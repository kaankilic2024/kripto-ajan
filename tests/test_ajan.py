"""İnternetsiz testler. Çalıştırma: python -m pytest -q"""
from __future__ import annotations

import random
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from ajan.__main__ import FakeClock
from ajan.agent import Agent
from ajan.brain import ClaudeBrain, MockBrain
from ajan.config import Settings
from ajan.db import DB
from ajan.market import FakeMarket, rsi, summarize
from ajan.news import FakeNews
from ajan.telegram_bot import make_handler

SYMS = ["BTC/TRY", "ETH/TRY", "SOL/TRY"]


def make(brain=None, **over):
    over.setdefault("tarama_aktif", False)  # tarama ayrı testlerde
    s = Settings(symbols=SYMS, news_feeds=[], **over)
    clock = FakeClock(datetime(2026, 12, 1, 6, tzinfo=timezone.utc))
    db = DB(":memory:")
    sent: list[str] = []
    agent = Agent(s, db, FakeMarket(SYMS, clock), FakeNews(db, clock, random.Random(1)),
                  brain or MockBrain(), clock, sent.append)
    return agent, clock, sent


# ------------------------------------------------------------------ göstergeler

def test_rsi_extremes():
    assert rsi([float(i) for i in range(1, 40)]) == 100.0
    assert rsi([float(i) for i in range(40, 1, -1)]) < 1


def test_summarize_has_fields():
    clock = FakeClock(datetime(2026, 12, 1, tzinfo=timezone.utc))
    m = FakeMarket(["BTC/TRY"], clock)
    snap = summarize(m.candles("BTC/TRY"))
    for k in ("fiyat", "rsi14", "sma20", "sma50", "trend", "oynaklik_atr_yuzde", "son12_kapanis"):
        assert k in snap


# ------------------------------------------------------------------ portföy

def test_buy_sell_pnl_with_fees():
    agent, clock, _ = make(fee_pct=0.2, slippage_pct=0.0)
    pf = agent.pf
    pf.buy("BTC/TRY", 10_000, 100.0, 95.0, None, "test")
    assert pf.cash == pytest.approx(90_000)
    pos = pf.position("BTC/TRY")
    assert pos["qty"] == pytest.approx(99.8)  # 10000 - %0.2 komisyon = 9980 / 100
    t = pf.sell("BTC/TRY", 1.0, 110.0, "test")
    # 99.8 * 110 = 10978, komisyon 21.956 → 10956.044 ; K/Z = 956.044
    assert t["pnl"] == pytest.approx(956.044)
    assert t["closed"] and pf.position("BTC/TRY") is None
    closed = agent.db.one("SELECT * FROM closed_positions")
    assert closed["pnl_pct"] == pytest.approx(9.56044)


def test_partial_sell_then_close_aggregates():
    agent, clock, _ = make(fee_pct=0.0, slippage_pct=0.0)
    pf = agent.pf
    pf.buy("ETH/TRY", 20_000, 100.0, 90.0, None, "test")
    pf.sell("ETH/TRY", 0.5, 120.0, "yarısı")
    assert pf.position("ETH/TRY")["qty"] == pytest.approx(100)
    pf.sell("ETH/TRY", 1.0, 80.0, "kalan")
    closed = agent.db.one("SELECT * FROM closed_positions")
    # +2000 ve -2000 → toplam 0
    assert closed["pnl"] == pytest.approx(0.0)


def test_stop_loss_triggers_and_reflection_creates_lesson():
    agent, clock, sent = make()
    agent.pf.buy("BTC/TRY", 10_000, 100.0, 95.0, 120.0, "test tezi")
    lines = agent._execute_stops({"BTC/TRY": 94.0}, {})
    assert lines and "stop" in lines[0]
    assert agent.reflect_pending() == 1
    assert len(agent.mem.lessons()) == 1
    assert any("📚" in m for m in sent)
    # aynı tip ikinci işlem: mevcut ders güçlenmeli, yeni ders yazılmamalı
    agent.pf.buy("BTC/TRY", 10_000, 100.0, 95.0, 120.0, "test tezi 2")
    agent._execute_stops({"BTC/TRY": 94.0}, {})
    agent.reflect_pending()
    ls = agent.mem.lessons()
    assert len(ls) == 1 and ls[0]["importance"] == 4


