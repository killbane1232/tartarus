import os


# ======== CONFIG ========
BOT_API_URL = os.getenv("BOT_API_URL", "http://localhost:8081")
BOT_API_TOKEN = os.getenv("BOT_API_TOKEN", "")
BOT_API_POLL_TIMEOUT = int(os.getenv("BOT_API_POLL_TIMEOUT", "25"))
BOT_API_REQUEST_TIMEOUT = int(os.getenv("BOT_API_REQUEST_TIMEOUT", "10"))

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434/api/chat")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "gpt-oss:20b")
USE_OLLAMA = os.getenv("USE_OLLAMA", "true").lower() in {"1", "true", "yes", "on"}
DND_DB_PATH = os.getenv("DND_DB_PATH", "dnd.db")

# DnD Game Constants
RACES = ["Человек", "Эльф", "Дварф", "Тифлинг", "Полурослик"]
CLASSES = {
    "Воин": {"hit_die": 10, "items": ["Меч", "Щит", "Кольчуга"]},
    "Маг": {"hit_die": 6, "items": ["Посох", "Книга заклинаний", "Мантия"]},
    "Разбойник": {"hit_die": 8, "items": ["Кинжал", "Лёгкий арбалет", "Кожаная броня"]},
    "Жрец": {"hit_die": 8, "items": ["Булава", "Священный символ", "Кольчуга"]}
} 
