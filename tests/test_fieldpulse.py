import pytest
from fastapi.testclient import TestClient
from twilio.request_validator import RequestValidator

from app.config import Settings
from app.main import create_app


@pytest.fixture()
def client(tmp_path):
    db_file = str(tmp_path / "test_fieldpulse.db")
    cfg = Settings(db_path=db_file, ai_mode="local", twilio_validate_signature=False)
    app = create_app(cfg)
    with TestClient(app) as c:
        yield c


def test_health_and_dashboard_root(client):
    r = client.get("/health")
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "ok"
    assert data["ai_mode"] == "local"

    root = client.get("/")
    assert root.status_code == 200
    assert "FieldPulse AI" in root.text
    assert "ConversationRelay" in root.text


def test_twiml_voice_returns_conversation_relay(client):
    r = client.post(
        "/twiml/voice",
        data={"CallSid": "CAtest123456", "From": "+15550192027", "To": "+15550199000"},
    )
    assert r.status_code == 200
    assert "application/xml" in r.headers["content-type"]
    assert "<Connect>" in r.text
    assert "<ConversationRelay" in r.text
    assert "/ws/conversation-relay" in r.text
    assert 'interruptible="true"' in r.text
    assert 'dtmfDetection="true"' in r.text


def test_twilio_signature_validation_enforced(tmp_path):
    auth_token = "test_secret_token_999"
    cfg = Settings(
        db_path=str(tmp_path / "sig_test.db"),
        ai_mode="local",
        twilio_account_sid="AC00000000000000000000000000000000",
        twilio_auth_token=auth_token,
        twilio_validate_signature=True,
    )
    app = create_app(cfg)
    with TestClient(app) as c:
        params = {"CallSid": "CAsig001", "From": "+15550192027", "To": "+15550199000"}
        # Missing signature -> 403
        r_bad = c.post("/twiml/voice", data=params)
        assert r_bad.status_code == 403

        # Valid HMAC-SHA1 signature -> 200
        validator = RequestValidator(auth_token)
        sig = validator.compute_signature("http://testserver/twiml/voice", params)
        r_ok = c.post("/twiml/voice", data=params, headers={"X-Twilio-Signature": sig})
        assert r_ok.status_code == 200
        assert "<ConversationRelay" in r_ok.text


def test_conversation_relay_end_to_end_with_barge_in_and_tools(client):
    with client.websocket_connect("/ws/conversation-relay") as ws:
        ws.send_json({
            "type": "setup",
            "sessionId": "VXsession01",
            "callSid": "CAlive001",
            "from": "+15550192027",
            "to": "+15550199000",
        })

        # Turn 1: initial burst pipe report
        ws.send_json({
            "type": "prompt",
            "voicePrompt": "Emergency! A water pipe burst at 742 Evergreen Avenue Unit 4A!",
            "tokenDelaySec": 0.0,
        })
        tokens = []
        while True:
            frame = ws.receive_json()
            assert frame["type"] == "text"
            tokens.append(frame["token"])
            if frame["last"]:
                break
        reply1 = "".join(tokens)
        assert "742 Evergreen Avenue" in reply1
        assert "4A" in reply1
        assert "Marcus Vance" in reply1

        # Simulate Barge-In interrupt
        ws.send_json({
            "type": "interrupt",
            "utteranceUntilInterrupt": "I have logged P1-CRITICAL ticket for 742 Evergreen Avenue",
        })

        # Turn 2: caller corrects unit and adds electrical hazard
        ws.send_json({
            "type": "prompt",
            "voicePrompt": "Wait sorry, it is actually Unit 4B, and water is pouring onto the electrical panel!",
            "tokenDelaySec": 0.0,
        })
        tokens2 = []
        while True:
            frame = ws.receive_json()
            tokens2.append(frame["token"])
            if frame["last"]:
                break
        reply2 = "".join(tokens2)
        assert "4B" in reply2
        assert "Multi-Hazard" in reply2
        assert "Hannah Lindqvist" in reply2

        # Turn 3: warm closing mentioning "stepped away from the panel" must NOT corrupt Unit 4B
        ws.send_json({"type": "prompt", "voicePrompt": "Thank you, we stepped away from the panel. That's all for now.", "tokenDelaySec": 0.0})
        t_close = []
        while True:
            f = ws.receive_json()
            t_close.append(f["token"])
            if f["last"]:
                break
        assert "all set" in "".join(t_close).lower()
        assert "4B" in "".join(t_close)

        # DTMF 0 escalation
        ws.send_json({"type": "dtmf", "digit": "0"})
        tokens3 = []
        while True:
            frame = ws.receive_json()
            tokens3.append(frame["token"])
            if frame["last"]:
                break
        assert "supervisor" in "".join(tokens3).lower()

    # Verify SQLite state via dashboard API
    state = client.get("/api/dashboard/state").json()
    assert state["metrics"]["barge_ins_handled"] == 1
    assert state["metrics"]["critical_p1_orders"] == 1
    assert state["metrics"]["sms_sent"] == 2
    wo = state["work_orders"][0]
    assert wo["unit"] == "4B"
    assert wo["category"] == "multi_hazard"
    assert wo["technician_name"] == "Hannah Lindqvist"
    assert wo["status"] == "ESCALATED"
    tool_names = {ev["tool_name"] for ev in state["tool_events"]}
    assert {
        "assess_triage_severity",
        "match_and_dispatch_technician",
        "update_active_work_order",
        "send_dispatch_sms",
        "escalate_to_supervisor",
    }.issubset(tool_names)


