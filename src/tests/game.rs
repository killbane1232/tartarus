use super::*;
use crate::game::Game;

#[test]
fn commands_are_exact_and_can_target_the_bot() {
    let mut game = Game::default();
    let mut play = |t| game.render(&msg("id", t), "bot", &Model).unwrap();
    for cmd in ["/new@other test", "/new@", "/new@bot@other", " "] {
        assert_eq!(play(cmd), "");
    }
    assert!(play("/news").contains("Неизвестная"));
    assert!(play("/start@bot").contains("/new"));
    for cmd in ["/status", "/character", "/story", "Бегу"] {
        assert!(play(cmd).contains("Сначала"))
    }
    assert!(play("/new@bot Замок").contains("Замок"));
    assert!(play("/character Легенда").contains("Легенда"));
    assert!(play("/story").contains("Room1"));
}

#[test]
fn invalid_map_rejected_including_hidden_exits_and_disconnected_rooms() {
    assert!(state().valid_map());
    let mut s = state();
    s.player.location = "Room3".into();
    assert!(!s.valid_map());
    let mut s = state();
    let exit = &mut s.dungeon.rooms["Room1"].exits["door"];
    exit.target_room = "Room3".into();
    exit.is_hidden = true;
    assert!(!s.valid_map());
    s.dungeon.rooms["Room1"].exits.clear();
    assert!(!s.valid_map());
    s.dungeon.rooms.clear();
    assert!(!s.valid_map());
}

#[test]
fn state_changes_update_only_allowed_fields() {
    let mut s = state();
    s.apply(
        serde_json::from_value(json!({
            "player_hp_change":-2,"player_location_change":null,
            "inventory_add":["Ключ","Ключ"],"room_items_remove":["Ключ"],
            "room_enemies_add":["Зомби"],"room_friendly_npcs_add":["Том"],
            "room_exits_unblock":["Room2"],"room_description_change":"Арка",
            "last_action_description":"Взял ключ","player":{"hp":900}
        }))
        .unwrap(),
    )
    .unwrap();
    let room = &s.dungeon.rooms["Room1"];
    assert_eq!(room.description, "Арка");
    assert_eq!(room.enemies, ["Зомби"]);
    assert_eq!(room.friendly_npcs, ["Том"]);
    assert!(room.items.is_empty());
    assert_eq!(s.player.hp, 3);
    assert_eq!(s.player.inventory, ["Ключ"]);
    assert!(!room.exits["door"].is_blocked);
    s.apply(
        serde_json::from_value(
            json!({"room_exits_hide":["Room2"],"inventory_remove":["Ключ"],
        "room_enemies_remove":["Зомби"],"room_friendly_npcs_remove":["Том"]}),
        )
        .unwrap(),
    )
    .unwrap();
    assert!(s.player.inventory.is_empty());
    let room = &s.dungeon.rooms["Room1"];
    assert!(
        room.enemies.is_empty() && room.friendly_npcs.is_empty() && room.exits["door"].is_hidden
    );
    s.apply(
        serde_json::from_value(json!({"room_exits_reveal":["Room2"],"room_exits_block":["Room2"]}))
            .unwrap(),
    )
    .unwrap();
    let exit = &s.dungeon.rooms["Room1"].exits["door"];
    assert!(exit.is_blocked && !exit.is_hidden);
}

#[test]
fn ignored_actions_do_not_modify_the_world() {
    let mut s = state();
    s.apply(Change {
        player_hp_change: Some(-10),
        ignore_action: true,
        ..Change::default()
    })
    .unwrap();
    assert_eq!(s.player, state().player);
    assert_eq!(
        s.last_action_description.as_deref(),
        Some("Ничего не происходит.")
    );
}

