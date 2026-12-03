-- Runs once, on the first start with an empty volume (postgres entrypoint).
-- shortcut: no migration tool; schema changes after first deploy need a manual ALTER or a fresh volume.

CREATE EXTENSION IF NOT EXISTS timescaledb;

-- Current state per market, written by the poller (Gamma API).
CREATE TABLE markets (
    condition_id text PRIMARY KEY,
    question     text        NOT NULL,
    slug         text,
    end_date     timestamptz,
    closed       boolean     NOT NULL,
    tag_ids      integer[]   NOT NULL DEFAULT '{}',
    outcomes     text[]      NOT NULL,
    token_ids    text[]      NOT NULL,
    updated_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX markets_end_date_idx ON markets (end_date) WHERE NOT closed;

-- Wording history per market, written by the poller: one row when first seen and one per change.
-- Not covered: "additional context" clarifications, which Polymarket publishes on-chain, not in the description.
CREATE TABLE market_texts (
    condition_id      text        NOT NULL,
    seen_at           timestamptz NOT NULL,  -- our clock when first seen; the edit itself may be earlier
    question          text        NOT NULL,
    description       text        NOT NULL,
    resolution_source text        NOT NULL,
    PRIMARY KEY (condition_id, seen_at)
);

-- Who won, written once per market when Polymarket reports it resolved (needed to backtest strategies).
-- winning_* are NULL if no outcome won outright (e.g. a 50/50 refund); final_prices has the raw values.
CREATE TABLE market_resolutions (
    condition_id     text PRIMARY KEY,
    resolved_at      timestamptz        NOT NULL,
    winning_token_id text,
    winning_outcome  text,
    final_prices     double precision[] NOT NULL,
    recorded_at      timestamptz        NOT NULL DEFAULT now()
);

-- Price/volume history per poll cycle (one row per market per poll).
CREATE TABLE market_snapshots (
    time           timestamptz        NOT NULL,
    condition_id   text               NOT NULL,
    outcome_prices double precision[] NOT NULL,
    volume         double precision,
    volume_24h     double precision,
    liquidity      double precision
);
SELECT create_hypertable('market_snapshots', 'time');
CREATE INDEX ON market_snapshots (condition_id, time DESC);

-- WebSocket events kept raw: order-book snapshots (book), trades (last_trade_price), tick size changes.
-- price_change events (99.7 % of the feed) are split into typed rows in price_changes below; only a
-- price_change that cannot be split ends up here.
CREATE TABLE ws_events (
    time        timestamptz NOT NULL,  -- event time from Polymarket
    received_at timestamptz NOT NULL,  -- our clock, to measure feed latency
    event_type  text        NOT NULL,
    market      text,
    asset_id    text,
    payload     jsonb       NOT NULL
);
-- 1-day chunks: compression only touches chunks that ended more than the policy age ago,
-- so with the default 7-day chunks nothing would be compressed for about 8 days.
SELECT create_hypertable('ws_events', 'time', chunk_time_interval => INTERVAL '1 day');
CREATE INDEX ON ws_events (market, time DESC);
ALTER TABLE ws_events SET (timescaledb.compress, timescaledb.compress_segmentby = 'market');
SELECT add_compression_policy('ws_events', INTERVAL '1 day');

-- Order-book changes, one row per changed asset. Typed columns instead of a ~660 byte JSON per event.
-- segmentby asset_id: compression stores each asset's series together (time deltas, price runs), and
-- reads of one asset in compressed chunks are fast without an index. An (asset_id, time) index would be
-- as big as the table itself (measured: 25 MB for a 33 MB table) for the few uncompressed hours only.
CREATE TABLE price_changes (
    time        timestamptz      NOT NULL,  -- event time from Polymarket
    received_at timestamptz      NOT NULL,  -- our clock
    market      text             NOT NULL,
    asset_id    text             NOT NULL,
    price       double precision NOT NULL,
    size        double precision NOT NULL,  -- new size at this price level; 0 = level removed
    side        text             NOT NULL,
    best_bid    double precision,
    best_ask    double precision
);
-- 6-hour chunks, compressed 2 h after they end (checked hourly): at most about 9 h stay uncompressed.
-- With 1-day chunks and a 1-day delay, two uncompressed days would not fit on the 100 GB volume.
SELECT create_hypertable('price_changes', 'time', chunk_time_interval => INTERVAL '6 hours');
ALTER TABLE price_changes SET (timescaledb.compress, timescaledb.compress_segmentby = 'asset_id',
                               timescaledb.compress_orderby = 'time DESC');
SELECT add_compression_policy('price_changes', INTERVAL '2 hours', schedule_interval => INTERVAL '1 hour');

-- Trades with wallet, from the Data API. transaction_hash joins with ws_events (last_trade_price).
-- One row per wallet and fill: the taker plus the makers it matched. Filter on is_taker before summing
-- volume or joining with ws_events, or every fill counts about twice.
CREATE TABLE trades (
    time             timestamptz      NOT NULL,
    transaction_hash text             NOT NULL,
    condition_id     text             NOT NULL,
    token_id         text             NOT NULL,
    proxy_wallet     text             NOT NULL,
    side             text             NOT NULL,
    size             double precision NOT NULL,
    price            double precision NOT NULL,
    outcome          text,
    -- our clock at insert, to simulate when a strategy could have known the wallet; NULL for rows from before it existed.
    recorded_at      timestamptz DEFAULT now(),
    -- default true: rows from before this column existed are all taker rows (the API's default filter).
    is_taker         boolean          NOT NULL DEFAULT true,
    -- shortcut: two identical rows (same wallet, token, side, size, price) in one tx collapse into one.
    -- Seen for about 1 % of rows when maker rows are included (2 markets sampled); revisit if volume must be exact.
    UNIQUE (transaction_hash, token_id, proxy_wallet, side, size, price, time)
);
SELECT create_hypertable('trades', 'time');
CREATE INDEX ON trades (condition_id, time DESC);
CREATE INDEX ON trades (proxy_wallet, time DESC);

-- Volume spikes found live by the ws-subscriber.
CREATE TABLE spikes (
    time              timestamptz      NOT NULL,
    asset_id          text             NOT NULL,
    market            text,
    window_notional   double precision NOT NULL,
    baseline_notional double precision NOT NULL
);
SELECT create_hypertable('spikes', 'time');
