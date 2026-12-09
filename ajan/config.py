"""Ayarlar ve zaman yardımcıları.

Tüm ayarlar .env dosyasından okunur; her birinin makul bir varsayılanı vardır.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

PROJE_KOKU = Path(__file__).resolve().parent.parent


def _str(key: str, default: str = "") -> str:
    return (os.getenv(key) or default).strip()


def _int(key: str, default: int) -> int:
    try:
        return int(_str(key, str(default)))
    except ValueError:
        return default


def _float(key: str, default: float) -> float:
    try:
        return float(_str(key, str(default)).replace(",", "."))
    except ValueError:
        return default


def _list(key: str, default: str) -> list[str]:
    return [p.strip() for p in _str(key, default).split(",") if p.strip()]


@dataclass
class Settings:
    # Beyin
    anthropic_api_key: str = ""
    model: str = "claude-sonnet-5-5"
    research_model: str = "claude-haiku-5-5"
    brain: str = "mock"  # "claude", "gemini" ya da "mock"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.6-flash"
    gemini_research_model: str = "gemini-3.5-flash-lite"
    # Telegram
    telegram_token: str = ""
    telegram_chat_id: str = ""
    # Piyasa
    exchange: str = "btcturk"
    symbols: list[str] = field(default_factory=lambda: ["BTC/TRY", "ETH/TRY"])
    timeframe: str = "1h"
    # Sanal para
    start_balance: float = 100_000.0
    fee_pct: float = 0.2
    slippage_pct: float = 0.05
    # Çalışma düzeni
    cycle_minutes: int = 30
    price_check_minutes: int = 5
    report_hour: int = 23
    timezone: str = "Europe/Istanbul"
    # Risk freni
    max_position_pct: float = 25.0
    max_total_exposure_pct: float = 80.0
    max_daily_loss_pct: float = 5.0
    default_stop_loss_pct: float = 5.0
    max_stop_loss_pct: float = 15.0
    min_confidence: float = 0.6
    max_trades_per_day: int = 10
    min_trade_amount: float = 100.0
    loss_cooldown_hours: float = 6.0
    # Haberler
    news_feeds: list[str] = field(default_factory=list)
    # Dosyalar
    db_path: Path = PROJE_KOKU / "veri" / "ajan.db"
    log_dir: Path = PROJE_KOKU / "loglar"

    @property
    def quote(self) -> str:
        """Karşı para birimi (BTC/TRY -> TRY)."""
        if self.symbols and "/" in self.symbols[0]:
            return self.symbols[0].split("/")[1]
        return "TRY"

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


def load_settings(env_file: str | Path | None = None) -> Settings:
    load_dotenv(env_file or PROJE_KOKU / ".env", override=False)
    api_key = _str("ANTHROPIC_API_KEY")
    gemini_key = _str("GEMINI_API_KEY")
    brain = _str("BRAIN").lower() or ("claude" if api_key else "gemini" if gemini_key else "mock")
    return Settings(
        anthropic_api_key=api_key,
        model=_str("MODEL", "claude-sonnet-5-5"),
        research_model=_str("RESEARCH_MODEL", "claude-haiku-5-5"),
        brain=brain,
        gemini_api_key=gemini_key,
        gemini_model=_str("GEMINI_MODEL", "gemini-3.6-flash"),
        gemini_research_model=_str("GEMINI_RESEARCH_MODEL", "gemini-3.5-flash-lite"),
        telegram_token=_str("TELEGRAM_BOT_TOKEN"),
        telegram_chat_id=_str("TELEGRAM_CHAT_ID"),
        exchange=_str("EXCHANGE", "btcturk").lower(),
        symbols=[s.upper() for s in _list("SYMBOLS", "BTC/TRY,ETH/TRY,SOL/TRY,XRP/TRY,AVAX/TRY")],
        timeframe=_str("TIMEFRAME", "1h"),
        start_balance=_float("START_BALANCE", 100_000),
        fee_pct=_float("FEE_PCT", 0.2),
        slippage_pct=_float("SLIPPAGE_PCT", 0.05),
        cycle_minutes=max(1, _int("CYCLE_MINUTES", 60)),
        price_check_minutes=max(1, _int("PRICE_CHECK_MINUTES", 5)),
        report_hour=_int("REPORT_HOUR", 23) % 24,
        timezone=_str("TIMEZONE", "Europe/Istanbul"),
        max_position_pct=_float("MAX_POSITION_PCT", 25),
        max_total_exposure_pct=_float("MAX_TOTAL_EXPOSURE_PCT", 80),
        max_daily_loss_pct=_float("MAX_DAILY_LOSS_PCT", 5),
        default_stop_loss_pct=_float("DEFAULT_STOP_LOSS_PCT", 5),
        max_stop_loss_pct=_float("MAX_STOP_LOSS_PCT", 15),
        min_confidence=_float("MIN_CONFIDENCE", 0.6),
        max_trades_per_day=_int("MAX_TRADES_PER_DAY", 10),
        min_trade_amount=_float("MIN_TRADE_AMOUNT", 100),
        loss_cooldown_hours=_float("LOSS_COOLDOWN_HOURS", 6),
        news_feeds=_list(
            "NEWS_FEEDS",
            "https://cointelegraph.com/rss,https://decrypt.co/feed,https://bitcoinmagazine.com/feed",
        ),
        db_path=Path(_str("DB_PATH") or PROJE_KOKU / "veri" / "ajan.db"),
        log_dir=Path(_str("LOG_DIR") or PROJE_KOKU / "loglar"),
    )


# ---------------------------------------------------------------- zaman

class Clock:
    """Gerçek saat. Demo/testte sahte saatle değiştirilebilir."""

    def now(self) -> datetime:
        return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_iso(s: str) -> datetime:
    dt = datetime.fromisoformat(s)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def local_str(ts: str | None, tz=None) -> str:
    """Kayıtlı UTC zamanını yerel saate çevirip 'YYYY-AA-GG SS:DD' yazar."""
    if not ts:
        return ""
    try:
        return parse_iso(ts).astimezone(tz or timezone.utc).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return ts[:16]
