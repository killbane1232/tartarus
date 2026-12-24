use crate::bot::Message;
use crate::model::{Change, Character, State};
use anyhow::{Context, Result};
use serde::{Deserialize, Serialize};
use std::time::{SystemTime, UNIX_EPOCH};

const RACES: [&str; 5] = ["Человек", "Эльф", "Дварф", "Тифлинг", "Полурослик"];
const CLASSES: [(&str, i64, [&str; 3]); 4] = [
    ("Воин", 10, ["Меч", "Щит", "Кольчуга"]),
    ("Маг", 6, ["Посох", "Книга заклинаний", "Мантия"]),
    (
        "Разбойник",
        8,
        ["Кинжал", "Лёгкий арбалет", "Кожаная броня"],
    ),
    ("Жрец", 8, ["Булава", "Священный символ", "Кольчуга"]),
];
const HELP: &str = "🎲 Привет! Я DnD бот.

Команды:
/new [описание приключения] — начать новую игру
/character [имя] — создать персонажа
/status — показать статус
/story — история приключения

Просто пишите действия на русском языке!";
const NO_SAVE: &str = "❌ Сначала начните игру: /new";
const RESTART: &str = "🎮 Начните новую игру командой /new [описание приключения]";

pub fn creation_prompt() -> String {
    let classes: serde_json::Map<String, serde_json::Value> = CLASSES
        .iter()
        .map(|(name, die, items)| {
            (
                name.to_string(),
                serde_json::json!({"hit_die":die,"items":items}),
            )
        })
        .collect();
    include_str!("prompts/dungeon.txt")
        .replace("{RACES}", &serde_json::json!(RACES).to_string())
        .replace("{CLASSES}", &serde_json::Value::Object(classes).to_string())
}

fn character(name: &str) -> Character {
    let (cls, die, items) = CLASSES[fastrand::usize(..CLASSES.len())];
    Character {
        name: if name.is_empty() { "Герой" } else { name }.to_owned(),
        race: RACES[fastrand::usize(..RACES.len())].into(),
        cls: cls.into(),
        hp: die + fastrand::i64(0..=3),
        inventory: items.map(str::to_owned).into(),
        location: "Room1".into(),
    }
}

pub trait Narrator {
    fn create(&self, prompt: Option<&str>) -> Option<State>;
    fn action(&self, state: &State, action: &str) -> Change;
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq)]
pub struct Reset {
    code: String,
    actor: String,
    prompt: Option<String>,
    expires: f64,
}

#[derive(Default, Debug, PartialEq, Clone)]
pub struct Game {
    // Defer decoding until a command needs the state. /start and /new can
    // still recover a save encoded by an earlier release.
    pub state_json: Option<String>,
    pub pending_reset: Option<Reset>,
}

impl Game {
    fn save(&mut self, state: &State) -> Result<()> {
        self.state_json = Some(serde_json::to_string(state)?);
        self.pending_reset = None;
        Ok(())
    }

    fn new_game(&mut self, narrator: &impl Narrator, prompt: Option<&str>) -> Result<String> {
        let Some(state) = narrator.create(prompt).filter(State::valid_map) else {
            return Ok("❌ Ошибка генерации подземелья. Игра не изменена. Повторите /new.".into());
        };
        let details = state.details()?;
        self.save(&state)?;
        Ok(format!("🎮 Новая игра начата!\n\n{details}"))
    }

    fn reset(
        &mut self,
        narrator: &impl Narrator,
        command: &str,
        arg: &str,
        actor: &str,
        now: f64,
    ) -> Result<String> {
        if command == "/new" {
            let prompt = (!arg.is_empty()).then_some(arg);
            if self.state_json.is_none() {
                return self.new_game(narrator, prompt);
            }
            let code = uuid::Uuid::new_v4().simple().to_string()[..8].to_owned();
            self.pending_reset = Some(Reset {
                code: code.clone(),
                actor: actor.to_owned(),
                prompt: prompt.map(str::to_owned),
                expires: now + 600.0,
            });
            return Ok(format!(
                "Новая игра заменит сохранение всего чата. Для подтверждения отправьте в течение 10 минут команду\n/confirm {code}\nЧтобы оставить текущую игру, отправьте /cancel."
            ));
        }
        let Some(request) = self.pending_reset.as_ref().filter(|r| r.expires > now) else {
            self.pending_reset = None;
            return Ok("Нет активного запроса на замену игры. Начните заново с /new.".into());
        };
        if request.actor != actor {
            return Ok("Подтвердить или отменить замену может только автор запроса.".into());
        }
        if command == "/cancel" && arg.is_empty() {
            self.pending_reset = None;
            return Ok("Замена отменена. Текущая игра сохранена.".into());
        }
        if command != "/confirm" || arg != request.code {
            return Ok(
                "Проверьте команду и код подтверждения. Для отмены отправьте /cancel.".into(),
            );
        }
        let prompt = self.pending_reset.take().and_then(|r| r.prompt);
        self.new_game(narrator, prompt.as_deref())
    }

