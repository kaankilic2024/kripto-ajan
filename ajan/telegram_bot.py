"""Telegram bağlantısı: bildirim gönderir, komutları ve sohbeti dinler.

Ek kütüphane gerektirmez; Telegram Bot API'sine doğrudan istek atar.
Güvenlik: sadece .env'deki TELEGRAM_CHAT_ID'den gelen mesajlara cevap verir.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable

import requests

from .db import DB

log = logging.getLogger(__name__)

YARDIM = """🤖 Kripto Ajan komutları
/durum – portföy ve açık pozisyonlar
/islemler – son işlemler ve başarı oranı
/dersler – öğrendiğim dersler
/talimatlar – senin kalıcı talimatların
/unut <id> – talimatı sil
/notlar – kendime aldığım notlar
/haberler – son haberler
/takip – takip listesi
/ekle <coin> – takibe ekle (örn: /ekle DOGE)
/cikar <coin> – takipten çıkar
/tara – tüm listeyi şimdi tara, aday seç
/calistir – şimdi analiz yap
/rapor – gün sonu raporunu şimdi yaz
/dur – yeni işlemleri durdur
/devam – yeniden başlat
/sifirla EVET – sanal parayı başa al (dersler kalır)

📈 BIST ajanı için mesajın başına "bist" yaz:
bist /durum, bist /tara, bist ASELS'i neden aldın?

