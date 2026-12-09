"""Uzun ve kısa vadeli hafıza işlemleri: dersler, talimatlar, notlar, takip listesi, sohbet."""
from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from .config import iso, local_str, parse_iso
from .db import DB


class Memory:
    def __init__(self, db: DB, clock, tz=None):
        self.db = db
        self.clock = clock
        self.tz = tz

    # ------------------------------------------------------------ dersler
    def add_lesson(self, text: str, tags: list[str] | None = None, importance: int = 3, source: str = "") -> int:
        importance = max(1, min(5, int(importance or 3)))
        tags = [str(t).strip().lower() for t in (tags or ["genel"]) if str(t).strip()] or ["genel"]
        return self.db.execute(
            "INSERT INTO lessons(ts, text, tags, importance, source) VALUES(?,?,?,?,?)",
            (iso(self.clock.now()), text.strip(), json.dumps(tags, ensure_ascii=False), importance, source),
        )

    def adjust_lessons(self, ids: list[int], delta: int) -> None:
        """Bir dersi güçlendirir (+1) ya da zayıflatır (-1). Önemi 0'a düşen ders unutulur."""
        for i in ids or []:
            row = self.db.one("SELECT importance FROM lessons WHERE id=? AND active=1", (int(i),))
            if not row:
                continue
            imp = row["importance"] + delta
            if imp <= 0:
                self.db.execute("UPDATE lessons SET active=0 WHERE id=?", (int(i),))
            else:
                self.db.execute("UPDATE lessons SET importance=? WHERE id=?", (min(imp, 5), int(i)))

    def mark_used(self, ids: list[int]) -> None:
        for i in ids or []:
            self.db.execute("UPDATE lessons SET times_used = times_used + 1 WHERE id=?", (int(i),))

    def lessons(self, active_only: bool = True) -> list[dict[str, Any]]:
        sql = "SELECT * FROM lessons" + (" WHERE active=1" if active_only else "") + " ORDER BY importance DESC, ts DESC"
        rows = self.db.query(sql)
        for r in rows:
            r["tags"] = json.loads(r["tags"] or "[]")
        return rows

    def lessons_for(self, symbols: list[str], limit: int = 15) -> list[dict[str, Any]]:
        """Bu döngüyle en alakalı dersleri seçer: önem + ilgili coin + yenilik."""
        bases = {s.split("/")[0].lower() for s in symbols}
        now = self.clock.now()
        scored = []
        for r in self.lessons():
            score = r["importance"] * 2
            if bases & {t.lower() for t in r["tags"]}:
                score += 2
            if "genel" in r["tags"]:
                score += 1
            if now - parse_iso(r["ts"]) < timedelta(days=7):
                score += 1
            scored.append((score, r))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [
            {"id": r["id"], "ders": r["text"], "onem": r["importance"], "etiketler": r["tags"]}
            for _, r in scored[:limit]
        ]

    def replace_lessons(self, new: list[dict[str, Any]]) -> None:
        """Birleştirme sonrası: eski aktif dersleri arşivler, yenilerini yazar."""
        self.db.execute("UPDATE lessons SET active=0 WHERE active=1")
        for d in new:
            self.add_lesson(d.get("text", ""), d.get("tags"), d.get("importance", 3), "birlestirme")

    # ------------------------------------------------------------ kullanıcı talimatları
    def add_instruction(self, text: str) -> int:
        return self.db.execute("INSERT INTO instructions(ts, text) VALUES(?,?)", (iso(self.clock.now()), text.strip()))

    def remove_instruction(self, iid: int) -> bool:
        row = self.db.one("SELECT id FROM instructions WHERE id=? AND active=1", (int(iid),))
        if row:
            self.db.execute("UPDATE instructions SET active=0 WHERE id=?", (int(iid),))
        return bool(row)

    def instructions(self) -> list[dict[str, Any]]:
        return [{"id": r["id"], "talimat": r["text"]} for r in
                self.db.query("SELECT id, text FROM instructions WHERE active=1 ORDER BY id")]

    # ------------------------------------------------------------ ajanın kendi notları
    def add_note(self, text: str, hours: float = 24) -> int:
        now = self.clock.now()
        hours = max(1.0, min(float(hours or 24), 24 * 14))
        return self.db.execute(
            "INSERT INTO agent_notes(ts, text, expires_at) VALUES(?,?,?)",
            (iso(now), text.strip(), iso(now + timedelta(hours=hours))),
        )

    def notes(self) -> list[dict[str, Any]]:
        now = iso(self.clock.now())
        self.db.execute("DELETE FROM agent_notes WHERE expires_at < ?", (now,))
        return [{"zaman": local_str(r["ts"], self.tz), "not": r["text"]} for r in
                self.db.query("SELECT ts, text FROM agent_notes ORDER BY ts DESC LIMIT 20")]

    # ------------------------------------------------------------ takip listesi
    def watchlist(self) -> list[str]:
        return [r["symbol"] for r in self.db.query("SELECT symbol FROM watchlist ORDER BY added_at, symbol")]

    def add_watch(self, symbol: str) -> None:
        self.db.execute("INSERT OR IGNORE INTO watchlist(symbol, added_at) VALUES(?,?)", (symbol, iso(self.clock.now())))

    def remove_watch(self, symbol: str) -> bool:
        row = self.db.one("SELECT symbol FROM watchlist WHERE symbol=?", (symbol,))
        self.db.execute("DELETE FROM watchlist WHERE symbol=?", (symbol,))
        return bool(row)

    # ------------------------------------------------------------ sohbet
    def add_chat(self, role: str, text: str) -> None:
        self.db.execute("INSERT INTO chat(ts, role, text) VALUES(?,?,?)", (iso(self.clock.now()), role, text))

    def chat_history(self, n: int = 12) -> list[dict[str, str]]:
        rows = self.db.query("SELECT role, text FROM chat ORDER BY id DESC LIMIT ?", (n,))
        return list(reversed(rows))

    # ------------------------------------------------------------ kararlar
    def recent_decisions(self, n: int = 3) -> list[dict[str, Any]]:
        rows = self.db.query("SELECT ts, market_view, actions_json, results_json FROM decisions ORDER BY id DESC LIMIT ?", (n,))
        out = []
        for r in rows:
            out.append({
                "zaman": local_str(r["ts"], self.tz),
                "yorum": r["market_view"],
                "kararlar": json.loads(r["actions_json"] or "[]"),
                "sonuclar": json.loads(r["results_json"] or "[]"),
            })
        return out
