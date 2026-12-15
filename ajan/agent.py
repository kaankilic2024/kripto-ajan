"""Ajanın ana mantığı: her döngüde gör → hatırla → düşün → işlem yap → kaydet → ders çıkar."""
from __future__ import annotations

import json
import logging
import threading
from datetime import timedelta
from typing import Any, Callable

from .config import Settings, iso, local_str, parse_iso
from .db import DB
from .market import price_round
from .memory import Memory
from .portfolio import PaperPortfolio
from .risk import RiskManager
from .tarayici import scan as tara

log = logging.getLogger(__name__)


def _num(x: Any) -> float | None:
    try:
        return float(x) if x is not None and x != "" else None
    except (TypeError, ValueError):
        return None


def _fmt(x: float) -> str:
    return f"{x:,.2f}" if abs(x) < 1000 else f"{x:,.0f}"


class Agent:
    def __init__(self, settings: Settings, db: DB, market, news, brain, clock,
                 notify: Callable[[str], None] | None = None):
        self.s = settings
        self.db = db
        self.market = market
        self.news = news
        self.brain = brain
        self.clock = clock
        self.notify = notify or (lambda text: None)
        self.mem = Memory(db, clock, settings.tz)
        self.news.tz = settings.tz
        self.pf = PaperPortfolio(db, settings, clock)
        self.risk = RiskManager(settings, self.pf)
        self.lock = threading.RLock()
        self.last_prices: dict[str, float] = {}
        self.extra_context: dict[str, Any] = {}   # örn. geçmiş testte "haber verisi yok" notu
        self.last_decision_ok = False
        self._last_error_notice = None
        if not db.get("watchlist_init"):
            for sym in settings.symbols:
                self.mem.add_watch(sym)
            db.set("watchlist_init", True)

    # ------------------------------------------------------------ yardımcılar
    @property
    def paused(self) -> bool:
        return bool(self.db.get("paused", False))

    def set_paused(self, value: bool) -> None:
        self.db.set("paused", value)

    def normalize(self, symbol: str) -> str:
        if hasattr(self.market, "normalize"):
            return self.market.normalize(symbol)
        s = (symbol or "").upper().replace("-", "/").replace("_", "/").replace(" ", "").strip()
        if "/" in s:
            return s
        q = self.s.quote
        if s.endswith(q) and len(s) > len(q):
            return f"{s[:-len(q)]}/{q}"
        return f"{s}/{q}"

    def tracked(self) -> list[str]:
        syms = self.mem.watchlist()
        for s in self.pf.positions():
            if s not in syms:
                syms.append(s)
        return syms

    def _error(self, where: str, e: Exception) -> None:
        log.exception("%s sırasında hata: %s", where, e)
        now = self.clock.now()
        if not self._last_error_notice or now - self._last_error_notice > timedelta(hours=1):
            self._last_error_notice = now
            self.notify(f"⚠️ {where} sırasında hata: {str(e)[:300]}")

    def _fresh_prices(self) -> dict[str, float]:
        syms = self.tracked()
        if self.s.kiyas_sembol not in syms:
            syms.append(self.s.kiyas_sembol)  # "endeksi tutsaydım" kıyası için
        try:
            p = self.market.prices(syms)
            self.last_prices.update(p)
        except Exception as e:
            log.warning("Fiyatlar alınamadı: %s", e)
        return dict(self.last_prices)

    @property
    def label(self) -> str:
        return "BIST" if self.s.piyasa == "bist" else "Kripto"

    def _is_open(self) -> bool:
        f = getattr(self.market, "is_open", None)
        return True if f is None else bool(f(self.clock.now()))

    def _index(self) -> dict[str, Any] | None:
        f = getattr(self.market, "index_snapshot", None)
        return f() if f else None

    def _tradable(self, symbol: str) -> bool:
        f = getattr(self.market, "tradable", None)
        return True if f is None else bool(f(symbol))

    def _company_news(self, symbols: list[str], limit: int = 4) -> dict[str, list[str]]:
        """Her sembolün kendi haberleri (önbellekli). Haber kaynağı desteklemiyorsa boş."""
        if not hasattr(self.news, "company_news"):
            return {}
        out = {}
        for sym in symbols[:12]:
            q = self.market.news_query(sym) if hasattr(self.market, "news_query") else f"{sym.split('/')[0]} kripto"
            try:
                hs = self.news.company_news(sym, q, limit=limit)
            except Exception as e:
                log.info("%s haberleri alınamadı: %s", sym, e)
                continue
            if hs:
                out[sym] = [f"{h['baslik']} ({h['kaynak']}, {h['zaman']})" for h in hs]
        return out

    # ------------------------------------------------------------ ana döngü
    def run_cycle(self) -> str:
        """Tam döngü: veri topla, yapay zekâya sor, işlemleri uygula. Özet metin döner."""
        with self.lock:
            is_open = self._is_open()
            scan_due = self.scan_due()

            # 1) Haberler (piyasa kapalıyken de: sabah taraması haberleri kullanır)
            new_count = 0
            try:
                new_count = self.news.refresh()
            except Exception as e:
                log.warning("Haberler yenilenemedi: %s", e)
            headlines = self.news.recent(hours=24, limit=20)
            brief = None
            if is_open or scan_due:
                brief = self._research(headlines, new_count, self.tracked())

            # 2) Günlük tarama: tüm listeden aday seç, takip listesini güncelle
            if scan_due:
                try:
                    self.daily_scan(brief)
                except Exception as e:
                    self._error("Günlük tarama", e)

            if not is_open:
                self.reflect_pending()
                return f"{self.label}: piyasa kapalı (seans dışı ya da tatil). Sadece haber/tarama yapıldı."

            symbols = self.tracked()
            snapshots: dict[str, dict] = {}
            for s in symbols:
                try:
                    snapshots[s] = self.market.snapshot(s)
                except Exception as e:
                    log.warning("%s verisi alınamadı: %s", s, e)
            prices = {s: snap["fiyat"] for s, snap in snapshots.items() if snap.get("fiyat")}
            if not prices:
                self._error("Piyasa verisi alma", RuntimeError("Hiçbir sembolün fiyatı alınamadı (internet/borsa?)"))
                return "Fiyat alınamadı."
            index = self._index()
            if index and index.get("fiyat") and self.s.kiyas_sembol not in prices:
                prices[self.s.kiyas_sembol] = index["fiyat"]
            self.last_prices.update(prices)
            self.pf.ensure_benchmark(prices)
            self.pf.update_extremes(prices)

            # 3) Stop-loss / kâr-al kontrolü (yapay zekâdan bağımsız)
            lines = self._execute_stops(prices, snapshots)
            fg = self.news.fear_greed()

            if self.paused:
                self.pf.record_equity(prices)
                self.reflect_pending()
                return "Ajan durdurulmuş; sadece stop kontrolü yapıldı."

            # 4) Düşün
            context = self._decision_context(snapshots, prices, headlines, fg, brief, index)
            try:
                self.last_decision_ok = False
                decision = self.brain.decide(context)
                self.last_decision_ok = True
            except Exception as e:
                self._error("Karar verme", e)
                self.pf.record_equity(prices)
                return "Karar verilemedi."

            compact = {"piyasa": snapshots, "korku_acgozluluk": fg, "haberler": [h["baslik"] for h in headlines[:10]]}
            decision_id = self.db.execute(
                "INSERT INTO decisions(ts, market_view, actions_json, context_json) VALUES(?,?,?,?)",
                (iso(self.clock.now()), decision.get("piyasa_yorumu", ""),
                 json.dumps(decision.get("islemler", []), ensure_ascii=False),
                 json.dumps(compact, ensure_ascii=False, default=str)),
            )

            # 5) Uygula
            results = self._execute_decision(decision, prices, snapshots, fg, headlines, decision_id)
            self.db.execute("UPDATE decisions SET results_json=? WHERE id=?",
                            (json.dumps(results, ensure_ascii=False, default=str), decision_id))
            for n in decision.get("kendime_notlar") or []:
                if isinstance(n, dict) and n.get("not"):
                    self.mem.add_note(n["not"], _num(n.get("gecerlilik_saat")) or 24)
            used = set()
            for a in decision.get("islemler") or []:
                for i in a.get("uygulanan_dersler") or []:
                    try:
                        used.add(int(float(i)))
                    except (TypeError, ValueError):
                        pass
            self.mem.mark_used(list(used))

            eq = self.pf.record_equity(prices)
            done = [r["mesaj"] for r in results if r["durum"] == "yapildi"]
            skipped = [r["mesaj"] for r in results if r["durum"] != "yapildi"]
            for m in skipped:
                log.info(m)
            should_notify = bool(lines or done)
            lines += done + skipped

            # 6) Kapanan işlemlerden ders çıkar
            self.reflect_pending()

            if should_notify:
                self.notify("🤖 " + decision.get("piyasa_yorumu", "")[:600] + "\n\n" + "\n".join(lines)
                            + f"\n\n💼 Toplam varlık: {_fmt(eq)}")
            return (decision.get("piyasa_yorumu", "") + "\n" + ("\n".join(lines) or "İşlem yok, bekleniyor.")
                    + f"\nToplam varlık: {_fmt(eq)}")

    def price_check(self) -> None:
        """Hafif kontrol: sadece açık pozisyonların stop/kâr-al seviyeleri. Yapay zekâ çağırmaz."""
        with self.lock:
            open_syms = list(self.pf.positions())
            if not open_syms or not self._is_open():
                return
            try:
                prices = self.market.prices(open_syms)
            except Exception as e:
                log.warning("Fiyat kontrolü yapılamadı: %s", e)
                return
            self.last_prices.update(prices)
            self.pf.update_extremes(prices)
            lines = self._execute_stops(prices, {})
            if lines:
                self.notify("\n".join(lines) + f"\n💼 Toplam varlık: {_fmt(self.pf.equity(self.last_prices))}")
                self.reflect_pending()

    # ------------------------------------------------------------ bağlam
    def _research(self, headlines, new_count: int, symbols: list[str]) -> dict[str, Any] | None:
        """Araştırmacı: yeni haber geldiyse ucuz modelle özetletir, yoksa son özeti kullanır."""
        saved = self.db.get("research_brief")
        fresh = saved and (self.clock.now() - parse_iso(saved["ts"])).total_seconds() < 6 * 3600
        if not headlines:
            return None
        if new_count == 0 and fresh:
            return saved["brief"]
        try:
            evren = self.market.universe_text() if hasattr(self.market, "universe_text") else None
            brief = (self.brain.research(headlines, symbols, evren) if evren
                     else self.brain.research(headlines, symbols))
            self.db.set("research_brief", {"ts": iso(self.clock.now()), "brief": brief})
            return brief
        except Exception as e:
            log.warning("Haber analizi yapılamadı, ham başlıklar kullanılacak: %s", e)
            return saved["brief"] if fresh else None

    def _decision_context(self, snapshots, prices, headlines, fg, brief=None, index=None) -> dict[str, Any]:
        local = self.clock.now().astimezone(self.s.tz)
        scan = self.db.get("tarama") or {}
        ctx = self.extra_context | {
            "zaman": local.strftime("%Y-%m-%d %H:%M (%A)"),
            "mod": self.extra_context.get("mod", "SANAL PARA - gerçek para yok"),
            "piyasa_turu": "Borsa İstanbul hisseleri (TL)" if self.s.piyasa == "bist" else "kripto (TRY pariteleri)",
            "portfoy": self.pf.summary(prices),
            "piyasa": snapshots,
            "mum_araligi": self.s.timeframe,
        }
        if index:
            ctx["endeks"] = {"BIST100": index}
        if fg:
            ctx["korku_acgozluluk"] = fg
        if scan.get("tarih") == local.date().isoformat():
            ctx["tarama"] = {"yorum": scan.get("yorum"), "secilenler": scan.get("secilenler")}
        ctx["sirket_haberleri"] = self._company_news(list(snapshots))
        return ctx | {
            # Araştırmacı çalıştıysa onun özeti + son 5 başlık; çalışmadıysa tüm başlıklar
            "haber_analizi": brief,
            "haberler_24s": headlines[:5] if brief else headlines,
            "derslerim": self.mem.lessons_for(list(snapshots), limit=15),
            "kullanici_talimatlari": self.mem.instructions(),
            "kendime_notlarim": self.mem.notes(),
            "son_kararlarim": self.mem.recent_decisions(3),
            "son_islemler": self._recent_trades(8),
            "risk_kurallari": self.risk.limits(),
        }

    def _recent_trades(self, n: int, since: str | None = None) -> list[dict[str, Any]]:
        if since:
            rows = self.db.query("SELECT * FROM trades WHERE ts >= ? ORDER BY id DESC LIMIT ?", (since, n))
        else:
            rows = self.db.query("SELECT * FROM trades ORDER BY id DESC LIMIT ?", (n,))
        return [{
            "zaman": local_str(r["ts"], self.s.tz), "sembol": r["symbol"], "islem": r["side"], "fiyat": price_round(r["price"]),
            "tutar": round(r["amount"], 2),
            "kar_zarar_yuzde": round(r["pnl_pct"], 2) if r["pnl_pct"] is not None else None,
            "kaynak": r["source"], "gerekce": (r["reason"] or "")[:200],
        } for r in rows]

    def _point_context(self, sym, snapshots, fg, headlines, view="") -> dict[str, Any]:
        """Alım/satım anının fotoğrafı: ders çıkarırken 'o an ne görüyordum' sorusuna cevap."""
        return {
            "zaman": iso(self.clock.now()),
            "gostergeler": snapshots.get(sym, {}),
            "korku_acgozluluk": fg,
            "haber_basliklari": [h["baslik"] for h in (headlines or [])[:8]],
            "piyasa_yorumu": view,
        }

    # ------------------------------------------------------------ uygulama
    def _execute_stops(self, prices, snapshots) -> list[str]:
        lines = []
        for sym, src, desc in self.pf.triggered_stops(prices):
            try:
                t = self.pf.sell(sym, 1.0, prices[sym], desc, src, None, self._point_context(sym, snapshots, None, None))
                icon = "🛑" if src == "stop_loss" else "🎯"
                lines.append(f"{icon} {sym} {src.replace('_', '-')} ile kapandı: "
                             f"K/Z %{t.get('total_pnl_pct', t['pnl_pct']):.2f} ({_fmt(t.get('total_pnl', t['pnl']))})")
            except Exception as e:
                self._error(f"{sym} stop satışı", e)
        return lines

    def _execute_decision(self, decision, prices, snapshots, fg, headlines, decision_id) -> list[dict[str, Any]]:
        results = []
        view = decision.get("piyasa_yorumu", "")
        for a in decision.get("islemler") or []:
            sym = self.normalize(a.get("sembol", ""))
            action = (a.get("eylem") or "").lower()
            reason = a.get("gerekce", "")
            conf = _num(a.get("guven")) or 0.0
            price = prices.get(sym)
            res = {"sembol": sym, "eylem": action, "durum": "reddedildi", "mesaj": ""}
            try:
                if not self._tradable(sym):
                    res["mesaj"] = f"⏭ {sym} endekstir, doğrudan alınıp satılamaz"
                elif price is None:
                    res["mesaj"] = f"⏭ {sym} {action}: fiyat yok (takip listesinde mi?)"
                elif action == "al":
                    pct = _num(a.get("oran_yuzde")) or 10.0
                    amount = self.pf.equity(prices) * pct / 100
                    r = self.risk.check_buy(sym, amount, price, _num(a.get("stop_loss")), _num(a.get("kar_al")),
                                            conf, prices, self.paused)
                    if not r.ok:
                        res["mesaj"] = f"⏭ {sym} alımı reddedildi: {r.note}"
                    else:
                        t = self.pf.buy(sym, r.amount, price, r.stop_loss, r.take_profit, reason, "ajan", decision_id,
                                        self._point_context(sym, snapshots, fg, headlines, view))
                        res.update(durum="yapildi", tutar=round(t["amount"], 2), fiyat=price_round(t["price"]),
                                   stop=r.stop_loss, hedef=r.take_profit, risk_notu=r.note)
                        res["mesaj"] = (f"🟢 {sym} ALINDI: {_fmt(t['amount'])} @ {price_round(t['price'])}"
                                        f" | stop {r.stop_loss}" + (f" | hedef {r.take_profit}" if r.take_profit else "")
                                        + f"\n   ↳ {reason[:250]}" + (f"\n   ⚙️ {r.note}" if r.note else ""))
                elif action == "sat":
                    if not self.pf.position(sym):
                        res["mesaj"] = f"⏭ {sym} satışı: pozisyon yok"
                    else:
                        frac = (_num(a.get("oran_yuzde")) or 100.0) / 100
                        t = self.pf.sell(sym, frac, price, reason, "ajan", decision_id,
                                         self._point_context(sym, snapshots, fg, headlines, view))
                        pnl_pct = t.get("total_pnl_pct", t["pnl_pct"])
                        res.update(durum="yapildi", kar_zarar_yuzde=round(pnl_pct, 2), kapandi=t["closed"])
                        res["mesaj"] = (f"🔴 {sym} SATILDI ({'tamamı' if t['closed'] else f'%{frac * 100:.0f}'}) "
                                        f"@ {price_round(t['price'])} | K/Z %{pnl_pct:.2f}\n   ↳ {reason[:250]}")
                elif action == "stop_guncelle":
                    if not self.pf.position(sym):
                        res["mesaj"] = f"⏭ {sym} stop güncelleme: pozisyon yok"
                    else:
                        pos = self.pf.position(sym)
                        r = self.risk.check_stop_update(price, _num(a.get("stop_loss")), _num(a.get("kar_al")),
                                                        pos["stop_loss"])
                        if not r.ok:
                            res["mesaj"] = f"⏭ {sym} stop güncellenemedi: {r.note}"
                        else:
                            self.pf.set_stops(sym, r.stop_loss, r.take_profit)
                            p = self.pf.position(sym)
                            res.update(durum="yapildi")
                            res["mesaj"] = (f"🔧 {sym} stop {price_round(p['stop_loss'])}"
                                            + (f", hedef {price_round(p['take_profit'])}" if p["take_profit"] else "")
                                            + f"\n   ↳ {reason[:200]}")
                else:
                    res["mesaj"] = f"⏭ Bilinmeyen eylem: {action}"
            except Exception as e:
                log.exception("İşlem uygulanamadı")
                res["mesaj"] = f"⚠️ {sym} {action} uygulanamadı: {e}"
            results.append(res)
        return results

    # ------------------------------------------------------------ günlük tarama
    def scan_due(self) -> bool:
        if not self.s.tarama_aktif or not hasattr(self.market, "universe") or not hasattr(self.brain, "screen"):
            return False
        local = self.clock.now().astimezone(self.s.tz)
        if local.hour < self.s.tarama_saati:
            return False
        today = local.date().isoformat()
        last = self.db.get("tarama") or {}
        tries = self.db.get("tarama_deneme") or {}
        if tries.get("tarih") == today and tries.get("n", 0) >= 3:
            return False  # bugün 3 kez denendi, olmadı; yarın tekrar
        return last.get("tarih") != today

    def daily_scan(self, brief: dict[str, Any] | None = None) -> str:
        """Tüm listeyi tarar, yapay zekâya en iyi adayları seçtirir ve takip listesini günceller.

        Kullanıcının kendi eklediği semboller ve açık pozisyonlar listeden asla çıkarılmaz; sadece
        önceki taramaların eklediği ve bugün seçilmeyen semboller çıkarılır."""
        with self.lock:
            local = self.clock.now().astimezone(self.s.tz)
            today = local.date().isoformat()
            tries = self.db.get("tarama_deneme") or {}
            self.db.set("tarama_deneme", {"tarih": today, "n": (tries.get("n", 0) if tries.get("tarih") == today else 0) + 1})
            universe = [self.normalize(x) for x in self.s.tarama_evren] or self.market.universe()
            positions = list(self.pf.positions())
            flagged, flag_notes = [], {}
            for f in (brief or {}).get("firsat_semboller") or []:
                sym = self.normalize(f.get("sembol", ""))
                if sym in universe and sym not in flagged:
                    flagged.append(sym)
                    flag_notes[sym] = f"{f.get('etki', '')}: {f.get('neden', '')}"
            cands = tara(self.market, universe, top=self.s.tarama_aday, min_turnover=self.s.tarama_min_ciro,
                         must_include=positions + flagged)
            if not cands:
                raise RuntimeError("Tarama sonucu boş: fiyat verisi alınamadı")
            for c in cands:
                if c["sembol"] in flag_notes:
                    c["haber_isareti"] = flag_notes[c["sembol"]]
            prices = self._fresh_prices()
            ctx = {
                "tarih": local.strftime("%Y-%m-%d (%A)"),
                "piyasa_turu": "Borsa İstanbul hisseleri" if self.s.piyasa == "bist" else "kripto",
                "endeks": self._index(),
                "adaylar": cands,
                "sirket_haberleri": self._company_news([c["sembol"] for c in cands], limit=3),
                "haber_analizi": brief,
                "portfoy": self.pf.summary(prices),
                "takip_listesi": self.mem.watchlist(),
                "derslerim": self.mem.lessons_for([c["sembol"] for c in cands], limit=10),
                "kullanici_talimatlari": self.mem.instructions(),
            }
            out = self.brain.screen(ctx, self.s.tarama_secim)

            valid = {c["sembol"] for c in cands}
            picks: list[dict[str, Any]] = []
            for p in out.get("secilenler") or []:
                sym = self.normalize(p.get("sembol", ""))
                if sym in valid and sym not in {x["sembol"] for x in picks}:
                    picks.append({"sembol": sym, "neden": p.get("neden", ""), "izleme_plani": p.get("izleme_plani", "")})
            picks = picks[: self.s.tarama_secim]
            chosen = {p["sembol"] for p in picks}

            prev = self.db.get("tarama_eklenenler") or []
            removed = [x for x in prev if x not in chosen and x not in positions]
            for x in removed:
                self.mem.remove_watch(x)
            watch = set(self.mem.watchlist())
            added = [p["sembol"] for p in picks if p["sembol"] not in watch]
            for x in added:
                self.mem.add_watch(x)
            self.db.set("tarama_eklenenler", [x for x in prev if x not in removed] + added)
            self.db.set("tarama", {"tarih": local.date().isoformat(), "yorum": out.get("yorum", ""),
                                   "secilenler": picks, "aday_sayisi": len(cands)})

            lines = [f"🔎 GÜNLÜK TARAMA ({len(universe)} sembol tarandı, {len(cands)} aday)", out.get("yorum", "")]
            for p in picks:
                lines.append(f"\n• {p['sembol']}: {p['neden']}")
                if p["izleme_plani"]:
                    lines.append(f"   ↳ {p['izleme_plani']}")
            if not picks:
                lines.append("\nBugün izlemeye değer aday bulunamadı.")
            if added:
                lines.append(f"\n➕ Takibe eklendi: {', '.join(added)}")
            if removed:
                lines.append(f"➖ Takipten çıktı: {', '.join(removed)}")
            text = "\n".join(x for x in lines if x is not None)
            self.notify(text)
            return text

    # ------------------------------------------------------------ ders çıkarma
    def reflect_pending(self) -> int:
        """Kapanmış ama henüz üzerine düşünülmemiş pozisyonlardan ders çıkarır."""
        done = 0
        for r in self.db.query("SELECT * FROM closed_positions WHERE reflected=0 ORDER BY id"):
            entry = r["entry_price"] or 0
            hours = (parse_iso(r["closed_at"]) - parse_iso(r["opened_at"])).total_seconds() / 3600
            history = self.db.query(
                "SELECT closed_at, pnl_pct, verdict FROM closed_positions WHERE symbol=? AND id<? ORDER BY id DESC LIMIT 5",
                (r["symbol"], r["id"]),
            )
            info = {
                "sembol": r["symbol"],
                "acilis": local_str(r["opened_at"], self.s.tz), "kapanis": local_str(r["closed_at"], self.s.tz),
                "sure_saat": round(hours, 1),
                "giris_maliyeti": price_round(entry), "cikis_fiyati": price_round(r["exit_price"]),
                "kar_zarar_yuzde": round(r["pnl_pct"], 2), "kar_zarar_tutar": round(r["pnl"], 2),
                "alis_tezi": r["thesis"], "cikis_nedeni": r["exit_reason"],
                "acikken_en_yuksek_yuzde": round((r["max_price"] - entry) / entry * 100, 2) if entry and r["max_price"] else None,
                "acikken_en_dusuk_yuzde": round((r["min_price"] - entry) / entry * 100, 2) if entry and r["min_price"] else None,
                "alis_anindaki_durum": json.loads(r["entry_context"] or "{}"),
                "cikis_anindaki_durum": json.loads(r["exit_context"] or "{}"),
                "bu_coinde_onceki_sonuclar": history,
                "mevcut_dersler": self.mem.lessons_for([r["symbol"]], limit=25),
                "komisyon_yuzde": self.s.fee_pct,
            }
            try:
                out = self.brain.reflect(info)
            except Exception as e:
                self._error("Ders çıkarma", e)
                break  # bir sonraki döngüde tekrar denenir
            new_ids = []
            for d in out.get("yeni_dersler") or []:
                if d.get("ders"):
                    new_ids.append(self.mem.add_lesson(d["ders"], d.get("etiketler"), d.get("onem", 3),
                                                       f"pozisyon#{r['id']} {r['symbol']}"))
            self.mem.adjust_lessons(out.get("guclendir") or [], +1)
            self.mem.adjust_lessons(out.get("zayiflat") or [], -1)
            self.db.execute("UPDATE closed_positions SET reflected=1, analysis=?, verdict=? WHERE id=?",
                            (out.get("analiz", ""), out.get("hukum", ""), r["id"]))
            done += 1
            msg = [f"📚 {r['symbol']} işlemi analizi (%{r['pnl_pct']:.2f}, hüküm: {out.get('hukum', '-')})",
                   out.get("analiz", "")]
            for d in out.get("yeni_dersler") or []:
                msg.append(f"➕ Yeni ders: {d.get('ders')}")
            if out.get("guclendir"):
                msg.append(f"💪 Doğrulanan dersler: {out['guclendir']}")
            if out.get("zayiflat"):
                msg.append(f"🔻 Zayıflayan dersler: {out['zayiflat']}")
            self.notify("\n".join(m for m in msg if m))
        return done

    # ------------------------------------------------------------ gün sonu
    def maybe_daily_report(self) -> None:
        local = self.clock.now().astimezone(self.s.tz)
        if local.hour >= self.s.report_hour and not self.db.one(
            "SELECT date FROM journal WHERE date=?", (local.date().isoformat(),)
        ):
            self.daily_report()

    def daily_report(self) -> str:
        with self.lock:
            local = self.clock.now().astimezone(self.s.tz)
            today = local.date().isoformat()
            midnight = self.pf._local_midnight_utc()
            prices = self._fresh_prices()
            context = {
                "tarih": today,
                "portfoy": self.pf.summary(prices),
                "bugunku_islemler": self._recent_trades(100, since=midnight),
                "bugun_kapanan_pozisyonlar": self.db.query(
                    "SELECT symbol, pnl_pct, verdict, analysis FROM closed_positions WHERE closed_at >= ?", (midnight,)),
                "bugunku_dersler": [l["text"] for l in self.mem.lessons() if l["ts"] >= midnight],
                "bugunku_piyasa_yorumlarim": [d["market_view"] for d in self.db.query(
                    "SELECT market_view FROM decisions WHERE ts >= ? ORDER BY id DESC LIMIT 6", (midnight,))],
                "talimatlar": self.mem.instructions(),
                "notlarim": self.mem.notes(),
            }
            try:
                out = self.brain.daily_report(context)
            except Exception as e:
                self._error("Gün sonu raporu", e)
                return "Rapor yazılamadı."
            report = out.get("rapor", "")
            self.db.execute("INSERT OR REPLACE INTO journal(date, report) VALUES(?,?)", (today, report))
            for n in out.get("yarin_notlari") or []:
                self.mem.add_note(n, 30)
            self.notify(f"📒 GÜN SONU RAPORU ({today})\n\n{report}")
            # Ders listesi çok büyüdüyse sadeleştir
            active = self.mem.lessons()
            if len(active) > 30:
                try:
                    slim = self.brain.consolidate(
                        [{"id": l["id"], "ders": l["text"], "onem": l["importance"], "etiketler": l["tags"],
                          "kullanim": l["times_used"]} for l in active])
                    new = [{"text": d["ders"], "tags": d.get("etiketler"), "importance": d.get("onem", 3)}
                           for d in slim.get("dersler", []) if d.get("ders")]
                    if new:
                        self.mem.replace_lessons(new)
                        self.notify(f"🧹 Dersler sadeleştirildi: {len(active)} → {len(new)}")
                except Exception as e:
                    self._error("Ders sadeleştirme", e)
            return report

    # ------------------------------------------------------------ sohbet
    def chat(self, message: str) -> str:
        prices = self._fresh_prices()
        context = {
            "zaman": self.clock.now().astimezone(self.s.tz).strftime("%Y-%m-%d %H:%M"),
            "durum": "durduruldu" if self.paused else "aktif",
            "beyin": self.brain.name,
            "portfoy": self.pf.summary(prices),
            "takip_listesi": self.mem.watchlist(),
            "son_islemler": self._recent_trades(10),
            "son_kararim": self.mem.recent_decisions(1),
            "derslerim": self.mem.lessons_for(self.tracked(), limit=20),
            "kullanici_talimatlari": self.mem.instructions(),
            "notlarim": self.mem.notes(),
            "son_haberler": [h["baslik"] for h in self.news.recent(hours=12, limit=8)],
            "son_tarama": self.db.get("tarama"),
        }
        history = self.mem.chat_history(12)
        try:
            reply = self.brain.chat(context, history, message, self._chat_tool)
        except Exception as e:
            log.exception("Sohbet hatası")
            return f"⚠️ Şu an cevap veremiyorum: {str(e)[:200]}"
        self.mem.add_chat("user", message)
        self.mem.add_chat("assistant", reply)
        return reply

    def _chat_tool(self, name: str, args: dict[str, Any]) -> str:
        if name == "talimat_kaydet":
            iid = self.mem.add_instruction(args["talimat"])
            return f"Talimat #{iid} kaydedildi: {args['talimat']}"
        if name == "talimat_sil":
            return "Silindi." if self.mem.remove_instruction(int(args["id"])) else "Bu id'de talimat yok."
        if name == "takibe_ekle":
            return self.add_watch(args["sembol"])
        if name == "takipten_cikar":
            return self.remove_watch(args["sembol"])
        if name == "not_al":
            self.mem.add_note(args["not"], _num(args.get("gecerlilik_saat")) or 24)
            return "Not alındı."
        return f"Bilinmeyen araç: {name}"

    def add_watch(self, symbol: str) -> str:
        sym = self.normalize(symbol)
        try:
            if not self.market.has_symbol(sym):
                return f"{sym} bu borsada bulunamadı."
        except Exception as e:
            return f"{sym} kontrol edilemedi: {e}"
        self.mem.add_watch(sym)
        return f"{sym} takip listesine eklendi."

    def remove_watch(self, symbol: str) -> str:
        sym = self.normalize(symbol)
        return f"{sym} takipten çıkarıldı." if self.mem.remove_watch(sym) else f"{sym} zaten takipte değildi."

    # ------------------------------------------------------------ Telegram metinleri
    def status_text(self) -> str:
        prices = self._fresh_prices()
        s = self.pf.summary(prices)
        lines = [
            f"💼 Toplam varlık: {_fmt(s['toplam_varlik'])} (başlangıç {_fmt(s['baslangic'])})",
            f"📈 Toplam: %{s['toplam_getiri_yuzde']:.2f} | Bugün: %{s['bugunku_getiri_yuzde']:.2f}",
            f"💵 Nakit: {_fmt(s['nakit'])}",
            *([self._kiyas_line(s["kiyas"])] if s.get("kiyas") else []),
            f"🧠 Beyin: {self.brain.name} | Durum: {'⏸ durduruldu' if self.paused else '▶️ aktif'}",
        ]
        if s["pozisyonlar"]:
            lines.append("\nAçık pozisyonlar:")
            for p in s["pozisyonlar"]:
                lines.append(f"• {p['sembol']}: %{p['kar_zarar_yuzde']:.2f} | değer {_fmt(p['deger'])} | "
                             f"stop {p['stop_loss']}" + (f" | hedef {p['kar_al']}" if p["kar_al"] else ""))
        else:
            lines.append("\nAçık pozisyon yok.")
        return "\n".join(lines)

    @staticmethod
    def _kiyas_line(k: dict[str, Any]) -> str:
        if "endeks_tutsaydim_yuzde" in k:
            return f"⚖️ Kıyas: BIST 100 tutsaydım %{k['endeks_tutsaydim_yuzde']} | Sepet %{k['sepet_tutsaydim_yuzde']}"
        return f"⚖️ Kıyas: BTC tutsaydım %{k['btc_tutsaydim_yuzde']} | Sepet %{k['sepet_tutsaydim_yuzde']}"

    def performance_text(self) -> str:
        p = self.pf.performance(self._fresh_prices())
        k = p["kiyas"] or {}
        def f(x, suffix="%"):
            return "-" if x is None else f"{x}{suffix}"
        lines = [
            f"📊 {self.label.upper()} PERFORMANS (başlangıç: {k.get('baslangic', '-')})",
            f"Bot getirisi:        {f(p['toplam_getiri_yuzde'])}",
            (f"BIST 100 tutsaydım:  {f(k.get('endeks_tutsaydim_yuzde'))}" if "endeks_tutsaydim_yuzde" in k
             else f"BTC tutsaydım:       {f(k.get('btc_tutsaydim_yuzde'))}"),
            f"Sepet tutsaydım:     {f(k.get('sepet_tutsaydim_yuzde'))}",
            f"En büyük düşüş:      {f(p['en_buyuk_dusus_yuzde'])}",
            f"Kapanan işlem:       {p['kapanan_islem']}",
            f"Kazanma oranı:       {f(p['kazanma_orani_yuzde'])}",
            f"Ort. kazanç / kayıp: {f(p['ort_kazanc_yuzde'])} / {f(p['ort_kayip_yuzde'])}",
            f"Kâr faktörü:         {f(p['kar_faktoru'], '')}  (1'in üstü = kazandıran)",
        ]
        if p["kapanan_islem"] < 30:
            lines.append("\n⚠️ 30 işlemden az: sonuçlar henüz şans olabilir, karar vermek için erken.")
        return "\n".join(lines)

    def trades_text(self, n: int = 10) -> str:
        rows = self._recent_trades(n)
        if not rows:
            return "Henüz işlem yok."
        out = []
        for t in rows:
            pnl = f" | K/Z %{t['kar_zarar_yuzde']:.2f}" if t["kar_zarar_yuzde"] is not None else ""
            out.append(f"{t['zaman'][5:]} {t['islem'].upper()} {t['sembol']} @ {t['fiyat']}{pnl} [{t['kaynak']}]")
        stats = self.db.one(
            "SELECT COUNT(*) n, SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END) w, SUM(pnl) p FROM closed_positions")
        if stats and stats["n"]:
            out.append(f"\nKapanan pozisyon: {stats['n']} | Kazanan: %{stats['w'] / stats['n'] * 100:.0f} "
                       f"| Toplam K/Z: {_fmt(stats['p'] or 0)}")
        return "\n".join(out)

    def lessons_text(self) -> str:
        ls = self.mem.lessons()
        if not ls:
            return "Henüz ders yok. İlk işlemler kapandıkça öğrenmeye başlayacağım."
        return "📚 Derslerim:\n" + "\n".join(
            f"#{l['id']} [{'★' * l['importance']}] {l['text']} ({', '.join(l['tags'])})" for l in ls[:30])

    def instructions_text(self) -> str:
        ins = self.mem.instructions()
        if not ins:
            return "Kayıtlı talimatın yok. Bana normal yazarak söyleyebilirsin (örn: 'bundan sonra hafta sonu işlem yapma')."
        return "📌 Talimatların:\n" + "\n".join(f"#{i['id']} {i['talimat']}" for i in ins) + "\n\nSilmek için: /unut <id>"

    def notes_text(self) -> str:
        ns = self.mem.notes()
        return "🗒 Notlarım:\n" + "\n".join(f"{n['zaman'][5:]} {n['not']}" for n in ns) if ns else "Not yok."

    def news_text(self) -> str:
        try:
            self.news.refresh()
        except Exception:
            pass
        hs = self.news.recent(hours=12, limit=10)
        return "📰 Son haberler:\n" + "\n".join(f"• {h['baslik']} ({h['kaynak']})" for h in hs) if hs else "Haber yok."
