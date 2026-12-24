"""Price history: one shared download, kept on disk.

The charts used to ask Yahoo for each position, chart and period separately (23 s for
29 positions after a launch), and an outage removed the investments from past months.
Yahoo is played by a function here; nothing touches the network.
"""
import asyncio
import json
from datetime import date, datetime, timedelta

import pytest

from models import Holding
from services import market_data as md
from services import price_history as ph

TODAY = date.today()


def _days(n: int, close: float = 100.0) -> list[tuple[str, float]]:
    return [((TODAY - timedelta(days=i)).isoformat(), close) for i in range(n, -1, -1)]


@pytest.fixture
def yahoo(monkeypatch):
    """A fake Yahoo: `answers` by ticker (default: 800 days at 100), `calls` made."""
    class Fake:
        def __init__(self):
            self.calls, self.answers, self.down = [], {}, False

        def download(self, tickers, period):
            self.calls.append((list(tickers), period))
            if self.down:
                return {t: [] for t in tickers}
            return {t: self.answers.get(t, _days(800)) for t in tickers}

    fake = Fake()
    monkeypatch.setattr(md, "_download_closes", fake.download)
    monkeypatch.setitem(md._PROVIDER_MIN_INTERVAL, "yahoo", 0.0)
    return fake


async def _settle():
    """Let the downloads running behind finish."""
    while md._downloads:
        await asyncio.wait(set(md._downloads.values()))


def _saved(at: datetime, **series):
    ph.PATH.write_text(json.dumps({t: {"fetched_at": at.isoformat(), "closes": rows} for t, rows in series.items()}))
    ph.forget_memory()


async def test_requests_made_together_share_one_download(yahoo):
    await asyncio.gather(*(md.fetch_historical_prices(t, p) for p in ("2y", "1y") for t in ("AAA", "BBB", "CCC")))
    assert yahoo.calls == [(["AAA", "BBB", "CCC"], "2y")]
    # Known now: nothing more is asked.
    await md.fetch_historical_prices("AAA", "6mo")
    assert len(yahoo.calls) == 1


async def test_a_request_made_during_a_download_waits_for_it(yahoo, monkeypatch):
    import time
    fast = yahoo.download
    monkeypatch.setattr(md, "_download_closes", lambda t, p: (time.sleep(0.1), fast(t, p))[1])
    first = asyncio.create_task(md.fetch_historical_prices("AAA", "2y"))
    await asyncio.sleep(0.06)
    assert await md.fetch_historical_prices("AAA", "1y")
    await first
    assert len(yahoo.calls) == 1


async def test_giving_up_a_request_does_not_cancel_the_others(yahoo):
    given_up = asyncio.create_task(md.fetch_historical_prices("AAA"))
    other = asyncio.create_task(md.fetch_historical_prices("AAA"))
    await asyncio.sleep(0)
    given_up.cancel()
    assert await other


@pytest.mark.parametrize("period,months", [("1mo", 1), ("3mo", 3), ("6mo", 6), ("1y", 12), ("2y", 24)])
async def test_a_period_is_cut_at_the_calendar_date(yahoo, period, months):
    rows = await md.fetch_historical_prices("AAA", period)
    assert rows[0]["date"] == ph._months_ago(TODAY, months).isoformat()
    assert rows[-1] == {"date": TODAY.isoformat(), "close": 100.0}


def test_months_ago_keeps_to_the_end_of_a_shorter_month():
    assert ph._months_ago(date(2026, 3, 31), 1) == date(2026, 2, 28)
    assert ph._months_ago(date(2028, 2, 29), 12) == date(2027, 2, 28)
    assert ph._months_ago(date(2027, 1, 15), 1) == date(2026, 12, 15)
    assert ph._months_ago(date(2026, 12, 31), 24) == date(2024, 12, 31)


async def test_five_years_keep_their_own_request(yahoo):
    await md.fetch_historical_prices("AAA", "5y")
    await md.fetch_historical_prices("AAA", "5y")
    assert yahoo.calls == [(["AAA"], "5y")]


async def test_recent_saved_closes_are_shown_then_refreshed(yahoo, monkeypatch):
    # Mid-month, whatever the day the suite runs.
    now = datetime(2026, 6, 15, 12)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now
    monkeypatch.setattr(ph, "datetime", Clock)
    _saved(now - timedelta(hours=5), AAA=_days(30, 50.0))
    yahoo.answers["AAA"] = _days(30, 60.0)

    assert (await md.fetch_historical_prices("AAA", "2y"))[-1]["close"] == 50.0
    await _settle()
    assert (await md.fetch_historical_prices("AAA", "2y"))[-1]["close"] == 60.0
    assert len(yahoo.calls) == 1
    # And kept for the next launch.
    ph.forget_memory()
    assert ph.closes("AAA", "2y")[-1]["close"] == 60.0


@pytest.mark.parametrize("now,saved", [
    (datetime(2026, 7, 1, 8), datetime(2026, 6, 30, 20)),    # last month's: its last days may be missing
    (datetime(2026, 6, 20, 8), datetime(2026, 6, 10, 8)),    # this month's, but ten days old
])
async def test_older_saved_closes_wait_for_the_download(yahoo, monkeypatch, now, saved):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now
    monkeypatch.setattr(ph, "datetime", Clock)
    _saved(saved, AAA=_days(30, 50.0))
    yahoo.answers["AAA"] = _days(30, 60.0)
    assert (await md.fetch_historical_prices("AAA", "2y"))[-1]["close"] == 60.0


async def test_an_outage_never_erases_saved_closes(yahoo):
    _saved(datetime.now() - timedelta(days=60), AAA=_days(300, 50.0))
    yahoo.down = True
    assert (await md.fetch_historical_prices("AAA", "2y"))[-1]["close"] == 50.0
    assert md._backoff.blocked("yahoo"), "an empty answer for a known ticker is an outage"
    # While Yahoo is given a rest, no call and the same closes.
    assert (await md.fetch_historical_prices("AAA", "2y"))[-1]["close"] == 50.0
    assert len(yahoo.calls) == 1


async def test_a_ticker_yahoo_does_not_know_is_not_an_outage(yahoo):
    yahoo.answers["NOPE"] = []
    assert await md.fetch_historical_prices("NOPE") == []
    assert await md.fetch_historical_prices("NOPE") == []
    assert len(yahoo.calls) == 1, "not asked again within the hour"
    assert not md._backoff.blocked("yahoo")


async def test_a_damaged_file_is_ignored(yahoo):
    ph.PATH.write_text('{"AAA": {"fetched')
    ph.forget_memory()
    assert await md.fetch_historical_prices("AAA")
    assert "AAA" in json.loads(ph.PATH.read_text())


async def test_past_months_keep_the_investments_when_yahoo_is_down(yahoo, client, db_session, seed_data):
    """The net-worth chart used to lose the positions from every past month."""
    acc, profile = seed_data["account_inv"], seed_data["profile"]
    db_session.add(Holding(profile_id=profile.id, account_id=acc.id, ticker="AAA", name="Titre",
                           quantity=3, cost_basis_cents=20000, currency=acc.currency))
    await db_session.commit()
    headers = {"X-Profile-Id": str(profile.id)}

    async def past_months():
        series = (await client.get("/api/investments/total-series", headers=headers)).json()
        return [p for p in series if p["month"] < TODAY.strftime("%Y-%m")]

    before = await past_months()
    assert len(before) >= 23
    await _settle()
    # A later launch, long after, with Yahoo down.
    _saved(datetime.now() - timedelta(days=40), **{t: rows for t, (_, rows) in ph._all().items()})
    yahoo.down = True
    assert await past_months() == before
