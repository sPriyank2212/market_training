//! Live paper loop: every 60 s in market hours, pull today's NIFTY rolling-option legs (ATM-5..ATM+5, CE and PE) from Dhan's
//! read-only /charts/rollingoption, run the four engines on the completed bars, write rust/out/live.json. Each engine has its
//! own Rs1 lakh paper account (rust/out/live_state.json); a finished day is booked once after 15:30.
//! Paper only: there is no order code. The token is read from backtest/.env each cycle and never printed or written.

use crate::data::{build_day, Row, LIVE_KS, N_BARS, OPEN_MIN};
use crate::strategy::{run_engine, Trade, ENGINES, START};
use chrono::{Datelike, NaiveDateTime, Timelike, Utc};
use serde::{Deserialize, Serialize};
use serde_json::json;
use std::collections::BTreeMap;
use std::path::Path;
use std::time::Duration;

const BASE: &str = "https://api.dhan.co/v2";
const PATH: &str = "/charts/rollingoption";

#[derive(Serialize, Deserialize, Default)]
struct State {
    capital: BTreeMap<String, f64>,
    history: Vec<serde_json::Value>,
    booked: Vec<String>,
}

fn ist_now() -> NaiveDateTime {
    (Utc::now() + chrono::Duration::seconds(19_800)).naive_utc()
}

fn read_env(root: &Path) -> (String, String) {
    let mut id = String::new();
    let mut tok = String::new();
    if let Ok(t) = std::fs::read_to_string(root.join("backtest").join(".env")) {
        for line in t.lines() {
            let line = line.trim();
            if let Some(v) = line.strip_prefix("DHAN_CLIENT_ID=") {
                id = v.trim().trim_matches('"').to_string();
            } else if let Some(v) = line.strip_prefix("DHAN_ACCESS_TOKEN=") {
                tok = v.trim().trim_matches('"').to_string();
            }
        }
    }
    (id, tok)
}

enum FetchErr {
    Token,
    Other(String),
}

fn fetch_leg(agent: &ureq::Agent, id: &str, tok: &str, date: &str, opt: &str, k: i32) -> Result<Vec<Row>, FetchErr> {
    let url = format!("{BASE}{PATH}");
    assert!(PATH.starts_with("/charts/") && !url.to_lowercase().contains("/orders"), "read-only endpoints only");
    let body = json!({
        "exchangeSegment": "NSE_FNO", "interval": "1", "securityId": 13, "instrument": "OPTIDX", "expiryFlag": "WEEK", "expiryCode": 1,
        "strike": if k == 0 { "ATM".to_string() } else { format!("ATM{k:+}") }, "drvOptionType": if opt == "CE" { "CALL" } else { "PUT" },
        "requiredData": ["open", "high", "low", "close", "iv", "volume", "strike", "oi", "spot"], "fromDate": date, "toDate": date,
    });
    let mut last = String::new();
    for attempt in 1..=3u64 {
        let r = agent.post(&url).set("access-token", tok).set("client-id", id).set("Accept", "application/json").send_json(body.clone());
        match r {
            Ok(resp) => {
                let v: serde_json::Value = resp.into_json().map_err(|e| FetchErr::Other(e.to_string()))?;
                let leg = &v["data"][if opt == "CE" { "ce" } else { "pe" }];
                let col = |n: &str| leg[n].as_array().cloned().unwrap_or_default();
                let ts = col("timestamp");
                let (o, h, l, c, vol, s, sp) = (col("open"), col("high"), col("low"), col("close"), col("volume"), col("strike"), col("spot"));
                let g = |a: &Vec<serde_json::Value>, i: usize| a.get(i).and_then(|x| x.as_f64()).unwrap_or(f64::NAN);
                let mut rows = Vec::new();
                for i in 0..ts.len() {
                    let Some(t) = ts[i].as_f64() else { continue };
                    let dt = chrono::DateTime::from_timestamp(t as i64 + 19_800, 0).unwrap().naive_utc();
                    let (close, strike) = (g(&c, i), g(&s, i));
                    if close.is_nan() || strike.is_nan() {
                        continue;
                    }
                    rows.push(Row {
                        ts: dt.format("%Y-%m-%d %H:%M:%S").to_string(), m: (dt.hour() * 60 + dt.minute()) as i64 - OPEN_MIN,
                        open: g(&o, i), high: g(&h, i), low: g(&l, i), close, volume: g(&vol, i), strike, spot: g(&sp, i),
                    });
                }
                return Ok(rows);
            }
            Err(ureq::Error::Status(401 | 403, _)) => return Err(FetchErr::Token),
            Err(ureq::Error::Status(code, _)) if code == 429 || code >= 500 => last = format!("HTTP {code}"),
            Err(ureq::Error::Status(code, resp)) => {
                let t = resp.into_string().unwrap_or_default();
                return Err(FetchErr::Other(format!("HTTP {code}: {}", &t[..t.len().min(200)])));
            }
            Err(e) => last = e.to_string(),
        }
        std::thread::sleep(Duration::from_millis(1500 * attempt));
    }
    Err(FetchErr::Other(last))
}

