import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import live_signals as ls  # noqa: E402

# layout A: row of labels, then row of values
PAGE_A = """Signals
NIFTY
BUY
25,100 PE · 17 Nov 2026
Lot: 65
ENTRY PREMIUM EXIT PREMIUM
105.50 118.05
+₹815.75 (+11.90%)
PREMIUM SL TARGET 1 TARGET 2
90 115 130
Target 1 Hit
13 Nov at 09:18 AM
SENSEX
BUY
83,000 CE · 19 Nov 2026
Lot: 20
ENTRY PREMIUM EXIT PREMIUM
- -
PREMIUM SL TARGET 1 TARGET 2
- - -
Not Triggered
13 Nov at 01:05 PM
"""

# layout B: label / value alternating lines
PAGE_B = """NIFTY
BUY
25,100 PE · 17 Nov 2026
Lot: 65
ENTRY PREMIUM
105.50
EXIT PREMIUM
80.00
-₹1,657.50 (-24.17%)
PREMIUM SL
90
TARGET 1
115
TARGET 2
130
SL Hit
13 Nov at 09:18 AM
"""


def test_layout_a():
    a, b = ls.parse_page(PAGE_A)
    assert (a["Index"], a["Trade"], a["Date"], a["Time"]) == ("NIFTY", "25100 PE", "2026-11-13", "09:18")
    assert (a["Entry Premium"], a["Exit Premium"], a["Premium SL"], a["Target 1"], a["Target 2"]) == (105.5, 118.05, 90, 115, 130)
    assert (a["Lot"], a["P&L (Rs)"], a["P&L (%)"], a["Status"], a["Side"]) == (65, 815.75, 11.9, "Target 1 Hit", "BUY")
    assert a["Notes"] == ""
    assert (b["Index"], b["Time"], b["Status"], b["Entry Premium"], b["Target 1"]) == ("SENSEX", "13:05", "Not Triggered", None, None)


def test_layout_b_negative_pnl():
    (a,) = ls.parse_page(PAGE_B)
    assert (a["Entry Premium"], a["Exit Premium"], a["Premium SL"], a["Target 1"], a["Target 2"]) == (105.5, 80, 90, 115, 130)
    assert (a["P&L (Rs)"], a["P&L (%)"], a["Status"]) == (-1657.5, -24.17, "SL Hit")


def test_merge_updates_not_duplicates_and_never_reopens(tmp_path):
    path = tmp_path / "s.xlsx"
    active = PAGE_B.replace("SL Hit", "Active").replace("80.00", "-")
    rows, added, updated = ls.merge(ls.load_rows(path), ls.parse_page(active))
    assert (added, updated) == (1, 0)
    ls.save(rows, path)

    rows, added, updated = ls.merge(ls.load_rows(path), ls.parse_page(PAGE_B))  # trade closes
    assert (added, updated) == (0, 1) and len(rows) == 1
    assert rows[0]["Status"] == "SL Hit" and rows[0]["Exit Premium"] == 80
    ls.save(rows, path)

    rows, added, updated = ls.merge(ls.load_rows(path), ls.parse_page(active))  # stale "Active" misread
    assert rows[0]["Status"] == "SL Hit" and rows[0]["Exit Premium"] == 80
    assert len(ls.load_rows(path)) == 1


def test_card_without_date_is_skipped(tmp_path):
    cut = PAGE_B.replace("13 Nov at 09:18 AM", "")
    rows, added, _ = ls.merge([], ls.parse_page(cut))
    assert added == 0 and rows == []


# text as rendered by the real page (from a screenshot): chips, label row, value row, "P&L" column, date line
PAGE_REAL = """Signals
NIFTY
25,850 CE · 22 Dec 2026
BUY
25850 CE
Lot: 65
ENTRY PREMIUM
EXIT PREMIUM
P&L
—
—
—
PREMIUM SL
TARGET 1
TARGET 2
₹135.00
₹180.00
₹195.00
Not Triggered
16 Dec at 11:30 AM
NIFTY
25,750 PE · 22 Dec 2026
BUY
25750 PE
Lot: 65
ENTRY PREMIUM
EXIT PREMIUM
P&L
₹160.00
₹175.00
+₹975 (+9.38%)
PREMIUM SL
TARGET 1
TARGET 2
₹140.00
₹185.00
₹200.00
Target 1 Hit
16 Dec at 11:05 AM
"""


def test_real_page_layout():
    a, b = ls.parse_page(PAGE_REAL)
    assert (a["Trade"], a["Status"], a["Entry Premium"], a["Exit Premium"], a["P&L (Rs)"]) == ("25850 CE", "Not Triggered", None, None, None)
    assert (a["Premium SL"], a["Target 1"], a["Target 2"], a["Date"], a["Time"], a["Lot"]) == (135, 180, 195, "2026-12-16", "11:30", 65)
    assert (b["Entry Premium"], b["Exit Premium"], b["P&L (Rs)"], b["P&L (%)"]) == (160, 175, 975, 9.38)
    assert (b["Premium SL"], b["Target 1"], b["Target 2"], b["Status"], b["Notes"]) == (140, 185, 200, "Target 1 Hit", "")