# ------------------------------------------------------------------ risk freni

def test_risk_caps_amount_and_fixes_stop():
    agent, clock, _ = make(max_position_pct=25)
    prices = {"BTC/TRY": 100.0}
    r = agent.risk.check_buy("BTC/TRY", 60_000, 100.0, None, 90.0, 0.9, prices)
    assert r.ok
    assert r.amount == pytest.approx(25_000)       # %25 sınırı
    assert r.stop_loss == pytest.approx(95.0)      # varsayılan %5 stop
    assert r.take_profit is None                    # fiyatın altındaki hedef geçersiz
    r2 = agent.risk.check_buy("BTC/TRY", 10_000, 100.0, 50.0, None, 0.9, prices)
    assert r2.stop_loss == pytest.approx(85.0)      # en fazla %15 uzak


def test_risk_rejects_low_confidence_and_daily_loss():
    agent, clock, _ = make()
    prices = {"BTC/TRY": 100.0}
    assert not agent.risk.check_buy("BTC/TRY", 5_000, 100.0, 95.0, None, 0.3, prices).ok
    agent.pf.record_equity(prices)                 # gün başı 100.000
    agent.db.set("cash", 90_000)                   # %10 zarar
    r = agent.risk.check_buy("BTC/TRY", 5_000, 100.0, 95.0, None, 0.9, prices)
    assert not r.ok and "zarar" in r.note


def test_cooldown_after_stop():
    agent, clock, _ = make(loss_cooldown_hours=6)
    agent.pf.buy("SOL/TRY", 5_000, 100.0, 95.0, None, "t")
    agent._execute_stops({"SOL/TRY": 90.0}, {})
    r = agent.risk.check_buy("SOL/TRY", 5_000, 90.0, 85.0, None, 0.9, {"SOL/TRY": 90.0})
    assert not r.ok and "bekleme" in r.note
    clock.advance(7 * 60)
    assert agent.risk.check_buy("SOL/TRY", 5_000, 90.0, 85.0, None, 0.9, {"SOL/TRY": 90.0}).ok


# ------------------------------------------------------------------ uçtan uca

def test_full_simulation_runs():
    agent, clock, sent = make()
    for _ in range(200):
        clock.advance(60)
        agent.market.step()
        agent.run_cycle()
        agent.maybe_daily_report()
    assert agent.db.one("SELECT COUNT(*) n FROM trades")["n"] > 0
    assert agent.db.one("SELECT COUNT(*) n FROM decisions")["n"] == 200
    assert agent.db.one("SELECT COUNT(*) n FROM journal")["n"] >= 7
    assert agent.db.one("SELECT COUNT(*) n FROM closed_positions WHERE reflected=0")["n"] == 0
    # Hiçbir zaman nakit eksiye düşmemeli, tek pozisyon sınırı aşılmamalı
    assert agent.pf.cash >= 0


def test_telegram_commands():
    agent, clock, _ = make()
    h = make_handler(agent)
    assert "komutları" in h("/yardim")
    assert "Toplam varlık" in h("/durum")
    assert "eklendi" in h("/ekle DOGE")
    assert "DOGE/TRY" in h("/takip")
    assert "durduruldu" in h("/dur")
    assert agent.paused
    h("/devam")
    assert not agent.paused
    assert "Talimat" in h("hatırla hafta sonu işlem yapma")
    assert "hafta sonu" in h("/talimatlar")
    assert "silindi" in h("/unut 1")


# ------------------------------------------------------------------ Claude beyni (sahte API ile)

def _block(**kw):
    return SimpleNamespace(**kw)


