"""Sanal portföy: gerçek para yok, her şey hafızadaki bakiye üzerinden simüle edilir.

Komisyon ve kayma (slippage) eklenir ki sonuçlar gerçeğe yakın olsun.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, time, timedelta
from typing import Any

from .config import Settings, iso, local_str, parse_iso
from .db import DB
from .market import price_round

log = logging.getLogger(__name__)


class PaperPortfolio:
    def __init__(self, db: DB, settings: Settings, clock):
        self.db = db
        self.s = settings
        self.clock = clock
        if self.db.get("cash") is None:
            self.db.set("cash", settings.start_balance)
            self.db.set("start_balance", settings.start_balance)
            self.db.set("started_at", iso(clock.now()))

    # ------------------------------------------------------------ okuma
    @property
    def cash(self) -> float:
        return float(self.db.get("cash", 0.0))

    @property
    def start_balance(self) -> float:
        return float(self.db.get("start_balance", self.s.start_balance))

    def positions(self) -> dict[str, dict[str, Any]]:
        return {r["symbol"]: r for r in self.db.query("SELECT * FROM positions ORDER BY opened_at")}

    def position(self, symbol: str) -> dict[str, Any] | None:
        return self.db.one("SELECT * FROM positions WHERE symbol=?", (symbol,))

    def position_value(self, symbol: str, prices: dict[str, float]) -> float:
        p = self.position(symbol)
        if not p:
            return 0.0
        return p["qty"] * prices.get(symbol, p["avg_cost"])

    def exposure(self, prices: dict[str, float]) -> float:
        return sum(p["qty"] * prices.get(s, p["avg_cost"]) for s, p in self.positions().items())

    def equity(self, prices: dict[str, float]) -> float:
        return self.cash + self.exposure(prices)

    def _local_midnight_utc(self) -> str:
        local_now = self.clock.now().astimezone(self.s.tz)
        midnight = datetime.combine(local_now.date(), time(0), tzinfo=self.s.tz)
        return iso(midnight)

    def day_start_equity(self, prices: dict[str, float]) -> float:
        row = self.db.one(
            "SELECT equity FROM equity WHERE ts >= ? ORDER BY ts LIMIT 1", (self._local_midnight_utc(),)
        )
        return row["equity"] if row else self.equity(prices)

    def day_pnl_pct(self, prices: dict[str, float]) -> float:
        start = self.day_start_equity(prices)
        return (self.equity(prices) - start) / start * 100 if start else 0.0

    def trades_today(self) -> int:
        row = self.db.one("SELECT COUNT(*) n FROM trades WHERE ts >= ?", (self._local_midnight_utc(),))
        return row["n"] if row else 0

    def last_stop_loss(self, symbol: str) -> datetime | None:
        row = self.db.one(
            "SELECT ts FROM trades WHERE symbol=? AND source='stop_loss' ORDER BY ts DESC LIMIT 1", (symbol,)
        )
        return parse_iso(row["ts"]) if row else None

    # ------------------------------------------------------------ kıyas ve performans
    def ensure_benchmark(self, prices: dict[str, float]) -> None:
        """İlk fiyatları kaydeder: 'hiçbir şey yapmayıp tutsaydım' kıyası için."""
        b = self.db.get("benchmark") or {"ts": iso(self.clock.now()), "fiyatlar": {}}
        changed = False
        for s, p in prices.items():
            if s not in b["fiyatlar"] and p:
                b["fiyatlar"][s] = p
                changed = True
        if changed:
            self.db.set("benchmark", b)

    def benchmark(self, prices: dict[str, float]) -> dict[str, Any] | None:
        b = self.db.get("benchmark")
        if not b:
            return None
        rets = {s: (prices[s] - p0) / p0 * 100 for s, p0 in b["fiyatlar"].items() if prices.get(s) and p0}
        if not rets:
            return None
        btc = next((v for s, v in rets.items() if s.startswith("BTC/")), None)
        idx = getattr(self.s, "kiyas_sembol", "BTC/TRY")
        basket = [v for s, v in rets.items() if s != idx or idx.startswith("BTC/")]
        out = {
            "btc_tutsaydim_yuzde": round(btc, 2) if btc is not None else None,
            "sepet_tutsaydim_yuzde": round(sum(basket) / len(basket), 2) if basket else None,
            "baslangic": local_str(b["ts"], self.s.tz),
        }
        if not idx.startswith("BTC/"):
            out["endeks_tutsaydim_yuzde"] = round(rets[idx], 2) if idx in rets else None
            out.pop("btc_tutsaydim_yuzde")
        return out

    def performance(self, prices: dict[str, float]) -> dict[str, Any]:
        eq = self.equity(prices)
        peak, max_dd = None, 0.0
        for r in self.db.query("SELECT equity FROM equity ORDER BY ts"):
            peak = r["equity"] if peak is None else max(peak, r["equity"])
            max_dd = min(max_dd, (r["equity"] - peak) / peak * 100)
        closed = self.db.query("SELECT pnl, pnl_pct FROM closed_positions")
        wins = [c for c in closed if c["pnl"] > 0]
        losses = [c for c in closed if c["pnl"] <= 0]
        gross_loss = abs(sum(c["pnl"] for c in losses))
        return {
            "toplam_getiri_yuzde": round((eq - self.start_balance) / self.start_balance * 100, 2),
            "en_buyuk_dusus_yuzde": round(max_dd, 2),
            "kapanan_islem": len(closed),
            "kazanma_orani_yuzde": round(len(wins) / len(closed) * 100, 1) if closed else None,
            "ort_kazanc_yuzde": round(sum(c["pnl_pct"] for c in wins) / len(wins), 2) if wins else None,
            "ort_kayip_yuzde": round(sum(c["pnl_pct"] for c in losses) / len(losses), 2) if losses else None,
            "kar_faktoru": round(sum(c["pnl"] for c in wins) / gross_loss, 2) if gross_loss else None,
            "kiyas": self.benchmark(prices),
        }

    def summary(self, prices: dict[str, float]) -> dict[str, Any]:
        """Yapay zekâya ve Telegram'a gösterilecek portföy özeti."""
        eq = self.equity(prices)
        pos = []
        for s, p in self.positions().items():
            price = prices.get(s, p["avg_cost"])
            pos.append(
                {
                    "sembol": s,
                    "miktar": round(p["qty"], 8),
                    "maliyet": price_round(p["avg_cost"]),
                    "fiyat": price_round(price),
                    "deger": round(p["qty"] * price, 2),
                    "kar_zarar_yuzde": round((price - p["avg_cost"]) / p["avg_cost"] * 100, 2),
                    "portfoy_payi_yuzde": round(p["qty"] * price / eq * 100, 1) if eq else 0,
                    "stop_loss": price_round(p["stop_loss"]),
                    "kar_al": price_round(p["take_profit"]),
                    "acilis": local_str(p["opened_at"], self.s.tz),
                    "alis_gerekcesi": (p["thesis"] or "")[:400],
                }
            )
        return {
            "nakit": round(self.cash, 2),
            "toplam_varlik": round(eq, 2),
            "baslangic": self.start_balance,
            "toplam_getiri_yuzde": round((eq - self.start_balance) / self.start_balance * 100, 2),
            "bugunku_getiri_yuzde": round(self.day_pnl_pct(prices), 2),
            "bugunku_islem_sayisi": self.trades_today(),
            "kiyas": self.benchmark(prices),
            "pozisyonlar": pos,
        }

    # ------------------------------------------------------------ işlemler
    def buy(
        self,
        symbol: str,
        amount: float,
        price: float,
        stop_loss: float | None,
        take_profit: float | None,
        reason: str,
        source: str = "ajan",
        decision_id: int | None = None,
        context: dict | None = None,
    ) -> dict[str, Any]:
        amount = min(amount, self.cash)
        if amount <= 0:
            raise ValueError("Yetersiz nakit")
        fill = price * (1 + self.s.slippage_pct / 100)
        fee = amount * self.s.fee_pct / 100
        qty = (amount - fee) / fill
        now = iso(self.clock.now())
        self.db.set("cash", self.cash - amount)

        old = self.position(symbol)
        if old:
            total_qty = old["qty"] + qty
            avg_cost = (old["qty"] * old["avg_cost"] + amount) / total_qty
            thesis = f"{old['thesis']} | EKLEME ({now[:16]}): {reason}"
            self.db.execute(
                "UPDATE positions SET qty=?, avg_cost=?, stop_loss=?, take_profit=?, thesis=? WHERE symbol=?",
                (total_qty, avg_cost, max(filter(None, [stop_loss, old["stop_loss"]]), default=None),
                 take_profit or old["take_profit"], thesis, symbol),
            )
        else:
            self.db.execute(
                "INSERT INTO positions(symbol, qty, avg_cost, stop_loss, take_profit, opened_at, thesis, entry_context, max_price, min_price)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                (symbol, qty, amount / qty, stop_loss, take_profit, now, reason,
                 json.dumps(context or {}, ensure_ascii=False), fill, fill),
            )
        tid = self.db.execute(
            "INSERT INTO trades(ts, symbol, side, qty, price, amount, fee, reason, source, decision_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (now, symbol, "al", qty, fill, amount, fee, reason, source, decision_id),
        )
        log.info("ALIM %s: %.2f tutarında, fiyat %s", symbol, amount, price_round(fill))
        return {"id": tid, "side": "al", "symbol": symbol, "qty": qty, "price": fill, "amount": amount, "fee": fee}

    def sell(
        self,
        symbol: str,
        fraction: float,
        price: float,
        reason: str,
        source: str = "ajan",
        decision_id: int | None = None,
        context: dict | None = None,
    ) -> dict[str, Any]:
        pos = self.position(symbol)
        if not pos:
            raise ValueError(f"{symbol} pozisyonu yok")
        fraction = max(0.0, min(1.0, fraction))
        fill = price * (1 - self.s.slippage_pct / 100)
        # Geriye çok küçük bir parça kalacaksa tamamını sat
        if fraction >= 0.999 or pos["qty"] * (1 - fraction) * fill < self.s.min_trade_amount:
            fraction = 1.0
        qty = pos["qty"] * fraction
        gross = qty * fill
        fee = gross * self.s.fee_pct / 100
        proceeds = gross - fee
        pnl = proceeds - qty * pos["avg_cost"]
        pnl_pct = pnl / (qty * pos["avg_cost"]) * 100
        now = iso(self.clock.now())
        self.db.set("cash", self.cash + proceeds)
        tid = self.db.execute(
            "INSERT INTO trades(ts, symbol, side, qty, price, amount, fee, pnl, pnl_pct, reason, source, decision_id)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (now, symbol, "sat", qty, fill, proceeds, fee, pnl, pnl_pct, reason, source, decision_id),
        )
        result = {"id": tid, "side": "sat", "symbol": symbol, "qty": qty, "price": fill,
                  "amount": proceeds, "pnl": pnl, "pnl_pct": pnl_pct, "closed": fraction == 1.0}

        if fraction == 1.0:
            # Pozisyon kapandı: tüm ömrü boyunca gerçekleşen kâr/zararı hesapla ve ders için kaydet
            agg = self.db.one(
                "SELECT COALESCE(SUM(CASE WHEN side='al' THEN amount END),0) cost,"
                " COALESCE(SUM(pnl),0) pnl FROM trades WHERE symbol=? AND ts >= ?",
                (symbol, pos["opened_at"]),
            )
            total_pnl = agg["pnl"]
            total_pct = total_pnl / agg["cost"] * 100 if agg["cost"] else pnl_pct
            self.db.execute(
                "INSERT INTO closed_positions(symbol, opened_at, closed_at, entry_price, exit_price, pnl, pnl_pct,"
                " thesis, exit_reason, max_price, min_price, entry_context, exit_context) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (symbol, pos["opened_at"], now, pos["avg_cost"], fill, total_pnl, total_pct, pos["thesis"],
                 f"[{source}] {reason}", pos["max_price"], pos["min_price"], pos["entry_context"],
                 json.dumps(context or {}, ensure_ascii=False)),
            )
            self.db.execute("DELETE FROM positions WHERE symbol=?", (symbol,))
            result.update(total_pnl=total_pnl, total_pnl_pct=total_pct)
        else:
            self.db.execute("UPDATE positions SET qty=? WHERE symbol=?", (pos["qty"] - qty, symbol))
        log.info("SATIŞ %s: %%%.0f, fiyat %s, K/Z %.2f (%%%.2f)", symbol, fraction * 100, price_round(fill), pnl, pnl_pct)
        return result

    def set_stops(self, symbol: str, stop_loss: float | None, take_profit: float | None) -> None:
        pos = self.position(symbol)
        if not pos:
            raise ValueError(f"{symbol} pozisyonu yok")
        self.db.execute(
            "UPDATE positions SET stop_loss=?, take_profit=? WHERE symbol=?",
            (stop_loss if stop_loss is not None else pos["stop_loss"],
             take_profit if take_profit is not None else pos["take_profit"], symbol),
        )

    def update_extremes(self, prices: dict[str, float]) -> None:
        """Pozisyon açıkken görülen en yüksek/en düşük fiyatı tutar (ders çıkarmak için)."""
        for s, p in self.positions().items():
            if s in prices:
                self.db.execute(
                    "UPDATE positions SET max_price=MAX(COALESCE(max_price,?),?), min_price=MIN(COALESCE(min_price,?),?) WHERE symbol=?",
                    (prices[s], prices[s], prices[s], prices[s], s),
                )

    def triggered_stops(self, prices: dict[str, float]) -> list[tuple[str, str, str]]:
        """Stop-loss veya kâr-al seviyesine gelen pozisyonları döner: (sembol, kaynak, açıklama)."""
        out = []
        for s, p in self.positions().items():
            price = prices.get(s)
            if price is None:
                continue
            if p["stop_loss"] and price <= p["stop_loss"]:
                out.append((s, "stop_loss", f"Fiyat {price_round(price)} stop seviyesine ({price_round(p['stop_loss'])}) indi"))
            elif p["take_profit"] and price >= p["take_profit"]:
                out.append((s, "kar_al", f"Fiyat {price_round(price)} kâr-al seviyesine ({price_round(p['take_profit'])}) ulaştı"))
        return out

    def record_equity(self, prices: dict[str, float]) -> float:
        eq = self.equity(prices)
        self.db.execute("INSERT INTO equity(ts, equity, cash) VALUES(?,?,?)", (iso(self.clock.now()), eq, self.cash))
        return eq

    def reset(self) -> None:
        """Sanal parayı sıfırlar. Dersler, talimatlar ve geçmiş işlemler SAKLANIR."""
        self.db.execute("DELETE FROM positions")
        self.db.execute("DELETE FROM equity")
        self.db.execute("DELETE FROM kv WHERE key='benchmark'")
        self.db.set("cash", self.s.start_balance)
        self.db.set("start_balance", self.s.start_balance)
        self.db.set("started_at", iso(self.clock.now()))

    def cooldown_left(self, symbol: str) -> timedelta | None:
        last = self.last_stop_loss(symbol)
        if not last:
            return None
        left = last + timedelta(hours=self.s.loss_cooldown_hours) - self.clock.now()
        return left if left.total_seconds() > 0 else None
