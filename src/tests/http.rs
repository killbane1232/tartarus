use super::*;
use crate::{
    bot::{Api, Client},
    config::Provider,
    llm::Llm,
    worker,
};
use serde_json::Value;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::TcpListener;
use std::sync::atomic::AtomicBool;
use std::thread;
use std::time::{Duration, Instant};

struct Request {
    verb: String,
    headers: String,
    body: Value,
}

fn server(responses: Vec<Value>) -> (String, thread::JoinHandle<Vec<Request>>) {
    let socket = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}", socket.local_addr().unwrap());
    socket.set_nonblocking(true).unwrap();
    let handler = thread::spawn(move || {
        let mut requests = vec![];
        for response in responses {
            let deadline = Instant::now() + Duration::from_secs(3);
            let mut stream = loop {
                if let Ok((stream, _)) = socket.accept() {
                    break stream;
                }
                assert!(
                    Instant::now() < deadline,
                    "missing request {}",
                    requests.len()
                );
                thread::sleep(Duration::from_millis(1));
            };
            stream.set_nonblocking(false).unwrap();
            stream
                .set_read_timeout(Some(Duration::from_secs(3)))
                .unwrap();
            let mut reader = BufReader::new(&stream);
            let mut verb = String::new();
            reader.read_line(&mut verb).unwrap();
            let mut headers = String::new();
            let mut len = 0;
            loop {
                let mut line = String::new();
                reader.read_line(&mut line).unwrap();
                if line.trim().is_empty() {
                    break;
                }
                if let Some(value) = line.to_ascii_lowercase().strip_prefix("content-length:") {
                    len = value.trim().parse().unwrap();
                }
                headers.push_str(&line.to_ascii_lowercase());
            }
            let mut raw = vec![0; len];
            reader.read_exact(&mut raw).unwrap();
            let body = if len == 0 {
                Value::Null
            } else {
                serde_json::from_slice(&raw).unwrap()
            };
            requests.push(Request {
                verb,
                headers,
                body,
            });
            let status = if response.is_null() {
                "401 Unauthorized"
            } else {
                "200 OK"
            };
            let content = response.to_string();
            write!(stream,"HTTP/1.1 {status}\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: {}\r\n\r\n{content}",content.len()).unwrap();
        }
        requests
    });
    (url, handler)
}
fn client(url: &str) -> Client {
    Client::new(&settings(&[("BOT_API_URL", url)]).unwrap())
}
fn event() -> Value {
    json!({"event":{"type":"message","data":msg("test","/start")},"update_id":42,"cursor":41})
}
fn ok() -> Value {
    json!({"status":"ok"})
}
fn accepted() -> Value {
    json!({"status":"ok","message_id":"answer","message":{"msg_id":"answer"}})
}

#[test]
fn config_defaults_precedence_and_invalid_bot_values() {
    for (env, enabled) in [
        (vec![], true),
        (vec![("USE_OLLAMA", "false")], false),
        (vec![("USE_LLM", ""), ("USE_OLLAMA", "no")], false),
        (vec![("USE_LLM", "Yes"), ("USE_OLLAMA", "false")], true),
        (vec![("USE_LLM", "0"), ("USE_OLLAMA", "true")], false),
    ] {
        assert_eq!(settings(&env).unwrap().llm.enabled, enabled);
    }
    let cfg = settings(&[]).unwrap();
    assert_eq!(cfg.poll, 25);
    assert_eq!(cfg.timeout, Duration::from_secs(10));
    assert_eq!(cfg.llm.timeout, Duration::from_secs(1800));
    assert_eq!(cfg.llm.model, "gpt-oss:20b");
    assert!(
        settings(&[("LLM_PROVIDER", "unknown")])
            .unwrap()
            .llm
            .provider
            == Provider::Ollama
    );
    for pair in [
        ("BOT_API_TOKEN", ""),
        ("BOT_API_URL", ""),
        ("BOT_API_REQUEST_TIMEOUT", "0"),
        ("BOT_API_POLL_TIMEOUT", "31"),
        ("BOT_API_POLL_TIMEOUT", "-1"),
    ] {
        assert!(settings(&[pair]).is_err());
    }
}

