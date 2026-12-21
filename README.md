# FieldPulse AI — Real-Time Autonomous Emergency Dispatch Voice Agent

**Built for the Twilio Voice AI Hackathon — Track 1: The Voice AI Agent**

FieldPulse AI is a real-time, voice-first emergency dispatch agent powered by **Twilio ConversationRelay**, **Twilio Programmable SMS**, **Twilio Outbound Voice API**, **FastAPI WebSockets**, and **Google Gemini Flash** (with a zero-cost deterministic local fallback).

When a pipe bursts at 2:15 AM, a commercial freezer fails, or water reaches an electrical panel, callers are stressed, hands-free, and interrupt mid-sentence. FieldPulse AI answers on the first ring, handles live **barge-in interruptions**, executes **five autonomous dispatch tools** in milliseconds, updates SQLite work orders in real time, dispatches the nearest certified technician, and sends **two-way Twilio SMS** updates.

![FieldPulse AI Mission Control — Live Barge-In Dispatch](screenshots/01-live-barge-in-dispatch.png)

## Key Features

- **Native Twilio ConversationRelay WebSocket Core** (`POST /twiml/voice` + `WS /ws/conversation-relay`): Generates official `<Connect><ConversationRelay interruptible="true" dtmfDetection="true" /></Connect>` TwiML and handles `setup`, `prompt`, `interrupt`, `dtmf`, and `error` frames with word-by-word `text` token streaming.
- **Instant Mid-Sentence Barge-In Recovery**: Uses cooperative `asyncio.Event` stream cancellation to stop in-flight TTS immediately when an `interrupt` event arrives, records `utteranceUntilInterrupt`, and seamlessly applies caller corrections (e.g., changing Unit 4A to Unit 4B and escalating a burst pipe to a P1-CRITICAL Multi-Hazard).
- **Five Real Autonomous Dispatch Tools**:
  1. `assess_triage_severity()` — Classifies P1-CRITICAL vs P2-URGENT and retrieves life-safety instructions.
  2. `match_and_dispatch_technician()` — Matches the nearest available certified technician by trade and ETA in SQLite.
  3. `update_active_work_order()` — Mutates active tickets live on mid-call corrections and reassigns rapid dual-trade units.
  4. `send_dispatch_sms()` — Dispatches confirmation & urgent hazard SMS via the official Twilio Python SDK.
  5. `escalate_to_supervisor()` — Escalates via voice request or keypad `DTMF 0`.
- **Two-Way Twilio SMS Webhook** (`POST /twiml/sms`): Callers and technicians can reply `STATUS`, `ETA`, `ARRIVED`, or `CANCEL` to receive official TwiML `<Response><Message>` replies and update the live dispatch board.
- **Security & Judge Testing**: Full `X-Twilio-Signature` HMAC-SHA1 validation via `twilio.request_validator.RequestValidator`, plus a one-click **Outbound Twilio Call Trigger** (`POST /api/calls/outbound`) and interactive browser ConversationRelay simulator.

## Architecture

```
Caller Phone ──► Twilio Voice ──► POST /twiml/voice (X-Twilio-Signature)
                                        │
                                        ▼ <Connect><ConversationRelay wss://.../>
                                 WS /ws/conversation-relay
                                   ├── setup / prompt / interrupt / dtmf
                                   ├── asyncio.Event barge-in cancellation
                                   ├── Gemini Flash / Local NLU Orchestrator
                                   └── 5 Autonomous Dispatch Tools ──► SQLite DB
                                                                         │
Caller / Tech ◄── Twilio SMS ◄── POST /twiml/sms ◄───────────────────────┤
                                                                         ▼
                                                              WS /ws/dashboard
                                                         (Mission Control Web UI)
```

## Screenshots

| Two-Way Twilio SMS Webhook | ConversationRelay Wire Inspector & Outbound Trigger |
| --- | --- |
| ![Two-Way Twilio SMS](screenshots/02-twilio-sms-twoway.png) | ![Wire Inspector](screenshots/03-wire-inspector-outbound.png) |

## Quick Start

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Open `http://localhost:8000` and click **Run Live Barge-In Call Demo** to test the full ConversationRelay WebSocket flow in zero-cost Sandbox Mode.

### Connect a Live Twilio Phone Number

1. Expose port `8000` over HTTPS (e.g., `ngrok http 8000`, Cloudflare Tunnel, Railway, or Render).
2. Set `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_PHONE_NUMBER`, `PUBLIC_BASE_URL`, and `TWILIO_VALIDATE_SIGNATURE=true` in `.env`.
3. In the **Twilio Console -> Phone Numbers -> Active Numbers**, set:
   - **A call comes in (Webhook, HTTP POST):** `https://<your-domain>/twiml/voice`
   - **A message comes in (Webhook, HTTP POST):** `https://<your-domain>/twiml/sms`

### Run Tests

```bash
pytest -v
```

All 8 automated tests verify TwiML `<ConversationRelay>` generation, HMAC `X-Twilio-Signature` enforcement, full ConversationRelay WebSocket barge-in & tool calling, two-way SMS webhooks, outbound call triggering, and SQLite state resets.

### Docker

```bash
docker build -t fieldpulse-ai .
docker run -p 8000:8000 --env-file .env fieldpulse-ai
```

## License

MIT License — see [LICENSE](LICENSE).
