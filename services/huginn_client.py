import logging
from typing import Any, Dict, Optional

import requests


logger = logging.getLogger(__name__)


class HuginnBotAPIError(RuntimeError):
    """Ошибка обращения к Huginn Bot API."""


class HuginnBotAPIClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        request_timeout: int = 10,
        session: Optional[requests.Session] = None,
    ):
        if not base_url:
            raise ValueError("BOT_API_URL is required")
        if not token:
            raise ValueError("BOT_API_TOKEN is required")
        if request_timeout <= 0:
            raise ValueError("BOT_API_REQUEST_TIMEOUT must be positive")

        self.base_url = base_url.rstrip("/")
        self.request_timeout = request_timeout
        self.session = session or requests.Session()
        self.session.headers.update(
            {
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
            }
        )

    def _request(self, method: str, path: str, **kwargs) -> Any:
        try:
            response = self.session.request(
                method,
                f"{self.base_url}{path}",
                **kwargs,
            )
            response.raise_for_status()
            return response.json()
        except requests.RequestException as error:
            raise HuginnBotAPIError(f"Huginn Bot API request failed: {error}") from error
        except ValueError as error:
            raise HuginnBotAPIError("Huginn Bot API returned invalid JSON") from error

    def get_me(self) -> Dict[str, Any]:
        return self._request("GET", "/api/v1/me", timeout=self.request_timeout)

    def get_update(self, timeout: int = 25) -> Optional[Dict[str, Any]]:
        if timeout < 0 or timeout > 30:
            raise ValueError("BOT_API_POLL_TIMEOUT must be between 0 and 30")
        result = self._request(
            "GET",
            "/api/v1/updates",
            params={"timeout": timeout},
            timeout=timeout + self.request_timeout,
        )
        if not isinstance(result, dict):
            raise HuginnBotAPIError("Huginn Bot API returned an invalid update envelope")
        event = result.get("event")
        if event is not None and not isinstance(event, dict):
            raise HuginnBotAPIError("Huginn Bot API returned an invalid event")
        return event

    def send_message(self, chat_id: str, text: str) -> Dict[str, Any]:
        return self._request(
            "POST",
            "/api/v1/messages",
            json={"chat_id": chat_id, "text": text},
            timeout=self.request_timeout,
        )

    def mark_read(self, message_id: str) -> Dict[str, Any]:
        return self._request(
            "POST",
            "/api/v1/messages/read",
            json={"message_id": message_id},
            timeout=self.request_timeout,
        )
