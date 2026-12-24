use crate::{
    config::{LlmConfig, Provider},
    game::{Narrator, creation_prompt},
    model::{Change, State},
};
use serde::de::DeserializeOwned;
use serde_json::{Value, json};

pub struct Llm {
    settings: LlmConfig,
    agent: ureq::Agent,
}

fn parse<T: DeserializeOwned>(content: &str) -> Option<T> {
    let lowercase = content.to_lowercase();
    if ["okay", "the user sent", "empty message", "just the word"]
        .iter()
        .any(|marker| lowercase.contains(marker))
    {
        return None;
    }
    // Some compatible servers wrap a JSON object in prose or a code fence.
    let json = content.get(content.find('{')?..=content.rfind('}')?)?;
    serde_json::from_str(json).ok()
}

impl Llm {
    pub fn new(settings: LlmConfig) -> Self {
        let agent = ureq::Agent::config_builder()
            .timeout_global(Some(settings.timeout))
            .max_redirects(0)
            .build()
            .into();
        Self { settings, agent }
    }

    fn available(&self) -> bool {
        let cfg = &self.settings;
        if !cfg.enabled || cfg.url.trim().is_empty() {
            return false;
        }
        match cfg.provider {
            Provider::OpenAi => true,
            Provider::Ollama => self
                .agent
                .get(cfg.url.replace("/api/chat", "/api/tags"))
                .call()
                .is_ok_and(|r| r.status().as_u16() == 200),
        }
    }

    fn request(&self, body: &Value) -> Result<Value, ureq::Error> {
        let mut req = self.agent.post(&self.settings.url);
        if self.settings.provider == Provider::OpenAi && !self.settings.key.is_empty() {
            req = req.header("Authorization", format!("Bearer {}", self.settings.key));
        }
        req.send_json(body)?.body_mut().read_json()
    }

    fn generate<T: DeserializeOwned>(&self, system: &str, prompt: &str) -> Option<T> {
        if prompt.trim().is_empty() || !self.available() {
            return None;
        }
        let body = json!({
            "model":self.settings.model,
            "messages":[{"role":"system","content":system},{"role":"user","content":prompt}],
            "stream":false
        });
        let path = match self.settings.provider {
            Provider::OpenAi => "/choices/0/message/content",
            Provider::Ollama => "/message/content",
        };
        for _ in 0..3 {
            match self.request(&body) {
                Ok(data) => {
                    if let Some(result) = data.pointer(path).and_then(Value::as_str).and_then(parse)
                    {
                        return Some(result);
                    }
                }
                Err(ureq::Error::Timeout(_) | ureq::Error::Json(_)) => continue,
                Err(_) => break,
            }
        }
        eprintln!("Не удалось получить корректный ответ от модели.");
        None
    }
}

impl Narrator for Llm {
    fn create(&self, prompt: Option<&str>) -> Option<State> {
        let mut user = "Создай DnD приключение по указанной структуре.".to_owned();
        if let Some(value) = prompt {
            user.push_str("\n\nПользователь хочет примерно такое описание приключения: ");
            user.push_str(value);
        }
        self.generate(&creation_prompt(), &user)
    }

    fn action(&self, state: &State, action: &str) -> Change {
        let user = format!(
            "Действие игрока: \"{action}\"\n\nТекущее состояние игры:\n{}",
            json!(state)
        );
        self.generate(include_str!("prompts/action.txt"), &user)
            .unwrap_or_else(|| {
                let text = if self.settings.enabled {
                    format!("Действие '{action}' не было обработано.")
                } else {
                    format!("Действие '{action}' не обработано (LLM отключен).")
                };
                Change {
                    ignore_action: true,
                    last_action_description: Some(text),
                    ..Change::default()
                }
            })
    }
}
