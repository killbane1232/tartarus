mod bot;
mod config;
mod db;
mod game;
mod llm;
mod model;
mod worker;

use anyhow::{Result, bail};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Duration;

fn main() -> Result<()> {
    let arg = std::env::args().nth(1);
    match arg.as_deref() {
        Some("--help" | "-h") => {
            println!("tartarus [--peer-key]\nДля подключения укажите BOT_API_URL и BOT_API_TOKEN.");
            return Ok(());
        }
        Some("--peer-key") | None => {}
        _ => bail!("Неизвестный параметр. Используйте tartarus --help."),
    }
    let settings = config::Settings::from_env()?;
    let api = bot::Client::new(&settings);
    let me = api
        .me()
        .map_err(|_| anyhow::anyhow!("Проверьте доступность Huginn Bot API и ответ /me."))?;
    if arg.is_some() {
        println!("{}", me.peer_key);
        return Ok(());
    }
    let db = db::Store::open(settings.database)?;
    db.bind_owner(&me.peer_key)?;
    let stop = Arc::new(AtomicBool::new(false));
    let flag = stop.clone();
    let main_thread = std::thread::current();
    ctrlc::set_handler(move || {
        flag.store(true, Ordering::Release);
        main_thread.unpark();
    })?;
    eprintln!("Tartarus подключён к Huginn Bot API, ожидание сообщений.");
    worker::run(
        api,
        db,
        me,
        llm::Llm::new(settings.llm),
        stop,
        Duration::from_secs(5),
    )
}

#[cfg(test)]
mod tests;
