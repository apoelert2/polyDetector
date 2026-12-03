from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from domain.entities import Market, MarketText, Resolution, Trade
from domain.use_cases.poll_markets import PollMarkets
from domain.use_cases.poll_trades import PollTrades
from domain.use_cases.ports import MarketApiPort, RepositoryPort, ResolutionApiPort, TradeApiPort
from domain.use_cases.resolve_markets import ResolveMarkets

NOW = datetime(2026, 11, 10, 12, tzinfo=UTC)
MARKET = Market(
    "0xa", "Q?", None, NOW + timedelta(hours=2), False, ("Yes", "No"), ("1", "2"), (0.4, 0.6), None, None, None, (2,)
)


class FakeRepo(RepositoryPort):
    def __init__(self, ids: list[str] | None = None, latest: dict[str, datetime] | None = None):
        self.markets: list[Market] = []
        self.trades: list[Trade] = []
        self.resolutions: list[Resolution] = []
        self.texts: list[MarketText] = []
        self.unresolved_range: tuple[datetime, datetime] | None = None
        self._ids = ids or []
        self._latest = latest or {}

    def save_markets(self, markets: list[Market], polled_at: datetime) -> None:
        self.markets = markets

    def save_market_texts(self, texts: list[MarketText], seen_at: datetime) -> None:
        self.texts += texts

    def closing_market_ids(self, end_min: datetime, end_max: datetime) -> list[str]:
        return self._ids

    def latest_trade_times(self, condition_ids: list[str]) -> dict[str, datetime]:
        return self._latest

    def save_trades(self, trades: list[Trade]) -> None:
        self.trades += trades

    def unresolved_market_ids(self, ended_after: datetime, ended_before: datetime) -> list[str]:
        self.unresolved_range = (ended_after, ended_before)
        return self._ids

    def save_resolutions(self, resolutions: list[Resolution]) -> None:
        self.resolutions += resolutions


class FakeMarketApi(MarketApiPort):
    def __init__(self) -> None:
        self.ranges: list[tuple[datetime, datetime]] = []

    def fetch_closing_markets(self, tag_id: int, end_min: datetime, end_max: datetime) -> list[Market]:
        self.ranges.append((end_min, end_max))
        if tag_id == 99:
            raise ConnectionError("boom")
        return [replace(MARKET, tag_ids=(tag_id,))]


def trade(cid: str, minutes_ago: int) -> Trade:
    return Trade(
        NOW - timedelta(minutes=minutes_ago), f"0xtx{cid}{minutes_ago}", cid, "1", "0xw", "BUY", 10, 0.5, "Yes"
    )


class FakeTradeApi(TradeApiPort):
    def __init__(self, trades: list[Trade], makers: list[Trade] | None = None):
        self._takers = sorted(trades, key=lambda t: t.time, reverse=True)
        # Like the real API, the unfiltered answer holds all rows and does not say which are makers.
        self._all = sorted(trades + (makers or []), key=lambda t: t.time, reverse=True)
        self.consumed = 0
        self.requests: list[bool] = []  # taker_only of each request

    def iter_trades(self, condition_ids: list[str], taker_only: bool) -> Iterator[Trade]:
        self.requests.append(taker_only)
        for t in self._takers if taker_only else self._all:
            if t.condition_id in condition_ids:
                self.consumed += 1
                yield t


def test_poll_markets_merges_tags_and_survives_failing_tag() -> None:
    repo = FakeRepo()
    api = FakeMarketApi()
    count = PollMarkets(api, repo, timedelta(hours=24), timedelta(hours=6)).execute([2, 99, 126], NOW)
    assert count == 1
    assert repo.markets[0].tag_ids == (2, 126)
    # Markets that ended up to 6 h ago are still watched: trading often continues until resolution.
    assert api.ranges[0] == (NOW - timedelta(hours=6), NOW + timedelta(hours=24))


def test_poll_trades_respects_backfill_and_last_seen() -> None:
    repo = FakeRepo(ids=["0xa", "0xb"], latest={"0xa": NOW - timedelta(minutes=10)})
    api = FakeTradeApi([trade("0xa", 5), trade("0xa", 30), trade("0xb", 30), trade("0xb", 300)])
    use_case = PollTrades(api, repo, window=timedelta(hours=24), grace=timedelta(hours=6), backfill=timedelta(hours=1))

    assert use_case.execute(NOW) == 2  # 0xa: only newer than last seen; 0xb: only within backfill
    assert {(t.condition_id, t.time) for t in repo.trades} == {
        ("0xa", NOW - timedelta(minutes=5)),
        ("0xb", NOW - timedelta(minutes=30)),
    }


