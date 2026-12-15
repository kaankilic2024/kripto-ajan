"""Ayarlar ve zaman yardımcıları.

Tüm ayarlar .env dosyasından okunur; her birinin makul bir varsayılanı vardır.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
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


def _bool(key: str, default: bool) -> bool:
    v = _str(key, "1" if default else "0").lower()
    return v in ("1", "true", "evet", "yes", "acik", "açık", "on")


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
    # Hangi piyasa: "kripto" ya da "bist"
    piyasa: str = "kripto"
    kiyas_sembol: str = "BTC/TRY"
    # Tarayıcı (her sabah tüm listeyi tarayıp takip listesine aday seçer)
    tarama_aktif: bool = True
    tarama_saati: int = 9
    tarama_aday: int = 12
    tarama_secim: int = 4
    tarama_min_ciro: float = 0.0
    tarama_evren: list[str] = field(default_factory=list)
    # BIST ajanı (ayrı sanal bakiye, ayrı hafıza)
    bist_aktif: bool = False
    bist_tarama: bool = True
    bist_symbols: list[str] = field(default_factory=lambda: ["THYAO", "BIMAS", "ASELS", "TUPRS"])
    bist_start_balance: float = 100_000.0
    bist_fee_pct: float = 0.1
    bist_news_feeds: list[str] = field(default_factory=list)
    bist_min_ciro: float = 50_000_000.0
    bist_evren: list[str] = field(default_factory=list)
    bist_db_path: Path = PROJE_KOKU / "veri" / "bist.db"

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
        # KRIPTO_TARAMA=0: BIST taranır ama kripto takip listesi elle kalır
        tarama_aktif=_bool("TARAMA_AKTIF", True) and _bool("KRIPTO_TARAMA", True),
        bist_tarama=_bool("TARAMA_AKTIF", True),
        tarama_saati=_int("TARAMA_SAATI", 9) % 24,
        tarama_aday=max(3, _int("TARAMA_ADAY", 12)),
        tarama_secim=max(1, _int("TARAMA_SECIM", 4)),
        tarama_evren=[s.upper() for s in _list("TARAMA_EVREN", "")],
        bist_aktif=_bool("BIST_AKTIF", True),
        bist_symbols=[s.upper() for s in _list("BIST_SYMBOLS", "THYAO,BIMAS,ASELS,TUPRS")],
        bist_start_balance=_float("BIST_START_BALANCE", 100_000),
        bist_fee_pct=_float("BIST_FEE_PCT", 0.1),
        bist_news_feeds=_list("BIST_NEWS_FEEDS", ",".join(BIST_HABER_KAYNAKLARI)),
        bist_min_ciro=_float("BIST_MIN_CIRO", 50_000_000),
        bist_evren=[s.upper() for s in _list("BIST_EVREN", "")],
        bist_db_path=Path(_str("BIST_DB_PATH") or PROJE_KOKU / "veri" / "bist.db"),
    )


# Türkiye ekonomi ve borsa haberleri (RSS). Google Haberler aramaları en güvenilir kaynak;
# biri çalışmazsa ajan onu atlayıp diğerleriyle devam eder.
BIST_HABER_KAYNAKLARI = [
    "https://news.google.com/rss/search?q=borsa+istanbul+when:2d&hl=tr&gl=TR&ceid=TR:tr",
    "https://news.google.com/rss/search?q=KAP+bildirimi+hisse+when:2d&hl=tr&gl=TR&ceid=TR:tr",
    "https://news.google.com/rss/search?q=merkez+bankas%C4%B1+faiz+enflasyon+when:2d&hl=tr&gl=TR&ceid=TR:tr",
    "https://www.ntv.com.tr/ekonomi.rss",
]


def bist_settings(s: Settings) -> Settings:
    """Kripto ayarlarından BIST ajanının ayarlarını türetir (risk freni aynı, bakiye/hafıza ayrı)."""
    return replace(
        s,
        piyasa="bist",
        exchange="yahoo",
        kiyas_sembol="XU100",
        symbols=list(s.bist_symbols),
        start_balance=s.bist_start_balance,
        fee_pct=s.bist_fee_pct,
        news_feeds=list(s.bist_news_feeds),
        db_path=s.bist_db_path,
        timeframe="1h",
        tarama_aktif=s.bist_tarama,
        tarama_min_ciro=s.bist_min_ciro,
        tarama_evren=list(s.bist_evren),
        loss_cooldown_hours=max(s.loss_cooldown_hours, 24),  # hisse daha yavaş: stop sonrası en az 1 gün bekle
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
