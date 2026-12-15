import logging
from typing import Any, Dict, Optional

import requests


logger = logging.getLogger(__name__)


class HuginnBotAPIError(RuntimeError):
    """Ошибка обращения к Huginn Bot API."""


class HuginnSendError(HuginnBotAPIError):
    """Bot API сохранил ошибку, повтор возможен по ID сообщения."""

    def __init__(self, message_id: Optional[str]):
        self.message_id = message_id
        super().__init__("Huginn Bot API did not queue the reply")


def validate_send_receipt(receipt: Any, expected_id: Optional[str] = None) -> str:
    """v1 подтверждает локальную запись даже при отказе в постановке в очередь."""
    if not isinstance(receipt, dict):
        raise HuginnBotAPIError("Invalid send receipt")
    message = receipt.get("message", {})
    if not isinstance(message, dict):
        raise HuginnBotAPIError("Invalid message in send receipt")
    message_id = receipt.get("message_id", message.get("msg_id"))
    if message_id is not None and (
        not isinstance(message_id, str)
        or not message_id.strip()
        or message.get("msg_id", message_id) != message_id
        or (expected_id and message_id != expected_id)
    ):
        raise HuginnBotAPIError("Invalid reply ID")
    if (receipt.get("queued") is False or receipt.get("send_error")
            or message.get("send_error")):
        raise HuginnSendError(message_id)
    if (receipt.get("status") != "ok" or not message_id or receipt.get("error")
            or receipt.get("queued", True) is not True):
        raise HuginnBotAPIError("Unconfirmed send receipt")
    return message_id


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
        return self.poll_update(timeout)[0]

    def poll_update(self, timeout: int, consumer: Optional[str] = None):
        if timeout < 0 or timeout > 30:
            raise ValueError("BOT_API_POLL_TIMEOUT must be between 0 and 30")
        result = self._request(
            "GET",
            "/api/v1/updates",
            params={"timeout": timeout, **({"consumer": consumer} if consumer else {})},
            timeout=timeout + self.request_timeout,
        )
        if not isinstance(result, dict):
            raise HuginnBotAPIError("Huginn Bot API returned an invalid update envelope")
        event = result.get("event")
        if event is not None and not isinstance(event, dict):
            raise HuginnBotAPIError("Huginn Bot API returned an invalid event")
        # Старый Bot API не поддерживает именованные подписки и не даёт cursor.
        update_id = result.get("update_id")
        if consumer and ("cursor" in result or update_id is not None) and event is not None:
            if type(update_id) is not int or update_id <= 0:
                raise HuginnBotAPIError("Missing or invalid update_id")
            return event, update_id
        return event, None

    def ack_update(self, consumer: str, update_id: int):
        result = self._request(
            "POST", "/api/v1/updates/ack",
            json={"consumer": consumer, "update_id": update_id},
            timeout=self.request_timeout,
        )
        if not isinstance(result, dict) or result.get("status") != "ok":
            raise HuginnBotAPIError("Unconfirmed update acknowledgement")

    def send_message(
        self, chat_id: str, text: str, idempotency_key: Optional[str] = None
    ) -> Dict[str, Any]:
        receipt = self._request(
            "POST",
            "/api/v1/messages",
            json={"chat_id": chat_id, "text": text},
            headers={"Idempotency-Key": idempotency_key} if idempotency_key else {},
            timeout=self.request_timeout,
        )
        validate_send_receipt(receipt)
        return receipt

    def retry_message(self, message_id: str) -> Dict[str, Any]:
        receipt = self._request(
            "POST",
            "/api/v1/messages/retry",
            json={"message_id": message_id},
            timeout=self.request_timeout,
        )
        validate_send_receipt(receipt, message_id)
        return receipt

    def mark_read(self, message_id: str) -> Dict[str, Any]:
        receipt = self._request(
            "POST",
            "/api/v1/messages/read",
            json={"message_id": message_id},
            timeout=self.request_timeout,
        )
        if not isinstance(receipt, dict) or receipt.get("status") != "ok":
            raise HuginnBotAPIError("Unconfirmed read receipt")
        return receipt
