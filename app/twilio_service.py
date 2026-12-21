import uuid
from typing import Any
from urllib.parse import urlparse

from twilio.request_validator import RequestValidator
from twilio.rest import Client
from twilio.twiml.messaging_response import MessagingResponse
from twilio.twiml.voice_response import Connect, ConversationRelay, VoiceResponse

from app.config import Settings


class TwilioService:
    """Official Twilio SDK integration for ConversationRelay TwiML, Signature Validation, SMS, and Outbound Voice."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client = (
            Client(settings.twilio_account_sid, settings.twilio_auth_token)
            if settings.twilio_configured
            else None
        )

    def validate_signature(self, url: str, params: dict[str, Any], signature: str) -> bool:
        if not self.settings.twilio_validate_signature:
            return True
        if not self.settings.twilio_auth_token or not signature:
            return False
        validator = RequestValidator(self.settings.twilio_auth_token)
        return bool(validator.validate(url, params, signature))

    def build_conversation_relay_ws_url(self, host_header: str | None = None, scheme: str = "https") -> str:
        if self.settings.public_base_url and "localhost" not in self.settings.public_base_url:
            parsed = urlparse(self.settings.public_base_url)
            ws_scheme = "wss" if parsed.scheme == "https" else "ws"
            return f"{ws_scheme}://{parsed.netloc}/ws/conversation-relay"
        if host_header:
            ws_scheme = "wss" if scheme == "https" else "ws"
            return f"{ws_scheme}://{host_header}/ws/conversation-relay"
        return "wss://localhost:8000/ws/conversation-relay"

    def build_voice_twiml(self, ws_url: str, call_sid: str = "") -> str:
        response = VoiceResponse()
        connect = Connect()
        relay = ConversationRelay(
            url=ws_url,
            welcome_greeting=self.settings.welcome_greeting,
            tts_provider=self.settings.tts_provider,
            voice=self.settings.tts_voice,
            transcription_provider=self.settings.transcription_provider,
            speech_model=self.settings.speech_model,
            interruptible="true",
            dtmf_detection="true",
            welcome_greeting_interruptible="true",
        )
        if call_sid:
            relay.parameter(name="callSid", value=call_sid)
        connect.append(relay)
        response.append(connect)
        return str(response)

    def build_sms_twiml(self, reply_text: str) -> str:
        response = MessagingResponse()
        response.message(reply_text)
        return str(response)

    def send_sms(self, to_number: str, body: str) -> dict[str, str]:
        if self._client and self.settings.twilio_phone_number:
            msg = self._client.messages.create(
                to=to_number,
                from_=self.settings.twilio_phone_number,
                body=body,
            )
            return {
                "twilio_sid": msg.sid,
                "from_number": self.settings.twilio_phone_number,
                "delivery_mode": "twilio_live",
            }
        return {
            "twilio_sid": f"SM{uuid.uuid4().hex[:30]}",
            "from_number": self.settings.twilio_phone_number,
            "delivery_mode": "sandbox",
        }

    def trigger_outbound_call(self, to_number: str, voice_webhook_url: str) -> dict[str, str]:
        if self._client and self.settings.twilio_phone_number:
            call = self._client.calls.create(
                to=to_number,
                from_=self.settings.twilio_phone_number,
                url=voice_webhook_url,
                method="POST",
            )
            return {
                "call_sid": call.sid,
                "status": str(call.status),
                "mode": "twilio_live",
            }
        return {
            "call_sid": f"CA{uuid.uuid4().hex[:30]}",
            "status": "queued",
            "mode": "sandbox",
        }
