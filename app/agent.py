import asyncio
import re
import time
from dataclasses import dataclass, field
from typing import AsyncGenerator, Optional

import httpx

from app.config import Settings
from app.database import Database
from app.tools import DispatchToolkit


@dataclass
class CallContext:
    call_sid: str
    caller_phone: str
    called_phone: str
    category: Optional[str] = None
    address: Optional[str] = None
    unit: Optional[str] = None
    description: str = ""
    ticket_id: Optional[str] = None
    last_interrupt_note: Optional[str] = None
    history: list[dict[str, str]] = field(default_factory=list)


def _extract_address(text: str) -> Optional[str]:
    m = re.search(
        r"(\d{2,5}\s+[A-Za-z0-9\s\.]{2,32}?(?:Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Drive|Dr|Lane|Ln|Way|Plaza|Court|Ct))",
        text,
        re.IGNORECASE,
    )
    if m:
        return m.group(1).strip()
    return None


def _extract_unit(text: str) -> Optional[str]:
    m = re.search(r"\b(?:unit|apt|apartment|suite|ste|floor|room)\b\s*#?\s*([A-Za-z0-9\-]+)", text, re.IGNORECASE)
    if m:
        return m.group(1).upper()
    return None


def _detect_category(text: str) -> Optional[str]:
    lower = text.lower()
    if any(w in lower for w in ("electrical", "panel", "spark", "breaker", "power", "outage", "short circuit")):
        if any(w in lower for w in ("pipe", "water", "flood", "leak")):
            return "multi_hazard"
        return "electrical"
    if any(w in lower for w in ("pipe", "water", "flood", "leak", "plumb", "burst", "valve", "drain")):
        return "plumbing"
    if any(w in lower for w in ("hvac", "ac", "air conditioning", "heater", "furnace", "freezer", "cooler", "chiller")):
        return "hvac"
    if any(w in lower for w in ("elevator", "lift", "trapped", "stuck between floors")):
        return "elevator"
    return None


