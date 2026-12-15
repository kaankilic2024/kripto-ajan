"""BIST ajanı, tarayıcı ve Telegram yönlendirme testleri (internetsiz)."""
from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

from ajan.__main__ import FakeClock
from ajan.agent import Agent
from ajan.bist import BistMarket, normalize, session_open
from ajan.brain import MockBrain
from ajan.config import Settings, bist_settings
from ajan.db import DB
from ajan.market import FakeMarket
from ajan.news import FakeNews
from ajan.prompts import paket
from ajan.tarayici import scan, score
from ajan.telegram_bot import make_router


def daily(n=260, start=100.0, step=0.3, vol=1_000_000):
    out, p = [], start
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for i in range(n):
        p *= 1 + step / 100
        out.append([int((t0 + timedelta(days=i)).timestamp() * 1000), p * 0.995, p * 1.01, p * 0.99, p, vol])
    return out


# ------------------------------------------------------------------ yardımcılar

def test_normalize_and_session():
    assert normalize("thyao") == "THYAO"
    assert normalize("THYAO.IS") == "THYAO"
    assert normalize("asels/try") == "ASELS"
    # 2026-12-16 Çarşamba 11:00 TR = 08:00 UTC
    assert session_open(datetime(2026, 12, 16, 8, tzinfo=timezone.utc))
    assert not session_open(datetime(2026, 12, 16, 16, tzinfo=timezone.utc))  # 19:00 TR
    assert not session_open(datetime(2026, 12, 19, 8, tzinfo=timezone.utc))  # Cumartesi


def test_yahoo_chart_parsing(monkeypatch):
    m = BistMarket(["THYAO"])
    res = {
        "meta": {"regularMarketPrice": 310.5, "regularMarketTime": 1765890000},
        "timestamp": [1, 2, 3],
        "indicators": {"quote": [{"open": [300, None, 305], "high": [301, None, 311],
                                  "low": [299, None, 304], "close": [300, None, 310], "volume": [10, None, 20]}]},
    }
    monkeypatch.setattr(m, "_chart", lambda *a, **k: res)
    c = m._candles(res)
    assert len(c) == 2 and c[-1][4] == 310  # boş (None) mum atlandı
    t = m.ticker("THYAO")
    assert t["price"] == 310.5
    assert round(t["change_24h_pct"], 2) == 3.5
    assert m.prices(["THYAO"]) == {"THYAO": 310.5}
    assert not m.tradable("XU100") and m.tradable("THYAO")


# ------------------------------------------------------------------ tarayıcı

def test_score_prefers_uptrend():
    up = score(daily(step=0.4))
    down = score(daily(step=-0.4))
    assert up["puan"] > down["puan"]
    assert any("yükseliş" in s for s in up["sinyaller"])
    assert score(daily(n=30)) is None  # veri az


def test_scan_ranks_filters_and_forces_includes():
    class M:
        index_symbol = "XU100"
        data = {"AAA": daily(step=0.5), "BBB": daily(step=-0.5), "CCC": daily(step=0.2, vol=10), "XU100": daily(step=0.1)}

        def daily_candles(self, s):
            return self.data[s]

        def tradable(self, s):
            return s != "XU100"

    res = scan(M(), ["AAA", "BBB", "CCC"], top=1, min_turnover=1_000_000, must_include=["BBB"])
    assert [r["sembol"] for r in res] == ["AAA", "BBB"]  # CCC cirosu düşük, BBB zorla eklendi
    assert res[1]["zorunlu_eklendi"]
    assert res[0]["endekse_gore_20g"] > 0


# ------------------------------------------------------------------ BIST ajanı

def make_bist(start=datetime(2026, 12, 16, 6, 30, tzinfo=timezone.utc), is_open=True):
    s = bist_settings(Settings(news_feeds=[], tarama_aktif=True))
    s.db_path = ":memory:"
    s.tarama_min_ciro = 0
    s.symbols = ["THYAO", "ASELS"]
    clock = FakeClock(start)
    db = DB(":memory:")
    syms = ["THYAO", "ASELS", "BIMAS", "TUPRS", "XU100"]
    market = FakeMarket(syms, clock)
    market.normalize = normalize
    market.index_symbol = "XU100"
    market.tradable = lambda x: x != "XU100"
    market.universe = lambda: ["THYAO", "ASELS", "BIMAS", "TUPRS"]
    market.index_snapshot = lambda: market.snapshot("XU100")
    market.is_open = lambda now: is_open
    sent: list[str] = []
    agent = Agent(s, db, market, FakeNews(db, clock, random.Random(1)), MockBrain(), clock, sent.append)
    return agent, clock, sent


