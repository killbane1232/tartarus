import logging
import queue
import threading
import time
from typing import Any, Dict, Optional

from config.settings import (
    BOT_API_POLL_TIMEOUT,
    BOT_API_REQUEST_TIMEOUT,
    BOT_API_TOKEN,
    BOT_API_URL,
)
from services.huginn_client import HuginnBotAPIClient, HuginnBotAPIError

# Настройка логирования
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)

# Получаем логгер для main модуля
logger = logging.getLogger(__name__)
event_queue_size = 256


def handle_message(message: Dict[str, Any]) -> str:
    # Импорт игрового слоя отложен до обработки сообщения: служебные события и
    # проверка транспорта не должны зависеть от инициализации Ollama/Pydantic.
    from handlers.message_handlers import process_message

    return process_message(message)


def incoming_message(
    event: Dict[str, Any], bot_username: str
) -> Optional[Dict[str, Any]]:
    if event.get("type") != "message":
        return None

    message = event.get("data")
    if not isinstance(message, dict):
        logger.warning("Получено некорректное событие message")
        return None

    # Ядро публикует в очередь и входящие, и исходящие сообщения. Без этой
    # проверки бот начал бы отвечать на собственные ответы по кругу.
    if message.get("from") == bot_username:
        return None

    chat_id = message.get("chat_id")
    text = message.get("text")
    if (
        not isinstance(chat_id, str)
        or not chat_id
        or not isinstance(text, str)
        or not text
    ):
        return None
    return message


def process_event(
    event: Dict[str, Any], client: HuginnBotAPIClient, bot_username: str
) -> bool:
    """Обрабатывает одно входящее событие Huginn."""
    message = incoming_message(event, bot_username)
    if message is None:
        return False

    response = handle_message(message)
    if not response:
        return False

    client.send_message(message["chat_id"], response)
    message_id = message.get("msg_id")
    if isinstance(message_id, str) and message_id:
        try:
            client.mark_read(message_id)
        except HuginnBotAPIError as error:
            # Ответ уже принят Bot API. Ошибка необязательной read-квитанции не
            # должна останавливать обработку следующих сообщений.
            logger.warning("Не удалось отметить сообщение прочитанным: %s", error)
    return True


def event_worker(
    events: "queue.Queue[Optional[Dict[str, Any]]]",
    client: HuginnBotAPIClient,
    bot_username: str,
):
    """Последовательно обрабатывает сообщения, не останавливая long polling."""
    while True:
        event = events.get()
        try:
            if event is None:
                return
            process_event(event, client, bot_username)
        except Exception:
            logger.exception("Ошибка обработки сообщения")
        finally:
            events.task_done()


def main():
    """Основная функция запуска бота"""
    from database.db_manager import init_db

    init_db()

    polling_client = HuginnBotAPIClient(
        BOT_API_URL,
        BOT_API_TOKEN,
        request_timeout=BOT_API_REQUEST_TIMEOUT,
    )
    messaging_client = HuginnBotAPIClient(
        BOT_API_URL,
        BOT_API_TOKEN,
        request_timeout=BOT_API_REQUEST_TIMEOUT,
    )
    me = polling_client.get_me()
    bot_username = me.get("username")
    if not isinstance(bot_username, str) or not bot_username:
        raise RuntimeError("Huginn Bot API did not return the bot username")

    logger.info("Tartarus запущен как Huginn-пользователь %s", bot_username)
    logger.info("Ожидание сообщений...")

    events: "queue.Queue[Optional[Dict[str, Any]]]" = queue.Queue(event_queue_size)
    worker = threading.Thread(
        target=event_worker,
        args=(events, messaging_client, bot_username),
        name="tartarus-message-worker",
        daemon=True,
    )
    worker.start()

    try:
        while True:
            try:
                event = polling_client.get_update(BOT_API_POLL_TIMEOUT)
                if event and incoming_message(event, bot_username) is not None:
                    events.put(event)
            except HuginnBotAPIError:
                logger.exception("Ошибка long polling Huginn Bot API")
                time.sleep(5)
    except KeyboardInterrupt:
        logger.info("Бот остановлен.")
    finally:
        try:
            events.put_nowait(None)
        except queue.Full:
            pass


if __name__ == "__main__":
    main()
