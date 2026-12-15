"""Tarayıcı: tüm listeyi (BIST hisseleri ya da borsadaki coinler) günlük grafikte puanlar, adayları çıkarır.

Bu bir FİLTREDİR, al sinyali değildir. Amaç, yapay zekânın her gün 100 şirketi tek tek okumak yerine
teknik olarak ilgi çekici 10-15 adayı ve haberlerde adı geçenleri incelemesi.

Puan (kabaca -40 ile +100 arası) şunlardan oluşur:
  trend      fiyat > SMA20 > SMA50 ise güçlü yükseliş yapısı, tersi düşüş
  uzun vade  fiyat 200 günlük ortalamanın üstünde mi
  momentum   son 20 günün getirisi (aşırı uçlar kırpılır)
  RSI        50-68 sağlıklı güç, 75 üstü aşırı ısınma (eksi), 30 altı tepki adayı
  hacim      son 5 günün hacmi önceki 20 güne göre artmış mı (ilgi var mı)
  zirve      52 haftalık zirveye yakınlık (kırılım potansiyeli)
  göreli güç endeksten (BIST 100 ya da BTC) daha iyi mi gidiyor
  oynaklık   aşırı oynak olanlara eksi puan (ATR %7 üstü, %10 üstü daha fazla)
"""
from __future__ import annotations

import logging
from typing import Any

from .market import _r, atr_pct, pct, price_round, rsi, sma

log = logging.getLogger(__name__)


def score(candles: list[list[float]], index_change_20: float | None = None) -> dict[str, Any] | None:
    """Günlük mumlardan teknik puan ve okunabilir sinyal listesi üretir. Veri azsa None."""
    if len(candles) < 90:  # çok yeni listelenen varlıklar (3 aydan kısa geçmiş) taranmaz
        return None
    closes = [c[4] for c in candles]
    vols = [c[5] for c in candles]
    price = closes[-1]
    s20, s50 = sma(closes, 20), sma(closes, 50)
    s200 = sma(closes, 200)
    r = rsi(closes)
    mom20 = pct(closes[-21], price)
    mom60 = pct(closes[-61], price) if len(closes) > 60 else None
    v5, v20 = sma(vols, 5), sma(vols[:-5], 20)
    vol_ratio = v5 / v20 if v5 and v20 else None
    high52 = max(c[2] for c in candles[-250:])
    dist_high = (price / high52 - 1) * 100 if high52 else None
    atr = atr_pct(candles)
    turnover = sum(c[4] * c[5] for c in candles[-20:]) / 20

    pts = 0.0
    sig: list[str] = []
    if s20 and s50:
        if price > s20 > s50:
            pts += 25
            sig.append("yükseliş trendi (fiyat>SMA20>SMA50)")
        elif price > s50:
            pts += 12
            sig.append("SMA50 üstünde")
        elif price < s20 < s50:
            pts -= 15
            sig.append("düşüş trendi")
    if s200:
        if price > s200:
            pts += 10
        else:
            pts -= 5
            sig.append("200 günlük ortalamanın altında")
    if mom20 is not None:
        pts += max(-20.0, min(30.0, mom20)) * 0.6
    if r is not None:
        if 50 <= r <= 68:
            pts += 12
            sig.append(f"RSI {r:.0f} sağlıklı güç")
        elif 68 < r <= 75:
            pts += 3
        elif r > 75:
            pts -= 12
            sig.append(f"RSI {r:.0f} aşırı ısınmış")
        elif r < 30:
            pts += 5
            sig.append(f"RSI {r:.0f} aşırı satım (tepki adayı)")
    if vol_ratio:
        if vol_ratio >= 1.5:
            pts += 10
            sig.append(f"hacim artışı x{vol_ratio:.1f}")
        elif vol_ratio >= 1.2:
            pts += 5
    if dist_high is not None and dist_high >= -5:
        pts += 8
        sig.append("52 haftalık zirveye yakın")
    rel = None
    if index_change_20 is not None and mom20 is not None:
        rel = mom20 - index_change_20
        if rel > 5:
            pts += 10
            sig.append("endeksten güçlü")
        elif rel > 0:
            pts += 5
        elif rel < -10:
            pts -= 8
            sig.append("endeksten zayıf")
    if atr and atr > 10:
        pts -= 15
        sig.append(f"aşırı oynak (ATR %{atr:.1f})")
    elif atr and atr > 7:
        pts -= 8
        sig.append(f"çok oynak (ATR %{atr:.1f})")

    return {
        "puan": round(pts, 1),
        "fiyat": price_round(price),
        "rsi14": _r(r),
        "degisim_20g_yuzde": _r(mom20),
        "degisim_60g_yuzde": _r(mom60),
        "endekse_gore_20g": _r(rel),
        "zirveye_uzaklik_yuzde": _r(dist_high),
        "hacim_orani": _r(vol_ratio),
        "oynaklik_atr_yuzde": _r(atr),
        "ort_gunluk_ciro": round(turnover),
        "sinyaller": sig,
    }


def scan(market, symbols: list[str], top: int = 12, min_turnover: float = 0.0,
         must_include: list[str] | None = None, max_atr: float = 15.0) -> list[dict[str, Any]]:
    """Listeyi tarar, puana göre ilk 'top' adayı döner. must_include'daki semboller (haberde adı geçenler,
    açık pozisyonlar) puanı düşük olsa bile listeye eklenir ki yapay zekâ onları da görsün."""
    index_change = None
    idx = getattr(market, "index_symbol", None)
    if idx:
        try:
            ic = market.daily_candles(idx)
            if len(ic) > 21:
                index_change = pct(ic[-21][4], ic[-1][4])
        except Exception as e:
            log.info("Endeks verisi alınamadı (%s): %s", idx, e)

    results: dict[str, dict[str, Any]] = {}
    failed = 0
    for sym in dict.fromkeys(list(symbols) + list(must_include or [])):
        if idx and sym == idx and not getattr(market, "tradable", lambda s: True)(sym):
            continue
        try:
            sc = score(market.daily_candles(sym), index_change)
        except Exception as e:
            failed += 1
            log.debug("%s taranamadı: %s", sym, e)
            continue
        if not sc:
            continue
        sc["sembol"] = sym
        if hasattr(market, "name"):
            sc["sirket"] = market.name(sym)
            sc["sektor"] = market.sector(sym)
        results[sym] = sc
    if failed:
        log.info("Tarama: %d sembolün verisi alınamadı", failed)

    # Düşük hacimli (manipülasyona açık) ve aşırı oynak (günlük ortalama hareketi %15+) olanlar elenir
    liquid = [r for r in results.values() if r["ort_gunluk_ciro"] >= min_turnover
              and (r["oynaklik_atr_yuzde"] or 0) <= max_atr]
    ranked = sorted(liquid, key=lambda r: -r["puan"])[:top]
    picked = {r["sembol"] for r in ranked}
    for sym in must_include or []:
        if sym in results and sym not in picked:
            extra = dict(results[sym], zorunlu_eklendi=True)
            ranked.append(extra)
    return ranked