class VoiceDispatchAgent:
    """Real-time voice AI agent with deterministic tool calling, optional Gemini streaming, and barge-in cancellation."""

    def __init__(self, settings: Settings, db: Database, toolkit: DispatchToolkit) -> None:
        self.settings = settings
        self.db = db
        self.toolkit = toolkit

    async def handle_prompt(
        self,
        ctx: CallContext,
        utterance: str,
        cancel_event: asyncio.Event,
    ) -> tuple[str, float, bool]:
        """Process caller utterance, execute real dispatch tools, and prepare spoken reply."""
        t0 = time.perf_counter()
        ctx.history.append({"role": "user", "content": utterance})
        ctx.description = (ctx.description + " " + utterance).strip()

        extracted_addr = _extract_address(utterance)
        extracted_unit = _extract_unit(utterance)
        detected_cat = _detect_category(utterance)
        lower = utterance.lower()

        has_electrical_hazard = any(w in lower for w in ("electrical", "panel", "spark", "live wire", "breaker"))
        is_correction = any(w in lower for w in ("wait", "actually", "sorry", "not ", "correction", "change"))

        spoken_reply = ""

        # Case 1: Active work order already exists -> handle closing, mid-call corrections, hazard escalation, or status checks
        if ctx.ticket_id:
            is_closing = any(w in lower for w in ("thank", "goodbye", "bye", "that's all", "all set")) and not is_correction and not extracted_unit and not extracted_addr
            if is_closing:
                spoken_reply = (
                    f"You are all set. Ticket {ctx.ticket_id} is locked in for {ctx.address}"
                    + (f", Unit {ctx.unit}" if ctx.unit else "")
                    + ". Reply STATUS to your confirmation text anytime for live ETA updates. Stay safe, goodbye."
                )
            elif extracted_unit or extracted_addr or has_electrical_hazard or is_correction:
                new_unit = extracted_unit or ctx.unit
                new_addr = extracted_addr or ctx.address
                ctx.unit = new_unit
                ctx.address = new_addr

                if has_electrical_hazard:
                    triage = await self.toolkit.assess_triage_severity(
                        ctx.call_sid, "multi_hazard", ctx.description, has_electrical_or_life_safety=True
                    )
                    updated = await self.toolkit.update_active_work_order(
                        ctx.call_sid,
                        unit=new_unit,
                        address=new_addr,
                        category="multi_hazard",
                        severity="P1-CRITICAL",
                        safety_protocol=triage["safety_protocol"],
                        description_append=utterance,
                        reassign_multi_hazard=True,
                    )
                    if updated:
                        sms_body = (
                            f"[FieldPulse URGENT UPDATE {updated['ticket_id']}] Upgraded to P1-CRITICAL Multi-Hazard at "
                            f"{updated['address']}" + (f" Unit {updated['unit']}" if updated.get("unit") else "") +
                            f". Rapid Unit {updated['technician_name']} dispatched (ETA {updated['eta_minutes']} min). "
                            f"SAFETY: {updated['safety_protocol']}"
                        )
                        await self.toolkit.send_dispatch_sms(ctx.call_sid, updated["ticket_id"], ctx.caller_phone, sms_body)
                        spoken_reply = (
                            f"Got it, thank you for interrupting. I updated ticket {updated['ticket_id']} to "
                            f"{updated['address']}" + (f", Unit {updated['unit']}" if updated.get("unit") else "") +
                            f", and upgraded this to P1 Critical Multi-Hazard. "
                            f"Stay clear of the wet area near the electrical panel. "
                            f"I reassigned our dual-trade rapid unit, {updated['technician_name']}, arriving in "
                            f"{updated['eta_minutes']} minutes, and texted you the updated dispatch confirmation."
                        )
                else:
                    updated = await self.toolkit.update_active_work_order(
                        ctx.call_sid,
                        unit=new_unit,
                        address=new_addr,
                        description_append=utterance,
                    )
                    if updated:
                        sms_body = (
                            f"[FieldPulse UPDATE {updated['ticket_id']}] Location updated to {updated['address']}"
                            + (f" Unit {updated['unit']}" if updated.get("unit") else "")
                            + f". Technician {updated['technician_name']} notified (ETA {updated['eta_minutes']} min)."
                        )
                        await self.toolkit.send_dispatch_sms(ctx.call_sid, updated["ticket_id"], ctx.caller_phone, sms_body)
                        spoken_reply = (
                            f"Updated immediately. Ticket {updated['ticket_id']} now points to {updated['address']}"
                            + (f", Unit {updated['unit']}" if updated.get("unit") else "")
                            + f". {updated['technician_name']} has the corrected unit and is still {updated['eta_minutes']} minutes away."
                        )
            elif any(w in lower for w in ("supervisor", "human", "manager", "escalate")):
                await self.toolkit.escalate_to_supervisor(ctx.call_sid, "Caller requested live supervisor", ctx.ticket_id)
                spoken_reply = (
                    f"I have escalated ticket {ctx.ticket_id} to our on-call operations supervisor. "
                    f"They are reviewing your live transcript right now and will call you back within two minutes."
                )
            elif any(w in lower for w in ("thank", "goodbye", "bye", "that's all", "all set")):
                spoken_reply = (
                    f"You are all set. Reply STATUS to your confirmation text anytime for live ETA updates. Stay safe, goodbye."
                )
            else:
                wo = self.db.get_work_order_by_call(ctx.call_sid)
                if wo:
                    spoken_reply = (
                        f"Your ticket {wo['ticket_id']} is active with {wo['technician_name']}, ETA {wo['eta_minutes']} minutes. "
                        f"Tell me if any safety conditions change or press zero to reach a supervisor."
                    )

        # Case 2: No work order yet -> collect missing address/category or dispatch immediately
        else:
            if extracted_addr:
                ctx.address = extracted_addr
            if extracted_unit:
                ctx.unit = extracted_unit
            if detected_cat:
                ctx.category = detected_cat

            if not ctx.category:
                spoken_reply = (
                    "I am here to help right away. Is this a plumbing leak, an electrical issue, HVAC, or an elevator emergency, and what is your street address?"
                )
            elif not ctx.address:
                spoken_reply = (
                    f"Understood, this sounds like a {ctx.category.replace('_', ' ')} emergency. "
                    f"What is your exact street address and unit number so I can dispatch the nearest certified technician?"
                )
            else:
                triage = await self.toolkit.assess_triage_severity(
                    ctx.call_sid, ctx.category, ctx.description, has_electrical_or_life_safety=has_electrical_hazard
                )
                wo = await self.toolkit.match_and_dispatch_technician(
                    call_sid=ctx.call_sid,
                    caller_phone=ctx.caller_phone,
                    address=ctx.address,
                    unit=ctx.unit or "Main",
                    category=triage["category"],
                    severity=triage["severity"],
                    description=ctx.description,
                    safety_protocol=triage["safety_protocol"],
                )
                ctx.ticket_id = wo["ticket_id"]
                sms_body = (
                    f"[FieldPulse {wo['ticket_id']}] {wo['severity']} {wo['category'].upper()} dispatched to "
                    f"{wo['address']} Unit {wo['unit']}. Tech: {wo['technician_name']} (ETA {wo['eta_minutes']} min). "
                    f"Reply STATUS or CANCEL."
                )
                await self.toolkit.send_dispatch_sms(ctx.call_sid, wo["ticket_id"], ctx.caller_phone, sms_body)
                spoken_reply = (
                    f"I have logged {wo['severity']} ticket {wo['ticket_id']} for {wo['address']}, Unit {wo['unit']}. "
                    f"First, for your safety: {wo['safety_protocol']} "
                    f"I just dispatched {wo['technician_name']}, who is {wo['eta_minutes']} minutes away, "
                    f"and sent an SMS confirmation to your phone. Did I get the unit and details right?"
                )

        # Optional Gemini polish when GEMINI_API_KEY is configured and mode is gemini
        if self.settings.effective_ai_mode == "gemini" and spoken_reply:
            polished = await self._try_gemini_polish(ctx, utterance, spoken_reply)
            if polished:
                spoken_reply = polished

        ttft_ms = round((time.perf_counter() - t0) * 1000, 1)
        return spoken_reply, ttft_ms, cancel_event.is_set()

    async def _try_gemini_polish(self, ctx: CallContext, utterance: str, draft_reply: str) -> Optional[str]:
        """Use Google Gemini to make the dispatch response even more natural while preserving all exact ticket facts."""
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.settings.gemini_model}:generateContent?key={self.settings.gemini_api_key}"
        )
        prompt = (
            "You are FieldPulse AI, a calm, ultra-clear emergency voice dispatcher on a live phone call. "
            "Rewrite the draft spoken response in 2-3 concise spoken sentences with NO markdown, NO bullet points, "
            "and preserve EVERY exact ticket ID, address, unit, technician name, ETA, and safety instruction verbatim. "
            f"Caller said: {utterance}. "
            f"Draft response: {draft_reply}"
        )
        try:
            async with httpx.AsyncClient(timeout=3.5) as client:
                r = await client.post(
                    url,
                    json={"contents": [{"parts": [{"text": prompt}]}]},
                )
                if r.status_code == 200:
                    data = r.json()
                    text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
                    if text and len(text) < 600:
                        return text.replace("*", "")
        except Exception:
            return None
        return None

    async def stream_tokens(
        self,
        text: str,
        cancel_event: asyncio.Event,
        chunk_delay_sec: float = 0.015,
    ) -> AsyncGenerator[tuple[str, bool], None]:
        """Stream spoken text word-by-word to Twilio ConversationRelay with instant barge-in cancellation."""
        words = text.split(" ")
        for idx, word in enumerate(words):
            if cancel_event.is_set():
                return
            token = word if idx == len(words) - 1 else word + " "
            yield token, False
            if chunk_delay_sec > 0:
                await asyncio.sleep(chunk_delay_sec)
        if not cancel_event.is_set():
            yield "", True
