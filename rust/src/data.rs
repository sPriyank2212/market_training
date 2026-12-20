//! Real Dhan 1-minute option bars: the per-day cache (backtest/data/cache/signals) for finished days, Dhan's read-only
//! /charts/rollingoption for today. Same columns and the same handling as backtest/alphaedge_fixed.py + momentum_range.py.

use std::collections::HashMap;
use std::path::{Path, PathBuf};

pub const OPEN_MIN: i64 = 9 * 60 + 15; // bar m covers minute OPEN_MIN + m
pub const N_BARS: usize = 375;
pub const FLAT: usize = 360; // 15:15
pub const FULL_KS: std::ops::RangeInclusive<i32> = -10..=10;
pub const LIVE_KS: std::ops::RangeInclusive<i32> = -5..=5;

/// One row of a leg file (rows without a strike or close are dropped, as in Python's _frame).
#[derive(Clone, Debug)]
pub struct Row {
    pub ts: String,
    pub m: i64,
    pub open: f64,
    pub high: f64,
    pub low: f64,
    pub close: f64,
    pub volume: f64,
    pub strike: f64,
    pub spot: f64,
}

/// One strike's arrays over bars 0..=last_bar. Minutes without a trade carry the last close and are live = false.
#[derive(Clone, Debug)]
pub struct Leg {
    pub o: Vec<f64>,
    pub h: Vec<f64>,
    pub l: Vec<f64>,
    pub c: Vec<f64>,
    pub live: Vec<bool>,
    pub vwap: Vec<f64>,
    pub rng: Vec<f64>,
}

/// One side (CE or PE): strikes in the order they first appear in the legs (k = -10..10), which decides ties like Python.
#[derive(Clone, Debug, Default)]
pub struct Side {
    pub strikes: Vec<(f64, Leg)>,
}

#[derive(Clone, Debug)]
pub struct Day {
    pub date: String,
    pub last_bar: usize,
    pub spot: Vec<f64>,
    pub ce: Side,
    pub pe: Side,
}

impl Day {
    pub fn side(&self, opt: &str) -> &Side {
        if opt == "CE" { &self.ce } else { &self.pe }
    }
}

fn num(s: &str) -> f64 {
    s.trim().parse::<f64>().unwrap_or(f64::NAN)
}

fn minute(ts: &str) -> Option<i64> {
    // "YYYY-MM-DD HH:MM:SS"
    let t = ts.get(11..16)?;
    let hh: i64 = t.get(0..2)?.parse().ok()?;
    let mm: i64 = t.get(3..5)?.parse().ok()?;
    Some(hh * 60 + mm - OPEN_MIN)
}

/// Parse a leg CSV (ts,open,high,low,close,iv,volume,oi,strike,spot).
pub fn parse_leg(text: &str) -> Vec<Row> {
    let mut lines = text.lines();
    let head: Vec<&str> = match lines.next() {
        Some(h) => h.split(',').map(|x| x.trim()).collect(),
        None => return vec![],
    };
    let col = |n: &str| head.iter().position(|x| *x == n);
    let (its, io, ih, il, ic, iv, is, isp) = match (
        col("ts"), col("open"), col("high"), col("low"), col("close"), col("volume"), col("strike"), col("spot"),
    ) {
        (Some(a), Some(b), Some(c), Some(d), Some(e), Some(f), Some(g), Some(h)) => (a, b, c, d, e, f, g, h),
        _ => return vec![],
    };
    let mut out = Vec::new();
    for line in lines {
        let f: Vec<&str> = line.split(',').collect();
        let get = |i: usize| f.get(i).copied().unwrap_or("");
        let close = num(get(ic));
        let strike = num(get(is));
        if close.is_nan() || strike.is_nan() {
            continue;
        }
        let ts = get(its).to_string();
        let Some(m) = minute(&ts) else { continue };
        out.push(Row { ts, m, open: num(get(io)), high: num(get(ih)), low: num(get(il)), close, volume: num(get(iv)), strike, spot: num(get(isp)) });
    }
    out
}

pub fn cache_dir(root: &Path) -> PathBuf {
    root.join("backtest").join("data").join("cache").join("signals")
}

pub fn leg_file(root: &Path, sym: &str, date: &str, opt: &str, k: i32) -> PathBuf {
    cache_dir(root).join(format!("opt_{sym}_{date}_c1_{opt}_k{k:+}.csv"))
}

/// A finished day from the cache only (never fetches). None if no leg file exists for the day.
pub fn cached_rows(root: &Path, sym: &str, date: &str) -> Option<HashMap<&'static str, Vec<Vec<Row>>>> {
    let mut any_file = false;
    let mut out = HashMap::new();
    for opt in ["CE", "PE"] {
        let mut legs = Vec::new();
        for k in FULL_KS {
            let p = leg_file(root, sym, date, opt, k);
            if let Ok(t) = std::fs::read_to_string(&p) {
                any_file = true;
                legs.push(parse_leg(&t));
            }
        }
        out.insert(opt, legs);
    }
    if any_file { Some(out) } else { None }
}

