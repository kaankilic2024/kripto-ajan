"""Piyasa verisi (ccxt ile, API anahtarı gerektirmez) ve teknik göstergeler.

FakeMarket: internet olmadan deneme yapmak için sahte fiyat üretir (demo ve testler).
"""
from __future__ import annotations

import logging
import math
import random
from datetime import timedelta
from typing import Any

log = logging.getLogger(__name__)

# ---------------------------------------------------------------- göstergeler


def sma(values: list[float], n: int) -> float | None:
    return sum(values[-n:]) / n if len(values) >= n else None


def ema(values: list[float], n: int) -> float | None:
    if len(values) < n:
        return None
    k = 2 / (n + 1)
    e = sum(values[:n]) / n
    for v in values[n:]:
        e = v * k + e * (1 - k)
    return e


def rsi(closes: list[float], n: int = 14) -> float | None:
    """Wilder RSI. 70 üstü 'aşırı alım', 30 altı 'aşırı satım' kabul edilir."""
    if len(closes) <= n:
        return None
    gains, losses = [], []
    for a, b in zip(closes[:-1], closes[1:]):
        d = b - a
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    avg_g = sum(gains[:n]) / n
    avg_l = sum(losses[:n]) / n
    for g, l in zip(gains[n:], losses[n:]):
        avg_g = (avg_g * (n - 1) + g) / n
        avg_l = (avg_l * (n - 1) + l) / n
    if avg_l == 0:
        return 100.0
    rs = avg_g / avg_l
    return 100 - 100 / (1 + rs)


def atr_pct(candles: list[list[float]], n: int = 14) -> float | None:
    """Ortalama gerçek aralık, fiyata oranla % (oynaklık ölçüsü)."""
    if len(candles) <= n:
        return None
    trs = []
    for prev, cur in zip(candles[:-1], candles[1:]):
        _, _, h, l, c, _ = cur
        pc = prev[4]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    atr = sum(trs[-n:]) / n
    last = candles[-1][4]
    return atr / last * 100 if last else None


def pct(a: float | None, b: float | None) -> float | None:
    """a'dan b'ye yüzde değişim."""
    if not a or b is None:
        return None
    return (b - a) / a * 100


def _r(x: float | None, nd: int = 2) -> float | None:
    return None if x is None else round(x, nd)


def price_round(p: float | None) -> float | None:
    """Fiyatı büyüklüğüne göre anlamlı basamakta yuvarlar."""
    if p is None:
        return None
    if p == 0:
        return 0.0
    digits = max(2, 6 - int(math.floor(math.log10(abs(p)))) - 1)
    return round(p, digits)


def summarize(candles: list[list[float]]) -> dict[str, Any]:
    """Mum listesinden yapay zekânın okuyacağı kısa teknik özet çıkarır."""
    closes = [c[4] for c in candles]
    vols = [c[5] for c in candles]
    price = closes[-1]
    s20, s50 = sma(closes, 20), sma(closes, 50)
    if s20 and s50:
        if price > s20 > s50:
            trend = "yukari"
        elif price < s20 < s50:
            trend = "asagi"
        else:
            trend = "yatay/karisik"
    else:
        trend = "bilinmiyor"
    window = candles[-48:]
    vol_avg = sma(vols[:-1], 20)
    e12, e26 = ema(closes, 12), ema(closes, 26)
    return {
        "fiyat": price_round(price),
        "rsi14": _r(rsi(closes)),
        "sma20": price_round(s20),
        "sma50": price_round(s50),
        "macd_yuzde": _r((e12 - e26) / price * 100, 3) if e12 and e26 else None,
        "trend": trend,
        "degisim_6_mum_yuzde": _r(pct(closes[-7] if len(closes) > 6 else None, price)),
        "degisim_24_mum_yuzde": _r(pct(closes[-25] if len(closes) > 24 else None, price)),
        "son48_en_yuksek": price_round(max(c[2] for c in window)),
        "son48_en_dusuk": price_round(min(c[3] for c in window)),
        "oynaklik_atr_yuzde": _r(atr_pct(candles)),
        "hacim_orani": _r(vols[-1] / vol_avg) if vol_avg else None,
        "son12_kapanis": [price_round(c) for c in closes[-12:]],
    }


# ---------------------------------------------------------------- gerçek piyasa