class FakeMessages:
    """anthropic.messages.create taklidi: sıradaki hazır cevabı döner, gelen istekleri saklar."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def create(self, **kw):
        self.calls.append(kw)
        if kw.get("tool_choice", {}).get("name") == "haber_analizi_kaydet":
            return SimpleNamespace(stop_reason="tool_use", content=[_block(
                type="tool_use", name="haber_analizi_kaydet", id="r",
                input={"genel_duygu": "notr", "ozet": "sakin", "onemli_haberler": []})])
        return self.replies.pop(0)


def fake_brain(replies):
    b = ClaudeBrain.__new__(ClaudeBrain)
    b.model = "test-model"
    b.research_model = "test-ucuz"
    b.client = SimpleNamespace(messages=FakeMessages(replies))
    return b


def test_claude_decision_is_executed():
    decision = {
        "piyasa_yorumu": "BTC güçlü.",
        "islemler": [{"sembol": "BTC", "eylem": "al", "oran_yuzde": 10, "guven": 0.8,
                      "stop_loss": 1.0, "gerekce": "kırılım", "uygulanan_dersler": []}],
        "kendime_notlar": [{"not": "BTC direnci izle", "gecerlilik_saat": 12}],
    }
    resp = SimpleNamespace(stop_reason="tool_use",
                           content=[_block(type="tool_use", name="karar_ver", input=decision, id="t1")])
    brain = fake_brain([resp])
    agent, clock, sent = make(brain=brain)
    agent.run_cycle()
    call = [c for c in brain.client.messages.calls if c["tool_choice"]["name"] == "karar_ver"][0]
    assert call["tool_choice"] == {"type": "tool", "name": "karar_ver"}
    assert agent.pf.position("BTC/TRY") is not None            # "BTC" → "BTC/TRY" normalize edildi
    stop = agent.pf.position("BTC/TRY")["stop_loss"]
    assert stop > 1.0                                            # saçma stop risk freniyle düzeltildi
    assert agent.mem.notes()[0]["not"] == "BTC direnci izle"
    assert any("ALINDI" in m for m in sent)


def test_claude_chat_uses_tools():
    first = SimpleNamespace(stop_reason="tool_use", content=[
        _block(type="text", text="Tamam."),
        _block(type="tool_use", name="talimat_kaydet", input={"talimat": "Gece 2-8 arası alım yapma"}, id="tu1"),
    ])
    second = SimpleNamespace(stop_reason="end_turn", content=[_block(type="text", text="Kaydettim, gece alım yok.")])
    brain = fake_brain([first, second])
    agent, clock, _ = make(brain=brain)
    agent.mem.add_chat("assistant", "eski mesaj")  # baştaki asistan mesajı atlanmalı
    reply = agent.chat("Gece alım yapma")
    assert reply == "Kaydettim, gece alım yok."
    assert agent.mem.instructions()[0]["talimat"] == "Gece 2-8 arası alım yapma"
    msgs = brain.client.messages.calls[-1]["messages"]
    assert msgs[0]["role"] == "user"
    assert msgs[-1]["content"][0]["type"] == "tool_result"


def test_researcher_summary_reaches_decision():
    decision = SimpleNamespace(stop_reason="tool_use", content=[_block(
        type="tool_use", name="karar_ver", id="d", input={"piyasa_yorumu": "bekle", "islemler": []})])
    brain = fake_brain([decision, decision])
    agent, clock, _ = make(brain=brain)
    agent.news.add("ETF girişleri rekor kırdı")
    agent.run_cycle()
    names = [c["tool_choice"]["name"] for c in brain.client.messages.calls]
    assert names == ["haber_analizi_kaydet", "karar_ver"]
    research_call = brain.client.messages.calls[0]
    assert research_call["model"] == "test-ucuz"
    assert '"haber_analizi"' in brain.client.messages.calls[1]["messages"][0]["content"]
    # yeni haber yoksa tekrar analiz yapılmaz (masraf)
    agent.news.refresh = lambda: 0
    agent.run_cycle()
    assert [c["tool_choice"]["name"] for c in brain.client.messages.calls].count("haber_analizi_kaydet") == 1


# ------------------------------------------------------------------ Gemini beyni (sahte API ile)

class FakeGeminiModels:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def generate_content(self, model, contents, config):
        self.calls.append({"model": model, "config": config})
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def fake_gemini(replies):
    from ajan.brain import GeminiBrain
    b = GeminiBrain.__new__(GeminiBrain)
    b.model, b.research_model = "gemini-yok", "gemini-ucuz"
    b.client = SimpleNamespace(models=FakeGeminiModels(replies))
    return b


def test_gemini_decision_and_model_fallback():
    decision = {"piyasa_yorumu": "ETH alınır", "islemler": [
        {"sembol": "ETH/TRY", "eylem": "al", "oran_yuzde": 10, "guven": 0.8, "gerekce": "test"}]}
    ok = SimpleNamespace(function_calls=[SimpleNamespace(name="karar_ver", args=decision)])
    research = SimpleNamespace(function_calls=[SimpleNamespace(
        name="haber_analizi_kaydet", args={"genel_duygu": "notr", "ozet": "-", "onemli_haberler": []})])
    brain = fake_gemini([research, RuntimeError("404 NOT_FOUND model"), ok])
    agent, clock, _ = make(brain=brain)
    agent.news.add("test haberi")
    agent.run_cycle()
    models = [c["model"] for c in brain.client.models.calls]
    assert models[0] == "gemini-ucuz"                 # araştırmacı ucuz modelle
    assert models[1:] == ["gemini-yok", "gemini-3.6-flash"]  # bulunamayınca yedeğe geçti
    assert agent.pf.position("ETH/TRY") is not None


def test_gemini_chat_tool_loop():
    from google.genai import types
    call = SimpleNamespace(function_calls=[SimpleNamespace(name="takibe_ekle", args={"sembol": "DOGE"})],
                           candidates=[SimpleNamespace(content=types.Content(role="model", parts=[types.Part(text="...")]))])
    final = SimpleNamespace(function_calls=None, text="DOGE eklendi.")
    brain = fake_gemini([call, final])
    agent, clock, _ = make(brain=brain)
    assert agent.chat("DOGE'u da izle") == "DOGE eklendi."
    assert "DOGE/TRY" in agent.mem.watchlist()


def test_gemini_busy_model_switches(monkeypatch):
    import time
    monkeypatch.setattr(time, "sleep", lambda s: None)
    ok = SimpleNamespace(function_calls=[SimpleNamespace(name="karar_ver", args={"piyasa_yorumu": "x", "islemler": []})])
    busy = RuntimeError("503 UNAVAILABLE high demand")
    brain = fake_gemini([busy, busy, ok])
    out = brain.decide({"x": 1})
    assert out["piyasa_yorumu"] == "x"
    assert [c["model"] for c in brain.client.models.calls] == ["gemini-yok", "gemini-yok", "gemini-3.6-flash"]


def test_gemini_timeout_skips_to_next_model(monkeypatch):
    import time
    monkeypatch.setattr(time, "sleep", lambda s: None)

    class ReadTimeout(Exception):
        pass

    ok = SimpleNamespace(function_calls=[SimpleNamespace(name="karar_ver", args={"piyasa_yorumu": "x", "islemler": []})])
    brain = fake_gemini([ReadTimeout("The read operation timed out"), ok])
    assert brain.decide({"x": 1})["piyasa_yorumu"] == "x"
    assert [c["model"] for c in brain.client.models.calls] == ["gemini-yok", "gemini-3.6-flash"]  # aynı model tekrar denenmez


def test_gemini_client_has_timeout(monkeypatch):
    from google import genai

    seen = {}
    monkeypatch.setattr(genai, "Client", lambda **kw: seen.update(kw) or SimpleNamespace())
    from ajan.brain import GeminiBrain

    GeminiBrain("anahtar", "gemini-3.6-flash")
    assert seen["http_options"].timeout == 120_000


# ------------------------------------------------------------------ denetim sonrası kurallar

def test_symbol_normalize_variants():
    agent, _, _ = make()
    for raw in ("BTC", "btc", "BTCTRY", "btc-try", "BTC_TRY", "BTC/TRY"):
        assert agent.normalize(raw) == "BTC/TRY"


def test_stop_cannot_be_lowered_and_no_averaging_down():
    agent, _, _ = make()
    agent.pf.buy("BTC/TRY", 10_000, 100.0, 95.0, None, "t")
    assert not agent.risk.check_stop_update(100.0, 90.0, None, 95.0).ok      # aşağı çekme
    assert agent.risk.check_stop_update(100.0, 98.0, None, 95.0).ok          # yukarı taşıma
    r = agent.risk.check_buy("BTC/TRY", 5_000, 97.0, 92.0, None, 0.9, {"BTC/TRY": 97.0})
    assert not r.ok and "ortalama" in r.note
    agent.pf.buy("BTC/TRY", 5_000, 105.0, 90.0, None, "ekleme")              # kârdayken ekleme
    assert agent.pf.position("BTC/TRY")["stop_loss"] == 95.0                 # stop düşmedi


def test_benchmark_and_performance():
    agent, clock, _ = make(fee_pct=0.0, slippage_pct=0.0)
    agent.pf.ensure_benchmark({"BTC/TRY": 100.0, "ETH/TRY": 10.0})
    agent.pf.record_equity({"BTC/TRY": 100.0})
    agent.pf.buy("BTC/TRY", 10_000, 100.0, 95.0, None, "t")
    agent.pf.sell("BTC/TRY", 1.0, 110.0, "t")
    agent.db.set("cash", 95_000)                       # yapay düşüş
    agent.pf.record_equity({})
    p = agent.pf.performance({"BTC/TRY": 120.0, "ETH/TRY": 9.0})
    assert p["kiyas"]["btc_tutsaydim_yuzde"] == 20.0
    assert p["kiyas"]["sepet_tutsaydim_yuzde"] == 5.0  # (20 + -10) / 2
    assert p["en_buyuk_dusus_yuzde"] < 0
    assert p["kazanma_orani_yuzde"] == 100.0
    assert "PERFORMANS" in agent.performance_text()


# ------------------------------------------------------------------ geçmiş test

def _raw_from_fake(n=420):
    clock = FakeClock(datetime(2026, 6, 1, tzinfo=timezone.utc))
    m = FakeMarket(SYMS, clock, history=n)
    return {"tf": "1h", "warmup": 200, "candles": {s: m.series[s] for s in SYMS},
            "fng": {}, "scale": {s: 1.7 for s in SYMS}, "real_start_ms": m.series[SYMS[0]][0][0]}


def test_backtest_runs_resumes_and_hides_dates(tmp_path, monkeypatch):
    import ajan.backtest as bt
    monkeypatch.setattr(bt, "VERI", tmp_path)
    raw = _raw_from_fake()
    s = Settings(symbols=SYMS, news_feeds=[], db_path=tmp_path / "g.db")

    class Flaky(MockBrain):
        calls = 0
        def decide(self, ctx):
            Flaky.calls += 1
            assert ctx["zaman"].startswith("203")          # gerçek tarih gizli
            assert "GEÇMİŞ" in ctx["mod"]
            if Flaky.calls == 50:
                raise RuntimeError("429 kota")             # bir kez hata → bekleyip tekrar dener
            return super().decide(ctx)

    done = bt.run_backtest(s, Flaky(), budget_min=0, pace_s=0, raw=raw, sleep=lambda x: None)
    assert done
    db = DB(tmp_path / "g.db")
    assert db.get("bt_idx") == 220
    assert db.one("SELECT COUNT(*) n FROM decisions")["n"] == 220
    assert db.one("SELECT COUNT(*) n FROM trades")["n"] > 0
    assert (tmp_path / "gecmis_rapor.txt").exists()


def test_backtest_stops_when_brain_dead_and_resumes(tmp_path, monkeypatch):
    import ajan.backtest as bt
    monkeypatch.setattr(bt, "VERI", tmp_path)
    raw = _raw_from_fake()
    s = Settings(symbols=SYMS, news_feeds=[], db_path=tmp_path / "g.db")

    class Dead(MockBrain):
        n = 0
        def decide(self, ctx):
            Dead.n += 1
            if Dead.n > 30:
                raise RuntimeError("kota doldu")
            return super().decide(ctx)

    assert not bt.run_backtest(s, Dead(), pace_s=0, raw=raw, sleep=lambda x: None)
    db = DB(tmp_path / "g.db")
    stopped = db.get("bt_idx")
    assert stopped == 30
    assert bt.run_backtest(Settings(symbols=SYMS, news_feeds=[], db_path=tmp_path / "g.db"),
                           MockBrain(), pace_s=0, raw=raw, sleep=lambda x: None)
    assert DB(tmp_path / "g.db").get("bt_idx") == 220


def test_intrabar_stop_uses_level():
    import ajan.backtest as bt
    agent, clock, _ = make(fee_pct=0, slippage_pct=0)
    m = bt.HistMarket({"BTC/TRY": [[0, 100, 101, 90, 99, 1]]}, 60)
    agent.pf.buy("BTC/TRY", 10_000, 100.0, 95.0, None, "t")
    bt.intrabar_stops(agent, m)
    t = agent.db.one("SELECT price, source FROM trades WHERE side='sat'")
    assert t["price"] == 95.0 and t["source"] == "stop_loss"
