import json
import logging
from typing import List, Optional, Type

import requests
from pydantic import BaseModel, ValidationError

from config.settings import LLM_PROVIDER
from services.ollama_service import check_ollama_server, ollama_chat
from services.openai_service import check_openai_server, openai_chat

# Настройка логгера
logger = logging.getLogger(__name__)

# Ответы вида "Okay" или "the user sent" вместо JSON считаются мусором
# модели: их не стоит разбирать, лучше повторить запрос.
SIMPLE_RESPONSE_MARKERS = ["okay", "the user sent", "empty message", "just the word"]


def check_llm_server() -> bool:
    """Проверка доступности выбранного провайдера генерации"""
    if LLM_PROVIDER == "openai":
        return check_openai_server()
    return check_ollama_server()


def _chat(messages: List[dict]) -> str:
    """Один запрос к активному провайдеру, возвращает текст ответа модели"""
    if LLM_PROVIDER == "openai":
        return openai_chat(messages)
    return ollama_chat(messages)


def llm_with_validation(
    prompt: str,
    schema_model: Type[BaseModel],
    retries: int = 3,
    system_prompt: Optional[str] = None,
) -> Optional[BaseModel]:
    """Отправка запроса к LLM с валидацией JSON-ответа по Pydantic-схеме.

    Провайдер выбирается настройкой LLM_PROVIDER ("ollama" или "openai").
    Возвращает объект schema_model или None, если все попытки исчерпаны.
    """
    # Проверяем, что промпт не пустой
    if not prompt or not prompt.strip():
        logger.warning("[LLM] Пустой промпт")
        return None

    # Проверяем доступность выбранного провайдера
    if not check_llm_server():
        logger.error(f"[LLM] Сервер недоступен (провайдер: {LLM_PROVIDER})")
        return None

    messages = []

    # Добавляем системный промпт, если он есть
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})

    # Добавляем пользовательский промпт
    messages.append({"role": "user", "content": prompt})

    for attempt in range(retries):
        content = None
        try:
            content = _chat(messages)
            logger.info(f"[LLM] Получен ответ длиной {len(content)} символов")

            # Очищаем контент от лишних символов
            content = content.strip()
            if not content:
                logger.warning(f"[Attempt {attempt+1}] Пустой ответ от LLM")
                continue

            # Проверяем на простые ответы типа "Okay" или "the user sent"
            if any(marker in content.lower() for marker in SIMPLE_RESPONSE_MARKERS):
                logger.warning(
                    f"[Attempt {attempt+1}] LLM вернул простой ответ вместо JSON: {content}"
                )
                continue

            # Пытаемся найти JSON в ответе (модель может обёрнуть его в текст
            # или в ```-блок)
            json_start = content.find('{')
            json_end = content.rfind('}') + 1

            if json_start == -1 or json_end == 0:
                logger.warning(f"[Attempt {attempt+1}] JSON не найден в ответе: {content[:100]}...")
                continue

            json_content = content[json_start:json_end]
            logger.debug(f"[LLM] Извлечен JSON: {json_content[:100]}...")

            # Пытаемся распарсить JSON и проверить его по схеме
            data = json.loads(json_content)
            validated = schema_model.parse_obj(data)
            logger.info("[LLM] Успешная валидация данных")
            return validated

        except json.JSONDecodeError as e:
            logger.error(f"[Attempt {attempt+1}] JSON decode error: {e}")
            logger.debug(f"[LLM] Содержимое ответа: {(content or '')[:200]}...")
            continue
        except ValidationError as e:
            logger.error(f"[Attempt {attempt+1}] Validation error: {e}")
            continue
        except KeyError as e:
            logger.error(f"[Attempt {attempt+1}] Key error: {e}")
            continue
        except ValueError as e:
            # Неожиданный формат ответа провайдера
            logger.error(f"[Attempt {attempt+1}] {e}")
            continue
        except requests.exceptions.Timeout as e:
            logger.error(f"[Attempt {attempt+1}] Timeout error: {e}")
            continue
        except requests.RequestException as e:
            logger.error(f"[LLM] Request failed: {e}")
            break
        except Exception as e:
            logger.error(f"[Attempt {attempt+1}] Unexpected error: {e}")
            continue

    logger.error("[LLM] Все попытки исчерпаны, возвращаем None")
    return None