#[test]
fn invalid_destination_cannot_partially_commit_an_action() {
    let mut s = state();
    assert!(
        s.apply(Change {
            player_hp_change: Some(-10),
            player_location_change: Some("Room3".into()),
            ..Change::default()
        })
        .is_err()
    );
    assert_eq!(s, state());
    s.apply(Change {
        player_location_change: Some("Room2".into()),
        room_items_add: Some(vec!["Лук".into()]),
        ..Change::default()
    })
    .unwrap();
    assert_eq!(s.dungeon.rooms["Room2"].items, ["Лук"]);
}

#[test]
fn completion_and_defeat_are_visible_in_status_story_and_later_actions() {
    let f = Fixture::new();
    assert!(!f.play("a", "/new").contains("🚪"));
    for n in 1..5 {
        f.play(&n.to_string(), "Бегу");
    }
    assert!(f.play("5", "Бегу").contains("погиб"));
    assert!(f.play("6", "/status").contains("погиб"));
    assert!(f.play("7", "/story").contains("погиб"));
    assert!(f.play("8", "Осмотр").contains("Осмотр"));
    let mut s = state();
    s.apply(Change {
        is_adventure_completed: Some(true),
        ..Change::default()
    })
    .unwrap();
    let mut g = Game {
        state_json: Some(serde_json::to_string(&s).unwrap()),
        ..Game::default()
    };
    assert!(
        g.render(&msg("id", "/story"), "bot", &Model)
            .unwrap()
            .contains("Победа")
    );
}

#[test]
fn reset_requires_exact_code_same_actor_same_chat_and_survives_restart() {
    let f = Fixture::new();
    f.play("a", "/new");
    let reply = f.play("b", "/new Замок");
    let confirm = reply.lines().nth(1).unwrap();
    assert_eq!(confirm.len(), "/confirm ".len() + 8);
    let db = f.reopen();
    let play = |msg: Message| {
        db.prepare(&msg, |g| g.render(&msg, "bot", &Model))
            .unwrap()
            .unwrap()
            .reply
    };
    assert_eq!(play(msg("b", "/new Замок")), reply);
    let mut other = msg("c", confirm);
    other.chat_id = "other".into();
    assert!(play(other).contains("Нет активного"));
    for text in [confirm, "/cancel"] {
        let mut unauthorized = msg(text, text);
        unauthorized.author_key = Some("alice:other".into());
        assert!(play(unauthorized).contains("автор"));
    }
    assert!(play(msg("d", &format!("{confirm}1"))).contains("Проверьте"));
    let response = play(msg("e", confirm));
    assert!(response.contains("Замок"));
    assert_eq!(play(msg("e", confirm)), response);
    assert!(play(msg("f", confirm)).contains("Нет активного"));
}

#[test]
fn cancel_character_action_replacement_and_expiration_invalidate_reset() {
    for cmd in ["/cancel", "/character Аня", "Бегу", "/new Иной", "expired"] {
        let f = Fixture::new();
        f.play("a", "/new");
        let text = f.play("b", "/new Замок");
        if cmd == "expired" {
            f.sql()
                .execute(
                    "UPDATE game_state SET pending_reset=json_set(pending_reset,'$.expires',0)",
                    [],
                )
                .unwrap();
        } else {
            f.play("c", cmd);
        }
        assert!(
            !f.play("d", text.lines().nth(1).unwrap())
                .contains("Новая игра начата")
        );
        assert!(f.state().adventure_description.is_none());
    }
}

#[test]
fn invalid_dungeon_does_not_replace_a_save() {
    struct Bad;
    impl Narrator for Bad {
        fn create(&self, _: Option<&str>) -> Option<State> {
            let mut s = state();
            s.player.location = "missing".into();
            Some(s)
        }
        fn action(&self, _: &State, _: &str) -> Change {
            unreachable!()
        }
    }
    let f = Fixture::new();
    f.play("a", "/new");
    let text = f.play("b", "/new Замок");
    let m = msg("c", text.lines().nth(1).unwrap());
    assert!(
        f.db.prepare(&m, |g| g.render(&m, "bot", &Bad))
            .unwrap()
            .unwrap()
            .reply
            .contains("Ошибка")
    );
    assert_eq!(f.state(), state());
}
