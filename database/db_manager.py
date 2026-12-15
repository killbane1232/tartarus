import json
import sqlite3
import threading
import uuid
from contextlib import closing
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Optional

from config.settings import DND_DB_PATH

if TYPE_CHECKING:
    from models import GameStateModel


@dataclass
class Game:
    """Снимок партии. Изменения попадут в SQLite только вместе с ответом."""

    chat_id: str
    state_json: Optional[str] = None
    pending_reset: Optional[dict] = None

    def load(self) -> Optional["GameStateModel"]:
        if self.state_json is None:
            return None
        from models import GameStateModel

        return GameStateModel.parse_raw(self.state_json)

    def save(self, state: "GameStateModel"):
        self.state_json = state.json(ensure_ascii=False)
        self.pending_reset = None


@dataclass(frozen=True)
class Turn:
    chat_id: str
    msg_id: str
    reply: str
    send_key: str
    delivery: str = "pending"
    reply_id: Optional[str] = None


def init_db():
    """Инициализация базы и обновление существующих сохранений без перезаписи."""
    database_path = Path(DND_DB_PATH)
    database_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(database_path)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS game_state (
                user_id TEXT PRIMARY KEY,
                state_json TEXT,
                pending_reset TEXT
            )
            """
        )
        columns = {row[1] for row in conn.execute("PRAGMA table_info(game_state)")}
        if "pending_reset" not in columns:
            conn.execute("ALTER TABLE game_state ADD COLUMN pending_reset TEXT")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS game_turns (
                chat_id TEXT NOT NULL,
                msg_id TEXT NOT NULL,
                reply TEXT NOT NULL,
                send_key TEXT UNIQUE NOT NULL,
                delivery TEXT NOT NULL DEFAULT 'pending'
                    CHECK (delivery IN ('pending', 'failed', 'sent', 'read')),
                reply_id TEXT,
                PRIMARY KEY (chat_id, msg_id)
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS pending_turns ON game_turns(delivery) "
            "WHERE delivery != 'read'"
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS game_inbox (
                owner TEXT NOT NULL,
                chat_id TEXT NOT NULL,
                msg_id TEXT NOT NULL,
                payload TEXT NOT NULL,
                retry_at INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(owner, chat_id, msg_id)
            )
            """
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS game_owner ("
            "slot INTEGER PRIMARY KEY CHECK(slot=1), peer_key TEXT NOT NULL)"
        )


