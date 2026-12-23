import logging

import requests

from config.settings import LLM_TIMEOUT, OLLAMA_MODEL, OLLAMA_URL

# Настройка логгера
logger = logging.getLogger(__name__)


def check_ollama_server() -> bool:
    """Проверка доступности Ollama сервера"""
    try:
        # Проверяем доступность сервера
        health_url = OLLAMA_URL.replace("/api/chat", "/api/tags")
        response = requests.get(health_url, timeout=LLM_TIMEOUT)
        return response.status_code == 200
    except requests.RequestException:
        return False


def ollama_chat(messages: list) -> str:
    """Один запрос к Ollama, возвращает текст ответа модели.

    Бросает requests.RequestException при ошибках сети и HTTP,
    ValueError при неожиданном формате ответа.
    """
    payload = {
        "model": OLLAMA_MODEL,
        "messages": messages,
        "stream": False,
    }
    logger.info(f"[Ollama] Отправка запроса к модели {OLLAMA_MODEL}...")
    logger.debug(f"[Ollama] Адрес: {OLLAMA_URL}")
    resp = requests.post(OLLAMA_URL, json=payload, timeout=LLM_TIMEOUT)
    resp.raise_for_status()

    data = resp.json()
    message = data.get("message") if isinstance(data, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str):
        raise ValueError(f"Неожиданный формат ответа от Ollama: {str(data)[:200]}")
    return content
