"""Postgres tables. SQLite works too, for replays on your own computer.

Postgres holds settings, orders and results only. One-second bars go to files (see `files.py`).
"""

from __future__ import annotations

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    Date,
    DateTime,
    Engine,
    Float,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    create_engine,
    event,
    func,
    text,
)

meta = MetaData()
_now = func.now()


def _created() -> Column:
    return Column("created_at", DateTime(timezone=True), server_default=_now, nullable=False)


stocks = Table(
    "stocks", meta,
    Column("symbol", String(8), primary_key=True), Column("name", String(80), nullable=False),
    Column("group_name", String(40), nullable=False), Column("cik", Integer, nullable=False),
    Column("active", Boolean, nullable=False, default=True),
)

stock_fundamentals = Table(
    "stock_fundamentals", meta,
    Column("id", Integer, primary_key=True), Column("symbol", String(8), nullable=False),
    Column("period", String(12), nullable=False),  # FY2025 or 2025Q3
    Column("end_date", Date), Column("revenue", Float), Column("eps", Float), Column("net_margin", Float),
    Column("source", Text), _created(), UniqueConstraint("symbol", "period"),
)

earnings_events = Table(
    "earnings_events", meta,
    Column("id", Integer, primary_key=True), Column("symbol", String(8), nullable=False),
    Column("day", Date, nullable=False), Column("end_day", Date), Column("time", String(5)),
    Column("confirmed", Boolean, nullable=False, default=False), Column("eps_expected", Float),
    Column("eps_actual", Float), Column("reaction_pct", Float), Column("source", Text), _created(),
    UniqueConstraint("symbol", "day"),
)

stock_profiles = Table(
    "stock_profiles", meta,
    Column("symbol", String(8), primary_key=True), Column("as_of", Date, primary_key=True),
    Column("minute", Integer, primary_key=True), Column("days", Integer, nullable=False),
    Column("volume", Float), Column("spread_bps", Float), Column("vol_2min_bps", Float), Column("ofi_mean", Float),
    Column("ofi_sd", Float), Column("vwap_dist_bps", Float),
)

stock_behavior = Table(
    "stock_behavior", meta,
    Column("symbol", String(8), primary_key=True), Column("as_of", Date, primary_key=True),
    Column("doc", JSON, nullable=False),
)


def _versioned(name: str, *extra: Column) -> Table:
    return Table(name, meta, Column("version", Integer, primary_key=True), Column("doc", JSON, nullable=False),
                 Column("note", Text), *extra, _created())


stock_instructions = _versioned("stock_instructions")
capabilities = _versioned("capabilities")
fee_rates = _versioned("fee_rates", Column("applies_from", Date, nullable=False))
weights = _versioned(
    "weights", Column("status", String(12), nullable=False),  # proposed | active | retired | rejected
    Column("trained_from", Date), Column("trained_to", Date), Column("metrics", JSON),
)

market_calendar = Table(
    "market_calendar", meta,
    Column("id", Integer, primary_key=True), Column("kind", String(24), nullable=False), Column("symbol", String(8)),
    Column("day", Date, nullable=False), Column("end_day", Date), Column("time", String(5)), Column("title", Text),
    Column("confirmed", Boolean, nullable=False, default=True), Column("source", Text), _created(),
)

decisions = Table(
    "decisions", meta,
    Column("id", Integer, primary_key=True), Column("mode", String(6), nullable=False), Column("ts", Integer, nullable=False),
    Column("day", Date, nullable=False), Column("symbol", String(8), nullable=False), Column("setup", String(12)),
    Column("action", String(8), nullable=False), Column("why", Text), Column("trade_id", String(40)),
    Column("doc", JSON, nullable=False), Index("ix_decisions_day", "day"),
)

orders = Table(
    "orders", meta,
    Column("id", Integer, primary_key=True), Column("mode", String(6), nullable=False), Column("trade_id", String(40), nullable=False),
    Column("ts", Integer, nullable=False), Column("symbol", String(8), nullable=False), Column("status", String(24), nullable=False),
    Column("doc", JSON, nullable=False), Index("ix_orders_trade", "trade_id"),
)

