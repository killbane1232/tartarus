use super::*;
use crate::{
    bot::{Api, Receipt, Update},
    db::Turn,
    worker,
};
use std::sync::{
    Arc,
    atomic::{AtomicBool, Ordering},
    mpsc,
};
use std::time::{Duration, Instant};

struct NoRequests;
impl Api for NoRequests {
    fn poll(&self) -> anyhow::Result<Update> {
        panic!("full inbox must suspend polling")
    }
    fn ack(&self, _: u64) -> anyhow::Result<()> {
        unreachable!()
    }
    fn send(&self, _: &Turn) -> anyhow::Result<Receipt> {
        Ok(Receipt::Queued("reply".into()))
    }
    fn read(&self, _: &str) -> anyhow::Result<()> {
        Ok(())
    }
}

struct Slow(mpsc::SyncSender<()>, mpsc::Receiver<()>);
impl Narrator for Slow {
    fn create(&self, _: Option<&str>) -> Option<State> {
        self.0.send(()).unwrap();
        self.1.recv_timeout(Duration::from_secs(3)).unwrap();
        Some(state())
    }
    fn action(&self, _: &State, _: &str) -> Change {
        unreachable!()
    }
}

#[test]
fn shutdown_during_generation_leaves_a_full_queue_recoverable() {
    let f = Fixture::new();
    f.sql().execute_batch("WITH RECURSIVE seq(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM seq WHERE i<256)
        INSERT INTO game_inbox(owner,chat_id,msg_id,payload)
            SELECT 'bot:key','chat',i,json_object('chat_id','chat','msg_id',cast(i as text),'text','/new') FROM seq;").unwrap();
    let (a, b) = mpsc::sync_channel(1);
    let (c, d) = mpsc::sync_channel(1);
    let stop = Arc::new(AtomicBool::new(false));
    let flag = stop.clone();
    let db = f.reopen();
    let active = std::thread::spawn(move || {
        worker::run(
            NoRequests,
            db,
            me(),
            Slow(a, d),
            flag,
            Duration::from_millis(40),
        )
    });
    b.recv_timeout(Duration::from_secs(2)).unwrap();
    let start = Instant::now();
    stop.store(true, Ordering::Release);
    active.thread().unpark();
    active.join().unwrap().unwrap();
    assert!(start.elapsed() < Duration::from_secs(1));
    assert_eq!(f.db.count("bot:key").unwrap(), 256);
    c.send(()).unwrap();
    while f.db.count("bot:key").unwrap() == 256 {
        assert!(start.elapsed() < Duration::from_secs(3));
        std::thread::sleep(Duration::from_millis(10));
    }
    assert_eq!(f.db.count("bot:key").unwrap(), 255);
    assert_eq!(f.db.next("bot:key").unwrap().unwrap().msg_id, "2");
}
