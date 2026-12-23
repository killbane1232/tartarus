import importlib
import os
import unittest
from unittest.mock import Mock, patch

import requests
from pydantic import BaseModel

import services.llm_service as llm_service
import services.ollama_service as ollama_service
import services.openai_service as openai_service
from config import settings as settings_module
from models import StateChange
from tests.test_huginn_client import FakeResponse


OPENAI_BODY = {"choices": [{"message": {"role": "assistant", "content": '{"value": 1}'}}]}
OLLAMA_BODY = {"message": {"role": "assistant", "content": '{"value": 2}'}}


class SimpleSchema(BaseModel):
    value: int


class OpenAIChatTest(unittest.TestCase):
    def test_chat_sends_openai_payload_with_bearer_token(self):
        with (
            patch.object(openai_service, "OPENAI_API_URL", "http://llm:9000/v1/chat/completions"),
            patch.object(openai_service, "OPENAI_MODEL", "gpt-4o-mini"),
            patch.object(openai_service, "OPENAI_API_KEY", "sk-test"),
            patch("requests.post", return_value=FakeResponse(OPENAI_BODY)) as post,
        ):
            content = openai_service.openai_chat([{"role": "user", "content": "привет"}])

        self.assertEqual(content, '{"value": 1}')
        url, kwargs = post.call_args[0][0], post.call_args[1]
        self.assertEqual(url, "http://llm:9000/v1/chat/completions")
        self.assertEqual(kwargs["json"], {
            "model": "gpt-4o-mini",
            "messages": [{"role": "user", "content": "привет"}],
            "stream": False,
        })
        self.assertEqual(kwargs["headers"], {"Authorization": "Bearer sk-test"})
        self.assertEqual(kwargs["timeout"], openai_service.LLM_TIMEOUT)

    def test_chat_omits_authorization_without_key(self):
        with (
            patch.object(openai_service, "OPENAI_API_KEY", ""),
            patch("requests.post", return_value=FakeResponse(OPENAI_BODY)) as post,
        ):
            openai_service.openai_chat([])

        self.assertEqual(post.call_args[1]["headers"], {})

    def test_chat_strips_key_before_building_header(self):
        with (
            patch.object(openai_service, "OPENAI_API_KEY", "  "),
            patch("requests.post", return_value=FakeResponse(OPENAI_BODY)) as post,
        ):
            openai_service.openai_chat([])

        self.assertEqual(post.call_args[1]["headers"], {})

    def test_chat_raises_value_error_on_unexpected_shape(self):
        for body in [{"error": {"message": "bad key"}}, {"choices": []}, {"choices": [{"message": {}}]}]:
            with self.subTest(body=body), patch("requests.post", return_value=FakeResponse(body)):
                with self.assertRaises(ValueError):
                    openai_service.openai_chat([])

    def test_chat_propagates_http_error(self):
        with patch("requests.post", return_value=FakeResponse({}, requests.HTTPError("401"))):
            with self.assertRaises(requests.HTTPError):
                openai_service.openai_chat([])

    def test_server_check_requires_only_url(self):
        with patch.object(openai_service, "OPENAI_API_URL", "  "):
            self.assertFalse(openai_service.check_openai_server())
        with patch.object(openai_service, "OPENAI_API_URL", "http://llm/v1/chat/completions"):
            self.assertTrue(openai_service.check_openai_server())


class OllamaChatTest(unittest.TestCase):
    def test_chat_sends_ollama_payload(self):
        messages = [{"role": "system", "content": "sys"}, {"role": "user", "content": "привет"}]
        with (
            patch.object(ollama_service, "OLLAMA_URL", "http://ollama:11434/api/chat"),
            patch.object(ollama_service, "OLLAMA_MODEL", "gpt-oss:20b"),
            patch("requests.post", return_value=FakeResponse(OLLAMA_BODY)) as post,
        ):
            content = ollama_service.ollama_chat(messages)

        self.assertEqual(content, '{"value": 2}')
        url, kwargs = post.call_args[0][0], post.call_args[1]
        self.assertEqual(url, "http://ollama:11434/api/chat")
        self.assertEqual(kwargs["json"], {
            "model": "gpt-oss:20b",
            "messages": messages,
            "stream": False,
        })
        self.assertNotIn("headers", kwargs)

    def test_chat_raises_value_error_on_unexpected_shape(self):
        for body in [{"error": "model not found"}, {}, {"message": {}}, {"message": {"content": 5}}]:
            with self.subTest(body=body), patch("requests.post", return_value=FakeResponse(body)):
                with self.assertRaises(ValueError):
                    ollama_service.ollama_chat([])

    def test_server_check_probes_tags_endpoint(self):
        with (
            patch.object(ollama_service, "OLLAMA_URL", "http://ollama:11434/api/chat"),
            patch("requests.get", return_value=Mock(status_code=200)) as get,
        ):
            self.assertTrue(ollama_service.check_ollama_server())
        self.assertEqual(get.call_args[0][0], "http://ollama:11434/api/tags")

    def test_server_check_false_on_network_error(self):
        with patch("requests.get", side_effect=requests.ConnectionError("down")):
            self.assertFalse(ollama_service.check_ollama_server())


