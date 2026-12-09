"""Risk freni: yapay zekâ ne derse desin bu kurallar kodda sabittir, aşılamaz.

İyi bir insan trader'ın disiplini gibi: heyecan ya da korku bu sınırları değiştirmez.
"""
from __future__ import annotations

from dataclasses import dataclass

from .config import Settings
from .market import price_round
from .portfolio import PaperPortfolio


@dataclass
class RiskResult:
    ok: bool
    amount: float = 0.0
    stop_loss: float | None = None
    take_profit: float | None = None
    note: str = ""


class RiskManager:
    def __init__(self, settings: Settings, portfolio: PaperPortfolio):
        self.s = settings
        self.pf = portfolio

    def limits(self) -> dict:
        """Yapay zekâya kuralları önceden bildirmek için."""
        return {
            "tek_coin_en_fazla_yuzde": self.s.max_position_pct,
            "toplam_coin_en_fazla_yuzde": self.s.max_total_exposure_pct,
            "gunluk_zarar_limiti_yuzde": self.s.max_daily_loss_pct,
            "varsayilan_stop_yuzde": self.s.default_stop_loss_pct,
            "en_uzak_stop_yuzde": self.s.max_stop_loss_pct,
            "en_dusuk_guven": self.s.min_confidence,
            "gunluk_en_fazla_islem": self.s.max_trades_per_day,
            "en_kucuk_islem_tutari": self.s.min_trade_amount,
            "stop_sonrasi_bekleme_saat": self.s.loss_cooldown_hours,
            "komisyon_yuzde": self.s.fee_pct,
        }

    def check_buy(
        self,
        symbol: str,
        amount: float,
        price: float,
        stop_loss: float | None,
        take_profit: float | None,
        confidence: float,
        prices: dict[str, float],
        paused: bool = False,
    ) -> RiskResult:
        s = self.s
        if paused:
            return RiskResult(False, note="Ajan durduruldu (/devam ile açılır)")
        if confidence < s.min_confidence:
            return RiskResult(False, note=f"Güven düşük ({confidence:.2f} < {s.min_confidence})")
        if self.pf.trades_today() >= s.max_trades_per_day:
            return RiskResult(False, note="Günlük işlem limiti doldu")
        day_pnl = self.pf.day_pnl_pct(prices)
        if day_pnl <= -s.max_daily_loss_pct:
            return RiskResult(False, note=f"Günlük zarar limiti aşıldı (%{day_pnl:.2f}), bugün yeni alım yok")
        pos = self.pf.position(symbol)
        if pos and price < pos["avg_cost"]:
            return RiskResult(False, note="Zarardaki pozisyona ekleme (ortalama düşürme) yasak")
        cd = self.pf.cooldown_left(symbol)
        if cd:
            return RiskResult(False, note=f"{symbol} için stop sonrası bekleme süresi var ({cd.total_seconds() / 3600:.1f} saat)")

        equity = self.pf.equity(prices)
        notes = []
        room_symbol = equity * s.max_position_pct / 100 - self.pf.position_value(symbol, prices)
        room_total = equity * s.max_total_exposure_pct / 100 - self.pf.exposure(prices)
        capped = min(amount, room_symbol, room_total, self.pf.cash * 0.999)
        if capped < amount * 0.99:
            notes.append(f"tutar sınırlandı ({amount:.0f} → {max(capped, 0):.0f})")
        if capped < s.min_trade_amount:
            return RiskResult(False, note="Limitler içinde alım için yer yok ya da tutar çok küçük")

        # Stop-loss zorunlu ve makul mesafede olmalı
        min_sl = price * (1 - s.max_stop_loss_pct / 100)
        if not stop_loss or stop_loss >= price:
            stop_loss = price * (1 - s.default_stop_loss_pct / 100)
            notes.append(f"stop varsayılan %{s.default_stop_loss_pct} yapıldı")
        elif stop_loss < min_sl:
            stop_loss = min_sl
            notes.append(f"stop en fazla %{s.max_stop_loss_pct} uzaklığa çekildi")
        if take_profit and take_profit <= price:
            take_profit = None
            notes.append("geçersiz kâr-al kaldırıldı")

        return RiskResult(True, capped, price_round(stop_loss), price_round(take_profit), "; ".join(notes))

    def check_stop_update(self, price: float, stop_loss: float | None, take_profit: float | None,
                          current_stop: float | None = None) -> RiskResult:
        notes = []
        if stop_loss is not None:
            if stop_loss >= price:
                return RiskResult(False, note="Stop fiyatın üstünde olamaz")
            if current_stop and stop_loss < current_stop:
                return RiskResult(False, note="Stop aşağı çekilemez (zararı büyütmek yasak), sadece yukarı taşınabilir")
            min_sl = price * (1 - self.s.max_stop_loss_pct / 100)
            if stop_loss < min_sl:
                stop_loss = min_sl
                notes.append(f"stop en fazla %{self.s.max_stop_loss_pct} uzaklığa çekildi")
        if take_profit is not None and take_profit <= price:
            take_profit = None
            notes.append("geçersiz kâr-al yok sayıldı")
        return RiskResult(True, 0, price_round(stop_loss), price_round(take_profit), "; ".join(notes))
