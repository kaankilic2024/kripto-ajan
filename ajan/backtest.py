"""Geçmiş veriyle test: ajanı geçmiş aylarda gerçek fiyatlarla 'yaşatır'.

- Gerçek geçmiş mumlar BtcTurk'ten bir kez indirilir ve dosyaya kaydedilir (tekrar çalışmada aynı veri).
- Yapay zekâ geçmişi ezberden bilmesin diye tarihler gizlenir (ileri bir tarihe kaydırılır, haftanın
  günleri korunur) ve her coinin fiyatı gizli bir katsayıyla ölçeklenir. Yüzdesel sonuçlar değişmez.
- Mum içi stop/kâr-al: mumun en düşük/en yüksek fiyatı seviyeye değdiyse o seviyeden kapatılır.
- Kaldığı yerden devam eder: kota dolar ya da süre biterse sonraki çalıştırmada devam eder.
- Haber verisi yoktur (geçmiş haber arşivi yok); korku/açgözlülük endeksi geçmiş değerleriyle verilir.
- Canlı botun hafızasına dokunmaz: ayrı dosya (veri/gecmis.db) kullanır.
"""
from __future__ import annotations

import json
import logging
import random
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .agent import Agent
from .config import PROJE_KOKU, Settings
from .db import DB
from .market import pct, summarize
from .news import News

log = logging.getLogger(__name__)
VERI = PROJE_KOKU / "veri"
TF_MIN = {"1h": 60, "4h": 240, "1d": 1440}


class BTClock:
    def __init__(self):
        self.t = datetime(2031, 1, 1, tzinfo=timezone.utc)

    def now(self) -> datetime:
        return self.t


