use super::*;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::thread;

#[test]
fn legacy_upgrade_is_repeatable_and_preserves_original_json_and_chat_key() {
    let root = tempfile::tempdir().unwrap();
    let path = root.path().join("old.db");
    let conn = Connection::open(&path).unwrap();
    conn.execute(
        "CREATE TABLE game_state(user_id TEXT PRIMARY KEY,state_json TEXT)",
        [],
    )
    .unwrap();
    let raw = serde_json::to_string_pretty(&state()).unwrap();
    conn.execute("INSERT INTO game_state VALUES('alice:sig',?)", [&raw])
        .unwrap();
    let mut m = msg("old", "/status");
    m.chat_id = "alice:sig".into();
    for _ in 0..2 {
        let db = Store::open(path.clone()).unwrap();
        let reply = db
            .prepare(&m, |g| g.render(&m, "bot", &Model))
            .unwrap()
            .unwrap()
            .reply;
        assert!(reply.contains("Игрок"));
    }
    let saved: String = conn
        .query_row(
            "SELECT state_json FROM game_state WHERE user_id='alice:sig'",
            [],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(saved, raw);
    let count: i64 = conn
        .query_row("SELECT count(*) FROM game_turns", [], |r| r.get(0))
        .unwrap();
    assert_eq!(count, 1);
}

#[test]
fn simultaneous_duplicates_and_restart_generate_only_once() {
    let f = Fixture::new();
    f.play("a", "/new");
    let calls = AtomicUsize::new(0);
    let m = msg("x", "Бегу");
    thread::scope(|scope| {
        for _ in 0..8 {
            scope.spawn(|| {
                let turn =
                    f.db.prepare(&m, |g| {
                        calls.fetch_add(1, Ordering::Relaxed);
                        g.render(&m, "bot", &Model)
                    })
                    .unwrap()
                    .unwrap();
                assert!(turn.reply.contains("HP: 4"));
            });
        }
    });
    let _ = f.reopen().prepare(&m, |_| panic!("duplicate")).unwrap();
    assert_eq!(calls.load(Ordering::Relaxed), 1);
    assert_eq!(f.state().player.hp, 4);
}

#[test]
fn conflicting_save_during_generation_retries_without_holding_sql_write_lock() {
    let f = Fixture::new();
    f.play("a", "/new");
    let mut attempts = 0;
    let m = msg("x", "Бегу");
    let reply=f.db.prepare(&m, |g|{
        attempts+=1;
        if attempts==1 { f.sql().execute("UPDATE game_state SET state_json=json_set(state_json,'$.player.name','Магистр')",[])?; }
        g.render(&m,"bot",&Model)
    }).unwrap().unwrap().reply;
    assert!(reply.contains("Магистр"));
    assert_eq!(attempts, 2);
    assert_eq!(f.state().player.hp, 4);
}

#[test]
fn failed_journal_rolls_back_state_and_confirmation() {
    let f = Fixture::new();
    f.play("a", "/new");
    let text = f.play("b", "/new Замок");
    let m = msg("c", text.lines().nth(1).unwrap());
    f.sql().execute_batch("CREATE TRIGGER broken_journal BEFORE INSERT ON game_turns BEGIN SELECT RAISE(ABORT,'disk error'); END;").unwrap();
    assert!(f.db.prepare(&m, |g| g.render(&m, "bot", &Model)).is_err());
    assert_eq!(f.state(), state());
    f.sql()
        .execute_batch("DROP TRIGGER broken_journal;")
        .unwrap();
    assert!(f.play("c", &m.text).contains("Замок"));
}

#[test]
fn owner_follows_public_key_and_rejects_another_bot() {
    let f = Fixture::new();
    for value in ["bot", ":key", "bot:", "", "bot: "] {
        assert!(f.db.bind_owner(value).is_err());
    }
    f.db.bind_owner("bot:key").unwrap();
    let m = msg("1", "шаг");
    f.db.enqueue("bot:key", &m).unwrap();
    let db = f.reopen();
    assert!(db.bind_owner("bot:other").is_err());
    assert_eq!(db.next("bot:key").unwrap(), Some(m.clone()));
    db.bind_owner("renamed:key").unwrap();
    assert_eq!(db.next("renamed:key").unwrap(), Some(m));
    assert_eq!(db.count("bot:key").unwrap(), 0);
}

#[test]
fn inbox_deduplicates_and_defers_only_its_own_chat() {
    let f = Fixture::new();
    let mut other = msg("1", "шаг");
    other.chat_id = "another".into();
    for m in [
        msg("1", "шаг"),
        msg("1", "шаг"),
        msg("2", "следующий"),
        other.clone(),
    ] {
        f.db.enqueue("owner", &m).unwrap();
    }
    assert_eq!(f.db.count("owner").unwrap(), 3);
    let first = f.db.next("owner").unwrap().unwrap();
    f.db.finish("owner", &first, true).unwrap();
    assert_eq!(f.reopen().next("owner").unwrap(), Some(other));
}

#[test]
fn recovery_pages_skip_completed_turns() {
    let f = Fixture::new();
    f.sql()
        .execute_batch(
            "WITH RECURSIVE seq(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM seq WHERE i<10070)
        INSERT INTO game_turns(chat_id,msg_id,reply,send_key,delivery)
            SELECT 'chat',i,'reply',i,CASE WHEN i<=10000 THEN 'read' ELSE 'pending' END FROM seq;",
        )
        .unwrap();
    for (n, page) in [(0, 32), (32, 32), (64, 6)] {
        let batch = f.db.pending(0).unwrap();
        assert_eq!(batch.len(), page);
        assert_eq!(batch[0].1.msg_id, (10001 + n).to_string());
        for (_, t) in batch {
            f.db.record(&t, "read", None).unwrap();
        }
    }
    assert!(f.db.pending(0).unwrap().is_empty());
}
