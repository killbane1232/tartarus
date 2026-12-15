import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from database import db_manager as db
from main import process_event


class FakeClient:
    def __init__(self):
        self.sent = []
        self.read = []

    def send_message(self, chat_id, text, idempotency_key=None):
        self.sent.append((chat_id, text))
        return {"status": "ok", "message_id": "answer"}

    def mark_read(self, message_id):
        self.read.append(message_id)


class ProcessEventTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        settings = patch.object(db, "DND_DB_PATH", Path(directory.name) / "game.db")
        settings.start()
        self.addCleanup(settings.stop)
        db.init_db()

    @patch("main.handle_message", return_value="response")
    def test_incoming_message_is_answered_in_same_chat(self, handler):
        client = FakeClient()
        event = {
            "type": "message",
            "data": {
                "from": "alice",
                "chat_id": "alice:signature",
                "text": "/start",
                "msg_id": "message-1",
            },
        }

        self.assertTrue(process_event(event, client, "tartarus"))
        handler.assert_called_once_with(db.Game("alice:signature"), event["data"], "tartarus")
        self.assertEqual(client.sent, [("alice:signature", "response")])
        self.assertEqual(client.read, ["message-1"])

    @patch("main.handle_message")
    def test_outgoing_core_event_is_ignored(self, handler):
        client = FakeClient()
        event = {
            "type": "message",
            "data": {
                "from": "tartarus",
                "chat_id": "alice:signature",
                "text": "response",
            },
        }

        self.assertFalse(process_event(event, client, "tartarus"))
        handler.assert_not_called()
        self.assertEqual(client.sent, [])

    @patch("main.handle_message")
    def test_non_message_event_is_ignored(self, handler):
        client = FakeClient()

        self.assertFalse(
            process_event({"type": "file_ready", "data": {}}, client, "tartarus")
        )
        handler.assert_not_called()


if __name__ == "__main__":
    unittest.main()