def bind_owner(owner: str):
    """Проверить владельца до восстановления ответов и приёма новых ходов."""
    login, _, signing_key = owner.rpartition(":") if isinstance(owner, str) else ("", "", "")
    if not login.strip() or not signing_key.strip():
        raise ValueError("Bot API did not return a valid peer_key")
    with closing(sqlite3.connect(DND_DB_PATH)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT peer_key FROM game_owner WHERE slot=1").fetchone()
        if row is None:
            # В прежней схеме нет ключа бота. Привязка при первом запуске.
            conn.execute("INSERT INTO game_owner(slot,peer_key) VALUES(1,?)", (owner,))
        elif row[0] != owner:
            if row[0].rpartition(":")[2] != signing_key:
                raise RuntimeError("Game database belongs to another bot. Check DND_DB_PATH.")
            # Смена логина с сохранением ключа подписи сохраняет и очередь.
            conn.execute("UPDATE game_inbox SET owner=? WHERE owner=?", (owner, row[0]))
            conn.execute("UPDATE game_owner SET peer_key=? WHERE slot=1", (owner,))


def inbox_count(owner: str) -> int:
    with closing(sqlite3.connect(DND_DB_PATH)) as conn:
        return conn.execute(
            "SELECT count(*) FROM game_inbox WHERE owner=?", (owner,)
        ).fetchone()[0]


def enqueue_message(owner: str, message: dict):
    # Не сохраняем в очереди вложения и служебные поля события.
    payload = {key: message[key] for key in ("chat_id", "msg_id", "text", "from", "author_key")
               if key in message}
    with closing(sqlite3.connect(DND_DB_PATH)) as conn, conn:
        conn.execute(
            "INSERT INTO game_inbox(owner, chat_id, msg_id, payload) VALUES(?,?,?,?) "
            "ON CONFLICT(owner, chat_id, msg_id) DO NOTHING",
            (owner, message["chat_id"], message["msg_id"], json.dumps(payload, ensure_ascii=False)),
        )


def next_message(owner: str) -> Optional[dict]:
    # Ожидание повтора не должно менять порядок ходов в одной партии.
    with closing(sqlite3.connect(DND_DB_PATH)) as conn:
        row = conn.execute(
            """
            SELECT payload FROM game_inbox AS i
            WHERE owner=? AND retry_at<=CAST(strftime('%s','now') AS INTEGER)
              AND NOT EXISTS (
                 SELECT 1 FROM game_inbox AS earlier
                 WHERE earlier.owner=i.owner AND earlier.chat_id=i.chat_id
                   AND earlier.rowid<i.rowid
              )
            ORDER BY i.rowid LIMIT 1
            """, (owner,),
        ).fetchone()
        return json.loads(row[0]) if row else None


def finish_message(owner: str, message: dict, *, retry: bool = False):
    # Между записью хода и удалением события процесс может прерваться.
    # При повторе prepare_turn найдёт сохранённый ответ по chat_id и msg_id.
    action = (
        "UPDATE game_inbox SET retry_at=CAST(strftime('%s','now') AS INTEGER)+30"
        if retry else "DELETE FROM game_inbox"
    )
    with closing(sqlite3.connect(DND_DB_PATH)) as conn, conn:
        conn.execute(
            action + " WHERE owner=? AND chat_id=? AND msg_id=?",
            (owner, message["chat_id"], message["msg_id"]),
        )


def _store(conn, game):
    conn.execute(
        """
        INSERT INTO game_state (user_id, state_json, pending_reset) VALUES (?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            state_json=excluded.state_json, pending_reset=excluded.pending_reset
        """,
        (game.chat_id, game.state_json,
         json.dumps(game.pending_reset) if game.pending_reset else None),
    )


def save_state(user_id: str, state: "GameStateModel"):
    """Сохранение состояния вне обработки входящего сообщения."""
    game = Game(user_id)
    game.save(state)
    with closing(sqlite3.connect(DND_DB_PATH)) as conn, conn:
        _store(conn, game)


def _snapshot(conn, chat_id: str) -> Game:
    row = conn.execute(
        "SELECT state_json, pending_reset FROM game_state WHERE user_id = ?", (chat_id,)
    ).fetchone()
    if not row:
        return Game(chat_id)
    return Game(chat_id, row[0], json.loads(row[1]) if row[1] else None)


def load_state(user_id: str) -> Optional["GameStateModel"]:
    with closing(sqlite3.connect(DND_DB_PATH)) as conn:
        return _snapshot(conn, user_id).load()


def _find_turn(conn, chat_id: str, msg_id: str) -> Optional[Turn]:
    row = conn.execute(
        "SELECT reply, send_key, delivery, reply_id FROM game_turns "
        "WHERE chat_id = ? AND msg_id = ?", (chat_id, msg_id),
    ).fetchone()
    return Turn(chat_id, msg_id, *row) if row else None


# Один рабочий поток обрабатывает события. Блокировка также защищает от
# одновременных повторов при прямых вызовах обработчика из нескольких потоков.
_turn_lock = threading.Lock()


def prepare_turn(
    chat_id: str, msg_id: str, render: Callable[[Game], str]
) -> Optional[Turn]:
    """Сохранить ответ и партию атомарно или вернуть результат прежнего хода."""
    with _turn_lock, closing(sqlite3.connect(DND_DB_PATH)) as conn:
        for _ in range(3):
            previous = _find_turn(conn, chat_id, msg_id)
            if previous:
                return previous

            # Долгая генерация в Ollama не держит транзакцию SQLite.
            original = _snapshot(conn, chat_id)
            game = deepcopy(original)
            reply = render(game)
            if not reply:
                return None

            with conn:
                conn.execute("BEGIN IMMEDIATE")
                previous = _find_turn(conn, chat_id, msg_id)
                if previous:
                    return previous
                if _snapshot(conn, chat_id) != original:
                    # Другой процесс изменил партию, пока готовился ответ.
                    continue
                if game != original:
                    _store(conn, game)
                turn = Turn(chat_id, msg_id, reply, uuid.uuid4().hex)
                # Прямые вызовы игрового слоя без события не требуют доставки.
                if msg_id:
                    conn.execute(
                        "INSERT INTO game_turns (chat_id, msg_id, reply, send_key) "
                        "VALUES (?, ?, ?, ?)", (chat_id, msg_id, reply, turn.send_key),
                    )
                return turn
    raise RuntimeError("Партия изменилась во время подготовки хода")


def record_delivery(turn: Turn, delivery: str, reply_id: Optional[str] = None):
    """Фиксировать этапы отправки, не откатывая уже принятый ответ."""
    with closing(sqlite3.connect(DND_DB_PATH)) as conn, conn:
        conn.execute(
            """
            UPDATE game_turns SET delivery=?, reply_id=COALESCE(reply_id, ?)
            WHERE chat_id=? AND msg_id=? AND delivery != 'read'
              AND (delivery != 'sent' OR ? = 'read')
            """,
            (delivery, reply_id, turn.chat_id, turn.msg_id, delivery),
        )


def pending_turns():
    """Восстанавливать неотправленные ответы по порядку, без открытой транзакции."""
    last = 0
    with closing(sqlite3.connect(DND_DB_PATH)) as conn:
        while True:
            batch = conn.execute(
                "SELECT rowid, chat_id, msg_id, reply, send_key, delivery, reply_id "
                "FROM game_turns WHERE delivery != 'read' AND rowid > ? "
                "ORDER BY rowid LIMIT 32", (last,),
            ).fetchall()
            if not batch:
                return
            for last, *row in batch:
                yield Turn(*row)
