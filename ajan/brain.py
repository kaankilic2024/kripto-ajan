"""Ajanın beyni.

ClaudeBrain : gerçek yapay zekâ (Anthropic API). Karar verir, ders çıkarır, rapor yazar, sohbet eder.
MockBrain   : API anahtarı yokken ya da demo modunda kullanılan basit kural tabanlı beyin.
              Ücret çıkmaz; sistemin uçtan uca çalıştığını görmek içindir, akıllı değildir.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Callable

from . import prompts

log = logging.getLogger(__name__)


def _dump(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=1, default=str)


class ClaudeBrain:
    name = "claude"
    P = prompts.paket("kripto")

    def __init__(self, api_key: str, model: str, research_model: str | None = None):
        import anthropic

        if not api_key:
            raise ValueError("ANTHROPIC_API_KEY boş")
        self.client = anthropic.Anthropic(api_key=api_key, max_retries=3, timeout=180)
        self.model = model
        self.research_model = research_model or model

    def _tool_call(self, system: str, user: str, tool: dict, max_tokens: int = 3000,
                   model: str | None = None) -> dict[str, Any]:
        """Modeli belirli bir aracı çağırmaya zorlar ve aracın girdisini (yapılandırılmış cevap) döner."""
        resp = self.client.messages.create(
            model=model or self.model,
            max_tokens=max_tokens,
            system=system,
            tools=[tool],
            tool_choice={"type": "tool", "name": tool["name"]},
            messages=[{"role": "user", "content": user}],
        )
        for block in resp.content:
            if block.type == "tool_use" and block.name == tool["name"]:
                return dict(block.input)
        raise RuntimeError(f"Model {tool['name']} aracını çağırmadı (stop_reason={resp.stop_reason})")

    def decide(self, context: dict[str, Any]) -> dict[str, Any]:
        user = "Güncel durum aşağıda. Analiz et ve kararını ver.\n\n" + _dump(context)
        return self._tool_call(self.P.KARAR_SISTEM, user, self.P.KARAR_ARACI)

    def research(self, headlines: list[dict[str, Any]], symbols: list[str], evren: str | None = None) -> dict[str, Any]:
        user = f"Takip listesi: {', '.join(symbols)}\n"
        if evren:
            user += f"Tüm sembol listesi (fırsat aramak için): {evren}\n"
        user += "Son 24 saatin haberleri:\n\n" + _dump(headlines)
        return self._tool_call(self.P.ARASTIRMA_SISTEM, user, self.P.ARASTIRMA_ARACI, max_tokens=2000,
                               model=self.research_model)

    def screen(self, context: dict[str, Any], picks: int = 4) -> dict[str, Any]:
        user = "Bugünkü tarama adayları ve bağlam aşağıda. Seçimini yap.\n\n" + _dump(context)
        system = self.P.TARAMA_SISTEM.replace("{secim}", str(picks))
        return self._tool_call(system, user, self.P.TARAMA_ARACI, max_tokens=2500)

    def reflect(self, info: dict[str, Any]) -> dict[str, Any]:
        user = "Kapanan işlem ve bağlamı aşağıda. Analiz et ve ders çıkar.\n\n" + _dump(info)
        return self._tool_call(self.P.DERS_SISTEM, user, self.P.DERS_ARACI, max_tokens=2000)

    def daily_report(self, context: dict[str, Any]) -> dict[str, Any]:
        user = "Bugünün verileri aşağıda. Gün sonu raporunu yaz.\n\n" + _dump(context)
        return self._tool_call(self.P.RAPOR_SISTEM, user, self.P.RAPOR_ARACI, max_tokens=2000)

    def consolidate(self, lessons: list[dict[str, Any]]) -> dict[str, Any]:
        user = "Mevcut ders listesi aşağıda. Sadeleştir.\n\n" + _dump(lessons)
        return self._tool_call(self.P.BIRLESTIR_SISTEM, user, self.P.BIRLESTIR_ARACI, max_tokens=4000)

    def chat(
        self,
        context: dict[str, Any],
        history: list[dict[str, str]],
        message: str,
        execute_tool: Callable[[str, dict], str],
    ) -> str:
        system = self.P.SOHBET_SISTEM + "\n\nGÜNCEL BAĞLAM:\n" + _dump(context)
        # Geçmişi user/assistant sırasına oturt (API art arda aynı rolü kabul etmez)
        msgs: list[dict[str, Any]] = []
        for h in history:
            role = "assistant" if h["role"] == "assistant" else "user"
            if not msgs and role == "assistant":
                continue
            if msgs and msgs[-1]["role"] == role:
                msgs[-1]["content"] += "\n" + h["text"]
            else:
                msgs.append({"role": role, "content": h["text"]})
        if msgs and msgs[-1]["role"] == "user":
            msgs[-1]["content"] += "\n" + message
        else:
            msgs.append({"role": "user", "content": message})

        for _ in range(5):  # araç kullanımı için en fazla 5 tur
            resp = self.client.messages.create(
                model=self.model, max_tokens=1500, system=system, tools=self.P.SOHBET_ARACLARI, messages=msgs
            )
            if resp.stop_reason == "tool_use":
                msgs.append({"role": "assistant", "content": resp.content})
                results = []
                for block in resp.content:
                    if block.type == "tool_use":
                        try:
                            out = execute_tool(block.name, dict(block.input))
                        except Exception as e:
                            out = f"Hata: {e}"
                        results.append({"type": "tool_result", "tool_use_id": block.id, "content": out})
                msgs.append({"role": "user", "content": results})
                continue
            text = "".join(b.text for b in resp.content if b.type == "text").strip()
            return text or "👍"
        return "Bir şeyler karıştı, tekrar sorar mısın?"


class GeminiBrain(ClaudeBrain):
    """Google Gemini ile çalışan beyin. Karar/ders/rapor mantığı ClaudeBrain ile aynı, sadece bağlantı farklı."""

    name = "gemini"
    FALLBACKS = ["gemini-3.6-flash", "gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
    TIMEOUT_MS = 120_000

    def __init__(self, api_key: str, model: str, research_model: str | None = None):
        from google import genai
        from google.genai import types

        if not api_key:
            raise ValueError("GEMINI_API_KEY boş")
        # Cevapsız kalan istek tüm çalışmayı kilitlemesin: 2 dakikada cevap gelmezse vazgeç
        self.client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=self.TIMEOUT_MS))
        self.model = model
        self.research_model = research_model or model

    @staticmethod
    def _plain(x: Any) -> Any:
        return json.loads(json.dumps(x, default=lambda o: dict(o) if hasattr(o, "keys") else list(o)))

    def _generate(self, model: str, contents, config):
        """Model bulunamazsa sıradaki modeli dener; kota dolduysa bekleyip bir kez daha dener."""
        import time

        tried, last = [], None
        for m in [model] + [f for f in self.FALLBACKS if f != model]:
            for attempt in range(2):
                try:
                    return self.client.models.generate_content(model=m, contents=contents, config=config)
                except Exception as e:
                    last, msg = e, str(e)
                    busy = any(k in msg for k in ("429", "RESOURCE_EXHAUSTED", "503", "UNAVAILABLE", "500", "INTERNAL"))
                    missing = "404" in msg or "NOT_FOUND" in msg or "not found" in msg.lower()
                    # 504 DEADLINE_EXCEEDED: Google tarafinda zaman asimi; ayni modelde
                    # israr etmek yerine siradaki modele gec (yoksa o saatin karari atlaniyordu)
                    timeout = ("timeout" in type(e).__name__.lower() or "timed out" in msg.lower()
                               or "504" in msg or "DEADLINE_EXCEEDED" in msg)
                    if timeout:
                        log.warning("Gemini %s zamaninda cevap vermedi, sıradaki model deneniyor", m)
                        tried.append(m)
                        break
                    if busy and attempt == 0:
                        log.warning("Gemini meşgul/kota (%s), 20 sn bekleyip tekrar denenecek", m)
                        time.sleep(20)
                        continue
                    if busy or missing:
                        log.warning("Gemini modeli şu an kullanılamıyor: %s, sıradaki model deneniyor", m)
                        tried.append(m)
                        break
                    raise
            else:
                continue
        raise RuntimeError(f"Gemini çağrısı başarısız ({', '.join(tried) or model}): {last}")

    def _config(self, system: str, tools: list[dict], max_tokens: int, force: str | None = None):
        from google.genai import types

        decls = [types.FunctionDeclaration(name=t["name"], description=t["description"],
                                           parameters_json_schema=t["input_schema"]) for t in tools]
        fc = (types.FunctionCallingConfig(mode="ANY", allowed_function_names=[force]) if force
              else types.FunctionCallingConfig(mode="AUTO"))
        return types.GenerateContentConfig(
            system_instruction=system,
            max_output_tokens=max(max_tokens, 8192),  # düşünen modeller düşünce için de token harcar
            tools=[types.Tool(function_declarations=decls)],
            tool_config=types.ToolConfig(function_calling_config=fc),
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )

    def _tool_call(self, system: str, user: str, tool: dict, max_tokens: int = 3000,
                   model: str | None = None) -> dict[str, Any]:
        resp = self._generate(model or self.model, user, self._config(system, [tool], max_tokens, tool["name"]))
        for fc in resp.function_calls or []:
            if fc.name == tool["name"]:
                return self._plain(fc.args or {})
        raise RuntimeError(f"Gemini {tool['name']} aracını çağırmadı")

    def chat(self, context, history, message, execute_tool) -> str:
        from google.genai import types

        system = self.P.SOHBET_SISTEM + "\n\nGÜNCEL BAĞLAM:\n" + _dump(context)
        contents = []
        for h in history:
            role = "model" if h["role"] == "assistant" else "user"
            contents.append(types.Content(role=role, parts=[types.Part(text=h["text"])]))
        contents.append(types.Content(role="user", parts=[types.Part(text=message)]))
        config = self._config(system, self.P.SOHBET_ARACLARI, 1500)
        for _ in range(5):
            resp = self._generate(self.model, contents, config)
            calls = resp.function_calls or []
            if not calls:
                return (resp.text or "").strip() or "👍"
            contents.append(resp.candidates[0].content)
            parts = []
            for fc in calls:
                try:
                    out = execute_tool(fc.name, self._plain(fc.args or {}))
                except Exception as e:
                    out = f"Hata: {e}"
                parts.append(types.Part.from_function_response(name=fc.name, response={"sonuc": out}))
            contents.append(types.Content(role="user", parts=parts))
        return "Bir şeyler karıştı, tekrar sorar mısın?"


class MockBrain:
    """Basit kurallar: RSI düşükse al, yüksekse sat. Sadece sistemi denemek için."""

    name = "mock"

    def decide(self, context: dict[str, Any]) -> dict[str, Any]:
        held = {p["sembol"]: p for p in context["portfoy"]["pozisyonlar"]}
        actions = []
        for sym, snap in context["piyasa"].items():
            rsi = snap.get("rsi14")
            price = snap.get("fiyat")
            if rsi is None or not price:
                continue
            if sym not in held and rsi < 35:
                actions.append({
                    "sembol": sym, "eylem": "al", "oran_yuzde": 15, "guven": 0.7,
                    "stop_loss": price * 0.96, "kar_al": price * 1.07,
                    "gerekce": f"RSI {rsi:.0f} ile aşırı satım bölgesinde, tepki yükselişi bekleniyor. "
                               f"Stop %4 altı, hedef %7 üstü.",
                })
            elif sym in held and rsi > 68:
                actions.append({
                    "sembol": sym, "eylem": "sat", "oran_yuzde": 100, "guven": 0.7,
                    "gerekce": f"RSI {rsi:.0f} ile aşırı alım bölgesinde, kâr alınıyor.",
                })
        return {
            "piyasa_yorumu": f"[Deneme beyni] {len(context['piyasa'])} coin tarandı, {len(actions)} işlem sinyali.",
            "islemler": actions,
            "kendime_notlar": [],
        }

    def research(self, headlines, symbols, evren=None) -> dict[str, Any]:
        return {"genel_duygu": "notr", "ozet": f"[Deneme beyni] {len(headlines)} haber var, analiz yapılmadı.",
                "onemli_haberler": []}

    def screen(self, context: dict[str, Any], picks: int = 4) -> dict[str, Any]:
        best = sorted(context.get("adaylar", []), key=lambda a: -a.get("puan", 0))[:picks]
        return {"yorum": f"[Deneme beyni] {len(context.get('adaylar', []))} aday içinden puanı en yüksekler seçildi.",
                "secilenler": [{"sembol": a["sembol"], "neden": ", ".join(a.get("sinyaller", [])) or "yüksek puan",
                                "izleme_plani": "Trend sürerse geri çekilmede alım düşünülür."} for a in best]}

    def reflect(self, info: dict[str, Any]) -> dict[str, Any]:
        sym = info["sembol"].split("/")[0].lower()
        win = info["kar_zarar_yuzde"] > 0
        exit_src = info.get("cikis_nedeni", "")
        if "stop_loss" in exit_src:
            text = "RSI dip alımları düşüş trendinde stopla sonuçlanabiliyor; trend aşağıyken dip alımında temkinli ol."
        elif win:
            text = "RSI aşırı satım bölgesinden yapılan alımlar tepki yükselişinde kârla kapanabiliyor."
        else:
            text = "RSI sinyaliyle çıkılan işlemlerde komisyon kârı eritebiliyor; hedefi komisyonun üstünde tut."
        same = [l["id"] for l in info.get("mevcut_dersler", []) if l["ders"] == text]
        if same:
            return {"analiz": "[Deneme beyni] Mevcut ders doğrulandı.", "hukum": "belirsiz", "guclendir": same}
        return {
            "analiz": f"[Deneme beyni] İşlem %{info['kar_zarar_yuzde']:.2f} ile kapandı.",
            "hukum": "dogru_karar" if win else "hatali_karar",
            "yeni_dersler": [{"ders": text, "etiketler": [sym, "genel"], "onem": 3}],
        }

    def daily_report(self, context: dict[str, Any]) -> dict[str, Any]:
        pf = context["portfoy"]
        return {
            "rapor": (
                f"[Deneme beyni] Gün sonu\nToplam varlık: {pf['toplam_varlik']:,.0f} "
                f"(bugün %{pf['bugunku_getiri_yuzde']:.2f}, toplam %{pf['toplam_getiri_yuzde']:.2f})\n"
                f"Bugünkü işlem: {len(context['bugunku_islemler'])}\n"
                f"Bugün öğrenilen ders: {len(context['bugunku_dersler'])}"
            ),
            "yarin_notlari": [],
        }

    def consolidate(self, lessons: list[dict[str, Any]]) -> dict[str, Any]:
        seen, out = set(), []
        for l in sorted(lessons, key=lambda x: -x["onem"]):
            if l["ders"] not in seen:
                seen.add(l["ders"])
                out.append(l)
        return {"dersler": out[:25]}

    def chat(self, context, history, message, execute_tool) -> str:
        low = message.lower()
        if low.startswith(("hatırla", "hatirla", "talimat")):
            text = message.split(" ", 1)[1] if " " in message else message
            return execute_tool("talimat_kaydet", {"talimat": text})
        pf = context["portfoy"]
        return (
            "Şu an deneme beyniyle çalışıyorum, gerçek sohbet için .env'e ANTHROPIC_API_KEY eklenmeli.\n"
            f"Toplam varlık: {pf['toplam_varlik']:,.0f}, açık pozisyon: {len(pf['pozisyonlar'])}.\n"
            "Kalıcı talimat vermek için mesaja 'hatırla ...' diye başla."
        )


def make_brain(settings) -> ClaudeBrain | MockBrain:
    if settings.brain == "gemini":
        brain = GeminiBrain(settings.gemini_api_key, settings.gemini_model, settings.gemini_research_model)
    elif settings.brain == "claude":
        brain = ClaudeBrain(settings.anthropic_api_key, settings.model, settings.research_model)
    else:
        return MockBrain()
    brain.P = prompts.paket(getattr(settings, "piyasa", "kripto"))
    return brain