def test_inbound_sms_webhook_status_arrived_cancel(client):
    # Create an active dispatch first via WS
    with client.websocket_connect("/ws/conversation-relay") as ws:
        ws.send_json({"type": "setup", "callSid": "CAsms001", "from": "+15550192027", "to": "+15550199000"})
        ws.send_json({"type": "prompt", "voicePrompt": "Pipe leak at 100 Market Street Unit 2C", "tokenDelaySec": 0.0})
        while not ws.receive_json()["last"]:
            pass

    # 1. STATUS
    r_status = client.post("/twiml/sms", data={"From": "+15550192027", "To": "+15550199000", "Body": "STATUS"})
    assert r_status.status_code == 200
    assert "<Response><Message>" in r_status.text
    assert "100 Market Street" in r_status.text

    # 2. ARRIVED
    r_arr = client.post("/twiml/sms", data={"From": "+15550192027", "To": "+15550199000", "Body": "ARRIVED"})
    assert r_arr.status_code == 200
    assert "ON_SITE" in r_arr.text

    # 3. CANCEL
    r_can = client.post("/twiml/sms", data={"From": "+15550192027", "To": "+15550199000", "Body": "CANCEL"})
    assert r_can.status_code == 200
    assert "CANCELLED" in r_can.text


def test_outbound_call_trigger_endpoint(client):
    r_bad = client.post("/api/calls/outbound", json={"to_number": "12345"})
    assert r_bad.status_code == 400

    r_ok = client.post("/api/calls/outbound", json={"to_number": "+15550192027"})
    assert r_ok.status_code == 200
    data = r_ok.json()
    assert data["call_sid"].startswith("CA")
    assert data["mode"] == "sandbox"
    assert data["webhook_url"].endswith("/twiml/voice")


def test_multi_turn_clarification_when_address_missing(client):
    with client.websocket_connect("/ws/conversation-relay") as ws:
        ws.send_json({"type": "setup", "callSid": "CAclarify01", "from": "+15550192028", "to": "+15550199000"})
        ws.send_json({"type": "prompt", "voicePrompt": "Our commercial freezer HVAC unit just died!", "tokenDelaySec": 0.0})
        t1 = []
        while True:
            f = ws.receive_json()
            t1.append(f["token"])
            if f["last"]:
                break
        assert "street address" in "".join(t1).lower()

        ws.send_json({"type": "prompt", "voicePrompt": "We are at 880 Harbor Road Suite 12", "tokenDelaySec": 0.0})
        t2 = []
        while True:
            f = ws.receive_json()
            t2.append(f["token"])
            if f["last"]:
                break
        reply2 = "".join(t2)
        assert "880 Harbor Road" in reply2
        assert "Devon Brooks" in reply2


def test_demo_reset_clears_state_and_restores_fleet(client):
    with client.websocket_connect("/ws/conversation-relay") as ws:
        ws.send_json({"type": "setup", "callSid": "CAreset01", "from": "+15550192029", "to": "+15550199000"})
        ws.send_json({"type": "prompt", "voicePrompt": "Elevator trapped at 500 Pine Street Unit 1", "tokenDelaySec": 0.0})
        while not ws.receive_json()["last"]:
            pass
    assert client.get("/api/dashboard/state").json()["metrics"]["open_work_orders"] == 1
    assert client.post("/api/demo/reset").status_code == 200
    state = client.get("/api/dashboard/state").json()
    assert state["metrics"]["open_work_orders"] == 0
    assert all(t["status"] == "available" for t in state["technicians"])
