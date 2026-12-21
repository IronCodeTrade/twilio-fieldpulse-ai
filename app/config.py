import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    app_name: str = "FieldPulse AI"
    host: str = os.getenv("HOST", "0.0.0.0")
    port: int = int(os.getenv("PORT", "8000"))
    public_base_url: str = os.getenv("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/")
    db_path: str = os.getenv("DB_PATH", str(Path(__file__).resolve().parent.parent / "fieldpulse.db"))

    # Twilio credentials (optional for local sandbox / tests)
    twilio_account_sid: str = os.getenv("TWILIO_ACCOUNT_SID", "")
    twilio_auth_token: str = os.getenv("TWILIO_AUTH_TOKEN", "")
    twilio_phone_number: str = os.getenv("TWILIO_PHONE_NUMBER", "+15550199000")
    twilio_validate_signature: bool = os.getenv("TWILIO_VALIDATE_SIGNATURE", "false").lower() == "true"

    # ConversationRelay voice settings
    tts_provider: str = os.getenv("TTS_PROVIDER", "ElevenLabs")
    tts_voice: str = os.getenv("TTS_VOICE", "UgBBYS2sOqTuMpoF3BR0")
    transcription_provider: str = os.getenv("TRANSCRIPTION_PROVIDER", "Deepgram")
    speech_model: str = os.getenv("SPEECH_MODEL", "nova-3-general")
    welcome_greeting: str = os.getenv(
        "WELCOME_GREETING",
        "FieldPulse Emergency Dispatch. Tell me what is happening and your address, and you can interrupt me anytime.",
    )

    # AI Orchestrator settings
    ai_mode: str = os.getenv("AI_MODE", "auto").lower()  # auto | gemini | local
    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "")
    gemini_model: str = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")

    @property
    def twilio_configured(self) -> bool:
        return bool(self.twilio_account_sid and self.twilio_auth_token and self.twilio_account_sid.startswith("AC"))

    @property
    def effective_ai_mode(self) -> str:
        if self.ai_mode == "local":
            return "local"
        if self.ai_mode == "gemini" and self.gemini_api_key:
            return "gemini"
        if self.ai_mode == "auto" and self.gemini_api_key:
            return "gemini"
        return "local"


def get_settings() -> Settings:
    return Settings()
