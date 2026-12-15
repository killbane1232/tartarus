import unittest

import requests

from services.huginn_client import HuginnBotAPIClient, HuginnBotAPIError


class FakeResponse:
    def __init__(self, body, error=None):
        self.body = body
        self.error = error

    def raise_for_status(self):
        if self.error:
            raise self.error

    def json(self):
        return self.body


class FakeSession:
    def __init__(self, responses):
        self.headers = {}
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.responses.pop(0)


class HuginnBotAPIClientTest(unittest.TestCase):
    def test_long_poll_uses_bearer_token_and_unwraps_event(self):
        event = {
            "type": "message",
            "data": {"chat_id": "alice:key", "text": "/start"},
        }
        session = FakeSession([FakeResponse({"event": event})])
        client = HuginnBotAPIClient(
            "http://bot-api:8081/", "secret", request_timeout=4, session=session
        )

        self.assertEqual(client.get_update(25), event)
        self.assertEqual(session.headers["Authorization"], "Bearer secret")
        method, url, kwargs = session.calls[0]
        self.assertEqual(method, "GET")
        self.assertEqual(url, "http://bot-api:8081/api/v1/updates")
        self.assertEqual(kwargs["params"], {"timeout": 25})
        self.assertEqual(kwargs["timeout"], 29)

    def test_send_message_uses_huginn_payload(self):
        session = FakeSession([FakeResponse({"status": "ok", "message_id": "answer"})])
        client = HuginnBotAPIClient("http://bot-api", "secret", session=session)

        client.send_message("alice:key", "hello")

        method, url, kwargs = session.calls[0]
        self.assertEqual(method, "POST")
        self.assertEqual(url, "http://bot-api/api/v1/messages")
        self.assertEqual(
            kwargs["json"], {"chat_id": "alice:key", "text": "hello"}
        )

    def test_http_error_has_domain_specific_exception(self):
        response_error = requests.HTTPError("401 Client Error")
        session = FakeSession([FakeResponse({}, response_error)])
        client = HuginnBotAPIClient("http://bot-api", "bad-token", session=session)

        with self.assertRaises(HuginnBotAPIError):
            client.get_me()

    def test_rejects_poll_timeout_unsupported_by_server(self):
        client = HuginnBotAPIClient(
            "http://bot-api", "secret", session=FakeSession([])
        )

        with self.assertRaises(ValueError):
            client.get_update(31)


if __name__ == "__main__":
    unittest.main()