fn load_state(out: &Path) -> State {
    let mut s: State = std::fs::read(out.join("live_state.json")).ok().and_then(|b| serde_json::from_slice(&b).ok()).unwrap_or_default();
    for e in ENGINES.iter() {
        s.capital.entry(e.id.to_string()).or_insert(START);
    }
    s
}

fn write(out: &Path, v: &serde_json::Value) {
    let _ = std::fs::create_dir_all(out);
    let tmp = out.join("live.json.tmp");
    if std::fs::write(&tmp, serde_json::to_vec(v).unwrap()).is_ok() {
        let _ = std::fs::rename(tmp, out.join("live.json"));
    }
}

/// Fetch a finished day live from Dhan (ATM-5..+5, as the live loop does) and compare each engine with the same day from the cache.
pub fn check(root: &Path, date: &str) {
    let agent = ureq::AgentBuilder::new().timeout(Duration::from_secs(20)).build();
    let (id, tok) = read_env(root);
    let mut legs: BTreeMap<&str, Vec<Vec<Row>>> = BTreeMap::new();
    for opt in ["CE", "PE"] {
        let mut v = Vec::new();
        for k in LIVE_KS {
            match fetch_leg(&agent, &id, &tok, date, opt, k) {
                Ok(r) => v.push(r),
                Err(FetchErr::Token) => { println!("token expired"); return; }
                Err(FetchErr::Other(e)) => println!("{opt} k{k:+}: {e}"),
            }
            std::thread::sleep(Duration::from_millis(250));
        }
        legs.insert(opt, v);
    }
    let rows: usize = legs.values().flatten().map(|l| l.len()).sum();
    let live = build_day(date, &legs["CE"], &legs["PE"], N_BARS - 1);
    let cached = crate::data::cached_rows(root, "NIFTY", date)
        .and_then(|r| build_day(date, &r["CE"][5..16], &r["PE"][5..16], N_BARS - 1));
    println!("{date}: {rows} rows fetched from Dhan");
    for e in ENGINES.iter() {
        let p = |d: &Option<crate::data::Day>| d.as_ref().map(|d| run_engine(e.id, d, START)).unwrap_or_default();
        let (a, b) = (p(&live), p(&cached));
        let s = |t: &Vec<Trade>| t.iter().map(|x| x.pnl).sum::<f64>().round();
        println!("  {:<26} fetched: {} trades {}   cache (same legs): {} trades {}", e.name, a.len(), s(&a), b.len(), s(&b));
    }
}

