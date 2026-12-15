"""Haber takibi: RSS kaynaklarından kripto haberleri + Korku/Açgözlülük endeksi."""
from __future__ import annotations

import html
import logging
import re
from datetime import timedelta
from email.utils import parsedate_to_datetime
from typing import Any

from .config import iso, local_str, parse_iso
from .db import DB

log = logging.getLogger(__name__)
UA = {"User-Agent": "Mozilla/5.0 (KriptoAjan/0.1)"}


def _clean(text: str, limit: int = 300) -> str:
    text = re.sub(r"<[^>]+>", " ", html.unescape(text or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


class News:
    def __init__(self, db: DB, feeds: list[str], clock):
        self.db = db
        self.feeds = feeds
        self.clock = clock
        self.tz = None  # Agent yerel saat dilimini atar

    def refresh(self) -> int:
        """Kaynakları tarar, yeni haberleri hafızaya yazar. Yeni haber sayısını döner."""
        import feedparser
        import requests

        new = 0
        now = iso(self.clock.now())
        for url in self.feeds:
            try:
                r = requests.get(url, headers=UA, timeout=15)
                r.raise_for_status()
                feed = feedparser.parse(r.content)
                source = _clean(feed.feed.get("title", url), 60)
                for e in feed.entries[:30]:
                    link = e.get("link") or e.get("id")
                    if not link:
                        continue
                    published = now
                    for key in ("published", "updated"):
                        if e.get(key):
                            try:
                                published = iso(parsedate_to_datetime(e[key]))
                            except Exception:
                                pass
                            break
                    before = self.db.one("SELECT id FROM news WHERE url=?", (link,))
                    if before:
                        continue
                    self.db.execute(
                        "INSERT OR IGNORE INTO news(url, source, title, summary, published, fetched_at) VALUES(?,?,?,?,?,?)",
                        (link, source, _clean(e.get("title", ""), 200), _clean(e.get("summary", "")), published, now),
                    )
                    new += 1
            except Exception as ex:
                log.warning("Haber kaynağı okunamadı (%s): %s", url, ex)
        # 14 günden eski haberleri temizle
        cutoff = iso(self.clock.now() - timedelta(days=14))
        self.db.execute("DELETE FROM news WHERE fetched_at < ?", (cutoff,))
        return new

    def add(self, title: str, source: str = "demo", summary: str = "") -> None:
        """Elle/demoda haber eklemek için."""
        now = iso(self.clock.now())
        self.db.execute(
            "INSERT OR IGNORE INTO news(url, source, title, summary, published, fetched_at) VALUES(?,?,?,?,?,?)",
            (f"demo://{now}/{title}", source, title, summary, now, now),
        )

    def recent(self, hours: int = 24, limit: int = 25) -> list[dict[str, Any]]:
        cutoff = iso(self.clock.now() - timedelta(hours=hours))
        rows = self.db.query(
            "SELECT title, source, summary, published FROM news WHERE published >= ? ORDER BY published DESC LIMIT ?",
            (cutoff, limit),
        )
        return [
            {"baslik": r["title"], "kaynak": r["source"], "ozet": r["summary"][:200], "zaman": local_str(r["published"], self.tz)}
            for r in rows
        ]

    def company_news(self, key: str, query: str, hours: int = 72, limit: int = 5,
                     cache_hours: float = 4) -> list[dict[str, Any]]:
        """Belirli bir şirket/coin hakkındaki son haberler (Google Haberler araması).

        Sonuç birkaç saat önbellekte tutulur; her döngüde tekrar internete çıkılmaz."""
        import feedparser
        import requests
        from urllib.parse import quote_plus

        ck = f"sirket_haber:{key}"
        saved = self.db.get(ck)
        now = self.clock.now()
        if saved and (now - parse_iso(saved["ts"])).total_seconds() < cache_hours * 3600:
            return saved["haberler"]
        days = max(1, round(hours / 24))
        url = (f"https://news.google.com/rss/search?q={quote_plus(query + f' when:{days}d')}"
               "&hl=tr&gl=TR&ceid=TR:tr")
        out: list[dict[str, Any]] = []
        try:
            r = requests.get(url, headers=UA, timeout=15)
            r.raise_for_status()
            for e in feedparser.parse(r.content).entries[: limit * 2]:
                title = _clean(e.get("title", ""), 200)
                src = _clean((e.get("source") or {}).get("title", ""), 60)
                if src and title.endswith(f" - {src}"):
                    title = title[: -len(src) - 3]
                when = None
                if e.get("published"):
                    try:
                        when = parsedate_to_datetime(e["published"])
                    except Exception:
                        pass
                if when and (now - when).total_seconds() > hours * 3600:
                    continue
                out.append({"baslik": title, "kaynak": src, "zaman": local_str(iso(when), self.tz) if when else ""})
                if len(out) >= limit:
                    break
        except Exception as ex:
            log.info("%s haberleri alınamadı: %s", key, ex)
            return saved["haberler"] if saved else []
        self.db.set(ck, {"ts": iso(now), "haberler": out})
        return out

    def fear_greed(self) -> dict[str, Any] | None:
        """alternative.me Korku & Açgözlülük endeksi (0 = aşırı korku, 100 = aşırı açgözlülük)."""
        import requests

        try:
            r = requests.get("https://api.alternative.me/fng/?limit=2", headers=UA, timeout=10)
            r.raise_for_status()
            data = r.json()["data"]
            out = {"deger": int(data[0]["value"]), "durum": data[0]["value_classification"]}
            if len(data) > 1:
                out["dun"] = int(data[1]["value"])
            return out
        except Exception as ex:
            log.info("Korku/Açgözlülük endeksi alınamadı: %s", ex)
            return None


class BistNews(News):
    """Türkiye ekonomi haberleri. Kriptoya özel korku/açgözlülük endeksi burada yok."""

    def fear_greed(self) -> dict[str, Any] | None:
        return None


class FakeNews(News):
    """Demo için: internete çıkmaz, ara sıra uydurma başlık ekler."""

    HEADLINES = [
        "Büyük bir borsa yeni kripto listelemelerini duyurdu",
        "ABD enflasyon verisi beklentilerin üzerinde geldi",
        "Bitcoin ETF'lerine günlük giriş arttı",
        "Bir DeFi protokolü saldırıya uğradı, kullanıcı fonları risk altında",
        "Merkez bankası faiz kararını açıkladı",
        "Ethereum ağında yoğunluk ve işlem ücretleri yükseldi",
    ]

    def __init__(self, db: DB, clock, rng):
        super().__init__(db, [], clock)
        self.rng = rng

    def refresh(self) -> int:
        if self.rng.random() < 0.25:
            self.add(self.rng.choice(self.HEADLINES))
            return 1
        return 0

    def company_news(self, key, query, hours=72, limit=5, cache_hours=4) -> list[dict[str, Any]]:
        return []

    def fear_greed(self) -> dict[str, Any] | None:
        v = self.rng.randint(15, 85)
        return {"deger": v, "durum": "korku" if v < 45 else "nötr" if v < 55 else "açgözlülük"}
