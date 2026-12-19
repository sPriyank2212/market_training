"""
Live AlphaEdge signals -> Excel.

Reads the AlphaEdge "Signals" page that is already open (and logged in) in Safari, parses every trade card
and keeps signals/signals.xlsx up to date. Runs until you press Ctrl-C.

    python live_signals.py                 # run continuously (every 30 s in market hours, slower outside)
    python live_signals.py --once          # one pass, then exit
    python live_signals.py --sweep         # also scroll the feed top-to-bottom each pass (picks up older cards)
    python live_signals.py --dump page.txt # save the page text Safari returns (for debugging the parser)

One-time Safari setup (Safari can't be changed from a script):
    Safari > Settings > Advanced > tick "Show features for web developers"
    Menu bar > Develop > tick "Allow JavaScript from Apple Events"
Safari may stay in the background, but the AlphaEdge tab must be open (it does not have to be the active tab).
Rows are keyed on index + strike + expiry + date + time, so a card that later changes status (Active ->
Target 1 Hit ...) updates its existing row instead of adding a new one.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from extract_signals import (  # noqa: E402  (reuse the regexes/helpers already validated on 306 trades)
    KNOWN_INDICES, LOT_RE, MONTHS, PNL_RE, STATUS_RE, STRIKE_RE, WHEN_RE,
    _clean_status, _guess_index, _num, _resolve_year, write_output,
)
from datetime import date  # noqa: E402

try:
    from zoneinfo import ZoneInfo
    IST = ZoneInfo("Asia/Kolkata")
except Exception:  # pragma: no cover
    IST = None

COLUMNS = ["Index", "Trade", "Date", "Time", "Entry Premium", "Exit Premium", "Target 1", "Target 2",
           "Premium SL", "Side", "Expiry", "Lot", "P&L (Rs)", "P&L (%)", "Status", "Source", "Notes"]
KEY_COLS = ("Index", "Trade", "Expiry", "Date", "Time")
CLOSED = {"target1hit", "target2hit", "slhit", "eodclose", "expired", "exited", "closed", "nottriggered"}

# --------------------------------------------------------------------------- Safari

_APPLESCRIPT = '''
on run argv
    set js to item 1 of argv
    set needle to item 2 of argv
    tell application "Safari"
        repeat with w in windows
            repeat with t in tabs of w
                if (URL of t) contains needle then
                    return do JavaScript js in t
                end if
            end repeat
        end repeat
    end tell
    error "TAB_NOT_FOUND" number 1001
end run
'''


class SafariError(RuntimeError):
    pass


def safari_js(js: str, needle: str, timeout: int = 30) -> str:
    # AppleScript would launch Safari if it were closed - never do that (matters when started at login)
    if subprocess.run(["pgrep", "-x", "Safari"], capture_output=True).returncode != 0:
        raise SafariError("Safari is not running - waiting for it to be opened")
    try:
        p = subprocess.run(["osascript", "-e", _APPLESCRIPT, js, needle],
                           capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise SafariError("Safari did not answer in time")
    if p.returncode != 0:
        err = p.stderr.strip()
        if "TAB_NOT_FOUND" in err:
            raise SafariError(f"No Safari tab with '{needle}' in its URL - open the AlphaEdge Signals page")
        if "-1743" in err or "not authorized" in err.lower():
            raise SafariError("macOS has not allowed this program to control Safari: System Settings > Privacy & "
                              "Security > Automation, enable Safari for the app that runs this script")
        if "Allow JavaScript from Apple Events" in err:
            raise SafariError("Enable Safari > Develop > 'Allow JavaScript from Apple Events' (see --help)")
        if "not running" in err or "-600" in err:
            raise SafariError("Safari is not running")
        raise SafariError(err or "osascript failed")
    return p.stdout.rstrip("\n")


_FIND_SCROLLER = """(function(){var b=null;document.querySelectorAll('*').forEach(function(e){
var s=getComputedStyle(e).overflowY;if((s==='auto'||s==='scroll')&&e.scrollHeight>e.clientHeight+50&&
(!b||e.scrollHeight>b.scrollHeight))b=e;});window.__ae=b;
return b?b.scrollHeight+','+b.clientHeight:'';})()"""


def read_page(needle: str, sweep: bool) -> str:
    """Return the page text. With sweep, scroll the feed top to bottom and join the text of every step."""
    text = safari_js("document.body.innerText", needle)
    if not sweep:
        return text
    dims = safari_js(_FIND_SCROLLER, needle)
    if not dims:
        return text
    total, view = (int(x) for x in dims.split(","))
    chunks = []
    pos = 0
    try:
        while True:
            safari_js(f"window.__ae.scrollTop={pos};'ok'", needle)
            time.sleep(0.6)  # let the virtualised list render
            chunks.append(safari_js("document.body.innerText", needle))
            if pos + view >= total:
                break
            pos += int(view * 0.7)
    finally:
        safari_js("if(window.__ae){window.__ae.scrollTop=0};'ok'", needle)
    return "\n".join(chunks)


# --------------------------------------------------------------------------- parsing

_INDEX_RE = re.compile(r"\b(" + "|".join(sorted(KNOWN_INDICES, key=len, reverse=True)) + r")\b", re.I)
_LABEL_RE = re.compile(
    r"(ENTRY\s*PREMIUM|EXIT\s*PREMIUM|PREMIUM\s*SL|\bSL\b|TARGET\s*[1I](?!\s*hit)|TARGET\s*[2Z](?!\s*hit))", re.I)
_VALUE_RE = re.compile(r"(?<![\w.])(?:\d[\d,]*(?:\.\d+)?|[-–—])(?![\w])")
_LABEL_FIELD = {"ENTRYPREMIUM": "entry", "EXITPREMIUM": "exit", "PREMIUMSL": "sl", "SL": "sl",
                "TARGET1": "t1", "TARGETI": "t1", "TARGET2": "t2", "TARGETZ": "t2"}


def _field(label: str) -> str:
    return _LABEL_FIELD[re.sub(r"\s", "", label.upper())]


def _values(s: str) -> list:
    out = []
    for m in _VALUE_RE.finditer(s.replace("₹", " ")):
        tok = m.group(0)
        out.append(None if tok in "-–—" else _num(tok))
    return out


def parse_page(text: str, source: str = "live") -> list[dict]:
    """Parse the page text into trade-card rows. Layout-tolerant: labels and values are paired in reading
    order, whether the page lists 'label, value' pairs or a row of labels followed by a row of values."""
    anchors = list(STRIKE_RE.finditer(text))
    rows = []
    for n, m in enumerate(anchors):
        nxt = anchors[n + 1].start() if n + 1 < len(anchors) else len(text)
        tail = text[m.end():nxt]
        # the next card's header (index name / BUY badge) sits just before its strike line - leave it out
        hdr = list(_INDEX_RE.finditer(tail))
        if n + 1 < len(anchors) and hdr:
            tail = tail[:hdr[-1].start()]

        strike, opt_type = int(m.group(1).replace(",", "")), m.group(2).upper()
        expiry = date(int(m.group(5)), MONTHS.get(m.group(4).upper(), 1), int(m.group(3)))
        notes = []

        before = list(_INDEX_RE.finditer(text[max(0, m.start() - 160):m.start()]))
        index = before[-1].group(1).upper() if before else None
        if index is None:
            index = _guess_index(strike)
            notes.append("index inferred from strike")
        side = ""
        head = text[max(0, m.start() - 160):m.start()] + text[m.end():m.end() + 30]
        if re.search(r"\bSELL\b", head, re.I):
            side = "SELL"
        elif re.search(r"\bBUY\b", head, re.I):
            side = "BUY"

        entry = exit_ = pnl = pnl_pct = sl = t1 = t2 = None
        got = {}
        pending: list[str] = []
        for line in (l.strip() for l in tail.splitlines()):
            if not line or WHEN_RE.search(line):
                continue
            pm = PNL_RE.search(line)
            if pm and not re.search(r"[A-Za-z]{3,}", line):
                pnl, pnl_pct = _num(pm.group(2)), float(pm.group(4))
                if "-" in (pm.group(1) or "") + (pm.group(3) or "") or "−" in (pm.group(1) or ""):
                    pnl, pnl_pct = -pnl, -pnl_pct
                line = line[:pm.start()] + " " + line[pm.end():]
            labels = list(_LABEL_RE.finditer(line))
            if labels:
                for lm in labels:
                    f = _field(lm.group(0))
                    if f not in got and f not in pending:
                        pending.append(f)
                rest = line[labels[-1].end():]  # "Entry Premium 105.5" on one line
                if rest.strip() and not re.search(r"[A-Za-z]{3,}", rest):
                    vals = _values(rest)
                    while vals and pending:
                        got[pending.pop(0)] = vals.pop(0)
                continue
            if re.search(r"[A-Za-z]{3,}", line):
                continue  # status, lot, other words
            vals = _values(line)
            while vals and pending:
                got[pending.pop(0)] = vals.pop(0)
        entry, exit_, sl, t1, t2 = (got.get(k) for k in ("entry", "exit", "sl", "t1", "t2"))

        when = WHEN_RE.search(tail)
        lot_m = LOT_RE.search(tail)
        lot = int(lot_m.group(1)) if lot_m else None
        st = STATUS_RE.search(tail)
        status = _clean_status(st.group(1)) if st else ""

        trade_date = trade_time = ""
        if when:
            day, mon = int(when.group(1)), MONTHS.get(when.group(2).upper(), 0)
            if mon:
                trade_date = date(_resolve_year(day, mon, expiry), mon, day).isoformat()
            hh, mm, ampm = int(when.group(3)), when.group(4), when.group(5).upper()
            trade_time = f"{hh % 12 + (12 if ampm == 'P' else 0):02d}:{mm}"
        else:
            notes.append("date/time not found")

        pending_status = re.sub(r"\s", "", status.lower()) in ("nottriggered", "yettoactivate")
        if entry is None and not pending_status:
            notes.append("entry not found")
        if None not in (entry, exit_, lot, pnl, pnl_pct) and entry:
            expected = (exit_ - entry) * lot
            if abs(expected - pnl) > max(1.0, abs(pnl) * 0.005):
                notes.append("P&L doesn't match (exit-entry)*lot - check this row")
        if None not in (sl, t1, t2) and not (sl < t1 <= t2):
            notes.append("SL/targets look inconsistent - check this row")

        rows.append({
            "Index": index, "Trade": f"{strike} {opt_type}", "Date": trade_date, "Time": trade_time,
            "Entry Premium": entry, "Exit Premium": exit_, "Target 1": t1, "Target 2": t2, "Premium SL": sl,
            "Side": side, "Expiry": expiry.isoformat(), "Lot": lot, "P&L (Rs)": pnl, "P&L (%)": pnl_pct,
            "Status": status, "Source": source, "Notes": "; ".join(notes),
        })
    return rows


# --------------------------------------------------------------------------- Excel

def load_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    from openpyxl import load_workbook
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        data = list(wb.active.iter_rows(values_only=True))
    finally:
        wb.close()
    if not data:
        return []
    head = [str(h) if h is not None else "" for h in data[0]]
    out = []
    for r in data[1:]:
        if all(v is None or v == "" for v in r):
            continue
        d = dict(zip(head, r))
        out.append({c: d.get(c) for c in COLUMNS})
    return out


def _key(r: dict) -> tuple:
    return tuple(str(r.get(c) or "") for c in KEY_COLS)


def _closed(status) -> bool:
    return re.sub(r"\s", "", str(status or "").lower()) in CLOSED


def merge(existing: list[dict], live: list[dict]) -> tuple[list[dict], int, int]:
    """Add new cards, update known ones. A value read from the page replaces the stored one only when it is
    non-empty, and a closed trade is never reopened (Active after Target 1 Hit would be a misread)."""
    by_key = {_key(r): r for r in existing if r.get("Date")}
    added = updated = 0
    for r in live:
        if not r["Date"]:
            continue  # can't key a card without its date/time (usually cut off by the viewport)
        k = _key(r)
        old = by_key.get(k)
        if old is None:
            by_key[k] = {c: r.get(c) for c in COLUMNS}
            existing.append(by_key[k])
            added += 1
            continue
        changed = False
        for c in COLUMNS:
            if c in ("Source", "Notes") or c in KEY_COLS:
                continue
            v = r.get(c)
            if v is None or v == "" or v == old.get(c):
                continue
            if c == "Status" and _closed(old.get("Status")) and not _closed(v):
                continue
            old[c] = v
            changed = True
        if changed:
            old["Source"], old["Notes"] = "live", r.get("Notes", "")
            updated += 1
    return existing, added, updated


def save(rows: list[dict], path: Path) -> None:
    rows = sorted(rows, key=lambda r: (str(r.get("Date") or ""), str(r.get("Time") or "")))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.stem}.tmp.xlsx")
    write_output(rows, tmp)
    os.replace(tmp, path)  # atomic: Excel/anything reading the file never sees a half-written workbook


# --------------------------------------------------------------------------- loop

def market_open(now: datetime | None = None) -> bool:
    now = now or (datetime.now(IST) if IST else datetime.now())
    return now.weekday() < 5 and (9, 0) <= (now.hour, now.minute) <= (15, 45)


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def run_pass(args, out: Path) -> str:
    text = read_page(args.url_contains, args.sweep)
    if args.dump:
        Path(args.dump).write_text(text, encoding="utf-8")
    keep = None if "ALL" in {i.upper() for i in args.indices} else {i.upper() for i in args.indices}
    live = [r for r in parse_page(text) if keep is None or r["Index"] in keep]
    if not live:
        return f"no trade cards found on the page ({len(text)} chars of text read) - is the Signals feed showing?"
    rows, added, updated = merge(load_rows(out), live)
    if added or updated or not out.exists():
        save(rows, out)
    skipped = sum(1 for r in live if not r["Date"])
    flagged = sum(1 for r in live if r["Notes"])
    return (f"{len(live)} card(s) on page | +{added} new, {updated} updated | {len(rows)} rows in {out.name}"
            + (f" | {skipped} without date skipped" if skipped else "")
            + (f" | {flagged} with notes" if flagged else ""))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-o", "--output", default=str(HERE / "signals" / "signals.xlsx"))
    ap.add_argument("--url-contains", default="app.alphaedge-signals.com", help="match the Safari tab whose URL contains this")
    ap.add_argument("--interval", type=int, default=30, help="seconds between passes in market hours (default 30)")
    ap.add_argument("--off-hours-interval", type=int, default=300, help="seconds between passes outside 09:00-15:45 IST Mon-Fri")
    ap.add_argument("--indices", nargs="+", default=["NIFTY", "SENSEX"])
    ap.add_argument("--sweep", action="store_true", help="scroll the whole feed each pass (moves the page's scroll position)")
    ap.add_argument("--once", action="store_true", help="run a single pass and exit")
    ap.add_argument("--dump", metavar="FILE", help="write the raw page text to FILE each pass")
    args = ap.parse_args()

    out = Path(args.output)
    if out.exists():
        backup = out.with_name(f"{out.stem}.backup-{datetime.now():%Y%m%d-%H%M%S}{out.suffix}")
        shutil.copy2(out, backup)
        log(f"backed up existing workbook to {backup.name}")
        for stale in sorted(out.parent.glob(f"{out.stem}.backup-*{out.suffix}"))[:-5]:
            stale.unlink()  # keep only the 5 newest backups
    log(f"watching Safari tab '*{args.url_contains}*' -> {out}  (Ctrl-C to stop)")

    last_err = None
    while True:
        try:
            msg = run_pass(args, out)
            last_err = None
            log(msg)
        except SafariError as e:
            if str(e) != last_err:  # don't spam the same problem every 30 s
                log(f"waiting: {e}")
            last_err = str(e)
        except PermissionError:
            log(f"{out.name} is locked (open elsewhere?) - will retry")
        except KeyboardInterrupt:
            raise
        except Exception as e:  # keep the loop alive across parser surprises
            log(f"error: {type(e).__name__}: {e}")
        if args.once:
            return 0 if last_err is None else 1
        time.sleep(args.interval if market_open() else args.off_hours_interval)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nstopped.")