Komut dışında ne yazarsan sohbet olarak cevaplarım.
Örn: "BTC'yi neden sattın?" ya da "bundan sonra hafta sonu işlem yapma" """


class Telegram:
    def __init__(self, token: str, chat_id: str, db: DB):
        self.token = token
        self.chat_id = str(chat_id or "").strip()
        self.db = db

    @property
    def enabled(self) -> bool:
        return bool(self.token)

    def _call(self, method: str, http_timeout: int = 20, **params) -> dict:
        r = requests.post(f"https://api.telegram.org/bot{self.token}/{method}", json=params, timeout=http_timeout)
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(data.get("description", "Telegram hatası"))
        return data

    def send(self, text: str, chat_id: str | None = None) -> None:
        target = chat_id or self.chat_id
        if not self.enabled or not target:
            log.info("[TELEGRAM KAPALI] %s", text)
            return
        for i in range(0, len(text), 3900):  # Telegram sınırı ~4096 karakter
            try:
                self._call("sendMessage", chat_id=target, text=text[i:i + 3900], disable_web_page_preview=True)
            except Exception as e:
                log.warning("Telegram mesajı gönderilemedi: %s", e)

    def process_pending(self, handler: Callable[[str], str]) -> int:
        """Birikmiş mesajları bir kez okuyup cevaplar (sürekli çalışmayan kurulumlar için)."""
        offset = self.db.get("tg_offset", 0)
        try:
            data = self._call("getUpdates", offset=offset, timeout=0, allowed_updates=["message"])
        except Exception as e:
            log.warning("Telegram okunamadı: %s", e)
            return 0
        n = 0
        for upd in data.get("result", []):
            self.db.set("tg_offset", upd["update_id"] + 1)
            msg = upd.get("message") or {}
            text = (msg.get("text") or "").strip()
            if text and str(msg.get("chat", {}).get("id", "")) == self.chat_id:
                try:
                    reply = handler(text)
                except Exception as e:
                    reply = f"⚠️ Hata: {e}"
                if reply:
                    self.send(reply)
                n += 1
        return n

    def poll_forever(self, handler: Callable[[str], str], stop: threading.Event) -> None:
        """Mesajları dinler. Her mesaj için handler(metin) -> cevap çağrılır."""
        offset = self.db.get("tg_offset", 0)
        log.info("Telegram dinleniyor...")
        while not stop.is_set():
            try:
                # timeout=30: Telegram yeni mesaj gelene kadar 30 sn bekletir (long polling)
                data = self._call("getUpdates", http_timeout=40, offset=offset, timeout=30,
                                  allowed_updates=["message"])
            except Exception as e:
                log.warning("Telegram bağlantı sorunu: %s", e)
                time.sleep(10)
                continue
            for upd in data.get("result", []):
                offset = upd["update_id"] + 1
                self.db.set("tg_offset", offset)
                msg = upd.get("message") or {}
                text = (msg.get("text") or "").strip()
                chat = str(msg.get("chat", {}).get("id", ""))
                if not text or not chat:
                    continue
                if not self.chat_id:
                    self.send(f"Merhaba! Senin chat ID'n: {chat}\n.env dosyasında TELEGRAM_CHAT_ID={chat} yap ve ajanı yeniden başlat.", chat)
                    continue
                if chat != self.chat_id:
                    log.warning("Yetkisiz kişiden mesaj (chat %s) yok sayıldı", chat)
                    continue
                try:
                    reply = handler(text)
                except Exception as e:
                    log.exception("Mesaj işlenemedi")
                    reply = f"⚠️ Hata: {e}"
                if reply:
                    self.send(reply)


def make_handler(agent) -> Callable[[str], str]:
    """Telegram mesajlarını ajan fonksiyonlarına yönlendirir."""

    def handle(text: str) -> str:
        if not text.startswith("/"):
            return agent.chat(text)
        parts = text.split(maxsplit=1)
        cmd = parts[0].lower().split("@")[0]
        arg = parts[1].strip() if len(parts) > 1 else ""
        if cmd in ("/start", "/yardim", "/help"):
            return YARDIM
        if cmd == "/durum":
            return agent.status_text()
        if cmd == "/islemler":
            return agent.trades_text(12)
        if cmd == "/dersler":
            return agent.lessons_text()
        if cmd == "/talimatlar":
            return agent.instructions_text()
        if cmd == "/unut":
            if not arg.isdigit():
                return "Kullanım: /unut <id>  (id'leri /talimatlar ile görebilirsin)"
            return "Talimat silindi." if agent.mem.remove_instruction(int(arg)) else "Bu id'de talimat yok."
        if cmd == "/notlar":
            return agent.notes_text()
        if cmd == "/haberler":
            return agent.news_text()
        if cmd == "/takip":
            return "👀 Takip listesi: " + ", ".join(agent.mem.watchlist())
        if cmd == "/ekle":
            return agent.add_watch(arg) if arg else "Kullanım: /ekle DOGE"
        if cmd == "/cikar":
            return agent.remove_watch(arg) if arg else "Kullanım: /cikar DOGE"
        if cmd == "/tara":
            if not hasattr(agent.market, "universe"):
                return "Bu piyasada tarama desteklenmiyor."
            agent.daily_scan(agent.db.get("research_brief", {}).get("brief"))
            return ""
        if cmd == "/calistir":
            return "🔄 Analiz sonucu:\n" + agent.run_cycle()
        if cmd == "/rapor":
            agent.daily_report()
            return ""
        if cmd == "/dur":
            agent.set_paused(True)
            return "⏸ Yeni işlemler durduruldu. Stop-loss'lar çalışmaya devam ediyor. /devam ile açılır."
        if cmd == "/devam":
            agent.set_paused(False)
            return "▶️ Ajan yeniden aktif."
        if cmd == "/sifirla":
            if arg.upper() != "EVET":
                return "Sanal para başa alınacak, açık pozisyonlar silinecek. Dersler ve talimatlar KALIR.\nOnaylıyorsan: /sifirla EVET"
            agent.pf.reset()
            return "♻️ Sanal portföy sıfırlandı."
        return "Bu komutu tanımıyorum. /yardim yazabilirsin."

    return handle


def make_router(handlers: dict[str, Callable[[str], str]], default: str) -> Callable[[str], str]:
    """Birden çok ajanı tek Telegram botundan yönetmek için: mesaj 'bist ...' ile başlıyorsa
    BIST ajanına, değilse varsayılan (kripto) ajana gider."""

    def route(text: str) -> str:
        t = text.strip()
        low = t.lower()
        for name, h in handlers.items():
            if name == default:
                continue
            for prefix in (f"/{name}", name):
                if low == prefix or low.startswith(prefix + " ") or low.startswith(prefix + ":"):
                    rest = t[len(prefix):].lstrip(" :").strip()
                    return h(rest or "/durum")
        return handlers[default](t)

    return route
