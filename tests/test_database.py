import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from database import db_manager


class FakeState:
    def json(self, ensure_ascii=False):
        return '{"game":"state"}'


class DatabaseTest(unittest.TestCase):
    def test_huginn_chat_id_is_stored_as_text(self):
        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "dnd.db"
            with patch.object(db_manager, "DND_DB_PATH", str(database_path)):
                db_manager.init_db()
                db_manager.save_state("alice:signature", FakeState())

            with sqlite3.connect(database_path) as conn:
                column_type = conn.execute(
                    "PRAGMA table_info(game_state)"
                ).fetchall()[0][2]
                rows = conn.execute(
                    "SELECT user_id, state_json FROM game_state ORDER BY user_id"
                ).fetchall()

            self.assertEqual(column_type, "TEXT")
            self.assertEqual(
                rows,
                [("alice:signature", '{"game":"state"}')],
            )


if __name__ == "__main__":
    unittest.main()
