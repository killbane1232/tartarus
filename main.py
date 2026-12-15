import logging
import signal
import sqlite3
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
subscription = "tartarus"
shutdown_timeout = 5.0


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


def resume_replies(client: HuginnBotAPIClient, stop=None):
    for turn in db.pending_turns():
        if stop is not None and stop.is_set():
            break
        try:
            deliver_reply(turn, client)
        except Exception:
            logger.exception("Ошибка восстановления отправки ответа")


def receive_update(client, bot_username, owner):
    event, update_id = client.poll_update(BOT_API_POLL_TIMEOUT, subscription)
    message = incoming_message(event, bot_username) if event else None
    if message:
        msg_id = message.get("msg_id")
        if isinstance(msg_id, str) and msg_id.strip():
            db.enqueue_message(owner, message)
        else:
            logger.warning("Сообщение без msg_id пропущено")
    # При ошибке SQLite управление сюда не дойдёт. До подтверждения сервер
    # повторит событие, уникальный ключ исключает дубль в локальной очереди.
    if update_id is not None:
        client.ack_update(subscription, update_id)


def poll_events(client, bot_username, owner, stop, ready):
    while not stop.is_set():
        try:
            if db.inbox_count(owner) >= event_queue_size:
                stop.wait(0.25)
                continue
            receive_update(client, bot_username, owner)
            ready.set()
        except (HuginnBotAPIError, sqlite3.Error):
            logger.exception("Не удалось получить или сохранить событие")
            stop.wait(5)


def process_next(client, bot_username, owner):
    message = db.next_message(owner)
    if message is None:
        return False
    try:
        process_event({"type": "message", "data": message}, client, bot_username)
    except Exception:
        logger.exception("Ошибка обработки сообщения, ход сохранён для повтора")
        db.finish_message(owner, message, retry=True)
    else:
        # Ответ уже в game_turns, даже если его отправка требует повтора.
        db.finish_message(owner, message)
    return True


def event_worker(client, bot_username, owner, stop, ready):
    try:
        resume_replies(client, stop)
    except Exception:
        logger.exception("Не удалось прочитать очередь ответов из SQLite")
    while not stop.is_set():
        ready.clear()
        try:
            if process_next(client, bot_username, owner):
                continue
        except sqlite3.Error:
            logger.exception("Ошибка чтения очереди ходов")
            stop.wait(1)
        ready.wait(1)


def run_workers(polling, messaging, username, owner, stop, timeout=shutdown_timeout):
    ready = threading.Event()
    workers = [
        threading.Thread(
            target=fn, args=(client, username, owner, stop, ready),
            name=name, daemon=True,
        )
        for fn, client, name in (
            (event_worker, messaging, "tartarus-message-worker"),
            (poll_events, polling, "tartarus-polling"),
        )
    ]
    for worker in workers:
        worker.start()
    try:
        while not stop.wait(0.5):
            if not all(worker.is_alive() for worker in workers):
                raise RuntimeError("Остановился рабочий поток Tartarus")
    finally:
        stop.set()
        ready.set()
        deadline = time.monotonic() + timeout
        for worker in workers:
            worker.join(max(0, deadline - time.monotonic()))
        if any(worker.is_alive() for worker in workers):
            logger.info("Время ожидания истекло. Очередь сохранена до перезапуска.")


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

    owner = me.get("peer_key")
    db.bind_owner(owner)
    logger.info("Tartarus запущен как Huginn-пользователь %s", bot_username)
    logger.info("Ожидание сообщений...")

    stop = threading.Event()

    def request_shutdown(signum, frame):
        stop.set()

    signal.signal(signal.SIGTERM, request_shutdown)
    signal.signal(signal.SIGINT, request_shutdown)
    run_workers(polling_client, messaging_client, bot_username, owner, stop)


if __name__ == "__main__":
    main()