    pub fn render(
        &mut self,
        message: &Message,
        username: &str,
        narrator: &impl Narrator,
    ) -> Result<String> {
        let text = message.text.trim();
        if text.is_empty() {
            return Ok(String::new());
        }
        let (command, arg) = if text.starts_with('/') {
            let (command, arg) = text.split_once(char::is_whitespace).unwrap_or((text, ""));
            let name = match command.split_once('@') {
                Some((name, target)) if !target.is_empty() && target == username => name,
                Some(_) => return Ok(String::new()),
                None => command,
            };
            (name, arg.trim_start())
        } else {
            ("", text)
        };
        match command {
            "/start" => return Ok(HELP.into()),
            "/new" | "/cancel" | "/confirm" => {
                let now = SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs_f64();
                return self.reset(narrator, command, arg, message.actor(), now);
            }
            "/character" | "/story" | "/status" | "" => {}
            _ => return Ok("Неизвестная команда. Список команд доступен по /start.".into()),
        }
        let Some(raw) = &self.state_json else {
            return Ok(NO_SAVE.into());
        };
        let mut state: State = serde_json::from_str(raw)?;
        match command {
            "/status" => Ok(format!(
                "📊 Статус игры:\n\n{}{}\n\n{}",
                state.adventure(),
                state.status(),
                if state.is_adventure_completed {
                    state.ending(false)
                } else {
                    state.room()?
                }
            )),
            "/story" => Ok(state.story()),
            "/character" => {
                let mut player = character(arg);
                if !state.dungeon.rooms.contains_key(&player.location) {
                    player.location.clone_from(&state.player.location);
                }
                state.player = player;
                let reply = format!(
                    "✨ Персонаж {} создан!\n\n{}",
                    state.player.name,
                    state.details()?
                );
                self.save(&state)?;
                Ok(reply)
            }
            _ => {
                let change = narrator.action(&state, text);
                if state.apply(change).is_err() {
                    return Ok("❌ Ошибка обработки действия.".into());
                }
                let mut reply = format!("🎯 Действие: {text}\n\n");
                section(&mut reply, "📝 ", &state.last_action_description);
                if state.is_adventure_completed {
                    reply.push_str(&state.ending(true));
                } else {
                    reply.push_str(&format!("{}\n\n{}", state.status(), state.room()?));
                }
                self.save(&state)?;
                Ok(reply)
            }
        }
    }
}

fn section(out: &mut String, heading: &str, content: &Option<String>) {
    if let Some(value) = content.as_deref().filter(|s| !s.is_empty()) {
        out.push_str(heading);
        out.push_str(value);
        out.push_str("\n\n");
    }
}

impl State {
    fn details(&self) -> Result<String> {
        Ok(format!(
            "{}{}\n\n{}",
            self.adventure(),
            self.status(),
            self.room()?
        ))
    }

    fn adventure(&self) -> String {
        let mut out = String::new();
        section(&mut out, "📖 ", &self.adventure_description);
        section(&mut out, "🎭 ", &self.story_context);
        out
    }

    fn status(&self) -> String {
        let p = &self.player;
        format!(
            "👤 {} ({} {})\n❤️ HP: {}\n🎒 Инвентарь: {}",
            p.name,
            p.race,
            p.cls,
            p.hp,
            p.inventory.join(", ")
        )
    }

    fn room(&self) -> Result<String> {
        let r = self
            .dungeon
            .rooms
            .get(&self.player.location)
            .context("Неверная стартовая комната")?;
        let mut out = format!("📍 {}\n\n", r.description);
        for (key, items) in [
            ("📦 Предметы", &r.items),
            ("⚔️ Враги", &r.enemies),
            ("👥 Дружественные NPC", &r.friendly_npcs),
        ] {
            if !items.is_empty() {
                out.push_str(&format!("{key}: {}\n", items.join(", ")));
            }
        }
        let exits: Vec<_> = r
            .exits
            .values()
            .filter(|e| !e.is_hidden && !e.is_blocked)
            .map(|e| e.name.as_str())
            .collect();
        if !exits.is_empty() {
            out.push_str(&format!("🚪 Выходы: {}\n", exits.join(", ")));
        }
        Ok(out)
    }

    fn ending(&self, action: bool) -> String {
        let text = match (self.player.hp <= 0, action) {
            (true, true) => "💀 ИГРА ОКОНЧЕНА! Ваш персонаж погиб.",
            (false, true) => "🏆 ПРИКЛЮЧЕНИЕ ЗАВЕРШЕНО! Поздравляем с победой!",
            (true, false) => "💀 ИГРА ОКОНЧЕНА - Персонаж погиб",
            (false, false) => "🏆 ПРИКЛЮЧЕНИЕ ЗАВЕРШЕНО - Победа!",
        };
        format!("{text}\n\n{RESTART}")
    }

    fn story(&self) -> String {
        let mut out = "📚 История приключения:\n\n".to_owned();
        section(
            &mut out,
            "🎯 Цель приключения:\n",
            &self.adventure_description,
        );
        section(&mut out, "🎭 Текущий контекст:\n", &self.story_context);
        section(
            &mut out,
            "📝 Последнее действие:\n",
            &self.last_action_description,
        );
        out.push_str(&format!(
            "📍 Текущее местоположение: {}",
            self.player.location
        ));
        if self.is_adventure_completed {
            out.push_str("\n\n");
            out.push_str(&self.ending(false));
        }
        out
    }
}