def test_poll_trades_second_cycle_does_not_reread_backfill() -> None:
    repo = FakeRepo(ids=["0xa", "0xquiet"])
    api = FakeTradeApi([trade("0xa", m) for m in range(0, 600, 10)])
    use_case = PollTrades(api, repo, window=timedelta(hours=24), grace=timedelta(hours=6), backfill=timedelta(hours=10))
    use_case.execute(NOW)
    api.consumed = 0
    use_case.execute(NOW + timedelta(minutes=1))
    assert api.consumed <= 6  # both requests stop near the last check, even though 0xquiet never had a trade
    use_case.execute(NOW + timedelta(minutes=4))
    api.requests.clear()
    use_case.execute(NOW + timedelta(minutes=7))
    assert api.requests == [True]  # no new taker rows: no second request for makers


def test_poll_trades_marks_makers_and_skips_rows_without_a_known_taker() -> None:
    taker = trade("0xa", 5)
    maker = replace(taker, proxy_wallet="0xmaker", side="SELL")
    late = replace(trade("0xa", 1), proxy_wallet="0xlate")  # appeared after the taker request
    repo = FakeRepo(ids=["0xa"])
    api = FakeTradeApi([taker], makers=[maker, late])
    use_case = PollTrades(api, repo, window=timedelta(hours=24), grace=timedelta(hours=6), backfill=timedelta(hours=1))

    assert use_case.execute(NOW) == 2
    assert {(t.proxy_wallet, t.is_taker) for t in repo.trades} == {("0xw", True), ("0xmaker", False)}
    assert api.requests == [True, False]


class FakeResolutionApi(ResolutionApiPort):
    def __init__(self, resolved: set[str]):
        self._resolved = resolved
        self.asked: list[list[str]] = []

    def fetch_resolutions(self, condition_ids: list[str]) -> list[Resolution]:
        self.asked.append(condition_ids)
        return [Resolution(c, NOW, "1", "Yes", (1.0, 0.0)) for c in condition_ids if c in self._resolved]


def test_resolve_markets_stores_only_resolved_and_limits_lookback() -> None:
    repo = FakeRepo(ids=["0xa", "0xb"])
    api = FakeResolutionApi({"0xa"})
    assert ResolveMarkets(api, repo, timedelta(days=14)).execute(NOW) == 1
    assert [r.condition_id for r in repo.resolutions] == ["0xa"]
    assert repo.unresolved_range == (NOW - timedelta(days=14), NOW)


def test_resolve_markets_does_not_call_api_when_nothing_is_pending() -> None:
    api = FakeResolutionApi(set())
    assert ResolveMarkets(api, FakeRepo(), timedelta(days=14)).execute(NOW) == 0
    assert api.asked == []


class NoTextTableRepo(FakeRepo):
    def save_market_texts(self, texts: list[MarketText], seen_at: datetime) -> None:
        raise RuntimeError('relation "market_texts" does not exist')


def test_poll_markets_records_wording() -> None:
    repo = FakeRepo()
    PollMarkets(FakeMarketApi(), repo, timedelta(hours=24), timedelta(hours=6)).execute([2], NOW)
    assert repo.texts == [MarketText("0xa", "Q?", "", "")]


def test_poll_markets_keeps_collecting_if_wording_cannot_be_saved() -> None:
    repo = NoTextTableRepo()
    assert PollMarkets(FakeMarketApi(), repo, timedelta(hours=24), timedelta(hours=6)).execute([2], NOW) == 1
    assert len(repo.markets) == 1


def test_resolve_markets_records_the_wording_at_resolution() -> None:
    text = MarketText("0xa", "Q?", "edited after the market ended", "")

    class Api(FakeResolutionApi):
        def fetch_resolutions(self, condition_ids: list[str]) -> list[Resolution]:
            return [replace(r, text=text) for r in super().fetch_resolutions(condition_ids)]

    repo = FakeRepo(ids=["0xa"])
    ResolveMarkets(Api({"0xa"}), repo, timedelta(days=14)).execute(NOW)
    assert repo.texts == [text]
