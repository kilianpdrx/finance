"""The last known daily closes of each Yahoo ticker, kept on disk.

A cache, not data: `price_history.json` in the data directory can be deleted at any
time, it is downloaded again. It exists so that a launch draws the net-worth chart at
once, and so that Yahoo being down never erases the investments from past months.

Only this module knows the file. Who downloads, and when, is decided in `market_data`.
"""
import json
import logging
import os
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

from database import DATA_DIR

logger = logging.getLogger(__name__)

PATH: Path = DATA_DIR / "price_history.json"

# Months back from today of the periods that are cut from the two years kept.
MONTHS = {"1mo": 1, "3mo": 3, "6mo": 6, "1y": 12, "2y": 24}

FRESH_FOR = timedelta(hours=1)      # not asked again before that
SHOWN_FOR = timedelta(days=3)       # shown while a newer copy is downloaded
FORGOTTEN_AFTER = timedelta(days=180)   # a ticker nobody asked for any more

# ticker -> (when it was downloaded, [(date, close), …])
_series: Optional[dict[str, tuple[datetime, list[tuple[str, float]]]]] = None
_write_lock = threading.Lock()


def _all() -> dict[str, tuple[datetime, list[tuple[str, float]]]]:
    global _series
    if _series is None:
        try:
            _series = {
                ticker: (datetime.fromisoformat(entry["fetched_at"]),
                         [(str(d), float(c)) for d, c in entry["closes"]])
                for ticker, entry in json.loads(PATH.read_text(encoding="utf-8")).items()
            }
        except FileNotFoundError:
            _series = {}
        except Exception as e:
            logger.warning("Saved price history unreadable, starting afresh: %s", type(e).__name__)
            _series = {}
    return _series


def known(ticker: str) -> bool:
    return ticker in _all()


def is_fresh(ticker: str) -> bool:
    entry = _all().get(ticker)
    return entry is not None and timedelta(0) <= datetime.now() - entry[0] < FRESH_FOR


def can_show(ticker: str) -> bool:
    """Whether the saved closes can be shown while newer ones are downloaded: recent,
    and saved this month. Closes saved last month may miss its last days, and the
    month-end value read from them would be wrong."""
    entry = _all().get(ticker)
    if entry is None:
        return False
    now = datetime.now()
    return (entry[0].year, entry[0].month) == (now.year, now.month) and now - entry[0] < SHOWN_FOR


def _months_ago(day: date, months: int) -> date:
    y, m = divmod(day.year * 12 + day.month - 1 - months, 12)
    last = (date(y + (m == 11), (m + 1) % 12 + 1, 1) - timedelta(days=1)).day
    return date(y, m + 1, min(day.day, last))


def closes(ticker: str, period: str) -> list[dict]:
    """[{date, close}] over `period` (a key of MONTHS), oldest first."""
    entry = _all().get(ticker)
    if entry is None:
        return []
    start = _months_ago(date.today(), MONTHS[period]).isoformat()
    return [{"date": d, "close": c} for d, c in entry[1] if d >= start]


def put(downloaded: dict[str, list[tuple[str, float]]]) -> None:
    """Keep what was downloaded. An empty series is ignored: it never replaces one."""
    now = datetime.now()
    series = _all()
    series.update({t: (now, rows) for t, rows in downloaded.items() if rows})
    for t in [t for t, (at, _) in series.items() if now - at > FORGOTTEN_AFTER]:
        del series[t]


def save() -> None:
    """Write the file (blocking: call it from a thread). Written beside, then swapped
    in, so a crash never leaves half a file."""
    with _write_lock:
        content = {t: {"fetched_at": at.isoformat(), "closes": rows} for t, (at, rows) in dict(_all()).items()}
        beside = PATH.with_name(PATH.name + ".tmp")
        try:
            beside.write_text(json.dumps(content), encoding="utf-8")
            os.replace(beside, PATH)
        except OSError as e:
            logger.warning("Price history not saved: %s", type(e).__name__)


def forget_memory() -> None:
    """Read the file again at the next use (tests)."""
    global _series
    _series = None