#[test]
fn bot_api_me_and_long_poll_have_auth_and_subscription() {
    let (url, requests) = server(vec![
        json!({"username":"bot","peer_key":"bot:key"}),
        event(),
        ok(),
    ]);
    let api = client(&format!("{url}/"));
    let me = api.me().unwrap();
    let f = Fixture::new();
    worker::receive(&api, &f.db, &me).unwrap();
    assert_eq!(f.db.next("bot:key").unwrap(), Some(msg("test", "/start")));
    let req = requests.join().unwrap();
    assert!(req[0].verb.starts_with("GET /api/v1/me "));
    assert!(
        req[1]
            .verb
            .starts_with("GET /api/v1/updates?timeout=25&consumer=tartarus ")
    );
    assert!(req[2].verb.starts_with("POST /api/v1/updates/ack "));
    assert_eq!(req[2].body, json!({"consumer":"tartarus","update_id":42}));
    assert!(
        req.iter()
            .all(|r| r.headers.contains("authorization: bearer test-token"))
    );
}

#[test]
fn owner_is_required_and_http_errors_are_not_successes() {
    let (url, requests) = server(vec![
        Value::Null,
        json!({}),
        json!({"username":"bot","peer_key":"bad"}),
    ]);
    let api = client(&url);
    for _ in 0..3 {
        assert!(api.me().is_err());
    }
    requests.join().unwrap();
}

#[test]
fn ack_follows_commit_and_redelivery_is_idempotent() {
    let f = Fixture::new();
    let (url, requests) = server(vec![event(), event(), Value::Null, event(), ok()]);
    let api = client(&url);
    f.sql().execute_batch("CREATE TRIGGER broken_inbox BEFORE INSERT ON game_inbox BEGIN SELECT RAISE(ABORT,'disk error'); END;").unwrap();
    assert!(worker::receive(&api, &f.db, &me()).is_err());
    assert_eq!(f.db.count("bot:key").unwrap(), 0);
    f.sql().execute_batch("DROP TRIGGER broken_inbox").unwrap();
    assert!(worker::receive(&api, &f.db, &me()).is_err());
    assert_eq!(f.db.count("bot:key").unwrap(), 1);
    worker::receive(&api, &f.reopen(), &me()).unwrap();
    assert_eq!(f.db.count("bot:key").unwrap(), 1);
    let req = requests.join().unwrap();
    assert!(req[1].verb.starts_with("GET"));
}

#[test]
fn legacy_events_are_supported_and_service_events_acknowledged() {
    let f = Fixture::new();
    let (url, requests) = server(vec![
        json!({"event":event()["event"]}),
        json!({"cursor":2,"event":null}),
        json!({"event":{"type":"file_ready"},"update_id":3,"cursor":2}),
        ok(),
        json!({"event":event()["event"],"cursor":42}),
        json!({"event":event()["event"],"update_id":true}),
    ]);
    let api = client(&url);
    for _ in 0..3 {
        worker::receive(&api, &f.db, &me()).unwrap();
    }
    for _ in 0..2 {
        assert!(worker::receive(&api, &f.db, &me()).is_err());
    }
    assert_eq!(f.db.count("bot:key").unwrap(), 1);
    assert_eq!(requests.join().unwrap()[3].body["update_id"], 3);
}

#[test]
fn invitations_and_failed_sends_are_acknowledged_without_becoming_turns() {
    let f = Fixture::new();
    let mut invite = event();
    invite["event"]["data"]["group_invitation"] = json!({"uid":"group","status":"pending"});
    let mut failed = event();
    failed["update_id"] = json!(43);
    failed["event"]["data"]["send_error"] = json!("recipient not found");
    let mut normal = event();
    normal["update_id"] = json!(44);
    normal["event"]["data"]["send_error"] = json!("");
    let (url, requests) = server(vec![invite, ok(), failed, ok(), normal, ok()]);
    let api = client(&url);
    for count in [0, 0, 1] {
        worker::receive(&api, &f.db, &me()).unwrap();
        assert_eq!(f.db.count("bot:key").unwrap(), count);
    }
    assert_eq!(f.db.next("bot:key").unwrap(), Some(msg("test", "/start")));
    let requests = requests.join().unwrap();
    for (ack, id) in requests.iter().skip(1).step_by(2).zip(42..=44) {
        assert!(ack.verb.starts_with("POST /api/v1/updates/ack "));
        assert_eq!(ack.body, json!({"consumer":"tartarus","update_id":id}));
    }
}

