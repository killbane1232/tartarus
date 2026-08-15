import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from config.settings import DND_DB_PATH

if TYPE_CHECKING:
    from models import GameStateModel


def init_db():
    """Инициализация базы данных"""
    database_path = Path(DND_DB_PATH)
    database_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(database_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS game_state (
                user_id TEXT PRIMARY KEY,
                state_json TEXT
            )
            """
        )


def save_state(user_id: str, state: "GameStateModel"):
    """Сохранение состояния игры пользователя"""
    with sqlite3.connect(DND_DB_PATH) as conn:
        conn.execute(
            "REPLACE INTO game_state (user_id, state_json) VALUES (?, ?)",
            (user_id, state.json(ensure_ascii=False)),
        )


def load_state(user_id: str) -> Optional["GameStateModel"]:
    """Загрузка состояния игры пользователя"""
    from models import GameStateModel

    with sqlite3.connect(DND_DB_PATH) as conn:
        row = conn.execute(
            "SELECT state_json FROM game_state WHERE user_id = ?", (user_id,)
        ).fetchone()
    if row:
        return GameStateModel.parse_raw(row[0])
    return None
