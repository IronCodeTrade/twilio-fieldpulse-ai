import time
import uuid
from typing import Any, Optional

from app.database import Database, EventBus
from app.twilio_service import TwilioService


SAFETY_PROTOCOLS = {
    ("plumbing", "P1-CRITICAL"): "Shut off the main water valve immediately and keep everyone away from standing water near electrical panels.",
    ("plumbing", "P2-URGENT"): "Close the nearest isolation valve under the fixture and place towels or a bucket to limit water spread.",
    ("electrical", "P1-CRITICAL"): "Do not touch wet surfaces or the panel. Evacuate the room and cut the main breaker only if it is dry and safe.",
    ("hvac", "P1-CRITICAL"): "Power down the HVAC unit at the disconnect switch and ventilate the area immediately.",
    ("elevator", "P1-CRITICAL"): "Keep passengers calm inside the cab, do not pry doors open, and maintain intercom contact until our QEI technician arrives.",
    ("multi_hazard", "P1-CRITICAL"): "Evacuate the immediate zone immediately. Do not touch water near live wiring. Our rapid-response dual-trade unit is en route.",
}


class DispatchToolkit:
    """Autonomous tool-calling layer executed during live Twilio ConversationRelay calls."""

    def __init__(self, db: Database, twilio: TwilioService, bus: EventBus) -> None:
        self.db = db
        self.twilio = twilio
        self.bus = bus

    async def assess_triage_severity(
        self, call_sid: str, category: str, description: str, has_electrical_or_life_safety: bool = False
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        lower = description.lower()
        p1_keywords = (
            "burst", "flood", "gushing", "sparking", "electrical", "panel", "smoke", "trapped",
            "gas", "fire", "freezer", "40 degrees", "live wire", "emergency", "leaking fast",
        )
        is_p1 = has_electrical_or_life_safety or any(k in lower for k in p1_keywords)
        severity = "P1-CRITICAL" if is_p1 else "P2-URGENT"
        effective_category = "multi_hazard" if (category == "plumbing" and ("electrical" in lower or "panel" in lower or "spark" in lower)) else category
        protocol = SAFETY_PROTOCOLS.get(
            (effective_category, severity),
            SAFETY_PROTOCOLS.get((category, severity), "Keep the area clear and wait for our certified technician."),
        )
        result = {
            "category": effective_category,
            "severity": severity,
            "safety_protocol": protocol,
        }
        latency_ms = (time.perf_counter() - t0) * 1000
        ev = self.db.log_tool_event(
            call_sid,
            "assess_triage_severity",
            {"category": category, "has_electrical_or_life_safety": has_electrical_or_life_safety},
            result,
            latency_ms,
        )
        await self.bus.publish("tool_event", ev)
        return result

    async def match_and_dispatch_technician(
        self,
        call_sid: str,
        caller_phone: str,
        address: str,
        unit: str,
        category: str,
        severity: str,
        description: str,
        safety_protocol: str,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        tech = self.db.find_available_technician(category)
        ticket_id = f"FP-{uuid.uuid4().hex[:6].upper()}"
        wo = self.db.create_work_order(
            ticket_id=ticket_id,
            call_sid=call_sid,
            caller_phone=caller_phone,
            address=address,
            unit=unit,
            category=category,
            severity=severity,
            description=description,
            safety_protocol=safety_protocol,
            technician=tech,
        )
        latency_ms = (time.perf_counter() - t0) * 1000
        ev = self.db.log_tool_event(
            call_sid,
            "match_and_dispatch_technician",
            {"address": address, "unit": unit, "category": category, "severity": severity},
            {"ticket_id": ticket_id, "technician": wo["technician_name"], "eta_minutes": wo["eta_minutes"]},
            latency_ms,
        )
        await self.bus.publish("tool_event", ev)
        await self.bus.publish("work_order", wo)
        return wo

    async def update_active_work_order(
        self,
        call_sid: str,
        unit: Optional[str] = None,
        address: Optional[str] = None,
        severity: Optional[str] = None,
        category: Optional[str] = None,
        safety_protocol: Optional[str] = None,
        description_append: Optional[str] = None,
        reassign_multi_hazard: bool = False,
    ) -> Optional[dict[str, Any]]:
        t0 = time.perf_counter()
        existing = self.db.get_work_order_by_call(call_sid)
        if not existing:
            return None

        updates: dict[str, Any] = {}
        if unit:
            updates["unit"] = unit
        if address:
            updates["address"] = address
        if severity:
            updates["severity"] = severity
            if severity == "P1-CRITICAL":
                updates["escalated"] = 1
        if category:
            updates["category"] = category
        if safety_protocol:
            updates["safety_protocol"] = safety_protocol
        if description_append:
            updates["description"] = f"{existing['description']} | Update: {description_append}"

        if reassign_multi_hazard and existing.get("category") != "multi_hazard":
            rapid_tech = self.db.find_available_technician("multi_hazard")
            if rapid_tech:
                if existing.get("technician_id"):
                    self.db.set_technician_status(existing["technician_id"], "available")
                self.db.set_technician_status(rapid_tech["id"], "dispatched")
                updates["technician_id"] = rapid_tech["id"]
                updates["technician_name"] = rapid_tech["name"]
                updates["eta_minutes"] = rapid_tech["eta_minutes"]

        updated = self.db.update_work_order(existing["ticket_id"], **updates)
        latency_ms = (time.perf_counter() - t0) * 1000
        ev = self.db.log_tool_event(
            call_sid,
            "update_active_work_order",
            {"ticket_id": existing["ticket_id"], "updates": updates},
            {"ticket_id": existing["ticket_id"], "status": "updated", "technician": updated["technician_name"] if updated else None},
            latency_ms,
        )
        await self.bus.publish("tool_event", ev)
        if updated:
            await self.bus.publish("work_order", updated)
        return updated

    async def send_dispatch_sms(self, call_sid: str, ticket_id: str, to_number: str, body: str) -> dict[str, Any]:
        t0 = time.perf_counter()
        sent = self.twilio.send_sms(to_number=to_number, body=body)
        record = self.db.log_sms(
            direction="outbound",
            call_sid=call_sid,
            ticket_id=ticket_id,
            to_number=to_number,
            from_number=sent["from_number"],
            body=body,
            twilio_sid=sent["twilio_sid"],
            delivery_mode=sent["delivery_mode"],
        )
        latency_ms = (time.perf_counter() - t0) * 1000
        ev = self.db.log_tool_event(
            call_sid,
            "send_dispatch_sms",
            {"ticket_id": ticket_id, "to": to_number},
            {"twilio_sid": sent["twilio_sid"], "delivery_mode": sent["delivery_mode"]},
            latency_ms,
        )
        await self.bus.publish("tool_event", ev)
        await self.bus.publish("sms_message", record)
        return record

    async def escalate_to_supervisor(self, call_sid: str, reason: str, ticket_id: Optional[str] = None) -> dict[str, Any]:
        t0 = time.perf_counter()
        if ticket_id:
            updated = self.db.update_work_order(ticket_id, escalated=1, status="ESCALATED")
            if updated:
                await self.bus.publish("work_order", updated)
        result = {"escalated": True, "supervisor_desk": "On-Call Ops Desk #1", "reason": reason}
        latency_ms = (time.perf_counter() - t0) * 1000
        ev = self.db.log_tool_event(
            call_sid,
            "escalate_to_supervisor",
            {"ticket_id": ticket_id, "reason": reason},
            result,
            latency_ms,
        )
        await self.bus.publish("tool_event", ev)
        return result