#[test]
fn ignores_outgoing_invalid_or_missing_identifiers() {
    let f = Fixture::new();
    let bad: Vec<_> = [
        ("from", "bot"),
        ("author_key", "bot:key"),
        ("chat_id", ""),
        ("msg_id", " "),
        ("text", ""),
    ]
    .into_iter()
    .map(|(k, v)| {
        let mut body = event();
        body["event"]["data"][k] = json!(v);
        body
    })
    .chain([json!({"event":{"type":"message","data":{"text":"a","chat_id":"chat"}}})])
    .collect();
    let (url, requests) = server(
        bad.into_iter()
            .flat_map(|b| {
                if b["update_id"].is_null() {
                    vec![b]
                } else {
                    vec![b, ok()]
                }
            })
            .collect(),
    );
    let api = client(&url);
    for _ in 0..6 {
        worker::receive(&api, &f.db, &me()).unwrap();
    }
    assert_eq!(f.db.count("bot:key").unwrap(), 0);
    requests.join().unwrap();
}

#[test]
fn unconfirmed_response_never_marks_read() {
    let bodies = vec![
        json!({}),
        json!([]),
        json!({"message_id":"id"}),
        ok(),
        json!({"status":"failed","message_id":"id"}),
        json!({"status":"ok","message":{"send_error":"offline"}}),
        json!({"status":"ok","message_id":"foo","queued":false}),
        json!({"status":"ok","message_id":"foo","send_error":"offline"}),
        json!({"status":"ok","message_id":"foo","message":{"msg_id":"bar"}}),
    ];
    let n = bodies.len();
    let (url, requests) = server(bodies);
    let api = client(&url);
    let f = Fixture::new();
    for i in 0..n {
        let m = msg(&i.to_string(), "/start");
        f.db.enqueue("bot:key", &m).unwrap();
        worker::process_next(&api, &f.db, &me(), &Model).unwrap();
    }
    let pending = f.db.pending(0).unwrap();
    assert_eq!(pending.len(), n);
    assert!(pending.iter().all(|(_, turn)| turn.delivery == "failed"));
    assert!(
        requests
            .join()
            .unwrap()
            .iter()
            .all(|r| r.verb.starts_with("POST /api/v1/messages "))
    );
}

#[test]
fn retried_send_preserves_exact_body_and_idempotency_key() {
    let (url, requests) = server(vec![Value::Null, accepted(), ok()]);
    let api = client(&url);
    let f = Fixture::new();
    let m = msg("turn", "/start");
    let turn = f.db.prepare(&m, |_| Ok("ответ".into())).unwrap().unwrap();
    worker::deliver(&api, &f.db, &turn).unwrap();
    worker::resume(&api, &f.reopen(), &AtomicBool::new(false)).unwrap();
    assert!(f.db.pending(0).unwrap().is_empty());
    let req = requests.join().unwrap();
    assert_eq!(req[0].body, json!({"chat_id":"chat","text":"ответ"}));
    assert_eq!(req[0].body, req[1].body);
    for r in &req[..2] {
        assert!(
            r.headers
                .contains(&format!("idempotency-key: {}", turn.send_key))
        );
    }
    assert_eq!(req[2].body, json!({"message_id":"turn"}));
}

#[test]
fn nested_error_preserves_retry_id_even_after_http_and_id_failures() {
    let (url, requests) = server(vec![
        json!({"status":"ok","message":{"msg_id":"answer","send_error":"offline"}}),
        Value::Null,
        json!({"status":"ok","message_id":"other"}),
        accepted(),
        ok(),
    ]);
    let api = client(&url);
    let f = Fixture::new();
    let m = msg("turn", "/new");
    for _ in 0..3 {
        f.db.enqueue("bot:key", &m).unwrap();
        worker::process_next(&api, &f.db, &me(), &Model).unwrap();
        let pending = f.db.pending(0).unwrap();
        assert_eq!(pending[0].1.reply_id.as_deref(), Some("answer"));
    }
    worker::resume(&api, &f.reopen(), &AtomicBool::new(false)).unwrap();
    let req = requests.join().unwrap();
    for r in &req[1..4] {
        assert!(r.verb.starts_with("POST /api/v1/messages/retry "));
        assert_eq!(r.body, json!({"message_id":"answer"}));
    }
    assert!(f.db.pending(0).unwrap().is_empty());
}

#[test]
fn repeated_event_after_read_failure_does_not_send_twice() {
    let (url, requests) = server(vec![accepted(), json!({"status":"failed"}), ok()]);
    let api = client(&url);
    let f = Fixture::new();
    let m = msg("turn", "/new");
    for _ in 0..3 {
        f.db.enqueue("bot:key", &m).unwrap();
        worker::process_next(&api, &f.db, &me(), &Model).unwrap();
    }
    assert!(f.db.pending(0).unwrap().is_empty());
    let req = requests.join().unwrap();
    assert!(
        req[1..]
            .iter()
            .all(|r| r.verb.starts_with("POST /api/v1/messages/read "))
    );
    let old = f.db.prepare(&m, |_| panic!("duplicate")).unwrap().unwrap();
    assert_eq!(old.delivery, "read");
    f.db.record(&old, "failed", None).unwrap();
    assert!(f.db.pending(0).unwrap().is_empty());
}

