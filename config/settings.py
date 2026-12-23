import logging
import os


logger = logging.getLogger(__name__)


def _env_flag(*names: str, default: str = "true") -> bool:
    """Признак из окружения: первое непустое значение, иначе default."""
    for name in names:
        raw = os.getenv(name)
        if raw is not None and raw.strip():
            return raw.strip().lower() in {"1", "true", "yes", "on"}
    return default.strip().lower() in {"1", "true", "yes", "on"}


# ======== CONFIG ========
BOT_API_URL = os.getenv("BOT_API_URL", "http://localhost:8081")
BOT_API_TOKEN = os.getenv("BOT_API_TOKEN", "")
BOT_API_POLL_TIMEOUT = int(os.getenv("BOT_API_POLL_TIMEOUT", "25"))
BOT_API_REQUEST_TIMEOUT = int(os.getenv("BOT_API_REQUEST_TIMEOUT", "10"))

# ======== LLM ========
# Общий выключатель генерации. USE_LLM имеет приоритет над устаревшим USE_OLLAMA.
USE_LLM = _env_flag("USE_LLM", "USE_OLLAMA")

# Провайдер генерации: "ollama" или "openai" (любой OpenAI-совместимый API).
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "ollama").strip().lower()
if LLM_PROVIDER not in {"ollama", "openai"}:
    logger.warning("Неизвестный LLM_PROVIDER=%r, используется ollama", LLM_PROVIDER)
    LLM_PROVIDER = "ollama"

# Ollama: адрес с эндпоинтом /api/chat и заранее загруженная модель.
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434/api/chat")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "gpt-oss:20b")

# OpenAI-совместимый API (OpenAI, OpenRouter, LM Studio, vLLM и т.п.).
# Ключ может быть пустым для локальных серверов без авторизации.
OPENAI_API_URL = os.getenv(
    "OPENAI_API_URL", "https://api.openai.com/v1/chat/completions"
)
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
if LLM_PROVIDER == "openai" and not OPENAI_API_KEY.strip():
    logger.warning(
        "LLM_PROVIDER=openai, но OPENAI_API_KEY не задан: запросы пойдут без "
        "авторизации (подходит для локальных серверов), api.openai.com их отклонит"
    )

# Таймаут запросов к провайдеру генерации в секундах.
LLM_TIMEOUT = int(os.getenv("LLM_TIMEOUT", "1800"))

DND_DB_PATH = os.getenv("DND_DB_PATH", "dnd.db")

# DnD Game Constants
RACES = ["Человек", "Эльф", "Дварф", "Тифлинг", "Полурослик"]
CLASSES = {
    "Воин": {"hit_die": 10, "items": ["Меч", "Щит", "Кольчуга"]},
    "Маг": {"hit_die": 6, "items": ["Посох", "Книга заклинаний", "Мантия"]},
    "Разбойник": {"hit_die": 8, "items": ["Кинжал", "Лёгкий арбалет", "Кожаная броня"]},
    "Жрец": {"hit_die": 8, "items": ["Булава", "Священный символ", "Кольчуга"]}
}