class Market:
    """ccxt üzerinden halka açık fiyat verisi. Hesap/anahtar gerekmez."""

    def __init__(self, exchange_id: str, timeframe: str = "1h"):
        import ccxt  # geç import: demo modunda gerekmez

        if not hasattr(ccxt, exchange_id):
            raise ValueError(f"ccxt bu borsayı tanımıyor: {exchange_id}")
        self.ex = getattr(ccxt, exchange_id)({"enableRateLimit": True, "timeout": 20000})
        self.timeframe = timeframe
        self._loaded = False
        self._fallback = None            # mum verisi için yedek borsa
        self._use_fallback: set[str] = set()

    def _load(self) -> None:
        if not self._loaded:
            self.ex.load_markets()
            self._loaded = True

    def has_symbol(self, symbol: str) -> bool:
        self._load()
        return symbol in self.ex.markets

    def ticker(self, symbol: str) -> dict[str, Any]:
        t = self.ex.fetch_ticker(symbol)
        return {
            "price": t.get("last") or t.get("close"),
            "change_24h_pct": t.get("percentage"),
            "volume_24h": t.get("quoteVolume"),
        }

    index_symbol = "BTC/TRY"  # tarayıcıda göreli güç kıyası için

    def _fetch(self, ex, symbol: str, limit: int, timeframe: str | None = None) -> list[list[float]]:
        # 'since' veriyoruz: ccxt'nin btcturk kodu since olmadan geçersiz istek üretiyor
        tf = timeframe or self.timeframe
        since = ex.milliseconds() - ex.parse_timeframe(tf) * 1000 * limit
        return ex.fetch_ohlcv(symbol, timeframe=tf, since=since, limit=limit)

    def candles(self, symbol: str, limit: int = 200, timeframe: str | None = None) -> list[list[float]]:
        """Mumları ana borsadan çeker; olmazsa aynı pariteyi yedek borsadan (Binance) alır."""
        if self._fallback is None or symbol not in self._use_fallback:
            try:
                c = self._fetch(self.ex, symbol, limit, timeframe)
                if len(c) >= 30:
                    return c
            except Exception as e:
                log.info("%s mumları %s'ten alınamadı (%s), yedek borsa deneniyor", symbol, self.ex.id, e)
        if self._fallback is None:
            import ccxt

            self._fallback = ccxt.binance({"enableRateLimit": True, "timeout": 20000})
        c = self._fetch(self._fallback, symbol, limit, timeframe)
        self._use_fallback.add(symbol)
        return c

    def daily_candles(self, symbol: str, limit: int = 200) -> list[list[float]]:
        return self.candles(symbol, limit, "1d")

    def universe(self, top: int = 20) -> list[str]:
        """Tarayıcı için: borsadaki aynı karşı paralı (TRY) pariteler, işlem hacmine göre ilk 'top' tanesi."""
        self._load()
        quote = self.index_symbol.split("/")[1]
        syms = [s for s, m in self.ex.markets.items() if m.get("quote") == quote and m.get("active", True)
                and m.get("spot", True)]
        def turnover(t: dict) -> float:
            # Bazı borsalar (BtcTurk) quoteVolume vermez: adet hacmi x son fiyat ile TL hacmi hesaplanır
            q = t.get("quoteVolume")
            if q:
                return float(q)
            return float(t.get("baseVolume") or 0) * float(t.get("last") or t.get("close") or 0)

        try:
            try:
                ts = self.ex.fetch_tickers(syms)
            except Exception:
                ts = self.ex.fetch_tickers()
            vol = {s: turnover(ts.get(s) or {}) for s in syms}
            if not any(vol.values()):
                log.warning("Borsa hacim verisi vermedi; tarama listesi hacme göre sıralanamadı")
            syms.sort(key=lambda s: -vol[s])
        except Exception as e:
            log.warning("Hacim sıralaması yapılamadı: %s", e)
        stable = {"USDT", "USDC", "DAI", "FDUSD", "TUSD", "EUR", "GBP"}
        return [s for s in syms if s.split("/")[0] not in stable][:top]

    def news_query(self, symbol: str) -> str:
        return f"{symbol.split('/')[0]} kripto"

    def snapshot(self, symbol: str) -> dict[str, Any]:
        t = self.ticker(symbol)
        snap: dict[str, Any] = {}
        try:
            c = self.candles(symbol)
            if len(c) >= 30:
                snap = summarize(c)
        except Exception as e:  # mum verisi gelmezse sadece ticker ile devam
            log.warning("%s mum verisi alınamadı: %s", symbol, e)
        snap["fiyat"] = price_round(t["price"])
        snap["degisim_24s_yuzde"] = _r(t["change_24h_pct"])
        snap["hacim_24s"] = round(t["volume_24h"]) if t["volume_24h"] else None
        return snap

    def prices(self, symbols: list[str]) -> dict[str, float]:
        out: dict[str, float] = {}
        try:
            ts = self.ex.fetch_tickers(symbols)
            for s in symbols:
                if s in ts and (ts[s].get("last") or ts[s].get("close")):
                    out[s] = ts[s].get("last") or ts[s].get("close")
        except Exception as e:
            log.debug("toplu fiyat alınamadı, tek tek denenecek: %s", e)
        for s in symbols:
            if s not in out:
                try:
                    out[s] = self.ticker(s)["price"]
                except Exception as e:
                    log.warning("%s fiyatı alınamadı: %s", s, e)
        return out


