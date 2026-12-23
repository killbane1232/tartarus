import logging

import requests

from config.settings import (
    LLM_TIMEOUT,
    OPENAI_API_KEY,
    OPENAI_API_URL,
    OPENAI_MODEL,
)

# Настройка логгера
logger = logging.getLogger(__name__)


def check_openai_server() -> bool:
    """Проверка конфигурации OpenAI-совместимого сервера.

    У OpenAI-совместимого API нет дешёвого health-эндпоинта, поэтому
    проверяется только заданный адрес. Ошибки авторизации и сети
    обнаруживаются при первом реальном запросе.
    """
    return bool(OPENAI_API_URL and OPENAI_API_URL.strip())


def openai_chat(messages: list) -> str:
    """Один запрос к OpenAI-совместимому API, возвращает текст ответа модели.

    Работает с api.openai.com и с локальными/сторонними серверами,
    говорящими на том же протоколе (OpenRouter, LM Studio, vLLM, llama.cpp).
    Бросает requests.RequestException при ошибках сети и HTTP,
    ValueError при неожиданном формате ответа.
    """
    payload = {
        "model": OPENAI_MODEL,
        "messages": messages,
        "stream": False,
    }
    headers = {}
    if OPENAI_API_KEY and OPENAI_API_KEY.strip():
        headers["Authorization"] = f"Bearer {OPENAI_API_KEY}"

    logger.info(f"[OpenAI] Отправка запроса к модели {OPENAI_MODEL}...")
    logger.debug(f"[OpenAI] Адрес: {OPENAI_API_URL}")
    resp = requests.post(OPENAI_API_URL, json=payload, headers=headers, timeout=LLM_TIMEOUT)
    resp.raise_for_status()

    data = resp.json()
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as error:
        raise ValueError(f"Неожиданный формат ответа от OpenAI API: {error}")
    if not isinstance(content, str):
        raise ValueError(f"Неожиданный формат ответа от OpenAI API: {str(data)[:200]}")
    return content
