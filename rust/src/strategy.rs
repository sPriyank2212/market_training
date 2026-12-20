//! The four paper engines, ported line for line from Python (momentum_range.py, research/decode2/s11_fixes.py, s14_daily_target.py):
//!   momentum      Momentum + range levels as it runs live (max 3 open, range stop/target, 1 lot)
//!   burst1        the same, one entry per burst of signal minutes
//!   daily_b       entries as the live rule (25 bps, VWAP), stop -20% / target +40%, day over at +15% / -5%, 3 lots per Rs1 lakh
//!   daily_a       15 bps entries, hold to 15:15, day over at +15% / -5%, 3 lots per Rs1 lakh
//! Fill at the close of the bar after the signal + 0.3% slippage; full costs (brokerage Rs20/order + GST, STT 0.1% on sells,
//! exchange 0.035%, SEBI, stamp 0.003% on buys).

use crate::data::{ema, hhmm, Day, FLAT, N_BARS};
use serde::Serialize;

pub const SLIP: f64 = 0.003;
pub const PREM: f64 = 160.0;
pub const PREM_BAND: f64 = 0.35;
pub const MOM_N: usize = 5;
pub const FIRST_BAR: usize = 2;
pub const MAX_OPEN: usize = 3;
pub const KS: f64 = 8.0;
pub const KT: f64 = 6.0;
pub const MIN_RANGE: f64 = 0.5;
pub const LOT: i64 = 65;
pub const DELAY: usize = 1;
pub const MAX_TRADES: usize = 5;
pub const START: f64 = 100_000.0;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Kind {
    Gated,
    Ungated,
}

#[derive(Clone, Debug)]
pub struct Signal {
    pub d: usize,
    pub side: i32,
    pub opt: &'static str,
    pub strike: f64,
    pub mom_bps: f64,
    pub range: f64,
}

pub fn fees(buy: f64, sell: f64, units: i64, orders: i64) -> f64 {
    let (tb, ts) = (buy * units as f64, sell * units as f64);
    let brok = orders as f64 * 20.0;
    let exch = 0.00035 * (tb + ts);
    let sebi = 1e-6 * (tb + ts);
    brok + exch + sebi + 0.18 * (brok + exch + sebi) + 0.001 * ts + 0.00003 * tb
}

pub fn signals(day: &Day, kind: Kind, mom_bps: f64) -> Vec<Signal> {
    let last = day.last_bar;
    let fast = ema(&day.spot, 5);
    let slow = ema(&day.spot, 20);
    let last_entry = if kind == Kind::Gated { 285 } else { 345 };
    let mut out = Vec::new();
    let hi = last_entry.min(last).min(FLAT - 2);
    for d in FIRST_BAR..=hi {
        let diff = fast[d] - slow[d];
        let side = if diff > 0.0 { 1 } else if diff < 0.0 { -1 } else { 0 };
        if side == 0 || d < MOM_N {
            continue;
        }
        let mom = side as f64 * (day.spot[d] / day.spot[d - MOM_N] - 1.0) * 1e4;
        if !(mom >= mom_bps) {
            continue;
        }
        let opt = if side > 0 { "CE" } else { "PE" };
        let mut best: Option<usize> = None;
        let mut gap = f64::INFINITY;
        for (i, (_, a)) in day.side(opt).strikes.iter().enumerate() {
            let g = (a.c[d] - PREM).abs();
            if a.live[d] && g < gap {
                best = Some(i);
                gap = g;
            }
        }
        let Some(bi) = best else { continue };
        if gap > PREM_BAND * PREM {
            continue;
        }
        let (strike, a) = &day.side(opt).strikes[bi];
        if kind == Kind::Gated && !(!a.vwap[d].is_nan() && a.c[d] > a.vwap[d]) {
            continue;
        }
        let r = a.rng[d];
        let range = if r.is_nan() { r } else { r.max(MIN_RANGE) };
        out.push(Signal { d, side, opt, strike: *strike, mom_bps: (mom * 10.0).round() / 10.0, range });
    }
    out
}