pub fn ema(x: &[f64], n: usize) -> Vec<f64> {
    let a = 2.0 / (n as f64 + 1.0);
    let mut out = Vec::with_capacity(x.len());
    let mut prev = f64::NAN;
    for &v in x {
        prev = if prev.is_nan() { v } else if v.is_nan() { prev } else { a * v + (1.0 - a) * prev };
        out.push(prev);
    }
    out
}

fn ewm_alpha(x: &[f64], a: f64) -> Vec<f64> {
    let mut out = Vec::with_capacity(x.len());
    let mut prev = f64::NAN;
    for &v in x {
        prev = if prev.is_nan() { v } else if v.is_nan() { prev } else { a * v + (1.0 - a) * prev };
        out.push(prev);
    }
    out
}

fn ffill(x: &mut [f64]) {
    let mut last = f64::NAN;
    for v in x.iter_mut() {
        if v.is_nan() { *v = last } else { last = *v }
    }
}

fn build_side(legs: &[Vec<Row>], last_bar: usize) -> Side {
    let n = last_bar + 1;
    // strikes in order of first appearance; per strike the first row of each ts (drop_duplicates keep first)
    let mut order: Vec<f64> = Vec::new();
    let mut rows: HashMap<u64, Vec<&Row>> = HashMap::new();
    let mut seen: HashMap<u64, std::collections::HashSet<&str>> = HashMap::new();
    for leg in legs {
        for r in leg {
            let key = r.strike.to_bits();
            if !rows.contains_key(&key) {
                order.push(r.strike);
                rows.insert(key, Vec::new());
                seen.insert(key, Default::default());
            }
            if seen.get_mut(&key).unwrap().insert(r.ts.as_str()) {
                rows.get_mut(&key).unwrap().push(r);
            }
        }
    }
    let mut side = Side::default();
    for strike in order {
        let rs = &rows[&strike.to_bits()];
        let (mut o, mut h, mut l, mut c, mut vol) = (vec![f64::NAN; n], vec![f64::NAN; n], vec![f64::NAN; n], vec![f64::NAN; n], vec![f64::NAN; n]);
        for r in rs.iter() {
            if r.m < 0 || r.m as usize > last_bar {
                continue;
            }
            let m = r.m as usize;
            o[m] = r.open;
            h[m] = r.high;
            l[m] = r.low;
            c[m] = r.close;
            vol[m] = r.volume;
        }
        if c.iter().all(|v| v.is_nan()) {
            continue;
        }
        let live: Vec<bool> = c.iter().map(|v| !v.is_nan()).collect();
        let mut tp = vec![0.0; n];
        for i in 0..n {
            let t = (h[i] + l[i] + c[i]) / 3.0;
            tp[i] = if t.is_nan() { 0.0 } else { t };
        }
        let mut cf = c.clone();
        ffill(&mut cf);
        let fill = |x: &mut Vec<f64>| {
            for i in 0..n {
                if x[i].is_nan() {
                    x[i] = cf[i];
                }
            }
        };
        fill(&mut o);
        fill(&mut h);
        fill(&mut l);
        let (mut cv, mut ctv) = (0.0, 0.0);
        let mut vwap = vec![f64::NAN; n];
        for i in 0..n {
            let v = if vol[i].is_nan() { 0.0 } else { vol[i] };
            cv += v;
            ctv += tp[i] * v;
            if cv > 0.0 {
                vwap[i] = ctv / cv;
            }
        }
        let hl: Vec<f64> = (0..n).map(|i| h[i] - l[i]).collect();
        let rng = ewm_alpha(&hl, 1.0 / 14.0);
        side.strikes.push((strike, Leg { o, h, l, c: cf, live, vwap, rng }));
    }
    side
}

/// Build a day from leg rows (CE legs then PE legs, each in k order) over bars 0..=last_bar. None if there is no spot at all.
pub fn build_day(date: &str, ce: &[Vec<Row>], pe: &[Vec<Row>], last_bar: usize) -> Option<Day> {
    let n = last_bar + 1;
    let mut spot = vec![f64::NAN; n];
    let mut any = false;
    for leg in ce.iter().chain(pe.iter()) {
        for r in leg {
            if r.m >= 0 && (r.m as usize) <= last_bar && spot[r.m as usize].is_nan() && !r.spot.is_nan() {
                spot[r.m as usize] = r.spot;
                any = true;
            }
        }
    }
    if !any {
        return None;
    }
    ffill(&mut spot);
    let first = spot.iter().copied().find(|v| !v.is_nan()).unwrap();
    for v in spot.iter_mut() {
        if v.is_nan() {
            *v = first;
        } else {
            break;
        }
    }
    Some(Day { date: date.to_string(), last_bar, spot, ce: build_side(ce, last_bar), pe: build_side(pe, last_bar) })
}

pub fn hhmm(m: usize) -> String {
    let t = OPEN_MIN + m as i64;
    format!("{:02}:{:02}", t / 60, t % 60)
}
