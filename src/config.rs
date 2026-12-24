use anyhow::{Context, Result, ensure};
use std::path::PathBuf;
use std::time::Duration;

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Provider {
    Ollama,
    OpenAi,
}

pub struct LlmConfig {
    pub provider: Provider,
    pub url: String,
    pub key: String,
    pub model: String,
    pub timeout: Duration,
    pub enabled: bool,
}

pub struct Settings {
    pub url: String,
    pub token: String,
    pub poll: u64,
    pub timeout: Duration,
    pub database: PathBuf,
    pub llm: LlmConfig,
}

impl Settings {
    pub fn from_env() -> Result<Self> {
        Self::read(|key| std::env::var(key).ok())
    }

    pub fn read(get: impl Fn(&str) -> Option<String>) -> Result<Self> {
        let value = |key, fallback: &str| get(key).unwrap_or_else(|| fallback.to_owned());
        let seconds = |key, fallback| -> Result<u64> {
            value(key, fallback)
                .trim()
                .parse()
                .with_context(|| format!("Некорректное значение {key}"))
        };
        let url = value("BOT_API_URL", "http://localhost:8081")
            .trim_end_matches('/')
            .to_owned();
        let token = value("BOT_API_TOKEN", "");
        let poll = seconds("BOT_API_POLL_TIMEOUT", "25")?;
        let timeout = seconds("BOT_API_REQUEST_TIMEOUT", "10")?;
        let llm_timeout = seconds("LLM_TIMEOUT", "1800")?;
        ensure!(!url.trim().is_empty(), "Задайте BOT_API_URL");
        ensure!(!token.trim().is_empty(), "Задайте BOT_API_TOKEN");
        ensure!(
            poll <= 30,
            "BOT_API_POLL_TIMEOUT должен быть в пределах 0–30"
        );
        ensure!(
            timeout > 0 && llm_timeout > 0,
            "Тайм-аут запроса должен быть положительным"
        );

        let enabled = ["USE_LLM", "USE_OLLAMA"]
            .iter()
            .filter_map(|key| get(key))
            .find(|s| !s.trim().is_empty())
            .is_none_or(|s| {
                matches!(
                    s.trim().to_ascii_lowercase().as_str(),
                    "1" | "yes" | "true" | "on"
                )
            });
        let llm = match value("LLM_PROVIDER", "ollama")
            .trim()
            .to_ascii_lowercase()
            .as_str()
        {
            "openai" => LlmConfig {
                provider: Provider::OpenAi,
                url: value(
                    "OPENAI_API_URL",
                    "https://api.openai.com/v1/chat/completions",
                ),
                key: value("OPENAI_API_KEY", "").trim().to_owned(),
                model: value("OPENAI_MODEL", "gpt-4o-mini"),
                timeout: Duration::from_secs(llm_timeout),
                enabled,
            },
            other => {
                if other != "ollama" {
                    eprintln!("Неизвестный LLM_PROVIDER, выбран Ollama");
                }
                LlmConfig {
                    provider: Provider::Ollama,
                    url: value("OLLAMA_URL", "http://localhost:11434/api/chat"),
                    key: String::new(),
                    model: value("OLLAMA_MODEL", "gpt-oss:20b"),
                    timeout: Duration::from_secs(llm_timeout),
                    enabled,
                }
            }
        };
        Ok(Self {
            url,
            token,
            poll,
            timeout: Duration::from_secs(timeout),
            database: value("DND_DB_PATH", "dnd.db").into(),
            llm,
        })
    }
}