#[derive(Clone, Debug, Serialize)]
pub struct Trade {
    pub date: String,
    pub time: String,
    pub signal: String,
    pub contract: String,
    pub lots: i64,
    pub entry: f64,
    pub sl: f64,
    pub target: f64,
    pub exit: f64,
    pub exit_reason: String,
    pub exit_time: String,
    pub pnl: f64,
}

fn r2(x: f64) -> f64 {
    if x.is_finite() { (x * 100.0).round() / 100.0 } else { 0.0 }
}

/// AF.trade_card in 'card' mode at market: all out at the stop or target; stop first in a bar; flat at 15:15; OPEN while the day runs.
/// Returns (entry, exit, reason, exit bar, net pnl).
fn card(a: &crate::data::Leg, f: usize, sl: f64, tg: f64, units: i64, last: usize) -> (f64, f64, &'static str, usize, f64) {
    let entry = a.c[f] * (1.0 + SLIP);
    let end = FLAT.min(last);
    let mut x = f + 1;
    let mut px = None;
    while x <= end {
        if a.l[x] <= sl {
            px = Some((sl.min(a.o[x]) * (1.0 - SLIP), "SL"));
            break;
        }
        if a.h[x] >= tg {
            px = Some((tg, "T1"));
            break;
        }
        x += 1;
    }
    let (exit, why) = match px {
        Some(p) => p,
        None if end >= FLAT => {
            x = FLAT;
            (a.c[FLAT] * (1.0 - SLIP), "TIME")
        }
        None => {
            x = end;
            (a.c[end] * (1.0 - SLIP), "OPEN")
        }
    };
    let pnl = (exit - entry) * units as f64 - fees(entry, exit, units, 2);
    (entry, exit, why, x.min(FLAT), pnl)
}

/// momentum (burst1 = false) or one entry per burst (true): 1 lot, max 3 open.
pub fn momentum_day(day: &Day, burst1: bool) -> Vec<Trade> {
    let last = day.last_bar;
    let mut rows = Vec::new();
    let mut open_until: Vec<usize> = Vec::new();
    let mut prev: Option<(usize, i32)> = None;
    for s in signals(day, Kind::Gated, 25.0) {
        let d = s.d;
        let new_burst = match prev {
            None => true,
            Some((pd, ps)) => !(d == pd + 1 && s.side == ps),
        };
        prev = Some((d, s.side));
        if burst1 && !new_burst {
            continue;
        }
        open_until.retain(|&x| x >= d);
        if open_until.len() >= MAX_OPEN {
            continue;
        }
        let side = day.side(s.opt);
        let a = &side.strikes.iter().find(|(k, _)| *k == s.strike).unwrap().1;
        let f = d + DELAY;
        if f > last || !a.live[f] {
            continue;
        }
        let e = a.c[f] * (1.0 + SLIP);
        let (sl, tg) = (e - KS * s.range, e + KT * s.range);
        let (entry, exit, why, xb, pnl) = card(a, f, sl, tg, LOT, last);
        open_until.push(if why == "OPEN" { N_BARS } else { xb });
        rows.push(Trade {
            date: day.date.clone(), time: hhmm(f), signal: hhmm(d), contract: format!("NIFTY {:.0} {}", s.strike, s.opt), lots: 1,
            entry: r2(entry), sl: r2(sl), target: r2(tg), exit: r2(exit), exit_reason: why.into(), exit_time: hhmm(xb), pnl: r2(pnl),
        });
    }
    rows
}

#[derive(Clone, Copy)]
pub enum Exit {
    Pct(f64, f64),
    Hold,
}

