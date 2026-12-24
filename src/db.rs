//! SQLite format shared with earlier Tartarus releases.
use crate::{bot::Message, game::Game};
use anyhow::{Result, bail, ensure};
use rusqlite::{Connection, OptionalExtension, Row, TransactionBehavior, params};
use std::path::PathBuf;
use std::sync::Mutex;

pub struct Store {
    path: PathBuf,
    render: Mutex<()>,
}

#[derive(Debug, PartialEq)]
pub struct Turn {
    pub chat_id: String,
    pub msg_id: String,
    pub reply: String,
    pub send_key: String,
    pub delivery: String,
    pub reply_id: Option<String>,
}

fn turn(row: &Row<'_>) -> rusqlite::Result<Turn> {
    Ok(Turn {
        chat_id: row.get(0)?,
        msg_id: row.get(1)?,
        reply: row.get(2)?,
        send_key: row.get(3)?,
        delivery: row.get(4)?,
        reply_id: row.get(5)?,
    })
}

fn find(conn: &Connection, message: &Message) -> rusqlite::Result<Option<Turn>> {
    conn.query_row("SELECT chat_id,msg_id,reply,send_key,delivery,reply_id FROM game_turns WHERE chat_id=? AND msg_id=?",
            params![message.chat_id,message.msg_id],turn).optional()
}

fn snapshot(conn: &Connection, chat_id: &str) -> Result<Game> {
    let pair: Option<(Option<String>, Option<String>)> = conn
        .query_row(
            "SELECT state_json,pending_reset FROM game_state WHERE user_id=?",
            [chat_id],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )
        .optional()?;
    let (state_json, pending) = pair.unwrap_or_default();
    Ok(Game {
        state_json,
        pending_reset: pending
            .as_deref()
            .filter(|s| !s.is_empty())
            .map(serde_json::from_str)
            .transpose()?,
    })
}