fills = Table(
    "fills", meta,
    Column("id", Integer, primary_key=True), Column("mode", String(6), nullable=False), Column("trade_id", String(40), nullable=False),
    Column("ts", Integer, nullable=False), Column("symbol", String(8), nullable=False), Column("leg", String(8), nullable=False),
    Column("qty", Integer, nullable=False), Column("price", Float, nullable=False), Column("mid", Float), Column("touch", Float),
    Column("fees", JSON), Index("ix_fills_trade", "trade_id"),
)

trades = Table(
    "trades", meta,
    Column("id", String(40), primary_key=True), Column("mode", String(6), nullable=False), Column("day", Date, nullable=False),
    Column("symbol", String(8), nullable=False), Column("setup", String(12), nullable=False), Column("side", String(5), nullable=False),
    Column("qty", Integer, nullable=False), Column("entry_ts", Integer, nullable=False), Column("exit_ts", Integer, nullable=False),
    Column("entry_price", Float), Column("exit_price", Float), Column("gross", Float), Column("cost", Float), Column("net", Float),
    Column("settings_version", Integer), Column("instructions_version", Integer), Column("weights_version", Integer),
    Column("doc", JSON, nullable=False), Index("ix_trades_day", "day"),
)

daily_results = Table(
    "daily_results", meta,
    Column("day", Date, primary_key=True), Column("mode", String(6), primary_key=True),
    Column("start_equity", Float), Column("end_equity", Float), Column("net", Float), Column("cost", Float),
    Column("largest_drop", Float), Column("trades", Integer), Column("wins", Integer), Column("settings_version", Integer),
)

test_runs = Table(
    "test_runs", meta,
    Column("id", String(16), primary_key=True), Column("kind", String(12), nullable=False),
    Column("status", String(12), nullable=False), Column("label", Text), Column("source", String(16)),
    Column("config", JSON, nullable=False), Column("result", JSON), _created(), Column("finished_at", DateTime(timezone=True)),
)

audit_log = Table(
    "audit_log", meta,
    Column("id", Integer, primary_key=True), Column("at", DateTime(timezone=True), server_default=_now, nullable=False),
    Column("who", String(40), nullable=False), Column("action", String(60), nullable=False), Column("detail", JSON),
)

engine_state = Table(
    "engine_state", meta, Column("key", String(40), primary_key=True), Column("value", JSON),
    Column("updated_at", DateTime(timezone=True), server_default=_now, onupdate=_now),
)

feed_checks = Table(
    "feed_checks", meta,
    Column("day", Date, primary_key=True), Column("symbol", String(8), primary_key=True),
    Column("live_volume", Float), Column("full_volume", Float), Column("coverage", Float), Column("missing_minutes", Integer),
)

fx_rates = Table("fx_rates", meta, Column("day", Date, primary_key=True), Column("usd_ils", Float, nullable=False), Column("source", Text))

passkeys = Table(
    "passkeys", meta, Column("credential_id", LargeBinary, primary_key=True), Column("public_key", LargeBinary, nullable=False),
    Column("sign_count", Integer, nullable=False), Column("name", String(60)), _created(),
)

_APPEND_ONLY_PG = """
CREATE OR REPLACE FUNCTION audit_log_append_only() RETURNS trigger AS $$
BEGIN RAISE EXCEPTION 'audit_log can only be added to'; END; $$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS audit_log_no_change ON audit_log;
CREATE TRIGGER audit_log_no_change BEFORE UPDATE OR DELETE OR TRUNCATE ON audit_log
FOR EACH STATEMENT EXECUTE FUNCTION audit_log_append_only();
"""


def connect(url: str) -> Engine:
    """Open the database and create anything missing."""
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    if url.startswith("sqlite"):
        engine = create_engine(url, connect_args={"check_same_thread": False, "timeout": 15})

        @event.listens_for(engine, "connect")
        def _pragmas(conn, _):
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
    else:
        # Neon closes idle connections, so check each one before use
        engine = create_engine(url, pool_pre_ping=True, pool_size=4, max_overflow=4, connect_args={"connect_timeout": 10})
    meta.create_all(engine)
    with engine.begin() as c:
        if engine.dialect.name == "postgresql":
            c.execute(text(_APPEND_ONLY_PG))
        else:
            for op in ("UPDATE", "DELETE"):
                c.execute(text(f"CREATE TRIGGER IF NOT EXISTS audit_log_no_{op.lower()} BEFORE {op} ON audit_log "
                               "BEGIN SELECT RAISE(ABORT, 'audit_log can only be added to'); END"))
    return engine
