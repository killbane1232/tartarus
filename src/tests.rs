use crate::{
    bot::{Identity, Message},
    config::Settings,
    db::Store,
    game::Narrator,
    model::{Change, State},
};
use rusqlite::Connection;
use serde_json::json;
use tempfile::TempDir;
mod game;
mod http;
mod storage;

fn state() -> State {
    serde_json::from_value(json!({
        "player":{"name":"Игрок","race":"Эльф","cls":"Маг","hp":5,"location":"Room1","inventory":[]},
        "dungeon":{"rooms":{
            "Room1":{"description":"Зал","items":["Ключ"],"enemies":[],"exits":{"door":{"target_room":"Room2","name":"Выход","is_blocked":true}}},
            "Room2":{"description":"Сад","items":[],"enemies":[],"exits":{}}
        }}
    })).unwrap()
}

fn msg(id: &str, text: &str) -> Message {
    Message {
        chat_id: "chat".into(),
        msg_id: id.into(),
        text: text.into(),
        from: Some("alice".into()),
        author_key: Some("alice:key".into()),
    }
}

fn me() -> Identity {
    Identity {
        username: "bot".into(),
        peer_key: "bot:key".into(),
    }
}

struct Model;
impl Narrator for Model {
    fn create(&self, prompt: Option<&str>) -> Option<State> {
        let mut game = state();
        game.adventure_description = prompt.map(str::to_string);
        Some(game)
    }
    fn action(&self, _: &State, text: &str) -> Change {
        Change {
            player_hp_change: Some(-1),
            last_action_description: Some(text.into()),
            ..Change::default()
        }
    }
}
struct Fixture {
    root: TempDir,
    db: Store,
}
impl Fixture {
    fn new() -> Self {
        let root = tempfile::tempdir().unwrap();
        let db = Store::open(root.path().join("test.db")).unwrap();
        Self { root, db }
    }
    fn sql(&self) -> Connection {
        Connection::open(self.root.path().join("test.db")).unwrap()
    }
    fn reopen(&self) -> Store {
        Store::open(self.root.path().join("test.db")).unwrap()
    }
    fn play(&self, id: &str, text: &str) -> String {
        let msg = msg(id, text);
        self.db
            .prepare(&msg, |g| g.render(&msg, "bot", &Model))
            .unwrap()
            .unwrap()
            .reply
    }
    fn state(&self) -> State {
        let raw: String = self
            .sql()
            .query_row(
                "SELECT state_json FROM game_state WHERE user_id='chat'",
                [],
                |r| r.get(0),
            )
            .unwrap();
        serde_json::from_str(&raw).unwrap()
    }
}
fn settings(env: &[(&str, &str)]) -> anyhow::Result<Settings> {
    Settings::read(|key| {
        env.iter()
            .find(|(k, _)| *k == key)
            .map(|(_, v)| v.to_string())
            .or_else(|| (key == "BOT_API_TOKEN").then(|| "test-token".into()))
    })
}

mod worker;
