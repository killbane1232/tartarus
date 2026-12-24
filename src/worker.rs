use crate::{
    bot::{Api, Identity, Receipt},
    db::{Store, Turn},
    game::Narrator,
};
use anyhow::{Result, bail};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::thread;
use std::time::{Duration, Instant};

const CAPACITY: i64 = 256;

pub(super) fn receive(api: &impl Api, db: &Store, me: &Identity) -> Result<()> {
    let update = api.poll()?;
    if let Some(message) = update.message.filter(|m| m.incoming(me)) {
        db.enqueue(&me.peer_key, &message)?;
    }
    // Acknowledge only after the durable insert, including a duplicate.
    if let Some(id) = update.update_id {
        api.ack(id)?;
    }
    Ok(())
}

pub(super) fn deliver(api: &impl Api, db: &Store, turn: &Turn) -> Result<()> {
    match turn.delivery.as_str() {
        "read" => return Ok(()),
        "sent" => {}
        _ => match api.send(turn) {
            Ok(Receipt::Queued(id)) => db.record(turn, "sent", Some(&id))?,
            failed => {
                let reply_id = if let Ok(Receipt::Failed(id)) = failed {
                    id
                } else {
                    None
                };
                db.record(turn, "failed", reply_id.as_deref())?;
                eprintln!("Ответ не подтверждён Bot API, сохранён для повтора.");
                return Ok(());
            }
        },
    }
    if api.read(&turn.msg_id).is_ok() {
        db.record(turn, "read", None)?;
    } else {
        eprintln!("Не удалось отметить входящее сообщение прочитанным.");
    }
    Ok(())
}

pub(super) fn resume(api: &impl Api, db: &Store, stop: &AtomicBool) -> Result<()> {
    let mut after = 0;
    while !stop.load(Ordering::Acquire) {
        let turns = db.pending(after)?;
        if turns.is_empty() {
            break;
        }
        for (rowid, turn) in turns {
            if stop.load(Ordering::Acquire) {
                return Ok(());
            }
            after = rowid;
            if deliver(api, db, &turn).is_err() {
                eprintln!("Не удалось восстановить отправку ответа.");
            }
        }
    }
    Ok(())
}

pub(super) fn process_next(
    api: &impl Api,
    db: &Store,
    me: &Identity,
    narrator: &impl Narrator,
) -> Result<bool> {
    let Some(msg) = db.next(&me.peer_key)? else {
        return Ok(false);
    };
    let result = if msg.incoming(me) {
        db.prepare(&msg, |game| game.render(&msg, &me.username, narrator))
            .and_then(|turn| match turn {
                Some(turn) => deliver(api, db, &turn),
                None => Ok(()),
            })
    } else {
        Ok(())
    };
    if result.is_err() {
        eprintln!("Не удалось обработать ход, оставлен в очереди.");
    }
    db.finish(&me.peer_key, &msg, result.is_err())?;
    Ok(true)
}

fn poll(api: &impl Api, db: &Store, me: &Identity, stop: &AtomicBool, worker: &thread::Thread) {
    while !stop.load(Ordering::Acquire) {
        match db.count(&me.peer_key) {
            Ok(n) if n >= CAPACITY => thread::park_timeout(Duration::from_millis(250)),
            Ok(_) if receive(api, db, me).is_ok() => worker.unpark(),
            _ => {
                eprintln!("Не удалось получить или сохранить событие, повтор через 5 секунд.");
                thread::park_timeout(Duration::from_secs(5));
            }
        }
    }
}

fn process(api: &impl Api, db: &Store, me: &Identity, narrator: &impl Narrator, stop: &AtomicBool) {
    if resume(api, db, stop).is_err() {
        eprintln!("Не удалось прочитать очередь ответов.");
    }
    while !stop.load(Ordering::Acquire) {
        match process_next(api, db, me, narrator) {
            Ok(true) => continue,
            Ok(false) => {}
            Err(_) => eprintln!("Ошибка чтения очереди ходов."),
        }
        thread::park_timeout(Duration::from_secs(1));
    }
}

pub fn run(
    api: impl Api + Send + Sync + 'static,
    db: Store,
    me: Identity,
    narrator: impl Narrator + Send + 'static,
    stop: Arc<AtomicBool>,
    grace: Duration,
) -> Result<()> {
    let context = Arc::new((api, db, me, stop.clone()));
    let worker = {
        let context = Arc::clone(&context);
        thread::Builder::new().name("turns".into()).spawn(move || {
            let (api, db, me, stop) = context.as_ref();
            process(api, db, me, &narrator, stop);
        })?
    };
    let wake = worker.thread().clone();
    let reader = thread::Builder::new()
        .name("polling".into())
        .spawn(move || {
            let (api, db, me, stop) = context.as_ref();
            poll(api, db, me, stop, &wake);
        })?;
    let workers = [reader, worker];
    let mut failed = false;
    while !stop.load(Ordering::Acquire) {
        if workers.iter().any(thread::JoinHandle::is_finished) {
            failed = !stop.swap(true, Ordering::AcqRel);
            break;
        }
        thread::park_timeout(Duration::from_millis(250));
    }
    for handle in &workers {
        handle.thread().unpark();
    }
    let deadline = Instant::now() + grace;
    while workers.iter().any(|w| !w.is_finished()) && Instant::now() < deadline {
        thread::sleep(Duration::from_millis(10));
    }
    for worker in workers {
        if worker.is_finished() {
            failed |= worker.join().is_err();
        } else {
            eprintln!("Время остановки истекло. Очередь сохранена до перезапуска.");
        }
    }
    if failed {
        bail!("Остановился рабочий поток Tartarus");
    }
    Ok(())
}