class HistMarket:
    """Kaydedilmiş geçmiş mumları adım adım oynatır (Market ile aynı arayüz)."""

    def __init__(self, data: dict[str, list[list[float]]], tf_min: int):
        self.data = data
        self.tf_min = tf_min
        self.idx = 0
        self.per_day = max(1, 1440 // tf_min)

    def has_symbol(self, symbol: str) -> bool:
        return symbol in self.data

    def candle(self, symbol: str) -> list[float]:
        return self.data[symbol][self.idx]

    def ticker(self, symbol: str) -> dict[str, Any]:
        c = self.data[symbol]
        prev = c[self.idx - self.per_day][4] if self.idx >= self.per_day else None
        return {"price": c[self.idx][4], "change_24h_pct": pct(prev, c[self.idx][4]),
                "volume_24h": sum(x[5] for x in c[max(0, self.idx - self.per_day + 1): self.idx + 1])}

    def candles(self, symbol: str, limit: int = 200) -> list[list[float]]:
        return self.data[symbol][max(0, self.idx + 1 - limit): self.idx + 1]

    def snapshot(self, symbol: str) -> dict[str, Any]:
        snap = summarize(self.candles(symbol))
        ch = self.ticker(symbol)["change_24h_pct"]
        snap["degisim_24s_yuzde"] = round(ch, 2) if ch is not None else None
        return snap

    def prices(self, symbols: list[str]) -> dict[str, float]:
        return {s: self.data[s][self.idx][4] for s in symbols if s in self.data}


class HistNews(News):
    """Geçmiş testte haber yok; korku/açgözlülük endeksi gerçek geçmiş değeriyle."""

    def __init__(self, db: DB, clock, fng: dict[str, int], offset: timedelta):
        super().__init__(db, [], clock)
        self.fng, self.offset = fng, offset

    def refresh(self) -> int:
        return 0

    def company_news(self, key, query, hours=72, limit=5, cache_hours=4) -> list[dict[str, Any]]:
        return []  # geçmiş testte bugünün haberleri sızmasın

    def fear_greed(self) -> dict[str, Any] | None:
        day = (self.clock.now() - self.offset).date().isoformat()
        v = self.fng.get(day)
        if v is None:
            return None
        durum = ("aşırı korku" if v < 25 else "korku" if v < 45 else "nötr" if v <= 55
                 else "açgözlülük" if v < 75 else "aşırı açgözlülük")
        return {"deger": v, "durum": durum}


# ---------------------------------------------------------------- veri hazırlama

def download(settings: Settings, days: int, tf: str, warmup: int = 200) -> dict[str, Any]:
    """Geçmiş mumları ve endeksi indirir, gizleme ayarlarıyla birlikte döner."""
    import requests

    from .market import Market

    m = Market(settings.exchange, tf)
    n = days * (1440 // TF_MIN[tf]) + warmup
    data = {}
    for s in settings.symbols:
        try:
            c = m.candles(s, n)
            if len(c) >= warmup + 50:
                data[s] = c
                print(f"  {s}: {len(c)} mum")
        except Exception as e:
            print(f"  {s} indirilemedi: {e}")
    if not data:
        raise RuntimeError("Hiçbir coin için geçmiş veri indirilemedi")
    # Tüm coinlerde ortak zaman aralığı
    start = max(c[0][0] for c in data.values())
    data = {s: [x for x in c if x[0] >= start] for s, c in data.items()}
    length = min(len(c) for c in data.values())
    data = {s: c[-length:] for s, c in data.items()}

    fng = {}
    try:
        r = requests.get("https://api.alternative.me/fng/?limit=0", timeout=20)
        for row in r.json()["data"]:
            fng[datetime.fromtimestamp(int(row["timestamp"]), timezone.utc).date().isoformat()] = int(row["value"])
    except Exception as e:
        print(f"  Korku/açgözlülük geçmişi alınamadı: {e}")

    rng = random.Random()
    return {
        "tf": tf, "warmup": min(warmup, length - 50), "candles": data, "fng": fng,
        "scale": {s: round(rng.uniform(0.4, 2.5), 4) for s in data},
        "real_start_ms": data[next(iter(data))][0][0],
    }


def _prepare(raw: dict[str, Any]) -> tuple[dict[str, list], timedelta]:
    """Fiyatları ölçekler ve tarihleri haftanın günü korunarak ileri kaydırır."""
    real0 = datetime.fromtimestamp(raw["real_start_ms"] / 1000, timezone.utc)
    weeks = ((datetime(2031, 1, 1, tzinfo=timezone.utc) - real0).days // 7) + 1
    offset = timedelta(weeks=weeks)
    off_ms = int(offset.total_seconds() * 1000)
    out = {}
    for s, c in raw["candles"].items():
        k = raw["scale"][s]
        out[s] = [[x[0] + off_ms, x[1] * k, x[2] * k, x[3] * k, x[4] * k, x[5]] for x in c]
    return out, offset


# ---------------------------------------------------------------- oynatma

def intrabar_stops(agent: Agent, market: HistMarket) -> list[str]:
    """Mum içinde stop ya da kâr-al seviyesine değildiyse o seviyeden kapatır."""
    lines = []
    for s, p in agent.pf.positions().items():
        if not market.has_symbol(s):
            continue
        _, o, h, l, c, _ = market.candle(s)
        if p["stop_loss"] and l <= p["stop_loss"]:
            fill, src = min(p["stop_loss"], o), "stop_loss"
        elif p["take_profit"] and h >= p["take_profit"]:
            fill, src = max(p["take_profit"], o), "kar_al"
        else:
            continue
        t = agent.pf.sell(s, 1.0, fill, f"Mum içinde {src.replace('_', '-')} seviyesine değdi", src)
        lines.append(f"{s} {src} %{t.get('total_pnl_pct', t['pnl_pct']):.2f}")
    return lines


def run_backtest(settings: Settings, brain, days: int = 90, tf: str = "4h", budget_min: float = 0,
                 fresh: bool = False, pace_s: float = 4.0, raw: dict | None = None,
                 sleep=time.sleep) -> bool:
    """Geçmiş testi çalıştırır. Bittiyse True, yarıda kaldıysa (devam edilecek) False döner."""
    VERI.mkdir(parents=True, exist_ok=True)
    db_path, data_path = Path(settings.db_path), VERI / "gecmis_veri.json"
    if fresh:
        for p in (db_path, data_path):
            if p.exists():
                p.unlink()
    if raw is None:
        if data_path.exists():
            raw = json.loads(data_path.read_text())
            print(f"Kayıtlı geçmiş veri kullanılıyor ({raw['tf']}).")
        else:
            print(f"Geçmiş veri indiriliyor: son {days} gün, {tf} mumlar...")
            raw = download(settings, days, tf)
            data_path.write_text(json.dumps(raw))

    data, offset = _prepare(raw)
    tf_min = TF_MIN[raw["tf"]]
    settings.timeframe = raw["tf"]
    settings.symbols = list(data)
    clock = BTClock()
    db = DB(db_path)
    market = HistMarket(data, tf_min)
    news = HistNews(db, clock, raw.get("fng", {}), offset)
    agent = Agent(settings, db, market, news, brain, clock, notify=lambda t: log.info(t))
    agent.extra_context = {
        "mod": "SANAL PARA - GEÇMİŞ VERİ TESTİ",
        "not": "Bu testte haber verisi yok; sadece fiyat, göstergeler ve korku/açgözlülük endeksi var.",
    }

    warm = raw["warmup"]
    total = len(next(iter(data.values()))) - warm
    start_i = int(db.get("bt_idx", 0))
    t0 = time.time()
    print(f"Test: {total} adım ({raw['tf']}), {start_i}. adımdan devam. Beyin: {brain.name}")

    for i in range(start_i, total):
        market.idx = warm + i
        clock.t = datetime.fromtimestamp(data[settings.symbols[0]][market.idx][0] / 1000, timezone.utc) \
            + timedelta(minutes=tf_min)
        for line in intrabar_stops(agent, market):
            log.info(line)
        for attempt in range(4):
            agent.run_cycle()
            if agent.last_decision_ok:
                break
            wait = 60 * (attempt + 1)
            print(f"  Yapay zekâ cevap vermedi, {wait} sn bekleniyor...")
            sleep(wait)
        else:
            print(f"\n⏸ Yapay zekâ kotası dolmuş olabilir. {i}. adımda durdu; tekrar çalıştırınca buradan devam eder.")
            return False
        db.set("bt_idx", i + 1)
        if (i + 1) % 20 == 0 or i + 1 == total:
            eq = agent.pf.equity(market.prices(settings.symbols))
            print(f"  {i + 1}/{total} adım | varlık {eq:,.0f} | işlem {agent.pf.db.one('SELECT COUNT(*) n FROM trades')['n']}")
        if budget_min and (time.time() - t0) / 60 > budget_min:
            print(f"\n⏸ Süre doldu. {i + 1}. adımda durdu; tekrar çalıştırınca devam eder.")
            return False
        if pace_s:
            sleep(pace_s)

    report = build_report(agent, raw, total)
    (VERI / "gecmis_rapor.txt").write_text(report, encoding="utf-8")
    print("\n" + report)
    return True


def build_report(agent: Agent, raw: dict[str, Any], total: int) -> str:
    real0 = datetime.fromtimestamp(raw["real_start_ms"] / 1000, timezone.utc) \
        + timedelta(minutes=TF_MIN[raw["tf"]] * raw["warmup"])
    days = total * TF_MIN[raw["tf"]] / 1440
    closed = agent.db.query("SELECT symbol, pnl_pct, verdict FROM closed_positions")
    by_src = agent.db.query("SELECT source, COUNT(*) n FROM trades WHERE side='sat' GROUP BY source")
    lines = [
        "=" * 50,
        "GEÇMİŞ VERİ TESTİ SONUCU",
        f"Dönem: {real0:%d.%m.%Y} başlangıçlı {days:.0f} gün ({raw['tf']} mumlar, {total} karar)",
        "=" * 50,
        agent.performance_text(),
        "",
        "Satışların nedeni: " + (", ".join(f"{r['source']}: {r['n']}" for r in by_src) or "-"),
        "Hükümler: " + (", ".join(f"{v}: {sum(1 for c in closed if c['verdict'] == v)}"
                                  for v in sorted({c['verdict'] or '-' for c in closed})) or "-"),
        "",
        agent.lessons_text(),
    ]
    return "\n".join(lines)