def test_bist_daily_scan_updates_watchlist_but_keeps_user_symbols():
    agent, clock, sent = make_bist()
    agent.mem.add_watch("SISE")  # kullanıcının kendi eklediği
    out = agent.daily_scan()
    assert "GÜNLÜK TARAMA" in out
    picks = [p["sembol"] for p in agent.db.get("tarama")["secilenler"]]
    assert picks and set(picks) <= {"THYAO", "ASELS", "BIMAS", "TUPRS"}
    for p in picks:
        assert p in agent.mem.watchlist()
    assert not agent.scan_due()  # bugün yapıldı
    # Ertesi gün: önceki taramanın eklediği ve artık seçilmeyenler çıkar, kullanıcınınki kalır
    agent.db.set("tarama_eklenenler", ["BIMAS", "TUPRS"])
    agent.mem.add_watch("BIMAS")
    agent.mem.add_watch("TUPRS")
    clock.advance(24 * 60)
    agent.brain.screen = lambda ctx, n: {"yorum": "x", "secilenler": [{"sembol": "thyao", "neden": "trend"}]}
    agent.daily_scan()
    w = agent.mem.watchlist()
    assert "SISE" in w and "THYAO" in w
    assert "BIMAS" not in w and "TUPRS" not in w


def test_bist_closed_market_skips_decisions():
    agent, clock, sent = make_bist(start=datetime(2026, 12, 16, 17, tzinfo=timezone.utc), is_open=False)
    called = []
    agent.brain.decide = lambda ctx: called.append(ctx) or {"piyasa_yorumu": "", "islemler": []}
    out = agent.run_cycle()
    assert "kapalı" in out and not called


def test_bist_cycle_has_index_and_cannot_trade_index():
    agent, clock, sent = make_bist()
    agent.db.set("tarama", {"tarih": "2026-12-16", "secilenler": [], "yorum": ""})  # taramayı atla
    seen = {}

    def decide(ctx):
        seen.update(ctx)
        return {"piyasa_yorumu": "test", "islemler": [
            {"sembol": "XU100", "eylem": "al", "oran_yuzde": 10, "guven": 0.9, "gerekce": "endeks"},
            {"sembol": "thyao", "eylem": "al", "oran_yuzde": 10, "guven": 0.9, "gerekce": "trend", "stop_loss": 1}]}

    agent.brain.decide = decide
    agent.news.fear_greed = lambda: None  # BIST'te kripto korku endeksi yok
    agent.run_cycle()
    assert "endeks" in seen and "korku_acgozluluk" not in seen
    assert seen["piyasa_turu"].startswith("Borsa İstanbul")
    assert "XU100" not in agent.pf.positions()
    assert "THYAO" in agent.pf.positions()  # "thyao" normalize edildi
    k = agent.pf.summary(agent.last_prices)["kiyas"]
    assert "endeks_tutsaydim_yuzde" in k and "btc_tutsaydim_yuzde" not in k
    assert "BIST 100 tutsaydım" in agent.performance_text()


def test_scan_gives_up_after_three_failures():
    agent, clock, sent = make_bist()
    agent.market.universe = lambda: []
    for _ in range(3):
        assert agent.scan_due()
        try:
            agent.daily_scan()
        except RuntimeError:
            pass
    assert not agent.scan_due()


# ------------------------------------------------------------------ prompt ve Telegram

def test_bist_prompts_are_adapted():
    b, k = paket("bist"), paket("kripto")
    assert "Borsa İstanbul" in b.KARAR_SISTEM and "kripto para portföy" not in b.KARAR_SISTEM
    assert "BİLGİ REHBERİ" in b.KARAR_SISTEM and "BİLGİ REHBERİ" in k.KARAR_SISTEM
    assert "kripto para portföy" in k.KARAR_SISTEM
    assert "hisse" in b.SOHBET_ARACLARI[2]["description"]
    assert "firsat_semboller" in b.ARASTIRMA_ARACI["input_schema"]["properties"]


def test_router_sends_bist_messages_to_bist_agent():
    got = []
    route = make_router({"kripto": lambda t: got.append(("k", t)) or "k",
                         "bist": lambda t: got.append(("b", t)) or "b"}, "kripto")
    route("/durum")
    route("bist /durum")
    route("BIST: ASELS'i neden aldın?")
    route("bist")
    route("bistro nasıl?")  # 'bist' ile başlayan başka kelime kriptoya gider
    assert got == [("k", "/durum"), ("b", "/durum"), ("b", "ASELS'i neden aldın?"), ("b", "/durum"),
                   ("k", "bistro nasıl?")]


def test_scan_drops_extremely_volatile():
    wild = daily(step=0.5)
    for i, c in enumerate(wild):  # günde %40 aralıkla oynayan coin
        c[2], c[3] = c[4] * 1.2, c[4] * 0.8

    class M:
        def daily_candles(self, s):
            return {"WILD": wild, "CALM": daily(step=0.3)}[s]

    assert [r["sembol"] for r in scan(M(), ["WILD", "CALM"])] == ["CALM"]


def test_kripto_tarama_can_be_off_while_bist_scans(monkeypatch):
    from ajan.config import load_settings

    monkeypatch.setenv("KRIPTO_TARAMA", "0")
    monkeypatch.setenv("TARAMA_AKTIF", "1")
    s = load_settings("/nonexistent.env")
    assert not s.tarama_aktif
    assert bist_settings(s).tarama_aktif
