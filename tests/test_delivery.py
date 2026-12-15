import sqlite3
from contextlib import closing
from unittest.mock import patch

import requests

import main
from database import db_manager as db
from models import StateChange
from services import dnd_service
from services.huginn_client import HuginnBotAPIClient
from tests.test_huginn_client import FakeResponse, FakeSession
from tests.test_turns import IsolatedGame, state


accepted = {"status": "ok", "message_id": "answer", "message": {"msg_id": "answer"}}
read = {"status": "ok"}


class DeliveryTest(IsolatedGame):
    def setUp(self):
        super().setUp()
        db.save_state("chat", state())
        self.event = {
            "type": "message",
            "data": {"from": "alice", "chat_id": "chat", "msg_id": "turn", "text": "Бегу"},
        }
        enabled = patch.object(dnd_service, "USE_OLLAMA", True)
        enabled.start()
        self.addCleanup(enabled.stop)
        model = patch.object(
            dnd_service, "ollama_with_validation", return_value=StateChange(player_hp_change=-1)
        )
        self.llm = model.start()
        self.addCleanup(model.stop)

    def client(self, *receipts):
        session = FakeSession([
            FakeResponse({}, error=r) if isinstance(r, Exception) else FakeResponse(r)
            for r in receipts
        ])
        return HuginnBotAPIClient("http://bot-api", "secret", session=session)

    def process(self, client):
        return main.process_event(self.event, client, "tartarus")

    def saved(self):
        with closing(sqlite3.connect(self.path)) as conn:
            return conn.execute(
                "SELECT delivery, reply_id FROM game_turns WHERE msg_id='turn'"
            ).fetchone()

    def test_confirmed_duplicate_does_not_send_or_mark_twice(self):
        client = self.client(accepted, read)
        self.assertTrue(self.process(client))
        db.init_db()
        self.assertTrue(self.process(client))
        self.assertEqual(self.saved(), ("read", "answer"))
        self.assertEqual(list(db.pending_turns()), [])
        send, mark = client.session.calls
        self.assertEqual(send[1], "http://bot-api/api/v1/messages")
        self.assertEqual(mark[1], "http://bot-api/api/v1/messages/read")
        self.assertEqual(mark[2]["json"], {"message_id": "turn"})
        self.llm.assert_called_once()
        self.assertEqual(db.load_state("chat").player.hp, 4)

    def test_unconfirmed_200_never_marks_read(self):
        for i, body in enumerate([
            None, {}, [], {"message_id": "id"}, {"status": "ok"},
            {"status": "failed", "message_id": "id"},
            {"status": "ok", "message": {"send_error": "unknown"}},
            {**accepted, "queued": False}, {**accepted, "send_error": "offline"},
            {**accepted, "message": {"send_error": "unknown"}},
            {**accepted, "message": {"msg_id": "other"}},
        ]):
            with self.subTest(body=body), self.assertLogs("main", level="WARNING"):
                self.event["data"]["msg_id"] = f"turn-{i}"
                client = self.client(body)
                self.assertFalse(self.process(client))
                self.assertEqual(len(client.session.calls), 1)
        self.assertTrue(all(turn.delivery == "failed" for turn in db.pending_turns()))

    def test_failed_receipt_retries_saved_id_on_worker_start(self):
        client = self.client({
            **accepted, "queued": False, "send_error": "recipient not found"
        })
        with self.assertLogs("main", level="WARNING"):
            self.assertFalse(self.process(client))
        self.assertEqual(self.saved(), ("failed", "answer"))
        db.init_db()
        retry = self.client({"status": "ok", "message": {"msg_id": "answer"}}, read)
        db.enqueue_message("bot", self.event["data"])
        main.resume_replies(retry)
        self.assertTrue(main.process_next(retry, "tartarus", "bot"))
        send, mark = retry.session.calls
        self.assertEqual(send[1], "http://bot-api/api/v1/messages/retry")
        self.assertEqual(send[2]["json"], {"message_id": "answer"})
        self.assertEqual(mark[2]["json"], {"message_id": "turn"})
        self.assertEqual(self.saved(), ("read", "answer"))
        self.llm.assert_called_once()

    def test_legacy_nested_send_error_preserves_retry_id_on_another_failure(self):
        client = self.client(
            {"status": "ok", "message": {"msg_id": "legacy", "send_error": "unknown"}},
            requests.HTTPError("502"),
            {"status": "ok", "message": {"msg_id": "wrong"}},
        )
        with self.assertLogs("main", level="WARNING"):
            self.assertFalse(self.process(client))
            self.assertFalse(self.process(client))
            self.assertFalse(self.process(client))
        self.assertEqual(self.saved(), ("failed", "legacy"))
        self.assertEqual(len(client.session.calls), 3)
        self.llm.assert_called_once()

    def test_timeout_reuses_exact_reply_and_idempotency_key_after_restart(self):
        first = self.client(requests.Timeout("response lost"))
        with self.assertLogs("main", level="WARNING"):
            self.assertFalse(self.process(first))
        self.assertEqual(self.saved(), ("failed", None))
        db.init_db()
        resumed = self.client(accepted, read)
        main.resume_replies(resumed)
        self.assertEqual(resumed.session.calls[0], first.session.calls[0])
        self.assertTrue(first.session.calls[0][2]["headers"]["Idempotency-Key"])
        self.assertEqual(self.saved(), ("read", "answer"))
        self.llm.assert_called_once()
        self.assertEqual(db.load_state("chat").player.hp, 4)

    def test_read_receipt_failure_resumes_only_read(self):
        client = self.client(accepted, {"error": "failed"})
        with self.assertLogs("main", level="WARNING"):
            self.assertTrue(self.process(client))
        self.assertEqual(self.saved(), ("sent", "answer"))
        db.init_db()
        resumed = self.client(read)
        main.resume_replies(resumed)
        self.assertEqual(len(resumed.session.calls), 1)
        self.assertEqual(resumed.session.calls[0][1], "http://bot-api/api/v1/messages/read")
        self.assertEqual(self.saved(), ("read", "answer"))
        self.llm.assert_called_once()

    def test_missing_event_id_cannot_start_a_turn(self):
        del self.event["data"]["msg_id"]
        with self.assertLogs("main", level="WARNING"):
            self.assertFalse(self.process(self.client()))
        self.llm.assert_not_called()
        self.assertEqual(db.load_state("chat"), state())

    def test_crash_before_send_recovers_committed_command_with_same_code(self):
        self.event["data"]["text"] = "/new@tartarus Город"
        with patch.object(main, "deliver_reply", side_effect=RuntimeError("crash")):
            with self.assertRaises(RuntimeError):
                self.process(self.client())
        turn, = db.pending_turns()
        self.assertIn("/confirm ", turn.reply)
        db.init_db()
        resumed = self.client(accepted, read)
        main.resume_replies(resumed)
        self.assertEqual(resumed.session.calls[0][2]["json"]["text"], turn.reply)
        self.assertTrue(self.process(resumed))
        self.assertEqual(self.saved(), ("read", "answer"))
        self.assertEqual(db.load_state("chat"), state())
        self.llm.assert_not_called()

    def test_paged_recovery_skips_ten_thousand_completed_turns(self):
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.executemany(
                "INSERT INTO game_turns(chat_id, msg_id, reply, send_key, delivery) "
                "VALUES ('chat', ?, 'reply', ?, ?)",
                ((str(i), f"key-{i}", "read" if i < 10_000 else "pending")
                 for i in range(10_070)),
            )
        resumed = []
        for turn in db.pending_turns():
            resumed.append(turn.msg_id)
            db.record_delivery(turn, "sent", f"reply-{turn.msg_id}")
            db.record_delivery(turn, "read")
        self.assertEqual(resumed, [str(i) for i in range(10_000, 10_070)])
        self.assertEqual(list(db.pending_turns()), [])
