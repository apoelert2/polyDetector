# 9. Order-book changes as typed rows

Date: 2026-11-10 · Status: Accepted

## Context
The first version stored every WebSocket event as raw JSON in `ws_events`. A two-hour local recording
(about 700 tokens, 24 h window) showed:

- 99.7 % of all events are `price_change` (order-book updates). Real trades (`last_trade_price`) are
  about 0.1 %, and trades with wallets come from the Data API anyway.
- One event is about 660 bytes of JSON. That is about 21 GB per day raw and, with compression
  (measured ratio 6.4 on a 30-minute sample), about 3.3 GB per day, or more than 100 GB per month.

## Decision
`price_change` events are split into one row per changed asset in `price_changes`, with typed columns
(`price`, `size`, `side`, `best_bid`, `best_ask`) instead of JSON. The split happens in the DB writer
thread, not on the WebSocket thread, so detection latency is unchanged. The table is compressed per
asset (`segmentby asset_id`): 6-hour chunks, 2 hours after they end.

Everything else stays raw in `ws_events`: order-book snapshots (`book`), trades and tick size changes.
A `price_change` that cannot be split (missing field, number that does not parse) is stored raw in
`ws_events` instead of being dropped. The order hash is not kept.

The writer also treats constraint violations (SQL state class 23) like data errors: it drops that batch
and logs it, instead of retrying it forever and blocking the queue.

## Result (measured)
A 6-minute sample of the new table (141,548 rows, 446 assets): 233 bytes/row uncompressed, 23 bytes/row
compressed (factor 11.8). At about 22,000 rows/min that is about 0.75 GB per day, or about 22 GB per
month, compared with more than 100 GB for raw JSON. The extra `(asset_id, time)` index that was in the
first version was as large as the table (25 MB for 33 MB), so it was dropped: compressed chunks are
segmented by asset and need no index.

Update 2026-11-29: first run on the server (72 h window, about 1,100 markets) wrote about 26 GB of
uncompressed rows in the first 18 hours of a day. The original setting (1-day chunks, compressed after
1 day) keeps up to two such days uncompressed, so the chunks were made smaller and are compressed sooner.

## Consequences
- Much smaller data, and queries like "best bid of an asset over time" need no JSON parsing.
- Full order-book depth over time can no longer be rebuilt from the changes alone. Each `book`
  snapshot still gives a starting point, and every change carries the resulting best bid and ask.
- Two tables to read for "everything that happened": `price_changes` and `ws_events`.
- The health checks look at `price_changes` (always flowing), not at `ws_events` (trades can be sparse
  at night).
