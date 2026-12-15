import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from database import db_manager as db
from handlers import message_handlers as handlers
from models import CharacterModel, DungeonModel, ExitModel, GameStateModel, RoomModel, StateChange
from services import dnd_service


def state(name="Игрок"):
    return GameStateModel(
        player=CharacterModel(
            name=name, race="Эльф", cls="Маг", hp=5, location="Room1", inventory=[]
        ),
        dungeon=DungeonModel(
            rooms={
                "Room1": RoomModel(
                    description="Зал", items=["Ключ"], enemies=[],
                    exits={"door": ExitModel(
                        target_room="Room2", name="Выход", is_blocked=True
                    )},
                ),
                "Room2": RoomModel(description="Сад", items=[], enemies=[], exits={}),
            }
        ),
    )


class IsolatedGame(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "game.db"
        settings = patch.object(db, "DND_DB_PATH", str(self.path))
        settings.start()
        self.addCleanup(settings.stop)
        db.init_db()

    def message(self, text="Бегу", msg_id="m1", chat="chat", actor="alice:key"):
        return handlers.process_message({
            "chat_id": chat, "text": text, "msg_id": msg_id, "author_key": actor,
        })


class TurnsTest(IsolatedGame):
    def test_existing_database_survives_repeated_upgrade(self):
        old = self.path.with_name("old.db")
        raw = state().json()
        with closing(sqlite3.connect(old)) as conn, conn:
            conn.execute("CREATE TABLE game_state(user_id TEXT PRIMARY KEY, state_json TEXT)")
            conn.execute("INSERT INTO game_state VALUES('chat', ?)", (raw,))
        with patch.object(db, "DND_DB_PATH", str(old)):
            db.init_db()
            self.assertIn("Игрок", self.message("/status"))
            db.init_db()
            self.assertEqual(db.load_state("chat"), state())
            with closing(sqlite3.connect(old)) as conn:
                self.assertEqual(conn.execute("SELECT state_json FROM game_state").fetchone()[0], raw)
                self.assertEqual(conn.execute("SELECT count(*) FROM game_turns").fetchone()[0], 1)

    def test_duplicate_turn_across_threads_and_restart(self):
        db.save_state("chat", state())
        with (
            patch.object(dnd_service, "USE_OLLAMA", True),
            patch.object(dnd_service, "ollama_with_validation",
                         return_value=StateChange(player_hp_change=-1)) as llm,
            ThreadPoolExecutor(max_workers=4) as pool,
        ):
            results = list(pool.map(lambda _: self.message(), range(8)))
            self.assertIn("HP: 4", results[0])
            self.assertEqual(results, [results[0]] * 8)
            db.init_db()
            self.assertEqual(self.message(), results[0])
            llm.assert_called_once()
        self.assertEqual(db.load_state("chat").player.hp, 4)

    def test_character_and_command_are_idempotent_per_chat(self):
        db.save_state("chat", state())
        db.save_state("other", state("Другой"))
        with patch.object(handlers, "generate_character", return_value=state("Аня").player) as gen:
            reply = self.message("/character Аня")
            self.assertEqual(self.message("/character Аня"), reply)
            gen.assert_called_once()
        self.assertIn("Другой", self.message("/status", chat="other"))
        self.assertEqual(db.load_state("chat").player.name, "Аня")

    def test_database_failure_after_state_update_rolls_everything_back(self):
        db.save_state("chat", state())
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("""CREATE TRIGGER broken_journal BEFORE INSERT ON game_turns
                            BEGIN SELECT RAISE(ABORT, 'disk error'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.message("/character Аня")
        self.assertEqual(db.load_state("chat"), state())
        with closing(sqlite3.connect(self.path)) as conn, conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM game_turns").fetchone()[0], 0)
            conn.execute("DROP TRIGGER broken_journal")
        self.assertIn("Аня", self.message("/character Аня"))

    def test_model_does_not_hold_write_lock_or_overwrite_concurrent_update(self):
        db.save_state("chat", state())
        calls = []

        def play(current, text):
            if not calls:
                db.save_state("chat", state("Новое сохранение"))
            calls.append(current.player.name)
            current.player.hp -= 1
            return current

        with patch.object(handlers, "process_player_action", side_effect=play):
            reply = self.message()
        self.assertEqual(calls, ["Игрок", "Новое сохранение"])
        self.assertIn("Новое сохранение", reply)
        self.assertEqual(db.load_state("chat").player.hp, 4)