#[test]
fn ollama_health_precedes_generation_and_malformed_outputs_are_retried() {
    let (url, requests) = server(vec![
        json!({"models":[]}),
        json!({"message":{"content":"Okay"}}),
        json!({"message":{"content":"{\"player\":{}}"}}),
        json!({"message":{"content":format!("json\n{}\nend",json!(state()))}}),
    ]);
    let cfg = settings(&[
        ("OLLAMA_URL", &format!("{url}/api/chat")),
        ("OLLAMA_MODEL", "mock"),
    ])
    .unwrap();
    let model = Llm::new(cfg.llm);
    assert_eq!(model.create(Some("Замок")), Some(state()));
    let req = requests.join().unwrap();
    assert!(req[0].verb.starts_with("GET /api/tags "));
    for r in &req[1..] {
        assert!(r.verb.starts_with("POST /api/chat "));
        assert!(!r.headers.contains("authorization:"));
        assert_eq!(r.body, req[1].body);
        assert_eq!(r.body["model"], "mock");
        assert_eq!(r.body["stream"], false);
        assert_eq!(r.body["messages"][0]["role"], "system");
        assert!(
            r.body["messages"][1]["content"]
                .as_str()
                .unwrap()
                .contains("Замок")
        );
    }
}

#[test]
fn openai_compatible_action_uses_optional_bearer_and_validates_changes() {
    for key in [" test-key ", "  "] {
        let response = json!({"choices":[{"message":{"content":"{\"player_hp_change\":-2}"}}]});
        let (url, requests) = server(vec![
            json!({"choices":[]}),
            json!({"choices":[{"message":{"content":"{no}"}}]}),
            response,
        ]);
        let cfg = settings(&[
            ("LLM_PROVIDER", "OpenAI"),
            ("OPENAI_API_URL", &format!("{url}/v1/chat/completions")),
            ("OPENAI_API_KEY", key),
        ])
        .unwrap();
        let change = Llm::new(cfg.llm).action(&state(), "Бегу");
        assert_eq!(change.player_hp_change, Some(-2));
        let req = requests.join().unwrap();
        assert_eq!(req.len(), 3);
        assert!(req[0].verb.starts_with("POST /v1/chat/completions "));
        assert_eq!(
            req[0].headers.contains("authorization: bearer test-key"),
            !key.trim().is_empty()
        );
        assert_eq!(
            req[0].headers.contains("authorization:"),
            !key.trim().is_empty()
        );
        assert_eq!(req[0].body["model"], "gpt-4o-mini");
    }
}

#[test]
fn unavailable_provider_does_not_retry_http_errors() {
    for provider in ["openai", "ollama"] {
        let (url, requests) = server(vec![Value::Null]);
        let cfg = settings(&[
            ("LLM_PROVIDER", provider),
            ("OPENAI_API_URL", &url),
            ("OLLAMA_URL", &url),
        ])
        .unwrap();
        let change = Llm::new(cfg.llm).action(&state(), "Бегу");
        assert!(change.ignore_action);
        let req = requests.join().unwrap();
        assert_eq!(req.len(), 1);
    }
}

#[test]
fn disabled_model_does_not_make_requests() {
    let cfg = settings(&[("USE_LLM", "false")]).unwrap();
    let model = Llm::new(cfg.llm);
    assert!(model.create(None).is_none());
    assert!(model.action(&state(), "Бегу").ignore_action);
}

#[test]
fn invalid_receipts_cannot_override_a_retry_id() {
    let (url, requests) = server(vec![
        json!({"status":"ok","message_id":"wrong"}),
        json!({"status":"ok","message":{"msg_id":"answer"}}),
    ]);
    let api = client(&url);
    let mut turn = Fixture::new()
        .db
        .prepare(&msg("id", "/start"), |_| Ok("reply".into()))
        .unwrap()
        .unwrap();
    turn.reply_id = Some("answer".into());
    assert!(api.send(&turn).is_err());
    assert_eq!(
        api.send(&turn).unwrap(),
        crate::bot::Receipt::Queued("answer".into())
    );
    requests.join().unwrap();
}
