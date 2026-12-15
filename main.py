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
from database import db_manager as db
from services.huginn_client import (
    HuginnBotAPIClient,
    HuginnBotAPIError,
    HuginnSendError,
    validate_send_receipt,
)

# Настройка логирования
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)

# Получаем логгер для main модуля
logger = logging.getLogger(__name__)
event_queue_size = 256


def handle_message(game: db.Game, message: Dict[str, Any], bot_username: str) -> str:
    # Импорт игрового слоя отложен до обработки сообщения: служебные события и
    # проверка транспорта не должны зависеть от инициализации Ollama/Pydantic.
    from handlers.message_handlers import render_message

    return render_message(game, message, bot_username)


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

    msg_id = message.get("msg_id")
    if not isinstance(msg_id, str) or not msg_id.strip():
        logger.warning("Сообщение без msg_id пропущено")
        return False

    turn = db.prepare_turn(
        message["chat_id"], msg_id, lambda game: handle_message(game, message, bot_username)
    )
    return deliver_reply(turn, client) if turn else False


def deliver_reply(turn: db.Turn, client: HuginnBotAPIClient) -> bool:
    """Продолжить с последнего подтверждённого этапа без нового хода."""
    if turn.delivery == "read":
        return True
    if turn.delivery != "sent":
        try:
            if turn.reply_id:
                receipt = client.retry_message(turn.reply_id)
            else:
                receipt = client.send_message(
                    turn.chat_id, turn.reply, idempotency_key=turn.send_key
                )
            reply_id = validate_send_receipt(receipt, turn.reply_id)
        except HuginnBotAPIError as error:
            failed_id = error.message_id if isinstance(error, HuginnSendError) else None
            db.record_delivery(turn, "failed", failed_id)
            logger.warning("Ответ не подтверждён Bot API: %s", error)
            return False
        db.record_delivery(turn, "sent", reply_id)
    try:
        client.mark_read(turn.msg_id)
    except HuginnBotAPIError as error:
        logger.warning("Не удалось отметить сообщение прочитанным: %s", error)
    else:
        db.record_delivery(turn, "read")
    return True


def resume_replies(client: HuginnBotAPIClient):
    for turn in db.pending_turns():
        try:
            deliver_reply(turn, client)
        except Exception:
            logger.exception("Ошибка восстановления отправки ответа")


def event_worker(
    events: "queue.Queue[Optional[Dict[str, Any]]]",
    client: HuginnBotAPIClient,
    bot_username: str,
):
    """Последовательно обрабатывает сообщения, не останавливая long polling."""
    try:
        resume_replies(client)
    except Exception:
        logger.exception("Не удалось прочитать очередь ответов из SQLite")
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
    db.init_db()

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