/// s14's daily-target engine: one position at a time, re-entry after an exit (at most 5 a day); the day ends when its P&L
/// (closed + open marked at the bar's close) reaches +15% or -5% of the morning's capital (sold at the next bar's close).
pub fn daily_day(day: &Day, kind: Kind, bps: f64, exit: Exit, cap0: f64, mult: i64) -> Vec<Trade> {
    let last = day.last_bar.min(FLAT);
    let lots = ((cap0 / 100_000.0).floor() as i64 * mult).max(1);
    let units = LOT * lots;
    let (up, dn) = (0.15 * cap0, -0.05 * cap0);
    let (mut real, mut free_at, mut done) = (0.0, -1i64, false);
    let mut rows: Vec<Trade> = Vec::new();
    for s in signals(day, kind, bps) {
        if done || rows.len() >= MAX_TRADES {
            break;
        }
        let d = s.d;
        if (d as i64) <= free_at {
            continue;
        }
        let a = &day.side(s.opt).strikes.iter().find(|(k, _)| *k == s.strike).unwrap().1;
        let f = d + DELAY;
        if f >= FLAT || f > last || !a.live[f] {
            continue;
        }
        let e = a.c[f] * (1.0 + SLIP);
        let (sl, tg) = match exit {
            Exit::Pct(a_, b_) => (e * (1.0 - a_), e * (1.0 + b_)),
            Exit::Hold => (f64::NEG_INFINITY, f64::INFINITY),
        };
        let mut x = f + 1;
        let mut res: Option<(f64, &str)> = None;
        while x <= last {
            if x == FLAT {
                res = Some((a.c[x] * (1.0 - SLIP), "TIME"));
                break;
            }
            if a.l[x] <= sl {
                res = Some((sl.min(a.o[x]) * (1.0 - SLIP), "SL"));
                break;
            }
            if a.h[x] >= tg {
                res = Some((tg, "T1"));
                break;
            }
            let mark = real + (a.c[x] * (1.0 - SLIP) - e) * units as f64 - fees(e, a.c[x], units, 2);
            if mark >= up || mark <= dn {
                if x + 1 > last {
                    // live: the next bar isn't there yet - still open at the last bar
                    break;
                }
                x += 1;
                done = true;
                res = Some((a.c[x] * (1.0 - SLIP), if mark >= up { "DAY+15%" } else { "DAY-5%" }));
                break;
            }
            x += 1;
        }
        let (px, why) = match res {
            Some(r) => r,
            None => {
                // the day is still running: open position marked at the last completed bar, no further entries
                x = last;
                done = true;
                (a.c[last] * (1.0 - SLIP), "OPEN")
            }
        };
        let pnl = (px - e) * units as f64 - fees(e, px, units, 2);
        real += pnl;
        rows.push(Trade {
            date: day.date.clone(), time: hhmm(f), signal: hhmm(d), contract: format!("NIFTY {:.0} {}", s.strike, s.opt), lots,
            entry: r2(e), sl: r2(sl), target: r2(tg), exit: r2(px), exit_reason: why.into(), exit_time: hhmm(x), pnl: r2(pnl),
        });
        free_at = x as i64;
        if real >= up || real <= dn {
            done = true;
        }
    }
    rows
}

pub struct EngineDef {
    pub id: &'static str,
    pub name: &'static str,
    pub rule: &'static str,
}

pub const ENGINES: [EngineDef; 4] = [
    EngineDef { id: "momentum", name: "Momentum (live rule)", rule: "Trend + 25 bps in 5 min + option above VWAP, strike near Rs160, up to 3 open, range stop/target (in practice held to 15:15), 1 lot" },
    EngineDef { id: "burst1", name: "Momentum, one per burst", rule: "As the live rule, but only the first minute of each burst of signals enters, 1 lot" },
    EngineDef { id: "daily_b", name: "Daily target B", rule: "Live-rule entries, stop -20% / target +40%, one at a time, day over at +15% or -5% of the account, 3 lots per Rs1 lakh" },
    EngineDef { id: "daily_a", name: "Daily target A", rule: "Trend + 15 bps entries, hold to 15:15, one at a time, day over at +15% or -5% of the account, 3 lots per Rs1 lakh" },
];

/// Trades of one engine on one day, for an account holding `cap0` at the open.
pub fn run_engine(id: &str, day: &Day, cap0: f64) -> Vec<Trade> {
    match id {
        "momentum" => momentum_day(day, false),
        "burst1" => momentum_day(day, true),
        "daily_b" => daily_day(day, Kind::Gated, 25.0, Exit::Pct(0.20, 0.40), cap0, 3),
        "daily_a" => daily_day(day, Kind::Gated, 15.0, Exit::Hold, cap0, 3),
        _ => vec![],
    }
}