# ---------------------------------------------------------------- sahte piyasa


class FakeMarket:
    """İnternetsiz deneme için rastgele ama trendli fiyat üretir.

    Her step() çağrısı bir mum ilerletir. Yükseliş / düşüş / yatay dönemler
    arasında geçiş yapar ki ajanın kazanıp kaybedebileceği durumlar oluşsun.
    """

    START = {"BTC": 3_500_000.0, "ETH": 120_000.0, "SOL": 6_000.0, "XRP": 90.0, "AVAX": 1_200.0}

    def __init__(self, symbols: list[str], clock, seed: int = 7, history: int = 200, tf_minutes: int = 60):
        self.rng = random.Random(seed)
        self.clock = clock
        self.tf = timedelta(minutes=tf_minutes)
        self.timeframe = f"{tf_minutes}m"
        self.series: dict[str, list[list[float]]] = {}
        self.regime: dict[str, tuple[float, int]] = {}
        self.history = history
        for s in symbols:
            self._create(s)

    def _create(self, symbol: str) -> None:
        base = symbol.split("/")[0]
        price = self.START.get(base, self.rng.uniform(5, 500))
        t0 = self.clock.now() - self.tf * self.history
        self.series[symbol] = []
        for i in range(self.history):
            price = self._next_price(symbol, price)
            self.series[symbol].append(self._candle(t0 + self.tf * i, price))

    def _next_price(self, symbol: str, price: float) -> float:
        drift, left = self.regime.get(symbol, (0.0, 0))
        if left <= 0:
            drift = self.rng.choice([-0.006, -0.003, 0.0, 0.0, 0.003, 0.006])
            left = self.rng.randint(15, 45)
        self.regime[symbol] = (drift, left - 1)
        return price * math.exp(drift + self.rng.gauss(0, 0.012))

    def _candle(self, ts, close: float) -> list[float]:
        o = close * math.exp(self.rng.gauss(0, 0.004))
        h = max(o, close) * (1 + abs(self.rng.gauss(0, 0.004)))
        l = min(o, close) * (1 - abs(self.rng.gauss(0, 0.004)))
        v = abs(self.rng.gauss(100, 30))
        return [int(ts.timestamp() * 1000), o, h, l, close, v]

    def step(self) -> None:
        for s, candles in self.series.items():
            p = self._next_price(s, candles[-1][4])
            candles.append(self._candle(self.clock.now(), p))
            del candles[: -self.history]

    # Market ile aynı arayüz
    def has_symbol(self, symbol: str) -> bool:
        if symbol not in self.series:
            self._create(symbol)
        return True

    def ticker(self, symbol: str) -> dict[str, Any]:
        c = self.series[symbol]
        return {"price": c[-1][4], "change_24h_pct": pct(c[-25][4], c[-1][4]), "volume_24h": sum(x[5] for x in c[-24:])}

    def candles(self, symbol: str, limit: int = 200) -> list[list[float]]:
        return self.series[symbol][-limit:]

    def snapshot(self, symbol: str) -> dict[str, Any]:
        snap = summarize(self.series[symbol])
        snap["degisim_24s_yuzde"] = _r(self.ticker(symbol)["change_24h_pct"])
        return snap

    def prices(self, symbols: list[str]) -> dict[str, float]:
        return {s: self.series[s][-1][4] for s in symbols if s in self.series}

    def daily_candles(self, symbol: str, limit: int = 200) -> list[list[float]]:
        if symbol not in self.series:
            self._create(symbol)
        return self.series[symbol][-limit:]

    def universe(self) -> list[str]:
        return list(self.series)
