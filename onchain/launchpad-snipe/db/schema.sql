-- ─────────────────────────────────────────────────────────────────────────────
-- launchpad-snipe ClickHouse schema
--
-- All tables live in database `lumina`.
-- Apply via: clickhouse client < launchpad-snipe/db/schema.sql
-- Or via the start script: scripts/start_clickhouse.sh
-- ─────────────────────────────────────────────────────────────────────────────

CREATE DATABASE IF NOT EXISTS lumina;

-- ─── tokens ────────────────────────────────────────────────────────────────
-- Per-token immutable summary (becomes immutable ~12 min after creation,
-- the four.meme "event tail"). ReplacingMergeTree dedupes on re-insert
-- so retrain can safely re-write recently created tokens.
CREATE TABLE IF NOT EXISTS lumina.tokens
(
    token_addr      String,
    dev_wallet      String,
    dev_name        LowCardinality(String),
    create_block    UInt64,
    create_ts       DateTime,
    create_day_jst  Date,
    has_kol         UInt8,
    kol_name        LowCardinality(Nullable(String)),
    secs_to_kol     Nullable(Float32),
    entry_mcap      Nullable(Float64),
    peak_mcap       Nullable(Float64),
    final_mcap      Nullable(Float64),
    peak_mult       Nullable(Float32),
    is_dump         UInt8,
    is_big_dump     UInt8,
    n_non_dev_buys  UInt32,
    is_bnb_quote    Nullable(UInt8),
    updated_at      DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(updated_at)
PARTITION BY toYYYYMM(create_day_jst)
ORDER BY token_addr;

-- ─── trades ────────────────────────────────────────────────────────────────
-- One row per closed paper-or-live trade. is_paper=1 paper, =0 real.
-- Drives the runtime dev blacklist (replay on startup).
CREATE TABLE IF NOT EXISTS lumina.trades
(
    closed_at_ts      DateTime,
    token_addr        String,
    dev_wallet        String,
    dev_name          LowCardinality(String),
    dev_score         Nullable(Float32),
    create_block      Nullable(UInt64),
    entry_block       Nullable(UInt64),
    hold_seconds      Float32,
    entry_mcap_usd    Float64,
    exit_mcap_usd     Float64,
    peak_mcap_seen    Nullable(Float64),
    low_mcap_seen     Nullable(Float64),
    exit_reason       String,
    kol_name          LowCardinality(Nullable(String)),
    secs_to_kol       Nullable(Float32),
    n_non_dev_buyers  Nullable(UInt32),
    is_bnb_quote      Nullable(UInt8),
    gross_pct         Float32,
    net_pnl_pct       Float32,
    pnl_bnb           Float64,
    pnl_usd           Float64,
    is_paper          UInt8,
    tx_hash           Nullable(String),
    gas_paid_bnb      Nullable(Float64)
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(closed_at_ts)
ORDER BY (closed_at_ts, token_addr);

-- ─── dev_scores ────────────────────────────────────────────────────────────
-- Replaced fully on each retrain. ReplacingMergeTree on (computed_at)
-- keeps the latest value when readers query.
CREATE TABLE IF NOT EXISTS lumina.dev_scores
(
    dev_name     String,
    n_total      UInt32,
    n_kol        UInt32,
    attract      Float32,
    med_pm       Float32,
    dump_rate    Float32,
    score        Float32,
    days_window  UInt8,
    computed_at  DateTime
)
ENGINE = ReplacingMergeTree(computed_at)
ORDER BY dev_name;

-- ─── kol_weights ───────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS lumina.kol_weights
(
    kol_name         String,
    n_samples        UInt32,
    median_peak_mult Float32,
    weight           Float32,
    days_window      UInt8,
    computed_at      DateTime
)
ENGINE = ReplacingMergeTree(computed_at)
ORDER BY kol_name;

-- ─── pair_scores ───────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS lumina.pair_scores
(
    dev_name      String,
    kol_name      String,
    n             UInt32,
    observed_med  Float32,
    prior         Float32,
    smoothed      Float32,
    confidence    Float32,
    days_window   UInt8,
    computed_at   DateTime
)
ENGINE = ReplacingMergeTree(computed_at)
ORDER BY (dev_name, kol_name);

-- ─── scan_state ────────────────────────────────────────────────────────────
-- Resume points: 'last_scanned_block', 'last_scanned_ts', etc.
CREATE TABLE IF NOT EXISTS lumina.scan_state
(
    key        String,
    value      String,
    updated_at DateTime
)
ENGINE = ReplacingMergeTree(updated_at)
ORDER BY key;

-- ─── token_checkpoints ─────────────────────────────────────────────────────
-- Time-windowed snapshots used by walk_forward_onchain.py and the C++
-- simulator. One row per (token, t_seconds) pair where t ∈ {5,10,15,30,45,
-- 60,120,180} seconds after creation. Only populated for tokens with a
-- non-dev buy. Phase E will populate this from walk-forward cache builds.
CREATE TABLE IF NOT EXISTS lumina.token_checkpoints
(
    token_addr     String,
    t_seconds      UInt16,
    mcap_usd       Nullable(Float64),
    n_buyers       UInt32,
    n_buy_events   UInt32,
    n_sell_events  UInt32,
    bundle_buyers  UInt32,
    updated_at     DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(updated_at)
ORDER BY (token_addr, t_seconds);

-- ─── weekly_tokens ─────────────────────────────────────────────────────────
-- Source-of-truth for backtesting. Mirrors the per-week CSVs at
-- data/weekly/<ISO-week>/{kol_prices.csv,dump_prices.csv}, but as a single
-- queryable table partitioned by ISO week. The +$102k validated strategy
-- (KOL_or_S_15s) reads from THIS table once Phase F (weekly retrain) ships.
CREATE TABLE IF NOT EXISTS lumina.weekly_tokens
(
    week                    LowCardinality(String),       -- e.g. '2026-W14'
    token_addr              String,
    create_block            UInt64,
    create_time             DateTime,
    dev_name                LowCardinality(String),
    dev_wallet              String,
    has_kol                 UInt8,
    first_kol_name          LowCardinality(Nullable(String)),
    secs_to_kol             Nullable(Int32),
    quote_is_bnb            UInt8,
    bnb_price_at_create     Nullable(Float64),
    entry_mcap_usd          Float64,
    peak_mcap_usd           Nullable(Float64),
    final_mcap_usd          Nullable(Float64),
    migrated                UInt8,
    kol_mult                Nullable(Float32),
    peak_mult               Nullable(Float32),
    -- Time-series mcap checkpoints
    mcap_t5s_usd            Nullable(Float64),
    mcap_t10s_usd           Nullable(Float64),
    mcap_t15s_usd           Nullable(Float64),
    mcap_t30s_usd           Nullable(Float64),
    mcap_t45s_usd           Nullable(Float64),
    mcap_t60s_usd           Nullable(Float64),
    mcap_t120s_usd          Nullable(Float64),
    -- Unique non-dev buyer counts at each checkpoint
    uniq_buyers_t5s         Nullable(Int32),
    uniq_buyers_t10s        Nullable(Int32),
    uniq_buyers_t15s        Nullable(Int32),
    uniq_buyers_t30s        Nullable(Int32),
    uniq_buyers_t45s        Nullable(Int32),
    uniq_buyers_t60s        Nullable(Int32),
    uniq_buyers_t120s       Nullable(Int32),
    updated_at              DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(updated_at)
PARTITION BY week
ORDER BY (week, token_addr);

-- ─── weekly_dev_discovery ──────────────────────────────────────────────────
-- Per-week curated dev list (top-30 by 30d hit_rate). Replaces the old
-- /home/kyi/LuminaV2/onchain/data/weekly/<W>/dev_discovery.csv. Live paper trader
-- queries the latest week's row to gate which devs to follow.
CREATE TABLE IF NOT EXISTS lumina.weekly_dev_discovery
(
    week              LowCardinality(String),
    dev_wallet        String,
    dev_name          LowCardinality(String),
    total_launches    UInt32,
    kol_hits          UInt32,
    hit_rate_pct      Float32,
    rank              UInt8,            -- 1..30 by hit_rate_pct
    updated_at        DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(updated_at)
PARTITION BY week
ORDER BY (week, dev_wallet);

-- Latest-week view for the live trader to read directly.
CREATE VIEW IF NOT EXISTS lumina.dev_discovery_latest AS
SELECT * FROM lumina.weekly_dev_discovery
WHERE week = (SELECT max(week) FROM lumina.weekly_dev_discovery);

-- ─────────────────────────────────────────────────────────────────────────────
-- Convenience views.
--   tokens_latest:   FINAL is correct — each token's row gets updated as new
--                    events come in; we want the latest version per token.
--   *_scores_latest: each retrain emits a complete snapshot, so "latest" means
--                    the most recent retrain's full output, NOT max-per-key.
--                    A stale dev from yesterday's retrain that drops out today
--                    must NOT appear in the latest view.
-- ─────────────────────────────────────────────────────────────────────────────

CREATE VIEW IF NOT EXISTS lumina.tokens_latest AS
SELECT * FROM lumina.tokens FINAL;

CREATE VIEW IF NOT EXISTS lumina.dev_scores_latest AS
SELECT * FROM lumina.dev_scores
WHERE computed_at = (SELECT max(computed_at) FROM lumina.dev_scores);

CREATE VIEW IF NOT EXISTS lumina.kol_weights_latest AS
SELECT * FROM lumina.kol_weights
WHERE computed_at = (SELECT max(computed_at) FROM lumina.kol_weights);

CREATE VIEW IF NOT EXISTS lumina.pair_scores_latest AS
SELECT * FROM lumina.pair_scores
WHERE computed_at = (SELECT max(computed_at) FROM lumina.pair_scores);