class LLMValidationTest(unittest.TestCase):
    def call(self, content, provider="ollama", schema=SimpleSchema, **kwargs):
        chat = f"{provider}_chat"
        check = f"check_{provider}_server"
        with (
            patch.object(llm_service, "LLM_PROVIDER", provider),
            patch.object(llm_service, check, return_value=True),
            patch.object(llm_service, chat, side_effect=content) as call,
        ):
            return llm_service.llm_with_validation("prompt", schema, **kwargs), call

    def test_empty_prompt_short_circuits(self):
        with (
            patch.object(llm_service, "LLM_PROVIDER", "openai"),
            patch.object(llm_service, "check_openai_server", return_value=True),
            patch.object(llm_service, "openai_chat") as chat,
        ):
            self.assertIsNone(llm_service.llm_with_validation("   ", SimpleSchema))
        chat.assert_not_called()

    def test_unavailable_provider_returns_none_without_request(self):
        with (
            patch.object(llm_service, "LLM_PROVIDER", "ollama"),
            patch.object(llm_service, "check_ollama_server", return_value=False),
            patch.object(llm_service, "ollama_chat") as chat,
        ):
            self.assertIsNone(llm_service.llm_with_validation("prompt", SimpleSchema))
        chat.assert_not_called()

    def test_ollama_provider_receives_system_and_user_messages(self):
        result, call = self.call(['{"value": 42}'])
        self.assertEqual(result.value, 42)
        call.assert_called_once_with([
            {"role": "user", "content": "prompt"},
        ])
        result, call = self.call(['{"value": 42}'], system_prompt="sys")
        call.assert_called_with([
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "prompt"},
        ])

    def test_openai_provider_dispatches_to_openai_chat(self):
        result, call = self.call(['{"value": 7}'], provider="openai")
        self.assertEqual(result.value, 7)
        call.assert_called_once()

    def test_json_wrapped_in_markdown_fence_is_extracted(self):
        content = 'Вот ответ:\n```json\n{"value": 5}\n```\nНадеюсь, поможет!'
        result, _ = self.call([content])
        self.assertEqual(result.value, 5)

    def test_simple_response_marker_triggers_retry(self):
        result, call = self.call(["Okay", '{"value": 3}'])
        self.assertEqual(result.value, 3)
        self.assertEqual(call.call_count, 2)

    def test_invalid_json_retries_then_returns_none(self):
        result, call = self.call(["без JSON здесь"], retries=2)
        self.assertIsNone(result)
        self.assertEqual(call.call_count, 2)

    def test_validation_error_retries_with_same_prompt(self):
        result, call = self.call(['{"value": "не число"}', '{"value": 9}'])
        self.assertEqual(result.value, 9)
        self.assertEqual(call.call_count, 2)

    def test_state_change_schema_is_accepted(self):
        result, _ = self.call(['{"player_hp_change": -3, "last_action_description": "удар"}'],
                              schema=StateChange)
        self.assertEqual(result.player_hp_change, -3)
        self.assertEqual(result.last_action_description, "удар")

    def test_request_error_stops_retries_immediately(self):
        result, call = self.call([requests.ConnectionError("сеть упала")], retries=3)
        self.assertIsNone(result)
        call.assert_called_once()

    def test_timeout_retries(self):
        result, call = self.call([requests.Timeout("долго"), '{"value": 1}'])
        self.assertEqual(result.value, 1)
        self.assertEqual(call.call_count, 2)


class SettingsCompatTest(unittest.TestCase):
    """USE_LLM и LLM_PROVIDER читаются при импорте, поэтому проверяем reload."""

    def load(self, env):
        with patch.dict(os.environ, env, clear=True):
            return importlib.reload(settings_module)

    def tearDown(self):
        importlib.reload(settings_module)

    def test_generation_is_enabled_by_default(self):
        self.assertTrue(self.load({}).USE_LLM)

    def test_legacy_use_ollama_flag_still_disables_generation(self):
        self.assertFalse(self.load({"USE_OLLAMA": "false"}).USE_LLM)

    def test_use_llm_overrides_legacy_flag(self):
        self.assertTrue(self.load({"USE_OLLAMA": "false", "USE_LLM": "true"}).USE_LLM)

    def test_empty_use_llm_falls_back_to_legacy_flag(self):
        self.assertFalse(self.load({"USE_LLM": "", "USE_OLLAMA": "off"}).USE_LLM)

    def test_provider_defaults_to_ollama(self):
        self.assertEqual(self.load({}).LLM_PROVIDER, "ollama")

    def test_provider_is_case_insensitive(self):
        self.assertEqual(self.load({"LLM_PROVIDER": " OpenAI "}).LLM_PROVIDER, "openai")

    def test_unknown_provider_falls_back_with_warning(self):
        with self.assertLogs("config.settings", level="WARNING"):
            module = self.load({"LLM_PROVIDER": "gpt"})
        self.assertEqual(module.LLM_PROVIDER, "ollama")


if __name__ == "__main__":
    unittest.main()
