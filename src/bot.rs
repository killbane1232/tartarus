use crate::{config::Settings, db::Turn};
use anyhow::{Context, Result, ensure};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::time::Duration;

const CONSUMER: &str = "tartarus";

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq)]
pub struct Message {
    pub chat_id: String,
    pub msg_id: String,
    pub text: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub from: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub author_key: Option<String>,
}

impl Message {
    pub fn actor(&self) -> &str {
        self.author_key
            .as_deref()
            .filter(|s| !s.is_empty())
            .or_else(|| self.from.as_deref().filter(|s| !s.is_empty()))
            .unwrap_or(&self.chat_id)
    }

    pub fn incoming(&self, me: &Identity) -> bool {
        !self.chat_id.is_empty()
            && !self.text.trim().is_empty()
            && !self.msg_id.trim().is_empty()
            && self.from.as_deref() != Some(&me.username)
            && self.author_key.as_deref() != Some(&me.peer_key)
    }
}

#[derive(Deserialize)]
pub struct Identity {
    pub username: String,
    pub peer_key: String,
}

pub struct Update {
    pub message: Option<Message>,
    pub update_id: Option<u64>,
}

impl Update {
    fn parse(body: Value) -> Result<Self> {
        ensure!(body.is_object(), "Некорректный ответ /updates");
        let event = &body["event"];
        if event.is_null() {
            return Ok(Self {
                message: None,
                update_id: None,
            });
        }
        ensure!(event.is_object(), "Некорректное событие");
        let update_id = if body.get("cursor").is_some() || !body["update_id"].is_null() {
            Some(
                body["update_id"]
                    .as_u64()
                    .filter(|id| *id != 0)
                    .context("Нет корректного update_id")?,
            )
        } else {
            // Older Bot API instances deliver an event without a cursor.
            None
        };
        // An invitation's text is the group name. It must not become a
        // command or a turn in the inviter's DM. Keep the update ID so
        // skipped invitations and failed sends still advance the cursor.
        let data = &event["data"];
        let message = if event["type"] == "message"
            && data["group_invitation"].is_null()
            && !has_error(&data["send_error"])
        {
            serde_json::from_value(data.clone()).ok()
        } else {
            None
        };
        Ok(Self { message, update_id })
    }
}

#[derive(Debug, PartialEq)]
pub enum Receipt {
    Queued(String),
    Failed(Option<String>),
}

fn has_error(value: &Value) -> bool {
    !matches!(value, Value::Null | Value::Bool(false)) && value != ""
}

fn receipt(value: &Value, expected: Option<&str>) -> Result<Receipt> {
    ensure!(value.is_object(), "Некорректный ответ на отправку");
    if let Some(message) = value.get("message") {
        ensure!(message.is_object(), "Некорректное сообщение в квитанции");
    }
    let nested = &value["message"];
    let raw = value.get("message_id").unwrap_or(&nested["msg_id"]);
    let id = raw.as_str().filter(|s| !s.trim().is_empty());
    ensure!(raw.is_null() || id.is_some(), "Некорректный ID ответа");
    if let Some(id) = id {
        ensure!(
            nested.get("msg_id").is_none_or(|v| v == id) && expected.is_none_or(|old| old == id),
            "ID ответа не совпал с запрошенным"
        );
    }
    if value["queued"] == false
        || has_error(&value["send_error"])
        || has_error(&nested["send_error"])
    {
        return Ok(Receipt::Failed(id.map(str::to_owned)));
    }
    ensure!(
        value["status"] == "ok"
            && !has_error(&value["error"])
            && value.get("queued").is_none_or(|value| value == true),
        "Отправка не подтверждена"
    );
    Ok(Receipt::Queued(id.context("Нет ID ответа")?.to_owned()))
}

pub trait Api {
    fn poll(&self) -> Result<Update>;
    fn ack(&self, update_id: u64) -> Result<()>;
    fn send(&self, turn: &Turn) -> Result<Receipt>;
    fn read(&self, msg_id: &str) -> Result<()>;
}

#[derive(Clone)]
pub struct Client {
    agent: ureq::Agent,
    base: String,
    bearer: String,
    poll: u64,
    timeout: Duration,
}

impl Client {
    pub fn new(cfg: &Settings) -> Self {
        Self {
            agent: ureq::Agent::config_builder()
                .timeout_global(Some(cfg.timeout))
                .max_redirects(0)
                .build()
                .into(),
            base: format!("{}/api/v1", cfg.url),
            bearer: format!("Bearer {}", cfg.token),
            poll: cfg.poll,
            timeout: cfg.timeout,
        }
    }

    pub fn me(&self) -> Result<Identity> {
        let identity: Identity = self
            .agent
            .get(format!("{}/me", self.base))
            .header("Authorization", &self.bearer)
            .header("Accept", "application/json")
            .call()?
            .body_mut()
            .read_json()?;
        ensure!(
            !identity.username.trim().is_empty(),
            "Bot API не вернул имя бота"
        );
        ensure!(
            identity
                .peer_key
                .rsplit_once(':')
                .is_some_and(|(login, key)| !login.trim().is_empty() && !key.trim().is_empty()),
            "Bot API не вернул корректный peer_key"
        );
        Ok(identity)
    }

    fn post(&self, path: &str, payload: Value, key: Option<&str>) -> Result<Value> {
        let mut req = self
            .agent
            .post(format!("{}{path}", self.base))
            .header("Authorization", &self.bearer)
            .header("Accept", "application/json");
        if let Some(key) = key {
            req = req.header("Idempotency-Key", key);
        }
        Ok(req.send_json(&payload)?.body_mut().read_json()?)
    }

    fn confirm(&self, path: &str, payload: Value) -> Result<()> {
        ensure!(
            self.post(path, payload, None)?["status"] == "ok",
            "Bot API не подтвердил операцию"
        );
        Ok(())
    }
}

impl Api for Client {
    fn poll(&self) -> Result<Update> {
        let response = self
            .agent
            .get(format!("{}/updates", self.base))
            .query("timeout", self.poll.to_string())
            .query("consumer", CONSUMER)
            .header("Authorization", &self.bearer)
            .header("Accept", "application/json")
            .config()
            .timeout_global(Some(
                self.timeout.saturating_add(Duration::from_secs(self.poll)),
            ))
            .build()
            .call()?
            .body_mut()
            .read_json()?;
        Update::parse(response)
    }

    fn ack(&self, update_id: u64) -> Result<()> {
        self.confirm(
            "/updates/ack",
            json!({"consumer":CONSUMER,"update_id":update_id}),
        )
    }

    fn send(&self, turn: &Turn) -> Result<Receipt> {
        let response = match &turn.reply_id {
            Some(id) => self.post("/messages/retry", json!({"message_id":id}), None)?,
            None => self.post(
                "/messages",
                json!({"chat_id":turn.chat_id,"text":turn.reply}),
                Some(&turn.send_key),
            )?,
        };
        receipt(&response, turn.reply_id.as_deref())
    }

    fn read(&self, msg_id: &str) -> Result<()> {
        self.confirm("/messages/read", json!({"message_id":msg_id}))
    }
}
