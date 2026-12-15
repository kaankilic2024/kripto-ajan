"""Kripto Ajan'ı başlatma.

  python -m ajan            → canlı çalışma: gerçek fiyatlar, SANAL para, 7/24
  python -m ajan --demo     → internetsiz deneme: sahte piyasada 1 haftalık simülasyon (birkaç saniye)
  python -m ajan --tek      → gerçek fiyatlarla tek bir analiz döngüsü yapıp çıkar
  python -m ajan --kontrol  → ayarları ve bağlantıları (borsa, haber, yapay zekâ, Telegram) test eder
"""
from __future__ import annotations

import argparse
import logging
import random
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler

from .agent import Agent
from .brain import MockBrain, make_brain
from .config import PROJE_KOKU, Clock, Settings, load_settings
from .db import DB
from .market import FakeMarket, Market
from .news import FakeNews, News
from .telegram_bot import Telegram, make_handler

log = logging.getLogger("ajan")


def setup_logging(settings: Settings, verbose: bool = False) -> None:
    # Windows konsolunda Türkçe karakter ve emoji sorunu olmasın
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    settings.log_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    file_h = RotatingFileHandler(settings.log_dir / "ajan.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    file_h.setFormatter(fmt)
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(fmt)
    root = logging.getLogger()
    root.handlers[:] = [file_h, console]
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    for noisy in ("urllib3", "httpx", "httpcore", "anthropic", "ccxt"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


class FakeClock:
    """Demo için hızlandırılmış zaman."""

    def __init__(self, start: datetime):
        self.t = start

    def now(self) -> datetime:
        return self.t

    def advance(self, minutes: float) -> None:
        self.t += timedelta(minutes=minutes)


# ------------------------------------------------------------------ canlı


def build_live(settings: Settings) -> tuple[Agent, Telegram]:
    db = DB(settings.db_path)
    clock = Clock()
    tg = Telegram(settings.telegram_token, settings.telegram_chat_id, db)
    agent = Agent(
        settings, db,
        market=Market(settings.exchange, settings.timeframe),
        news=News(db, settings.news_feeds, clock),
        brain=make_brain(settings),
        clock=clock,
        notify=tg.send,
    )
    return agent, tg


def run_live(settings: Settings) -> None:
    agent, tg = build_live(settings)
    stop = threading.Event()
    if tg.enabled:
        threading.Thread(target=tg.poll_forever, args=(make_handler(agent), stop), daemon=True).start()
    else:
        log.warning("TELEGRAM_BOT_TOKEN boş: bildirimler sadece bu pencereye/loga yazılacak.")
    if agent.brain.name == "mock":
        log.warning("ANTHROPIC_API_KEY boş: DENEME BEYNİ ile çalışılıyor (basit kurallar, yapay zekâ yok).")

    tg.send(f"🚀 Ajan başladı\nBeyin: {agent.brain.name} | Borsa: {settings.exchange}\n"
            f"Takip: {', '.join(agent.tracked())}\nHer {settings.cycle_minutes} dk'da analiz. Komutlar: /yardim")
    log.info("Ajan çalışıyor. Durdurmak için Ctrl+C.")

    next_cycle = 0.0
    next_check = time.time() + settings.price_check_minutes * 60
    try:
        while True:
            now = time.time()
            if now >= next_cycle:
                try:
                    log.info("Döngü sonucu:\n%s", agent.run_cycle())
                except Exception:
                    log.exception("Döngü hatası")
                next_cycle = now + settings.cycle_minutes * 60
                next_check = now + settings.price_check_minutes * 60
            elif now >= next_check:
                try:
                    agent.price_check()
                except Exception:
                    log.exception("Fiyat kontrolü hatası")
                next_check = now + settings.price_check_minutes * 60
            try:
                agent.maybe_daily_report()
            except Exception:
                log.exception("Rapor hatası")
            time.sleep(15)
    except KeyboardInterrupt:
        stop.set()
        tg.send("⏹ Ajan kapatıldı.")
        log.info("Kapatıldı.")


def run_task(settings: Settings) -> None:
    """Zamanlanmış tek çalışma: döngü + (saati geldiyse) gün sonu raporu + bekleyen Telegram mesajları."""
    agent, tg = build_live(settings)
    print(agent.run_cycle())
    agent.maybe_daily_report()
    if tg.enabled and tg.chat_id:
        tg.process_pending(make_handler(agent))
    agent.db.conn.execute("VACUUM")
    print()
    print(agent.performance_text())


def run_once(settings: Settings) -> None:
    agent, _ = build_live(settings)
    print(agent.run_cycle())
    print()
    print(agent.status_text())


# ------------------------------------------------------------------ demo


def run_demo(settings: Settings, cycles: int, use_claude: bool) -> None:
    start = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0) - timedelta(hours=cycles)
    clock = FakeClock(start)
    db_path = PROJE_KOKU / "veri" / "demo.db"
    if db_path.exists():
        db_path.unlink()
    db = DB(db_path)
    rng = random.Random(11)
    brain = make_brain(settings) if use_claude else MockBrain()

    def show(text: str) -> None:
        print(f"\n[{clock.now().astimezone(settings.tz):%d.%m %H:%M}] {text}")

    agent = Agent(settings, db, FakeMarket(settings.symbols, clock), FakeNews(db, clock, rng), brain, clock, show)
    print(f"DEMO: sahte piyasada {cycles} saatlik simülasyon, beyin = {brain.name}. Gerçek para/veri yok.")
    for _ in range(cycles):
        clock.advance(60)
        agent.market.step()
        agent.run_cycle()
        agent.maybe_daily_report()

    print("\n" + "=" * 60 + "\nDEMO SONUCU\n" + "=" * 60)
    print(agent.performance_text())
    print()
    print(agent.status_text())
    print()
    print(agent.trades_text(15))
    print()
    print(agent.lessons_text())
    print(f"\n(Demo verisi: {db_path})")


# ------------------------------------------------------------------ kontrol


def run_check(settings: Settings) -> None:
    ok = "✅"
    bad = "❌"
    print(f"Borsa: {settings.exchange} | Takip: {', '.join(settings.symbols)} | Beyin: {settings.brain}")

    try:
        m = Market(settings.exchange, settings.timeframe)
        t = m.ticker(settings.symbols[0])
        print(f"{ok} Piyasa verisi: {settings.symbols[0]} = {t['price']}")
        c = m.candles(settings.symbols[0], 60)
        print(f"{ok} Mum verisi: {len(c)} mum alındı")
        missing = [s for s in settings.symbols if not m.has_symbol(s)]
        if missing:
            print(f"{bad} Borsada bulunamayan pariteler: {', '.join(missing)} (SYMBOLS ayarını düzelt)")
    except Exception as e:
        print(f"{bad} Piyasa verisi alınamadı: {e}")

    import feedparser
    import requests

    for url in settings.news_feeds:
        try:
            r = requests.get(url, timeout=15, headers={"User-Agent": "Mozilla/5.0"})
            n = len(feedparser.parse(r.content).entries)
            print(f"{ok if n else bad} Haber: {url} → {n} haber")
        except Exception as e:
            print(f"{bad} Haber: {url} → {e}")

    fg = News(DB(":memory:"), [], Clock()).fear_greed()
    print(f"{ok if fg else bad} Korku/Açgözlülük endeksi: {fg}")

    if settings.anthropic_api_key:
        try:
            import anthropic

            client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
            resp = client.messages.create(model=settings.model, max_tokens=30,
                                          messages=[{"role": "user", "content": "Tek kelimeyle merhaba de."}])
            print(f"{ok} Yapay zekâ ({settings.model}): {resp.content[0].text.strip()}")
        except Exception as e:
            print(f"{bad} Yapay zekâ bağlantısı: {e}")
    elif not settings.gemini_api_key:
        print(f"{bad} Yapay zekâ anahtarı yok → deneme beyni kullanılacak")

    if settings.gemini_api_key:
        try:
            from .brain import GeminiBrain

            g = GeminiBrain(settings.gemini_api_key, settings.gemini_model)
            out = g._tool_call("Kısa cevap ver.", "Merhaba de.", {
                "name": "cevap", "description": "Cevabı kaydet",
                "input_schema": {"type": "object", "properties": {"metin": {"type": "string"}}, "required": ["metin"]}})
            print(f"{ok} Gemini ({settings.gemini_model}): {out.get('metin')}")
        except Exception as e:
            print(f"{bad} Gemini bağlantısı: {str(e)[:300]}")

    if settings.telegram_token:
        try:
            tg = Telegram(settings.telegram_token, settings.telegram_chat_id, DB(":memory:"))
            me = tg._call("getMe")["result"]
            print(f"{ok} Telegram botu: @{me['username']}")
            if settings.telegram_chat_id:
                tg.send("✅ Kripto Ajan bağlantı testi başarılı.")
                print(f"{ok} Test mesajı gönderildi (chat {settings.telegram_chat_id})")
            else:
                print(f"{bad} TELEGRAM_CHAT_ID boş → ajanı başlat, bota mesaj at, sana ID'ni söyleyecek")
        except Exception as e:
            print(f"{bad} Telegram: {e}")
    else:
        print(f"{bad} TELEGRAM_BOT_TOKEN boş → bildirimler sadece ekrana yazılır")


def main() -> None:
    p = argparse.ArgumentParser(prog="ajan", description="Hafızalı, ders çıkaran kripto yapay zekâ ajanı (sanal para)")
    p.add_argument("--demo", action="store_true", help="internetsiz sahte piyasa simülasyonu")
    p.add_argument("--saat", type=int, default=168, help="demo süresi (saat), varsayılan 168 = 1 hafta")
    p.add_argument("--claude", "--ai", dest="claude", action="store_true",
                   help="demoda gerçek yapay zekâyı kullan (.env'deki beyin: claude/gemini)")
    p.add_argument("--tek", action="store_true", help="tek döngü çalıştır ve çık")
    p.add_argument("--kontrol", action="store_true", help="bağlantıları test et")
    p.add_argument("--performans", action="store_true", help="performans raporu ve son işlemler")
    p.add_argument("--gorev", action="store_true", help="tek görev (GitHub Actions gibi zamanlanmış çalışma için)")
    p.add_argument("--gecmis", action="store_true", help="geçmiş veriyle test (kaldığı yerden devam eder)")
    p.add_argument("--gun", type=int, default=90, help="geçmiş test: kaç günlük veri (varsayılan 90)")
    p.add_argument("--aralik", default="4h", choices=["1h", "4h", "1d"], help="geçmiş test: mum aralığı")
    p.add_argument("--sure-dk", type=float, default=0, help="geçmiş test: en fazla kaç dakika çalışsın")
    p.add_argument("--sifirdan", action="store_true", help="geçmiş testi baştan başlat")
    p.add_argument("-v", "--detay", action="store_true", help="ayrıntılı log")
    args = p.parse_args()

    settings = load_settings()
    if args.demo:
        settings.db_path = PROJE_KOKU / "veri" / "demo.db"
    setup_logging(settings, args.detay)
    if args.demo:
        logging.getLogger().setLevel(logging.WARNING)  # demo çıktısı sade olsun
        run_demo(settings, args.saat, args.claude)
    elif args.kontrol:
        run_check(settings)
    elif args.performans:
        agent, _ = build_live(settings)
        print(agent.performance_text())
        print()
        print(agent.status_text())
        print()
        print(agent.trades_text(15))
        print()
        print(agent.lessons_text())
    elif args.gecmis:
        from .backtest import run_backtest

        settings.db_path = PROJE_KOKU / "veri" / "gecmis.db"
        logging.getLogger().setLevel(logging.WARNING)
        run_backtest(settings, make_brain(settings), args.gun, args.aralik, args.sure_dk, args.sifirdan)
    elif args.gorev:
        run_task(settings)
    elif args.tek:
        run_once(settings)
    else:
        run_live(settings)


if __name__ == "__main__":
    main()
