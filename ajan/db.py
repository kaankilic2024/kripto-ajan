"""Ajanın hafızası: tek bir SQLite dosyası (veri/ajan.db).

Burada tutulanlar:
  - positions / trades / closed_positions : sanal portföy ve işlem geçmişi
  - decisions      : her döngüde verdiği karar ve o anki piyasa özeti
  - lessons        : kapanan işlemlerden çıkardığı dersler (uzun vadeli hafıza)
  - instructions   : senin verdiğin kalıcı talimatlar ("hafta sonu işlem yapma" gibi)
  - agent_notes    : kendine bıraktığı kısa vadeli notlar ("BTC direnci kırarsa bak")
  - news           : okuduğu haberler
  - equity         : varlık geçmişi (performans takibi)
  - chat           : Telegram sohbet geçmişi
  - journal        : günlük raporlar
"""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS watchlist (symbol TEXT PRIMARY KEY, added_at TEXT);

CREATE TABLE IF NOT EXISTS positions (
    symbol TEXT PRIMARY KEY,
    qty REAL NOT NULL,
    avg_cost REAL NOT NULL,          -- komisyon dahil birim maliyet
    stop_loss REAL,
    take_profit REAL,
    opened_at TEXT NOT NULL,
    thesis TEXT,                     -- neden alındı
    entry_context TEXT,              -- alım anındaki piyasa/haber özeti (JSON)
    max_price REAL,
    min_price REAL
);

CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,              -- al / sat
    qty REAL NOT NULL,
    price REAL NOT NULL,
    amount REAL NOT NULL,
    fee REAL NOT NULL,
    pnl REAL,
    pnl_pct REAL,
    reason TEXT,
    source TEXT,                     -- ajan / stop_loss / kar_al
    decision_id INTEGER
);

CREATE TABLE IF NOT EXISTS closed_positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    opened_at TEXT, closed_at TEXT,
    entry_price REAL, exit_price REAL,
    pnl REAL, pnl_pct REAL,
    thesis TEXT, exit_reason TEXT,
    max_price REAL, min_price REAL,
    entry_context TEXT, exit_context TEXT,
    reflected INTEGER DEFAULT 0,
    analysis TEXT,                   -- işlem sonrası analiz
    verdict TEXT                     -- dogru_karar / hatali_karar / sans / belirsiz
);

CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    market_view TEXT,
    actions_json TEXT,
    results_json TEXT,
    context_json TEXT
);

CREATE TABLE IF NOT EXISTS lessons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    text TEXT NOT NULL,
    tags TEXT,                       -- JSON liste: ["BTC", "haber", "genel"]
    importance INTEGER DEFAULT 3,    -- 1-5
    source TEXT,                     -- hangi işlemden çıktı
    times_used INTEGER DEFAULT 0,
    active INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS instructions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    text TEXT NOT NULL,
    active INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS agent_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    text TEXT NOT NULL,
    expires_at TEXT
);

CREATE TABLE IF NOT EXISTS news (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT UNIQUE,
    source TEXT,
    title TEXT,
    summary TEXT,
    published TEXT,
    fetched_at TEXT
);

CREATE TABLE IF NOT EXISTS equity (ts TEXT NOT NULL, equity REAL, cash REAL);

CREATE TABLE IF NOT EXISTS chat (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    role TEXT NOT NULL,              -- user / assistant
    text TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS journal (date TEXT PRIMARY KEY, report TEXT);

CREATE INDEX IF NOT EXISTS idx_trades_ts ON trades(ts);
CREATE INDEX IF NOT EXISTS idx_equity_ts ON equity(ts);
CREATE INDEX IF NOT EXISTS idx_news_fetched ON news(fetched_at);
"""


class DB:
    """İş parçacığı güvenli, basit SQLite sarmalayıcı."""

    def __init__(self, path: str | Path):
        path = Path(path)
        if str(path) != ":memory:":
            path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self._lock:
            self.conn.executescript(SCHEMA)
            self.conn.commit()

    # -- temel
    def execute(self, sql: str, params: tuple | list = ()) -> int:
        with self._lock:
            cur = self.conn.execute(sql, params)
            self.conn.commit()
            return cur.lastrowid

    def query(self, sql: str, params: tuple | list = ()) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def one(self, sql: str, params: tuple | list = ()) -> dict[str, Any] | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    # -- anahtar/değer
    def get(self, key: str, default: Any = None) -> Any:
        row = self.one("SELECT value FROM kv WHERE key=?", (key,))
        return json.loads(row["value"]) if row else default

    def set(self, key: str, value: Any) -> None:
        self.execute(
            "INSERT INTO kv(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )

    def close(self) -> None:
        with self._lock:
            self.conn.close()
