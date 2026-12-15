import secrets
import time

from services.dnd_service import generate_character, generate_dungeon, process_player_action
from database.db_manager import Game, prepare_turn

def get_room_description(state):
    """Получение описания текущей комнаты"""
    current_room = state.dungeon.rooms[state.player.location]
    description = f"📍 {current_room.description}\n\n"
    
    if current_room.items:
        description += f"📦 Предметы: {', '.join(current_room.items)}\n"
    
    if current_room.enemies:
        description += f"⚔️ Враги: {', '.join(current_room.enemies)}\n"
    
    if current_room.friendly_npcs:
        description += f"👥 Дружественные NPC: {', '.join(current_room.friendly_npcs)}\n"
    
    # Отображаем только видимые и не заблокированные выходы
    visible_exits = []
    for exit_name, exit_info in current_room.exits.items():
        if not exit_info.is_hidden and not exit_info.is_blocked:
            visible_exits.append(exit_info.name)
    
    if visible_exits:
        description += f"🚪 Выходы: {', '.join(visible_exits)}\n"
    
    return description

def get_player_status(state):
    """Получение статуса игрока"""
    return f"👤 {state.player.name} ({state.player.race} {state.player.cls})\n❤️ HP: {state.player.hp}\n🎒 Инвентарь: {', '.join(state.player.inventory)}"

def get_adventure_info(state):
    """Получение информации о приключении"""
    info = ""
    if state.adventure_description:
        info += f"📖 {state.adventure_description}\n\n"
    if state.story_context:
        info += f"🎭 {state.story_context}\n\n"
    return info

def handle_start_command(chat_id: str) -> str:
    """Обработчик команды /start"""
    return "🎲 Привет! Я DnD бот.\n\nКоманды:\n/new [описание приключения] — начать новую игру\n/character [имя] — создать персонажа\n/status — показать статус\n/story — история приключения\n\nПросто пишите действия на русском языке!"

def valid_map(state) -> bool:
    """Проверить достижимость комнат, включая пути, которые можно открыть."""
    rooms = state.dungeon.rooms
    pending = [state.player.location]
    visited = set()
    while pending:
        location = pending.pop()
        if location in visited:
            continue
        if not location.strip() or location not in rooms:
            return False
        visited.add(location)
        pending.extend(exit_info.target_room for exit_info in rooms[location].exits.values())
    return len(visited) == len(rooms)


def handle_new_game_command(game: Game, adventure_prompt: str) -> str:
    """Менять сохранение только после проверки карты и подготовки ответа."""
    dungeon = generate_dungeon(adventure_prompt)
    if not dungeon or not valid_map(dungeon):
        return "❌ Ошибка генерации подземелья. Игра не изменена. Повторите /new."
    adventure_info = get_adventure_info(dungeon)
    status = get_player_status(dungeon)
    room_desc = get_room_description(dungeon)
    reply = f"🎮 Новая игра начата!\n\n{adventure_info}{status}\n\n{room_desc}"
    game.save(dungeon)
    return reply


def reset_command(game: Game, command: str, argument: str, actor: str) -> str:
    if command == "/new":
        if game.state_json is None:
            return handle_new_game_command(game, argument or None)
        code = secrets.token_hex(4)
        game.pending_reset = {
            "code": code, "actor": actor, "prompt": argument or None,
            "expires": time.time() + 600,
        }
        return (
            "Новая игра заменит сохранение всего чата. Для подтверждения "
            f"отправьте в течение 10 минут команду\n/confirm {code}\n"
            "Чтобы оставить текущую игру, отправьте /cancel."
        )

    request = game.pending_reset
    if not request or time.time() >= request["expires"]:
        game.pending_reset = None
        return "Нет активного запроса на замену игры. Начните заново с /new."
    if actor != request["actor"]:
        return "Подтвердить или отменить замену может только автор запроса."
    if command == "/cancel" and not argument:
        game.pending_reset = None
        return "Замена отменена. Текущая игра сохранена."
    if command != "/confirm" or argument != request["code"]:
        return "Проверьте команду и код подтверждения. Для отмены отправьте /cancel."
    game.pending_reset = None
    return handle_new_game_command(game, request["prompt"])


def handle_character_command(game: Game, text: str) -> str:
    """Обработчик команды /character"""
    parts = text.split(maxsplit=1)
    name = parts[1] if len(parts) > 1 else "Герой"
    char = generate_character(game.chat_id, name)
    state = game.load()
    if state:
        if char.location not in state.dungeon.rooms:
            char.location = state.player.location
        state.player = char
        adventure_info = get_adventure_info(state)
        status = get_player_status(state)
        room_desc = get_room_description(state)
        game.save(state)
        return f"✨ Персонаж {char.name} создан!\n\n{adventure_info}{status}\n\n{room_desc}"
    else:
        return "❌ Сначала начните игру: /new"

