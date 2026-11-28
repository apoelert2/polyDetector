import logging
from dataclasses import replace
from datetime import datetime, timedelta

from domain.entities import Trade
from domain.use_cases.ports import RepositoryPort, TradeApiPort

logger = logging.getLogger(__name__)

BATCH_SIZE = 20  # Data API v2: "'condition' accepts at most 20 distinct values"
OVERLAP = timedelta(minutes=1)  # re-read a little; duplicates are dropped by the DB


class PollTrades:
    """Use case: fetch new trades (with wallet) for markets that close within the window."""

    def __init__(
        self, api: TradeApiPort, repo: RepositoryPort, window: timedelta, grace: timedelta, backfill: timedelta
    ):
        self._api = api
        self._repo = repo
        self._window = window
        self._grace = grace
        self._backfill = backfill
        # Up to when each market was fetched. Lost on restart; then the DB or the backfill decides.
        self._checked: dict[str, datetime] = {}

    def execute(self, now: datetime) -> int:
        ids = self._repo.closing_market_ids(now - self._grace, now + self._window)  # same range as PollMarkets
        total = 0
        for i in range(0, len(ids), BATCH_SIZE):
            batch = ids[i : i + BATCH_SIZE]
            try:
                total += self._poll_batch(batch, now)
            except Exception as e:
                logger.error("Failed to poll trades for %d markets: %s", len(batch), e)
        return total

    def _poll_batch(self, batch: list[str], now: datetime) -> int:
        latest = self._repo.latest_trade_times(batch)
        since = {cid: self._checked.get(cid) or latest.get(cid) or now - self._backfill for cid in batch}
        stop_at = min(since.values()) - OVERLAP
        takers = self._fetch(batch, since, stop_at, taker_only=True)
        trades = takers + self._makers(batch, since, stop_at, takers)
        self._repo.save_trades(trades)
        for cid in batch:
            self._checked[cid] = now
        return len(trades)

    def _makers(
        self, batch: list[str], since: dict[str, datetime], stop_at: datetime, takers: list[Trade]
    ) -> list[Trade]:
        if not takers:
            return []  # every fill has a taker row: no new takers, no new makers
        taker_rows = set(takers)
        # Every fill (transaction) has one taker row. A fill that appeared after the taker request is
        # skipped here and read next cycle, so a taker row is never stored as a maker.
        taker_txs = {t.transaction_hash for t in takers}
        return [
            replace(t, is_taker=False)
            for t in self._fetch(batch, since, stop_at, taker_only=False)
            if t not in taker_rows and t.transaction_hash in taker_txs
        ]

    def _fetch(self, batch: list[str], since: dict[str, datetime], stop_at: datetime, taker_only: bool) -> list[Trade]:
        trades: list[Trade] = []
        for t in self._api.iter_trades(batch, taker_only):
            if t.time < stop_at:
                break
            if t.time >= since.get(t.condition_id, stop_at) - OVERLAP:
                trades.append(t)
        return trades