impl Store {
    pub fn open(path: PathBuf) -> Result<Self> {
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent)?;
        }
        let mut conn = Connection::open(&path)?;
        let tr = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
        tr.execute_batch(
            "CREATE TABLE IF NOT EXISTS game_state (
                user_id TEXT PRIMARY KEY, state_json TEXT, pending_reset TEXT
             );
             CREATE TABLE IF NOT EXISTS game_turns (
                chat_id TEXT NOT NULL, msg_id TEXT NOT NULL, reply TEXT NOT NULL,
                send_key TEXT UNIQUE NOT NULL, delivery TEXT NOT NULL DEFAULT 'pending'
                  CHECK(delivery IN ('pending','failed','sent','read')),
                reply_id TEXT, PRIMARY KEY(chat_id,msg_id)
             );
             CREATE INDEX IF NOT EXISTS pending_turns ON game_turns(delivery)
                 WHERE delivery != 'read';
             CREATE TABLE IF NOT EXISTS game_inbox (
                owner TEXT NOT NULL, chat_id TEXT NOT NULL, msg_id TEXT NOT NULL,
                payload TEXT NOT NULL, retry_at INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(owner,chat_id,msg_id)
             );
             CREATE TABLE IF NOT EXISTS game_owner (
                slot INTEGER PRIMARY KEY CHECK(slot=1), peer_key TEXT NOT NULL
             );",
        )?;
        let missing:bool = tr.query_row("SELECT NOT EXISTS(SELECT 1 FROM pragma_table_info('game_state') WHERE name='pending_reset')",[], |row| row.get(0))?;
        if missing {
            tr.execute("ALTER TABLE game_state ADD COLUMN pending_reset TEXT", [])?;
        }
        tr.commit()?;
        Ok(Self {
            path,
            render: Mutex::new(()),
        })
    }

    fn connect(&self) -> rusqlite::Result<Connection> {
        Connection::open_with_flags(&self.path, rusqlite::OpenFlags::SQLITE_OPEN_READ_WRITE)
    }

    pub fn bind_owner(&self, owner: &str) -> Result<()> {
        let Some((name, key)) = owner.rsplit_once(':') else {
            bail!("Отсутствует ключ бота")
        };
        ensure!(
            !name.trim().is_empty() && !key.trim().is_empty(),
            "Некорректный ключ бота"
        );
        let mut conn = self.connect()?;
        let tr = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let existing: Option<String> = tr
            .query_row("SELECT peer_key FROM game_owner WHERE slot=1", [], |row| {
                row.get(0)
            })
            .optional()?;
        if let Some(old) = existing {
            if old != owner {
                ensure!(
                    old.rsplit_once(':').is_some_and(|(_, prev)| prev == key),
                    "База принадлежит другому боту. Проверьте DND_DB_PATH."
                );
                tr.execute("UPDATE game_inbox SET owner=? WHERE owner=?", [owner, &old])?;
                tr.execute("UPDATE game_owner SET peer_key=? WHERE slot=1", [owner])?;
            }
        } else {
            tr.execute(
                "INSERT INTO game_owner(slot,peer_key) VALUES (1,?)",
                [owner],
            )?;
        }
        tr.commit()?;
        Ok(())
    }

    pub fn enqueue(&self, owner: &str, msg: &Message) -> Result<()> {
        self.connect()?.execute(
            "INSERT INTO game_inbox(owner,chat_id,msg_id,payload)
            VALUES(?,?,?,?) ON CONFLICT(owner,chat_id,msg_id) DO NOTHING",
            params![owner, msg.chat_id, msg.msg_id, serde_json::to_string(msg)?],
        )?;
        Ok(())
    }

    pub fn count(&self, owner: &str) -> Result<i64> {
        Ok(self.connect()?.query_row(
            "SELECT count(*) FROM game_inbox WHERE owner=?",
            [owner],
            |row| row.get(0),
        )?)
    }

    pub fn next(&self, owner: &str) -> Result<Option<Message>> {
        // A deferred command blocks only its own chat.
        let raw: Option<String> = self
            .connect()?
            .query_row(
                "SELECT payload FROM game_inbox AS i WHERE owner=? AND retry_at<=unixepoch()
             AND NOT EXISTS (
                 SELECT 1 FROM game_inbox AS earlier
                 WHERE earlier.owner=i.owner AND earlier.chat_id=i.chat_id AND earlier.rowid<i.rowid
             ) ORDER BY i.rowid LIMIT 1",
                [owner],
                |row| row.get(0),
            )
            .optional()?;
        Ok(raw.as_deref().map(serde_json::from_str).transpose()?)
    }

    pub fn finish(&self, owner: &str, msg: &Message, retry: bool) -> Result<()> {
        let sql = if retry {
            "UPDATE game_inbox SET retry_at=unixepoch()+30 WHERE owner=? AND chat_id=? AND msg_id=?"
        } else {
            "DELETE FROM game_inbox WHERE owner=? AND chat_id=? AND msg_id=?"
        };
        self.connect()?
            .execute(sql, params![owner, msg.chat_id, msg.msg_id])?;
        Ok(())
    }

    pub fn prepare(
        &self,
        message: &Message,
        mut render: impl FnMut(&mut Game) -> Result<String>,
    ) -> Result<Option<Turn>> {
        let _guard = self
            .render
            .lock()
            .map_err(|_| anyhow::anyhow!("Обработчик ходов остановлен"))?;
        let mut conn = self.connect()?;
        for _ in 0..3 {
            if let Some(old) = find(&conn, message)? {
                return Ok(Some(old));
            }
            // Never hold the write lock while the model is running.
            let original = snapshot(&conn, &message.chat_id)?;
            let mut game = original.clone();
            let reply = render(&mut game)?;
            if reply.is_empty() {
                return Ok(None);
            }
            let tr = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
            if let Some(old) = find(&tr, message)? {
                return Ok(Some(old));
            }
            if snapshot(&tr, &message.chat_id)? != original {
                continue;
            }
            if game != original {
                tr.execute("INSERT INTO game_state(user_id,state_json,pending_reset) VALUES(?,?,?)
                    ON CONFLICT(user_id) DO UPDATE SET state_json=excluded.state_json, pending_reset=excluded.pending_reset",
                    params![message.chat_id,game.state_json,game.pending_reset.as_ref().map(serde_json::to_string).transpose()?])?;
            }
            let turn = Turn {
                chat_id: message.chat_id.clone(),
                msg_id: message.msg_id.clone(),
                reply,
                send_key: uuid::Uuid::new_v4().simple().to_string(),
                delivery: "pending".to_owned(),
                reply_id: None,
            };
            tr.execute(
                "INSERT INTO game_turns(chat_id,msg_id,reply,send_key) VALUES(?,?,?,?)",
                params![turn.chat_id, turn.msg_id, turn.reply, turn.send_key],
            )?;
            tr.commit()?;
            return Ok(Some(turn));
        }
        bail!("Игра была изменена во время генерации")
    }

    pub fn record(&self, turn: &Turn, status: &str, reply_id: Option<&str>) -> Result<()> {
        self.connect()?.execute(
            "UPDATE game_turns SET delivery=?,reply_id=COALESCE(reply_id,?)
           WHERE chat_id=? AND msg_id=? AND delivery!='read' AND (delivery!='sent' OR ?='read')",
            params![status, reply_id, turn.chat_id, turn.msg_id, status],
        )?;
        Ok(())
    }

    pub fn pending(&self, after: i64) -> Result<Vec<(i64, Turn)>> {
        let conn = self.connect()?;
        let mut statement = conn.prepare(
            "SELECT chat_id,msg_id,reply,send_key,delivery,reply_id,rowid FROM game_turns
            WHERE delivery!='read' AND rowid>? ORDER BY rowid LIMIT 32",
        )?;
        Ok(statement
            .query_map([after], |row| Ok((row.get(6)?, turn(row)?)))?
            .collect::<rusqlite::Result<_>>()?)
    }
}
