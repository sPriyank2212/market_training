//! 14-month backtest of the four engines on the cached real Dhan bars; writes rust/out/backtest.json for the dashboard.

use crate::data::{build_day, cached_rows, cache_dir, Day, N_BARS};
use crate::strategy::{run_engine, Trade, ENGINES, START};
use chrono::{Datelike, Duration, NaiveDate};
use serde::Serialize;
use serde_json::json;
use std::collections::BTreeMap;
use std::path::Path;
use std::time::Instant;

pub fn cached_days(root: &Path, from: NaiveDate, to: Option<NaiveDate>) -> Vec<String> {
    let mut last = from;
    if let Ok(rd) = std::fs::read_dir(cache_dir(root)) {
        for e in rd.flatten() {
            let n = e.file_name().to_string_lossy().to_string();
            if let Some(rest) = n.strip_prefix("opt_NIFTY_") {
                if let Ok(d) = NaiveDate::parse_from_str(&rest[..10.min(rest.len())], "%Y-%m-%d") {
                    if d > last {
                        last = d;
                    }
                }
            }
        }
    }
    let end = to.map(|t| t.min(last)).unwrap_or(last);
    let mut out = Vec::new();
    let mut d = from;
    while d <= end {
        if d.weekday().num_days_from_monday() < 5 {
            out.push(d.format("%Y-%m-%d").to_string());
        }
        d += Duration::days(1);
    }
    out
}

fn load(root: &Path, date: &str) -> Option<Day> {
    let rows = cached_rows(root, "NIFTY", date)?;
    build_day(date, &rows["CE"], &rows["PE"], N_BARS - 1)
}

#[derive(Serialize)]
pub struct Summary {
    pub net: f64,
    pub end: f64,
    pub lowest: f64,
    pub max_fall_pct: f64,
    pub trades: usize,
    pub win_pct: f64,
    pub avg_day_pct: f64,
    pub days_15up: usize,
    pub days_5down: usize,
    pub worst_day: f64,
    pub worst_day_pct: f64,
    pub months_up: usize,
    pub months: usize,
    pub six_months: f64,
}

pub fn summarize(curve: &[(String, f64, f64)], trades: &[Trade]) -> (Summary, Vec<(String, f64)>) {
    // curve: (date, capital at the open, day pnl)
    let (mut peak, mut lowest, mut fall, mut worst, mut worst_pct) = (START, START, 0.0f64, 0.0f64, 0.0f64);
    let (mut up15, mut dn5, mut sum_pct) = (0, 0, 0.0);
    let mut months: BTreeMap<String, f64> = BTreeMap::new();
    let mut six = 0.0;
    for (d, cap0, pnl) in curve {
        let cap = cap0 + pnl;
        peak = peak.max(cap);
        lowest = lowest.min(cap);
        fall = fall.max((peak - cap) / peak * 100.0);
        if *cap0 > 0.0 {
            let p = pnl / cap0 * 100.0;
            sum_pct += p;
            if p >= 15.0 { up15 += 1 }
            if p <= -5.0 { dn5 += 1 }
            if p < worst_pct { worst_pct = p }
        }
        if *pnl < worst { worst = *pnl }
        *months.entry(d[..7].to_string()).or_default() += pnl;
        if d.as_str() >= "2026-06-19" {
            six += pnl;
        }
    }
    let end = curve.last().map(|(_, c, p)| c + p).unwrap_or(START);
    let wins = trades.iter().filter(|t| t.pnl > 0.0).count();
    let s = Summary {
        net: (end - START).round(), end: end.round(), lowest: lowest.round(), max_fall_pct: (fall * 10.0).round() / 10.0,
        trades: trades.len(), win_pct: if trades.is_empty() { 0.0 } else { (wins as f64 / trades.len() as f64 * 100.0).round() },
        avg_day_pct: if curve.is_empty() { 0.0 } else { (sum_pct / curve.len() as f64 * 100.0).round() / 100.0 },
        days_15up: up15, days_5down: dn5, worst_day: worst.round(), worst_day_pct: (worst_pct * 10.0).round() / 10.0,
        months_up: months.values().filter(|v| **v > 0.0).count(), months: months.len(), six_months: six.round(),
    };
    (s, months.into_iter().map(|(k, v)| (k, v.round())).collect())
}

pub fn run(root: &Path, out_dir: &Path, from: NaiveDate, to: Option<NaiveDate>) -> std::io::Result<()> {
    let t0 = Instant::now();
    let days = cached_days(root, from, to);
    let n_eng = ENGINES.len();
    let mut caps = vec![START; n_eng];
    let mut curves: Vec<Vec<(String, f64, f64)>> = vec![vec![]; n_eng];
    let mut trades: Vec<Vec<Trade>> = vec![vec![]; n_eng];
    let threads = std::thread::available_parallelism().map(|n| n.get()).unwrap_or(4);
    let mut used = 0usize;
    for chunk in days.chunks(threads * 2) {
        // load + build the chunk's days in parallel (the slow part), then run the engines in date order (accounts carry over)
        let built: Vec<Option<Day>> = std::thread::scope(|sc| {
            let hs: Vec<_> = chunk.iter().map(|d| sc.spawn(move || load(root, d))).collect();
            hs.into_iter().map(|h| h.join().unwrap()).collect()
        });
        for day in built.into_iter().flatten() {
            used += 1;
            for (i, e) in ENGINES.iter().enumerate() {
                let cap0 = caps[i];
                if cap0 <= 0.0 {
                    curves[i].push((day.date.clone(), cap0, 0.0));
                    continue;
                }
                let t = run_engine(e.id, &day, cap0);
                let pnl: f64 = t.iter().map(|x| x.pnl).sum();
                caps[i] = cap0 + pnl;
                curves[i].push((day.date.clone(), cap0, pnl));
                trades[i].extend(t);
            }
        }
    }
    let secs = t0.elapsed().as_secs_f64();
    let mut engines = Vec::new();
    println!("{:<26} {:>10} {:>10} {:>9} {:>7} {:>5} {:>8} {:>10}", "engine", "net", "end", "lowest", "fall%", "win%", "trades", "worst day");
    for (i, e) in ENGINES.iter().enumerate() {
        let (s, months) = summarize(&curves[i], &trades[i]);
        println!("{:<26} {:>10} {:>10} {:>9} {:>7} {:>5} {:>8} {:>10}", e.name, s.net, s.end, s.lowest, s.max_fall_pct, s.win_pct, s.trades, s.worst_day);
        let curve: Vec<_> = curves[i].iter().map(|(d, c, p)| json!([d, (c + p).round(), p.round()])).collect();
        engines.push(json!({"id": e.id, "name": e.name, "rule": e.rule, "summary": s, "months": months, "curve": curve, "trades": trades[i]}));
    }
    println!("{} days with data of {} weekdays, {:.2} s", used, days.len(), secs);
    let doc = json!({
        "generated": chrono::Utc::now().to_rfc3339(), "from": days.first(), "to": days.last(), "days": used, "seconds": secs,
        "start_capital": START, "engines": engines,
    });
    std::fs::create_dir_all(out_dir)?;
    std::fs::write(out_dir.join("backtest.json"), serde_json::to_vec(&doc)?)?;
    Ok(())
}
