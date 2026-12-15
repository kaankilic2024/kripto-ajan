"""Borsa İstanbul (BIST) piyasa verisi.

Fiyatlar Yahoo Finance'in halka açık grafik servisinden alınır (anahtar gerekmez, ücretsiz).
Veri yaklaşık 15 dakika gecikmeli olabilir; sanal işlem için yeterli.

Market sınıfıyla aynı arayüzü sunar (snapshot, prices, has_symbol ...), böylece ajanın geri kalanı
kripto mu hisse mi olduğunu bilmeden çalışır.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from .market import _r, price_round, summarize

log = logging.getLogger(__name__)
TR = ZoneInfo("Europe/Istanbul")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"}
HOSTS = ["https://query1.finance.yahoo.com", "https://query2.finance.yahoo.com"]
ENDEKS = "XU100"

# Taranacak hisseler: büyük ve işlem hacmi yüksek BIST şirketleri (yaklaşık BIST 100).
# Endeks üyeleri yılda birkaç kez değişir; .env'de BIST_EVREN ile kendi listeni verebilirsin.
# sembol: (şirket adı, sektör)
BIST_HISSELERI: dict[str, tuple[str, str]] = {
    "AKBNK": ("Akbank", "banka"), "GARAN": ("Garanti BBVA", "banka"), "ISCTR": ("İş Bankası", "banka"),
    "YKBNK": ("Yapı Kredi", "banka"), "HALKB": ("Halkbank", "banka"), "VAKBN": ("VakıfBank", "banka"),
    "TSKB": ("TSKB", "banka"), "SKBNK": ("Şekerbank", "banka"), "ALBRK": ("Albaraka Türk", "banka"),
    "ISMEN": ("İş Yatırım", "aracı kurum"), "TURSG": ("Türkiye Sigorta", "sigorta"),
    "ANSGR": ("Anadolu Sigorta", "sigorta"), "AGESA": ("Agesa Hayat Emeklilik", "sigorta"),
    "KCHOL": ("Koç Holding", "holding"), "SAHOL": ("Sabancı Holding", "holding"),
    "DOHOL": ("Doğan Holding", "holding"), "AGHOL": ("Anadolu Grubu Holding", "holding"),
    "ALARK": ("Alarko Holding", "holding"), "TKFEN": ("Tekfen Holding", "holding"),
    "BRYAT": ("Borusan Yatırım", "holding"), "ENKAI": ("Enka İnşaat", "inşaat"),
    "THYAO": ("Türk Hava Yolları", "havacılık"), "PGSUS": ("Pegasus", "havacılık"),
    "TAVHL": ("TAV Havalimanları", "havacılık"), "CLEBI": ("Çelebi Hava Servisi", "havacılık"),
    "ASELS": ("Aselsan", "savunma"), "OTKAR": ("Otokar", "savunma/otomotiv"), "SDTTR": ("SDT Uzay", "savunma"),
    "EREGL": ("Ereğli Demir Çelik", "demir-çelik"), "KRDMD": ("Kardemir", "demir-çelik"),
    "ISDMR": ("İskenderun Demir Çelik", "demir-çelik"), "BRSAN": ("Borusan Boru", "demir-çelik"),
    "KCAER": ("Kocaer Çelik", "demir-çelik"),
    "TUPRS": ("Tüpraş", "rafineri"), "PETKM": ("Petkim", "petrokimya"), "SASA": ("Sasa Polyester", "kimya"),
    "AKSA": ("Aksa Akrilik", "kimya"), "HEKTS": ("Hektaş", "tarım kimyası"), "GUBRF": ("Gübre Fabrikaları", "gübre"),
    "KORDS": ("Kordsa", "kimya/tekstil"),
    "BIMAS": ("BİM", "perakende"), "MGROS": ("Migros", "perakende"), "SOKM": ("Şok Marketler", "perakende"),
    "MAVI": ("Mavi Giyim", "perakende"), "ULKER": ("Ülker", "gıda"), "TABGD": ("TAB Gıda", "gıda"),
    "CCOLA": ("Coca-Cola İçecek", "içecek"), "AEFES": ("Anadolu Efes", "içecek"),
    "TTKOM": ("Türk Telekom", "telekom"), "TCELL": ("Turkcell", "telekom"),
    "FROTO": ("Ford Otosan", "otomotiv"), "TOASO": ("Tofaş", "otomotiv"), "DOAS": ("Doğuş Otomotiv", "otomotiv"),
    "TTRAK": ("Türk Traktör", "otomotiv"), "TMSN": ("Tümosan", "otomotiv"), "EGEEN": ("Ege Endüstri", "otomotiv yan sanayi"),
    "JANTS": ("Jantsa", "otomotiv yan sanayi"),
    "ARCLK": ("Arçelik", "beyaz eşya"), "VESTL": ("Vestel", "elektronik"), "VESBE": ("Vestel Beyaz Eşya", "beyaz eşya"),
    "SISE": ("Şişecam", "cam"), "CIMSA": ("Çimsa", "çimento"), "OYAKC": ("Oyak Çimento", "çimento"),
    "BTCIM": ("Batıçim", "çimento"), "KONYA": ("Konya Çimento", "çimento"),
    "EKGYO": ("Emlak Konut GYO", "gayrimenkul"),
    "AKSEN": ("Aksa Enerji", "enerji"), "ENJSA": ("Enerjisa", "enerji"), "ZOREN": ("Zorlu Enerji", "enerji"),
    "ODAS": ("Odaş Elektrik", "enerji"), "AYGAZ": ("Aygaz", "enerji"), "CANTE": ("Çan2 Termik", "enerji"),
    "GWIND": ("Galata Wind", "yenilenebilir enerji"), "CWENE": ("CW Enerji", "yenilenebilir enerji"),
    "SMRTG": ("Smart Güneş", "yenilenebilir enerji"), "ALFAS": ("Alfa Solar", "yenilenebilir enerji"),
    "YEOTK": ("Yeo Teknoloji", "enerji teknolojisi"), "ASTOR": ("Astor Enerji", "elektrik ekipmanı"),
    "EUPWR": ("Europower Enerji", "elektrik ekipmanı"), "GESAN": ("Girişim Elektrik", "elektrik ekipmanı"),
    "KONTR": ("Kontrolmatik", "teknoloji"), "MIATK": ("Mia Teknoloji", "teknoloji"),
    "REEDR": ("Reeder Teknoloji", "teknoloji"), "LOGO": ("Logo Yazılım", "yazılım"),
    "MPARK": ("MLP Sağlık", "sağlık"), "SELEC": ("Selçuk Ecza", "ilaç dağıtım"),
}


def normalize(symbol: str) -> str:
    """'thyao', 'THYAO.IS', 'THYAO/TRY' -> 'THYAO'."""
    s = (symbol or "").upper().replace(" ", "").strip()
    for suffix in (".IS", "/TRY", "-TRY", "_TRY", "/TL"):
        if s.endswith(suffix):
            s = s[: -len(suffix)]
    return s


def session_open(now: datetime) -> bool:
    """BIST seans saatleri: hafta içi 10:00-18:10 (TR). Resmî tatiller veri tazeliğinden anlaşılır."""
    local = now.astimezone(TR)
    if local.weekday() >= 5:
        return False
    minutes = local.hour * 60 + local.minute
    return 10 * 60 <= minutes <= 18 * 60 + 10


class BistMarket:
    """Yahoo Finance üzerinden BIST fiyatları ve mumları."""

    index_symbol = ENDEKS

    def __init__(self, evren: list[str] | None = None, timeframe: str = "1h", min_turnover: float = 0.0):
        import requests

        self.http = requests.Session()
        self.http.headers.update(UA)
        self.timeframe = timeframe
        self.min_turnover = min_turnover
        self.evren = [normalize(s) for s in evren] if evren else list(BIST_HISSELERI)
        self._cache: dict[tuple, tuple[float, dict]] = {}
        self.last_bar_time: datetime | None = None

    # ------------------------------------------------------------ yardımcılar
    def normalize(self, symbol: str) -> str:
        return normalize(symbol)

    def name(self, symbol: str) -> str:
        return BIST_HISSELERI.get(normalize(symbol), (normalize(symbol), ""))[0]

    def sector(self, symbol: str) -> str:
        return BIST_HISSELERI.get(normalize(symbol), ("", "bilinmiyor"))[1]

    def news_query(self, symbol: str) -> str:
        s = normalize(symbol)
        if s == ENDEKS:
            return "Borsa İstanbul BIST 100"
        return f'"{s}" OR "{self.name(s)}" hisse'

    def universe(self) -> list[str]:
        return list(self.evren)

    def universe_text(self) -> str:
        """Haber analistine verilecek kısa liste: haberden etkilenen şirketi bulabilsin diye."""
        return "; ".join(f"{s}={self.name(s)} ({self.sector(s)})" for s in self.evren)

    def tradable(self, symbol: str) -> bool:
        return normalize(symbol) != ENDEKS

    @staticmethod
    def _yahoo(symbol: str) -> str:
        return f"{normalize(symbol)}.IS"

    def _chart(self, symbol: str, interval: str, rng: str, ttl: float = 60) -> dict:
        key = (symbol, interval, rng)
        hit = self._cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        last = None
        for host in HOSTS:
            try:
                r = self.http.get(f"{host}/v8/finance/chart/{self._yahoo(symbol)}",
                                  params={"interval": interval, "range": rng}, timeout=15)
                if r.status_code == 429:
                    time.sleep(2)
                    continue
                r.raise_for_status()
                res = (r.json().get("chart") or {}).get("result") or []
                if not res:
                    raise ValueError(f"{symbol} için veri yok")
                self._cache[key] = (time.time(), res[0])
                return res[0]
            except Exception as e:
                last = e
        raise RuntimeError(f"{symbol} verisi alınamadı: {last}")

    @staticmethod
    def _candles(res: dict) -> list[list[float]]:
        q = ((res.get("indicators") or {}).get("quote") or [{}])[0]
        out = []
        for i, ts in enumerate(res.get("timestamp") or []):
            try:
                o, h, l, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
                v = q["volume"][i] or 0
            except (KeyError, IndexError):
                continue
            if None in (o, h, l, c):
                continue
            out.append([int(ts) * 1000, float(o), float(h), float(l), float(c), float(v)])
        return out

    # ------------------------------------------------------------ Market arayüzü
    def has_symbol(self, symbol: str) -> bool:
        try:
            return bool(self._candles(self._chart(symbol, "1d", "5d")))
        except Exception:
            return False

    def ticker(self, symbol: str) -> dict[str, Any]:
        res = self._chart(symbol, "1d", "5d", ttl=60)
        meta = res.get("meta") or {}
        c = self._candles(res)
        price = meta.get("regularMarketPrice") or (c[-1][4] if c else None)
        prev = c[-2][4] if len(c) >= 2 else meta.get("chartPreviousClose")
        t = meta.get("regularMarketTime")
        if t:
            self.last_bar_time = datetime.fromtimestamp(int(t), timezone.utc)
        return {
            "price": price,
            "change_24h_pct": (price - prev) / prev * 100 if price and prev else None,
            "volume_24h": (c[-1][5] * price) if c and price else None,  # TL cinsinden günlük işlem hacmi
            "time": self.last_bar_time,
        }

    def candles(self, symbol: str, limit: int = 200, timeframe: str | None = None) -> list[list[float]]:
        tf = timeframe or self.timeframe
        rng = {"1h": "60d", "60m": "60d", "30m": "30d", "15m": "30d", "1d": "2y"}.get(tf, "60d")
        return self._candles(self._chart(symbol, tf, rng))[-limit:]

    def daily_candles(self, symbol: str, limit: int = 260) -> list[list[float]]:
        return self._candles(self._chart(symbol, "1d", "2y", ttl=3600))[-limit:]

    def snapshot(self, symbol: str) -> dict[str, Any]:
        t = self.ticker(symbol)
        snap: dict[str, Any] = {}
        try:
            c = self.candles(symbol)
            if len(c) >= 30:
                snap = summarize(c)
        except Exception as e:
            log.warning("%s mum verisi alınamadı: %s", symbol, e)
        try:  # günlük grafikten orta vade resmi
            d = self.daily_candles(symbol)
            if len(d) >= 50:
                ds = summarize(d)
                snap["gunluk"] = {k: ds[k] for k in ("rsi14", "sma20", "sma50", "trend", "oynaklik_atr_yuzde")}
                snap["gunluk"]["degisim_20_gun_yuzde"] = _r((d[-1][4] - d[-21][4]) / d[-21][4] * 100) if len(d) > 21 else None
                highs = [x[2] for x in d[-250:]]
                snap["gunluk"]["52h_zirve"] = price_round(max(highs))
                snap["gunluk"]["52h_dip"] = price_round(min(x[3] for x in d[-250:]))
        except Exception as e:
            log.info("%s günlük veri alınamadı: %s", symbol, e)
        snap["fiyat"] = price_round(t["price"])
        snap["degisim_24s_yuzde"] = _r(t["change_24h_pct"])
        snap["hacim_24s"] = round(t["volume_24h"]) if t["volume_24h"] else None
        if symbol != ENDEKS:
            snap["sirket"] = self.name(symbol)
            snap["sektor"] = self.sector(symbol)
        return snap

    def prices(self, symbols: list[str]) -> dict[str, float]:
        out: dict[str, float] = {}
        for s in symbols:
            try:
                p = self.ticker(s)["price"]
                if p:
                    out[s] = float(p)
            except Exception as e:
                log.warning("%s fiyatı alınamadı: %s", s, e)
        return out

    def index_snapshot(self) -> dict[str, Any] | None:
        try:
            snap = self.snapshot(ENDEKS)
            snap.pop("son12_kapanis", None)
            return snap
        except Exception as e:
            log.info("BIST 100 endeksi alınamadı: %s", e)
            return None

    def is_open(self, now: datetime) -> bool:
        """Seans saatinde mi ve veri taze mi (tatil günü veri gelmez)."""
        if not session_open(now):
            return False
        try:
            t = self.ticker(ENDEKS).get("time")
        except Exception:
            return True  # endeks okunamazsa saate güven
        if t and (now - t).total_seconds() > 3 * 3600:
            log.info("BIST verisi %s'ten beri güncellenmemiş: bugün tatil olabilir", t)
            return False
        return True
