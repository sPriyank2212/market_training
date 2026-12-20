//! engine backtest [--from YYYY-MM-DD] [--to YYYY-MM-DD]   14-month test on the cached real Dhan bars -> rust/out/backtest.json
//! engine live                                              live paper loop (every 60 s in market hours) -> rust/out/live.json
//! engine serve [--port 8766]                               dashboard at http://127.0.0.1:8766
//! engine run [--port 8766]                                 live loop + dashboard in one process
//! --root <repo>  defaults to the repository this crate sits in.

mod backtest;
mod data;
mod live;
mod server;
mod strategy;

use chrono::NaiveDate;
use std::path::PathBuf;

fn arg(args: &[String], name: &str) -> Option<String> {
    args.iter().position(|a| a == name).and_then(|i| args.get(i + 1).cloned())
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let root = arg(&args, "--root").map(PathBuf::from).unwrap_or_else(|| PathBuf::from(env!("CARGO_MANIFEST_DIR")).join(".."));
    let root = root.canonicalize().unwrap_or(root);
    let out = root.join("rust").join("out");
    let port: u16 = arg(&args, "--port").and_then(|p| p.parse().ok()).unwrap_or(8766);
    match args.get(1).map(String::as_str) {
        Some("backtest") => {
            let from = arg(&args, "--from").and_then(|d| NaiveDate::parse_from_str(&d, "%Y-%m-%d").ok())
                .unwrap_or(NaiveDate::from_ymd_opt(2025, 10, 8).unwrap());
            let to = arg(&args, "--to").and_then(|d| NaiveDate::parse_from_str(&d, "%Y-%m-%d").ok());
            backtest::run(&root, &out, from, to).expect("backtest failed");
        }
        Some("live") => live::run(&root, &out),
        Some("check") => live::check(&root, &arg(&args, "--date").expect("--date YYYY-MM-DD")),
        Some("serve") => server::serve(&out, port),
        Some("run") => {
            let (r, o) = (root.clone(), out.clone());
            std::thread::spawn(move || live::run(&r, &o));
            server::serve(&out, port);
        }
        _ => eprintln!("usage: engine backtest|live|serve|run [--from D] [--to D] [--port N] [--root DIR]"),
    }
}
