# Tartarus

DnD-бот для сети Huginn с использованием Ollama для генерации контента. Tartarus
получает события и отправляет ответы через отдельный сервис
[Huginn Bot API](https://github.com/killbane1232/huginn-bot-api); Telegram больше
не используется.

## Флаг завершения приключения

### Описание
Флаг `is_adventure_completed` в модели `GameStateModel` используется для отслеживания состояния завершения приключения.

### Как работает флаг

#### В модели данных
```python
class GameStateModel(BaseModel):
    # ... другие поля ...
    is_adventure_completed: bool = False
```

#### Условия установки флага в `true`:
1. **Смерть персонажа** - когда HP игрока падает до 0 или ниже
2. **Достижение цели** - когда игрок выполняет основную задачу приключения:
   - Находит главное сокровище
   - Побеждает финального босса
   - Выполняет ключевую миссию

#### Логика в промпте для Ollama
AI-ведущий автоматически устанавливает флаг при следующих условиях:
- `hp <= 0` → `is_adventure_completed = true`
- Достижение основной цели приключения → `is_adventure_completed = true`

#### Обработка в интерфейсе
1. **Команда `/status`** - показывает статус завершения
2. **Команда `/story`** - включает информацию о финале
3. **Действия игрока** - при завершении показывает финальное сообщение

### Примеры сценариев завершения

#### Победа
```
🏆 ПРИКЛЮЧЕНИЕ ЗАВЕРШЕНО! Поздравляем с победой!
🎮 Начните новую игру командой /new [описание приключения]
```

#### Поражение (смерть)
```
💀 ИГРА ОКОНЧЕНА! Ваш персонаж погиб.
🎮 Начните новую игру командой /new [описание приключения]
```

### Техническая реализация

#### В `dnd_service.py`:
- Промпт для Ollama возвращает только изменения состояния (`StateChange`)
- Функция `apply_state_changes()` применяет изменения к состоянию игры
- AI автоматически определяет момент завершения и устанавливает флаг
- Безопасное применение изменений с проверкой валидности

#### В `message_handlers.py`:
- Проверка флага после каждого действия
- Разные сообщения для победы и поражения
- Блокировка дальнейших действий при завершении

#### Модель изменений состояния:
```python
class StateChange(BaseModel):
    player_hp_change: Optional[int] = None
    player_location_change: Optional[str] = None
    inventory_add: Optional[List[str]] = None
    inventory_remove: Optional[List[str]] = None
    room_items_add: Optional[List[str]] = None
    room_items_remove: Optional[List[str]] = None
    room_enemies_add: Optional[List[str]] = None
    room_enemies_remove: Optional[List[str]] = None
    room_description_change: Optional[str] = None
    room_friendly_npcs_add: Optional[List[str]] = None
    room_friendly_npcs_remove: Optional[List[str]] = None
    room_exits_reveal: Optional[List[str]] = None
    room_exits_hide: Optional[List[str]] = None
    room_exits_block: Optional[List[str]] = None
    room_exits_unblock: Optional[List[str]] = None
    is_adventure_completed: Optional[bool] = None
    last_action_description: Optional[str] = None
    ignore_action: bool = False
```

### Настройка условий завершения

Для изменения условий завершения отредактируйте промпт в `process_player_action()`:

```python
ПРАВИЛА ЗАВЕРШЕНИЯ ПРИКЛЮЧЕНИЯ:
9. Если игрок достиг основной цели приключения - установи is_adventure_completed = true.
10. Если игрок умирает (hp <= 0) - установи is_adventure_completed = true.
11. При завершении приключения добавь в last_action_description эпичное описание финала.
```

## Установка и запуск

### Docker Compose

`docker-compose.yml` запускает Tartarus и Huginn Bot API. Ollama и Muninn
должны быть запущены отдельно. Образ Bot API берётся из
`ghcr.io/killbane1232/huginn-bot-api:latest`; переменная `BOT_API_IMAGE`
позволяет выбрать другой образ или тег.

1. Создайте файл настроек:
```bash
cp .env.example .env
mkdir -p rns
cp rns-tcp.config rns/config
```

2. В `.env` задайте общий `BOT_API_TOKEN`, имя бота `HUGINN_USERNAME`,
   адрес Muninn `MUNINN_ADDR`, адрес Ollama `OLLAMA_URL` и модель
   `OLLAMA_MODEL`. Например:
```dotenv
BOT_API_URL=http://huginn-bot-api:8081
BOT_API_TOKEN=replace-with-a-long-random-token
HUGINN_USERNAME=tartarus
MUNINN_ADDR='rns://<32-hex-destination>'
OLLAMA_URL=http://host.docker.internal:11434/api/chat
OLLAMA_MODEL=gpt-oss:20b
```

Tartarus подключается к `http://huginn-bot-api:8081` по внутренней сети Compose
с заголовком `Authorization: Bearer <BOT_API_TOKEN>`. При старте он получает
идентичность через `GET /api/v1/me`, затем читает события через long polling
`GET /api/v1/updates` и отправляет ответы через `POST /api/v1/messages`.
Ядро Bot API связывается с Muninn и пирами только по RNS. Для `MUNINN_ADDR`
скопируйте из журнала запуска Muninn адрес `rns://` с 32 шестнадцатеричными
цифрами. В файле `rns/config` проверьте `target_host` и `target_port` доступного
TCP-узла Reticulum. Compose монтирует каталог `./rns` в `/app/data/rns`.
Выделите боту отдельный каталог с правом записи и сохраняйте его при обновлениях.

`host.docker.internal` указывает на хост Docker. Если Ollama или Muninn работают
на другом сервере, укажите его доступный из контейнера адрес. `OLLAMA_URL`
должен включать `/api/chat`. Выбранную модель заранее загрузите на сервере Ollama:
```bash
ollama pull gpt-oss:20b
```

Ollama должна слушать интерфейс, доступный контейнеру. Для сервера на хосте
при необходимости задайте `OLLAMA_HOST=0.0.0.0:11434` в окружении Ollama и
перезапустите её; способы настройки для разных ОС описаны в
[документации Ollama](https://docs.ollama.com/faq#how-do-i-configure-ollama-server).

3. Соберите и запустите бота из каталога `tartarus`:
```bash
docker compose up -d --build
docker compose logs -f tartarus
```

4. В Huginn добавьте бота по полному ключу `login:signature` и отправьте
   `/start`. В новой сети RNS поиск по имени работает среди известных
   контактов. Чтобы узнать ключ бота, запросите `peer_key` из `/me` в
   отдельном терминале, не открывая порт Bot API наружу.

```bash
docker compose exec -T tartarus python - <<'PY'
from os import environ
from services.huginn_client import HuginnBotAPIClient

client = HuginnBotAPIClient(environ["BOT_API_URL"], environ["BOT_API_TOKEN"])
print(client.get_me()["peer_key"])
PY
```

Для этой команды нужен образ Bot API с полем `peer_key` в `/me`.

Compose автоматически читает `.env`. Для смены модели измените `OLLAMA_MODEL`
в `.env` и выполните `docker compose up -d` либо переопределите её в shell:
```bash
OLLAMA_MODEL=llama3.2:3b docker compose up -d
```
Эта модель тоже должна быть заранее загружена на сервере Ollama.

SQLite сохраняется в volume `tartarus-data`, подключённом к `/app/data`.
При изменении `DND_DB_PATH` оставляйте БД внутри `/app/data`
(`data/dnd.db` из `.env.example` также указывает в этот каталог).
Ключи, идентичность и история Huginn Bot API сохраняются отдельно в `bot-data`.

### Сохранения и повторная доставка

При первом запуске Tartarus обновляет схему существующей SQLite на месте.
Для каждой пары `chat_id` и `msg_id` бот одной транзакцией сохраняет изменения
партии и готовый ответ в `game_turns`. Записи с текстами ответов хранятся
без автоматического удаления. Сохраняйте резервные копии обеих баз и используйте
отдельную базу игры для каждого бота.

Если отправка не подтверждена, при повторе события или перезапуске бот
продолжает доставку без нового обращения к Ollama. После таймаута повторяется
исходный запрос с прежним `Idempotency-Key`. Если Bot API сохранил ошибку
отправки, бот вызывает `/api/v1/messages/retry` с ID сохранённого ответа.
Для безопасных повторов нужен Bot API с поддержкой этих методов и сохранённым
журналом запросов. При HTTP 409 проверьте историю в Bot API, поскольку исход
отправки неизвестен.

Бот отмечает входящее сообщение прочитанным только после подтверждения
постановки ответа в очередь. Фактическая доставка игроку может занять время.
При ошибке отметки повторяется только эта отметка. События без `msg_id` бот
пропускает. Восстановление охватывает ходы, уже записанные в SQLite.

### Локальный запуск

1. Запустите `huginn_bot_api` и задайте ему `BOT_API_TOKEN` и
   `HUGINN_USERNAME`, адрес назначения `rns://…` в `MUNINN_ADDR` и путь к файлу
   интерфейсов Reticulum в `HUGINN_RNS_CONFIG`. Для запуска вне Docker замените
   `host.docker.internal` на адрес доступного узла.

2. Установите зависимости Tartarus:
```bash
pip install -r requirements.txt
```

3. Настройте окружение:
```bash
cp .env.example .env
export BOT_API_URL=http://localhost:8081
export BOT_API_TOKEN='тот же токен, что у huginn_bot_api'
export OLLAMA_URL=http://localhost:11434/api/chat
export OLLAMA_MODEL=gpt-oss:20b
export DND_DB_PATH=data/dnd.db
```

Переменные из `.env` автоматически не загружаются: перед локальным запуском
экспортируйте их в shell или передайте через Docker/Compose.

4. Настройте Ollama (опционально):
```bash
ollama pull gpt-oss:20b
```

5. Запустите бота:
```bash
python main.py
```

Для Docker передайте как минимум `BOT_API_URL` и `BOT_API_TOKEN`, а каталог
`/app/data` подключите как постоянный volume.

## Команды бота

- `/start` - приветствие и список команд
- `/new [описание]` — начать новую игру
- `/confirm <код>` — подтвердить замену сохранения
- `/cancel` — отменить замену
- `/character [имя]` - создать персонажа
- `/status` - показать статус игры
- `/story` - история приключения

Если в чате уже есть игра, бот пришлёт одноразовый код. В течение 10 минут
подтвердить замену или отменить её может автор запроса в том же чате. Новый
запрос, ход или смена персонажа аннулируют код. Бот проверяет стартовую
комнату, выходы и связность новой карты перед заменой сохранения.

## Структура проекта

```
tartarus/
├── config/          # Конфигурация
├── database/        # Работа с БД
├── handlers/        # Обработчики сообщений
├── models/          # Модели данных
├── services/        # Бизнес-логика
└── main.py         # Точка входа
```

## Возможности

### 🎮 **Игровой процесс:**
- Создание персонажей с рандомными характеристиками
- Исследование подземелий с комнатами
- Сбор предметов и сражения с врагами
- Система здоровья и инвентаря
- Взаимодействие с дружественными NPC
- Динамическое изменение описаний комнат
- Скрытые проходы и их поиск
- Блокировка выходов во время боя

### 📖 **Описания и история:**
- Описание приключения при создании игры
- Контекст истории и текущей ситуации
- Детальные описания действий игрока
- История приключения через команду `/story`

### 🤖 **AI интеграция:**
- Генерация подземелий с помощью Ollama
- Обработка действий игрока через AI
- Настраиваемые промпты для лучших результатов
- Fallback на подземелье по умолчанию при ошибках AI

### 🔧 **Технические особенности:**
- Модульная архитектура
- Сохранение состояния в SQLite
- Long polling событий через Huginn Bot API
- Ответы в личные и групповые Huginn-чаты
- Подробное логирование

## Технологии

- **requests** - HTTP-запросы к Huginn Bot API и Ollama
- **Pydantic** - Валидация данных и сериализация
- **SQLite** - База данных для сохранения состояния игры
- **Ollama** - Локальная LLM для генерации игрового контента

## Примеры действий

- "идти в Room2" - переход в другую комнату
- "взять факел" - подбор предмета
- "осмотреть комнату" - изучение окружения
- "атаковать скелет" - сражение с врагом
- "поговорить с библиотекарем" - взаимодействие с NPC
- "торговать с торговцем" - обмен предметами
- "зажечь факелы" - изменение окружения
- "открыть секретный проход" - изменение описания комнаты
- "осмотреть стену" - поиск скрытых проходов
- "нажать на камень" - активация секретных механизмов
- "сбежать из боя" - попытка бегства (может быть заблокирована)
- "пройти через ржавую дверь" - использование конкретного выхода

## Механизм изменений состояния

### Описание
Вместо возврата полного состояния игры, AI возвращает только изменения (`StateChange`), которые затем применяются к текущему состоянию через функцию `apply_state_changes()`.

### Преимущества нового подхода:
1. **Безопасность** - AI не может изменить непредвиденные части состояния
2. **Контроль** - все изменения проходят через валидацию
3. **Производительность** - передается только минимум данных
4. **Отладка** - легко отследить, что именно изменилось

### Примеры изменений:
```python
# Переход в другую комнату
changes = StateChange(
    player_location_change="Room2",
    last_action_description="Вы переходите в библиотеку."
)

# Подбор предмета
changes = StateChange(
    inventory_add=["Ключ"],
    room_items_remove=["Ключ"],
    last_action_description="Вы подбираете старинный ключ."
)

# Получение урона
changes = StateChange(
    player_hp_change=-5,
    last_action_description="Балка падает вам на голову! -5 HP"
)

# Игнорирование действия
changes = StateChange(
    ignore_action=True,
    last_action_description="Ничего не происходит."
)

# Изменение описания комнаты
changes = StateChange(
    room_description_change="Комната теперь освещена ярким светом факелов.",
    last_action_description="Вы зажигаете факелы, и комната наполняется теплым светом."
)

# Взаимодействие с NPC
changes = StateChange(
    inventory_add=["Зелье лечения"],
    inventory_remove=["Золотые монеты"],
    last_action_description="Торговец соглашается обменять ваши монеты на зелье лечения."
)

# NPC становится враждебным
changes = StateChange(
    room_enemies_add=["Разъяренный стражник"],
    room_friendly_npcs_remove=["Стражник"],
    last_action_description="Стражник разъярен вашими словами и готов к бою!"
)

# Обнаружение скрытого прохода
changes = StateChange(
    room_exits_reveal=["Room3"],
    last_action_description="Вы нажимаете на камень, и стена сдвигается, открывая секретный проход!"
)

# Блокировка выхода во время боя
changes = StateChange(
    room_exits_block=["Room2"],
    player_hp_change=-3,
    last_action_description="Скелет блокирует дверь! Вы получаете урон при попытке сбежать."
)

# Разблокировка после победы
changes = StateChange(
    room_exits_unblock=["Room2"],
    last_action_description="Теперь, когда враг повержен, выход снова свободен."
)
```

### Структура промпта для AI:
```python
Структура ответа:
{
  "player_hp_change": 0,
  "player_location_change": null,
  "inventory_add": [],
  "inventory_remove": [],
  "room_items_add": [],
  "room_items_remove": [],
  "room_enemies_add": [],
  "room_enemies_remove": [],
  "room_description_change": null,
  "room_friendly_npcs_add": [],
  "room_friendly_npcs_remove": [],
  "room_exits_reveal": [],
  "room_exits_hide": [],
  "room_exits_block": [],
  "room_exits_unblock": [],
  "is_adventure_completed": false,
  "last_action_description": "Описание действия",
  "ignore_action": false
}
```

## Система скрытых проходов и боя

### Скрытые проходы
- **Человекочитаемые имена**: Выходы имеют понятные названия ("Ржавая дверь", "Секретный проход")
- **Скрытые проходы**: Некоторые выходы скрыты (is_hidden=true) и не показываются игроку
- **Поиск проходов**: Игрок может найти скрытые проходы через исследование
- **Ограничения**: Игрок не может создавать новые проходы, только находить существующие

### Механика боя и блокировки
- **Блокировка выходов**: Враги могут блокировать выходы во время боя
- **Урон при бегстве**: Попытки сбежать из боя наносят урон игроку
- **Разблокировка**: Выходы разблокируются после победы над всеми врагами
- **Тактический выбор**: Игрок должен решить - сражаться или рисковать побегом