/// One cycle. Returns a short status line for the log.
pub fn cycle(root: &Path, out: &Path, agent: &ureq::Agent) -> String {
    let now = ist_now();
    let date = now.format("%Y-%m-%d").to_string();
    let mins = (now.hour() * 60 + now.minute()) as i64;
    let weekday = now.weekday().num_days_from_monday() < 5;
    let mut state = load_state(out);
    let accounts = |s: &State| ENGINES.iter().map(|e| json!({"id": e.id, "name": e.name, "rule": e.rule, "capital": s.capital[e.id].round()})).collect::<Vec<_>>();
    let base = |status: &str, s: &State| json!({"updated": now.format("%Y-%m-%d %H:%M:%S").to_string(), "date": date, "status": status,
        "accounts": accounts(s), "history": s.history, "today": []});
    if !weekday || mins < OPEN_MIN + 2 || state.booked.contains(&date) {
        let st = if state.booked.contains(&date) { "day booked; market closed" } else { "market closed" };
        write(out, &base(st, &state));
        return st.into();
    }
    let (id, tok) = read_env(root);
    if id.is_empty() || tok.is_empty() {
        write(out, &base("DHAN_CLIENT_ID / DHAN_ACCESS_TOKEN missing in backtest/.env", &state));
        return "no credentials".into();
    }
    let mut legs: BTreeMap<&str, Vec<Vec<Row>>> = BTreeMap::new();
    for opt in ["CE", "PE"] {
        let mut v = Vec::new();
        for k in LIVE_KS {
            match fetch_leg(agent, &id, &tok, &date, opt, k) {
                Ok(r) => v.push(r),
                Err(FetchErr::Token) => {
                    write(out, &base("Dhan token expired: put a fresh token in backtest/.env (picked up next cycle)", &state));
                    return "token expired".into();
                }
                Err(FetchErr::Other(_)) => {} // a leg the API rejects is simply absent (as in Python)
            }
            std::thread::sleep(Duration::from_millis(250));
        }
        legs.insert(opt, v);
    }
    let last_bar = ((mins - OPEN_MIN - 1).max(0) as usize).min(N_BARS - 1); // last COMPLETED bar
    let Some(day) = build_day(&date, &legs["CE"], &legs["PE"], last_bar) else {
        write(out, &base("no option data from Dhan today (holiday?)", &state));
        return "no data".into();
    };
    let mut today = Vec::new();
    let mut results: Vec<(String, f64, Vec<Trade>)> = Vec::new();
    for e in ENGINES.iter() {
        let cap0 = state.capital[e.id];
        let t = if cap0 > 0.0 { run_engine(e.id, &day, cap0) } else { vec![] };
        let pnl: f64 = t.iter().map(|x| x.pnl).sum();
        today.push(json!({"id": e.id, "name": e.name, "capital_open": cap0.round(), "pnl": pnl.round(), "trades": t}));
        results.push((e.id.to_string(), pnl, t));
    }
    let closed = mins >= 15 * 60 + 31;
    let mut status = format!("live: bars to {}", crate::data::hhmm(last_bar));
    if closed {
        for (id, pnl, t) in &results {
            let c = state.capital.get_mut(id).unwrap();
            *c += pnl;
            state.history.push(json!({"date": date, "id": id, "pnl": pnl.round(), "trades": t.len(), "capital": c.round()}));
        }
        state.booked.push(date.clone());
        let _ = std::fs::write(out.join("live_state.json"), serde_json::to_vec_pretty(&state).unwrap());
        status = "day booked".into();
    }
    let mut v = base(&status, &state);
    v["today"] = json!(today);
    v["last_bar"] = json!(crate::data::hhmm(last_bar));
    write(out, &v);
    status
}

pub fn run(root: &Path, out: &Path) {
    let agent = ureq::AgentBuilder::new().timeout(Duration::from_secs(20)).build();
    loop {
        let t = std::time::Instant::now();
        let s = cycle(root, out, &agent);
        println!("[{}] {} ({:.1} s)", ist_now().format("%Y-%m-%d %H:%M:%S"), s, t.elapsed().as_secs_f64());
        let wait = 60u64.saturating_sub(t.elapsed().as_secs()).max(5);
        std::thread::sleep(Duration::from_secs(wait));
    }
}
