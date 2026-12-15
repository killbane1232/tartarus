import sqlite3
import threading
import time
from unittest.mock import Mock, patch

import requests

import main
from database import db_manager as db
from services.huginn_client import HuginnBotAPIClient, HuginnBotAPIError
from tests.test_huginn_client import FakeResponse, FakeSession
from tests.test_main import FakeClient
from tests.test_turns import IsolatedGame


def command(index, chat="chat"):
    return {"from": "alice", "msg_id": str(index), "text": "Вперёд", "chat_id": chat}


def update(index):
    return {"cursor": index - 1, "update_id": index,
            "event": {"type": "message", "data": command(index)}}


def reader(*responses):
    return HuginnBotAPIClient(
        "http://bot-api", "test", session=FakeSession(responses)
    )


class InboxTest(IsolatedGame):
    def test_owner_change_stops_before_recovery_and_rename_keeps_queue(self):
        db.prepare_turn("chat", "old", lambda _: "answer")
        db.bind_owner("bot:first")
        db.enqueue_message("bot:first", command(1))
        db.init_db()
        with patch.object(main, "HuginnBotAPIClient") as api, patch.object(main, "run_workers") as run:
            api.return_value.get_me.return_value = {"username": "bot", "peer_key": "bot:second"}
            with self.assertRaisesRegex(RuntimeError, "another bot"):
                main.main()
            run.assert_not_called()
        for invalid in ("", "bot:", None, "bot", ":key"):
            with self.assertRaises(ValueError):
                db.bind_owner(invalid)
        self.assertEqual(db.next_message("bot:first"), command(1))
        db.bind_owner("renamed:first")
        self.assertEqual(db.next_message("renamed:first"), command(1))
        self.assertEqual([turn.msg_id for turn in db.pending_turns()], ["old"])

    def test_commit_precedes_ack_and_redelivery_is_idempotent(self):
        client = reader(
            FakeResponse(update(1)), FakeResponse(update(1)),
            FakeResponse({}, requests.Timeout()), FakeResponse(update(1)),
            FakeResponse({"status": "ok"}),
        )
        with patch.object(db, "enqueue_message", side_effect=sqlite3.OperationalError):
            with self.assertRaises(sqlite3.OperationalError):
                main.receive_update(client, "bot", "owner")
        self.assertEqual(len(client.session.calls), 1)
        self.assertEqual(db.inbox_count("owner"), 0)
        with self.assertRaises(HuginnBotAPIError):
            main.receive_update(client, "bot", "owner")
        self.assertEqual(db.inbox_count("owner"), 1)
        db.init_db()
        main.receive_update(client, "bot", "owner")
        self.assertEqual(db.inbox_count("owner"), 1)
        self.assertIsNone(db.next_message("other"))
        self.assertEqual(db.next_message("owner"), command(1))
        self.assertEqual(client.session.calls[0][2]["params"]["consumer"], "tartarus")
        self.assertEqual(client.session.calls[-1][1], "http://bot-api/api/v1/updates/ack")
        self.assertEqual(client.session.calls[-1][2]["json"],
                         {"consumer": "tartarus", "update_id": 1})

    def test_legacy_and_service_events(self):
        client = reader(
            FakeResponse({"event": update(2)["event"]}),
            FakeResponse({"event": None, "cursor": 2}),
            FakeResponse({"event": {"type": "file_ready"}, "update_id": 3, "cursor": 2}),
            FakeResponse({"status": "ok"}),
            FakeResponse({"event": update(4)["event"], "cursor": 3}),
        )
        for _ in range(3):
            main.receive_update(client, "bot", "owner")
        with self.assertRaises(HuginnBotAPIError):
            main.receive_update(client, "bot", "owner")
        self.assertEqual([call[0] for call in client.session.calls],
                         ["GET", "GET", "GET", "POST", "GET"])
        self.assertEqual(db.next_message("owner"), command(2))
        self.assertEqual(db.inbox_count("owner"), 1)

    def test_interruption_after_turn_commit(self):
        client = FakeClient()
        db.enqueue_message("owner", command(1))
        with patch.object(main, "handle_message", return_value="ответ") as render:
            with patch.object(db, "finish_message", side_effect=sqlite3.OperationalError):
                with self.assertRaises(sqlite3.OperationalError):
                    main.process_next(client, "bot", "owner")
            db.init_db()
            self.assertTrue(main.process_next(client, "bot", "owner"))
            render.assert_called_once()
        self.assertEqual(len(client.sent), 1)
        self.assertEqual(db.inbox_count("owner"), 0)

    def test_generation_error_preserves_order_and_allows_other_chats(self):
        for message in (command(1), command(2), command(3, "other")):
            db.enqueue_message("owner", message)
        with patch.object(main, "handle_message", side_effect=ValueError), self.assertLogs("main"):
            self.assertTrue(main.process_next(FakeClient(), "bot", "owner"))
        self.assertEqual(db.inbox_count("owner"), 3)
        self.assertEqual(db.next_message("owner"), command(3, "other"))

    def test_shutdown_mid_generation_with_full_queue(self):
        stop, generating, finish, done = (threading.Event() for _ in range(4))
        polling, client = Mock(), FakeClient()
        for index in range(3):
            db.enqueue_message("owner", command(index))

        def slow_render(*args):
            generating.set()
            finish.wait(3)
            return "ответ"

        process_next = main.process_next

        def observe(*args):
            try:
                return process_next(*args)
            finally:
                done.set()

        with patch.object(main, "handle_message", slow_render), patch.object(
            main, "event_queue_size", 3
        ), patch.object(main, "process_next", observe):
            thread = threading.Thread(
                target=main.run_workers, args=(polling, client, "bot", "owner", stop, .1)
            )
            thread.start()
            try:
                self.assertTrue(generating.wait(2))
                start = time.monotonic()
                stop.set()
                thread.join(1)
                self.assertFalse(thread.is_alive())
                self.assertLess(time.monotonic() - start, 1)
                self.assertEqual(db.inbox_count("owner"), 3)
                polling.poll_update.assert_not_called()
            finally:
                stop.set()
                finish.set()
                self.assertTrue(done.wait(2))
        db.init_db()
        self.assertEqual(db.next_message("owner"), command(1))
        self.assertEqual(db.inbox_count("owner"), 2)
