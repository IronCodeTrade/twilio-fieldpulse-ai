import asyncio
import json
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.agent import CallContext, VoiceDispatchAgent
from app.config import Settings, get_settings
from app.database import Database, EventBus
from app.tools import DispatchToolkit
from app.twilio_service import TwilioService

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


class OutboundCallRequest(BaseModel):
    to_number: str
    note: str = "FieldPulse AI outbound check-in"


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()
    db = Database(cfg.db_path)
    bus = EventBus()
    twilio_svc = TwilioService(cfg)
    toolkit = DispatchToolkit(db, twilio_svc, bus)
    agent = VoiceDispatchAgent(cfg, db, toolkit)

    app = FastAPI(title="FieldPulse AI — Twilio Voice AI Agent", version="1.0.0")
    app.state.settings = cfg
    app.state.db = db
    app.state.bus = bus
    app.state.twilio = twilio_svc
    app.state.toolkit = toolkit
    app.state.agent = agent

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    async def root() -> FileResponse:
        return FileResponse(str(STATIC_DIR / "index.html"))

    @app.get("/health")
    async def health() -> dict[str, Any]:
        state = db.get_dashboard_state()
        return {
            "status": "ok",
            "app": cfg.app_name,
            "twilio_configured": cfg.twilio_configured,
            "twilio_phone_number": cfg.twilio_phone_number,
            "ai_mode": cfg.effective_ai_mode,
            "tts_provider": cfg.tts_provider,
            "transcription_provider": cfg.transcription_provider,
            "metrics": state["metrics"],
        }

    @app.get("/api/dashboard/state")
    async def dashboard_state() -> dict[str, Any]:
        state = db.get_dashboard_state()
        state["config"] = {
            "twilio_configured": cfg.twilio_configured,
            "twilio_phone_number": cfg.twilio_phone_number,
            "ai_mode": cfg.effective_ai_mode,
            "tts_provider": cfg.tts_provider,
            "transcription_provider": cfg.transcription_provider,
            "ws_url": twilio_svc.build_conversation_relay_ws_url(),
        }
        return state

    @app.post("/api/demo/reset")
    async def reset_demo() -> dict[str, Any]:
        db.reset_demo()
        await bus.publish("reset", {"ok": True})
        return {"ok": True}

    @app.post("/api/calls/outbound")
    async def trigger_outbound(req: OutboundCallRequest, request: Request) -> dict[str, Any]:
        if not req.to_number.startswith("+") or len(req.to_number) < 8:
            raise HTTPException(status_code=400, detail="Phone number must be in E.164 format, e.g. +15551234567")
        scheme = request.headers.get("x-forwarded-proto", request.url.scheme)
        host = request.headers.get("x-forwarded-host", request.headers.get("host", "localhost:8000"))
        webhook_url = f"{scheme}://{host}/twiml/voice"
        res = twilio_svc.trigger_outbound_call(req.to_number, webhook_url)
        session = db.upsert_call_session(
            call_sid=res["call_sid"],
            caller_phone=req.to_number,
            called_phone=cfg.twilio_phone_number,
            status="outbound_" + res["status"],
            ai_mode=cfg.effective_ai_mode,
        )
        await bus.publish("call_session", session)
        return {"call_sid": res["call_sid"], "status": res["status"], "mode": res["mode"], "webhook_url": webhook_url}

    @app.post("/twiml/voice")
    async def twiml_voice(request: Request) -> Response:
        form = dict(await request.form())
        sig = request.headers.get("X-Twilio-Signature", "")
        scheme = request.headers.get("x-forwarded-proto", request.url.scheme)
        host = request.headers.get("x-forwarded-host", request.headers.get("host", "localhost:8000"))
        full_url = f"{scheme}://{host}{request.url.path}"

        if not twilio_svc.validate_signature(full_url, form, sig):
            raise HTTPException(status_code=403, detail="Invalid X-Twilio-Signature")

        call_sid = str(form.get("CallSid", f"CA{uuid.uuid4().hex[:16]}"))
        caller = str(form.get("From", "+15550199999"))
        called = str(form.get("To", cfg.twilio_phone_number))

        session = db.upsert_call_session(
            call_sid=call_sid,
            caller_phone=caller,
            called_phone=called,
            status="active",
            ai_mode=cfg.effective_ai_mode,
        )
        await bus.publish("call_session", session)

        ws_url = twilio_svc.build_conversation_relay_ws_url(host_header=host, scheme=scheme)
        xml = twilio_svc.build_voice_twiml(ws_url=ws_url, call_sid=call_sid)
        return Response(content=xml, media_type="application/xml")

    @app.post("/twiml/sms")
    async def twiml_sms(request: Request) -> Response:
        form = dict(await request.form())
        sig = request.headers.get("X-Twilio-Signature", "")
        scheme = request.headers.get("x-forwarded-proto", request.url.scheme)
        host = request.headers.get("x-forwarded-host", request.headers.get("host", "localhost:8000"))
        full_url = f"{scheme}://{host}{request.url.path}"

        if not twilio_svc.validate_signature(full_url, form, sig):
            raise HTTPException(status_code=403, detail="Invalid X-Twilio-Signature")

        from_number = str(form.get("From", "+15550199999"))
        to_number = str(form.get("To", cfg.twilio_phone_number))
        body = str(form.get("Body", "")).strip()
        msg_sid = str(form.get("MessageSid", f"SM{uuid.uuid4().hex[:30]}"))

        wo = db.get_latest_work_order_by_phone(from_number)
        inbound_rec = db.log_sms(
            direction="inbound",
            call_sid=wo["call_sid"] if wo else None,
            ticket_id=wo["ticket_id"] if wo else None,
            to_number=to_number,
            from_number=from_number,
            body=body,
            twilio_sid=msg_sid,
            delivery_mode="twilio_webhook",
        )
        await bus.publish("sms_message", inbound_rec)

        cmd = body.upper()
        if not wo:
            reply = "FieldPulse AI: No active dispatch found for this number. Call our hotline anytime for immediate dispatch."
        elif "STATUS" in cmd or "ETA" in cmd:
            reply = (
                f"FieldPulse {wo['ticket_id']}: Status {wo['status']} ({wo['severity']}). "
                f"Tech {wo['technician_name']} en route to {wo['address']} Unit {wo['unit']}, ETA {wo['eta_minutes']} min."
            )
        elif "CANCEL" in cmd:
            updated = db.update_work_order(wo["ticket_id"], status="CANCELLED")
            if wo.get("technician_id"):
                db.set_technician_status(wo["technician_id"], "available")
            if updated:
                await bus.publish("work_order", updated)
            reply = f"FieldPulse {wo['ticket_id']} has been CANCELLED and {wo['technician_name']} released."
        elif "ARRIVED" in cmd:
            updated = db.update_work_order(wo["ticket_id"], status="ON_SITE", eta_minutes=0)
            if updated:
                await bus.publish("work_order", updated)
            reply = f"FieldPulse {wo['ticket_id']}: Technician arrival confirmed. Status updated to ON_SITE."
        else:
            updated = db.update_work_order(wo["ticket_id"], description=f"{wo['description']} | SMS note: {body}")
            if updated:
                await bus.publish("work_order", updated)
            reply = f"FieldPulse {wo['ticket_id']}: Note added for {wo['technician_name']}. Reply STATUS for live ETA."

        outbound_rec = db.log_sms(
            direction="outbound",
            call_sid=wo["call_sid"] if wo else None,
            ticket_id=wo["ticket_id"] if wo else None,
            to_number=from_number,
            from_number=to_number,
            body=reply,
            twilio_sid=f"SM{uuid.uuid4().hex[:30]}",
            delivery_mode="twiml_reply",
        )
        await bus.publish("sms_message", outbound_rec)
        return Response(content=twilio_svc.build_sms_twiml(reply), media_type="application/xml")

    @app.websocket("/ws/conversation-relay")
    async def conversation_relay_ws(websocket: WebSocket) -> None:
        """Spec-compliant Twilio ConversationRelay WebSocket handler with real-time barge-in."""
        await websocket.accept()
        ctx: CallContext | None = None
        active_stream_task: asyncio.Task[None] | None = None
        cancel_event = asyncio.Event()

        async def _cancel_active_stream() -> None:
            nonlocal active_stream_task
            cancel_event.set()
            if active_stream_task and not active_stream_task.done():
                try:
                    await asyncio.wait_for(active_stream_task, timeout=0.5)
                except (asyncio.TimeoutError, asyncio.CancelledError):
                    active_stream_task.cancel()
            active_stream_task = None

        async def _stream_response(reply_text: str, ttft_ms: float, delay_sec: float = 0.015) -> None:
            assert ctx is not None
            turn = db.add_transcript_turn(ctx.call_sid, "assistant", reply_text, ttft_ms=ttft_ms)
            await bus.publish("transcript_turn", turn)
            async for token, is_last in agent.stream_tokens(reply_text, cancel_event, chunk_delay_sec=delay_sec):
                await websocket.send_json({"type": "text", "token": token, "last": is_last})

        try:
            while True:
                raw = await websocket.receive_text()
                msg = json.loads(raw)
                msg_type = msg.get("type", "")

                if msg_type == "setup":
                    call_sid = msg.get("callSid") or f"CA{uuid.uuid4().hex[:16]}"
                    caller = msg.get("from", "+15550199999")
                    called = msg.get("to", cfg.twilio_phone_number)
                    session_id = msg.get("sessionId", f"VX{uuid.uuid4().hex[:16]}")
                    ctx = CallContext(call_sid=call_sid, caller_phone=caller, called_phone=called)
                    session = db.upsert_call_session(
                        call_sid=call_sid,
                        caller_phone=caller,
                        called_phone=called,
                        session_id=session_id,
                        status="active",
                        ai_mode=cfg.effective_ai_mode,
                    )
                    await bus.publish("call_session", session)
                    await bus.publish("wire_frame", {"direction": "in", "call_sid": call_sid, "frame": msg})

                elif msg_type == "prompt":
                    if ctx is None:
                        ctx = CallContext(call_sid=f"CA{uuid.uuid4().hex[:16]}", caller_phone="+15550199999", called_phone=cfg.twilio_phone_number)
                        db.upsert_call_session(ctx.call_sid, ctx.caller_phone, ctx.called_phone, status="active", ai_mode=cfg.effective_ai_mode)

                    utterance = str(msg.get("voicePrompt", "")).strip()
                    if not utterance:
                        continue

                    await _cancel_active_stream()
                    cancel_event = asyncio.Event()

                    user_turn = db.add_transcript_turn(ctx.call_sid, "caller", utterance)
                    await bus.publish("transcript_turn", user_turn)
                    await bus.publish("wire_frame", {"direction": "in", "call_sid": ctx.call_sid, "frame": msg})

                    delay_sec = float(msg.get("tokenDelaySec", 0.015))
                    reply_text, ttft_ms, _ = await agent.handle_prompt(ctx, utterance, cancel_event)
                    active_stream_task = asyncio.create_task(_stream_response(reply_text, ttft_ms, delay_sec=delay_sec))

                elif msg_type == "interrupt":
                    await _cancel_active_stream()
                    partial = str(msg.get("utteranceUntilInterrupt", ""))
                    if ctx:
                        count = db.record_barge_in(ctx.call_sid, partial)
                        ctx.last_interrupt_note = partial
                        await bus.publish(
                            "barge_in",
                            {"call_sid": ctx.call_sid, "utteranceUntilInterrupt": partial, "barge_in_count": count},
                        )
                        await bus.publish("wire_frame", {"direction": "in", "call_sid": ctx.call_sid, "frame": msg})

                elif msg_type == "dtmf":
                    digit = str(msg.get("digit", ""))
                    if ctx:
                        await _cancel_active_stream()
                        cancel_event = asyncio.Event()
                        await bus.publish("wire_frame", {"direction": "in", "call_sid": ctx.call_sid, "frame": msg})
                        if digit == "0":
                            await toolkit.escalate_to_supervisor(ctx.call_sid, "Caller pressed DTMF 0", ctx.ticket_id)
                            reply = "Connecting your incident to our on-call operations supervisor now. Stay on the line."
                        else:
                            reply = f"Received keypad digit {digit}. Continue speaking whenever you are ready."
                        active_stream_task = asyncio.create_task(_stream_response(reply, ttft_ms=8.0, delay_sec=0.01))

                elif msg_type == "error":
                    if ctx:
                        await bus.publish("wire_frame", {"direction": "in", "call_sid": ctx.call_sid, "frame": msg})

        except WebSocketDisconnect:
            await _cancel_active_stream()
            if ctx:
                db.end_call_session(ctx.call_sid)
                await bus.publish("call_ended", {"call_sid": ctx.call_sid})

    @app.websocket("/ws/dashboard")
    async def dashboard_ws(websocket: WebSocket) -> None:
        await websocket.accept()
        q = bus.subscribe()
        try:
            await websocket.send_json({"event": "snapshot", "data": db.get_dashboard_state()})
            while True:
                msg = await q.get()
                await websocket.send_json(msg)
        except WebSocketDisconnect:
            bus.unsubscribe(q)

    return app


app = create_app()