def handle_status_command(game: Game) -> str:
    """Обработчик команды /status"""
    state = game.load()
    if state:
        adventure_info = get_adventure_info(state)
        status = get_player_status(state)
        
        # Проверяем статус завершения
        if state.is_adventure_completed:
            if state.player.hp <= 0:
                completion_status = "💀 ИГРА ОКОНЧЕНА - Персонаж погиб"
            else:
                completion_status = "🏆 ПРИКЛЮЧЕНИЕ ЗАВЕРШЕНО - Победа!"
            
            return f"📊 Статус игры:\n\n{adventure_info}{status}\n\n{completion_status}\n\n🎮 Начните новую игру командой /new [описание приключения]"
        else:
            room_desc = get_room_description(state)
            return f"📊 Статус игры:\n\n{adventure_info}{status}\n\n{room_desc}"
    else:
        return "❌ Сначала начните игру: /new"

def handle_story_command(game: Game) -> str:
    """Обработчик команды /story"""
    state = game.load()
    if state:
        story = "📚 История приключения:\n\n"
        
        if state.adventure_description:
            story += f"🎯 Цель приключения:\n{state.adventure_description}\n\n"
        
        if state.story_context:
            story += f"🎭 Текущий контекст:\n{state.story_context}\n\n"
        
        if state.last_action_description:
            story += f"📝 Последнее действие:\n{state.last_action_description}\n\n"
        
        story += f"📍 Текущее местоположение: {state.player.location}"
        
        # Добавляем информацию о завершении
        if state.is_adventure_completed:
            if state.player.hp <= 0:
                story += "\n\n💀 ИГРА ОКОНЧЕНА - Персонаж погиб"
            else:
                story += "\n\n🏆 ПРИКЛЮЧЕНИЕ ЗАВЕРШЕНО - Победа!"
            
            story += "\n\n🎮 Начните новую игру командой /new [описание приключения]"
        
        return story
    else:
        return "❌ Сначала начните игру: /new"

def handle_player_action(game: Game, text: str) -> str:
    """Обработчик действий игрока"""
    state = game.load()
    if not state:
        return "❌ Сначала начните игру: /new"

    updated_state = process_player_action(state, text)
    if updated_state:
        game.save(updated_state)
        
        # Формируем ответ
        response = f"🎯 Действие: {text}\n\n"
        
        # Добавляем описание действия, если есть
        if updated_state.last_action_description:
            response += f"📝 {updated_state.last_action_description}\n\n"
        
        # Проверяем завершение приключения
        if updated_state.is_adventure_completed:
            if updated_state.player.hp <= 0:
                response += "💀 ИГРА ОКОНЧЕНА! Ваш персонаж погиб.\n\n"
            else:
                response += "🏆 ПРИКЛЮЧЕНИЕ ЗАВЕРШЕНО! Поздравляем с победой!\n\n"
            
            response += "🎮 Начните новую игру командой /new [описание приключения]"
            return response
        
        response += get_player_status(updated_state) + "\n\n"
        response += get_room_description(updated_state)
        
        return response
    else:
        return "❌ Ошибка обработки действия."

def render_message(game: Game, message: dict, bot_username: str = "") -> str:
    """Подготовить изменения и текст ответа без записи в базу."""
    text = message["text"].strip()
    if not text:
        return ""
    if not text.startswith("/"):
        return handle_player_action(game, text)
    parts = text.split(maxsplit=1)
    command, addressed, target = parts[0].partition("@")
    if addressed and (not target or target != bot_username):
        return ""
    if command == "/start":
        return handle_start_command(game.chat_id)
    if command in ("/new", "/confirm", "/cancel"):
        actor = message.get("author_key") or message.get("from") or game.chat_id
        return reset_command(game, command, parts[1] if len(parts) > 1 else "", actor)
    if command == "/character":
        return handle_character_command(game, text)
    if command == "/status":
        return handle_status_command(game)
    if command == "/story":
        return handle_story_command(game)
    return "Неизвестная команда. Список команд доступен по /start."


def process_message(message: dict, bot_username: str = "") -> str:
    """Возвращает тот же ответ при повторной обработке входящего сообщения."""
    chat_id, text = message.get("chat_id"), message.get("text")
    if not isinstance(chat_id, str) or not chat_id or not isinstance(text, str) or not text:
        return ""
    turn = prepare_turn(
        chat_id, message.get("msg_id", ""), lambda game: render_message(game, message, bot_username)
    )
    return turn.reply if turn else ""
