"""AI providers PageFlow can use, with their endpoints, models and logos.

Gemini and OpenRouter take the audio directly in a chat call. The others turn
speech into text with a speech-to-text endpoint first; when they also have a
chat model, that model then cleans up the words and runs commands.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    color: str  # brand color for the logo; "" = the theme's text color
    logo: str = ""  # SVG path data (24x24); "" = a letter badge
    key_hint: str = ""
    # Speech-to-text (multipart upload). Empty for Gemini and OpenRouter.
    stt_url: str = ""
    stt_model: str = ""
    stt_model_field: str = "model"
    stt_language_field: str = "language"
    stt_prompt: bool = False  # accepts a "prompt" with words to expect
    auth: str = "bearer"  # "bearer" or "xi" (ElevenLabs header)
    # Chat model for cleanup and commands. Empty chat_url = speech-to-text only.
    chat_url: str = ""
    models: list[str] = field(default_factory=list)
    models_url: str = ""

    @property
    def speech_only(self) -> bool:
        return bool(self.stt_url) and not self.chat_url

    @property
    def uses_stt(self) -> bool:
        return bool(self.stt_url)

    def headers(self, key: str) -> dict:
        if self.auth == "xi":
            return {"xi-api-key": key}
        return {"Authorization": f"Bearer {key}"}


# Logo paths are from Simple Icons (CC0). OpenAI and Groq are not in Simple
# Icons, so they get a letter badge instead of a made-up logo.
PROVIDERS: list[Provider] = [
    Provider(
        id="gemini",
        name="Google Gemini",
        color="#8E75B2",
        logo="M11.04 19.32Q12 21.51 12 24q0-2.49.93-4.68.96-2.19 2.58-3.81t3.81-2.55Q21.51 12 24 12q-2.49 0-4.68-.93a12.3 12.3 0 0 1-3.81-2.58 12.3 12.3 0 0 1-2.58-3.81Q12 2.49 12 0q0 2.49-.96 4.68-.93 2.19-2.55 3.81a12.3 12.3 0 0 1-3.81 2.58Q2.49 12 0 12q2.49 0 4.68.96 2.19.93 3.81 2.55t2.55 3.81",
        key_hint="Paste your Gemini API key",
    ),
    Provider(
        id="openai",
        name="OpenAI",
        color="#10A37F",
        key_hint="Paste your OpenAI API key (sk-...)",
        stt_url="https://api.openai.com/v1/audio/transcriptions",
        stt_model="gpt-transcribe",
        stt_prompt=True,
        chat_url="https://api.openai.com/v1/chat/completions",
        models=["gpt-6-luna", "gpt-6.1-terra"],
        models_url="https://api.openai.com/v1/models",
    ),
    Provider(
        id="groq",
        name="Groq",
        color="#F55036",
        key_hint="Paste your Groq API key (gsk_...)",
        stt_url="https://api.groq.com/openai/v1/audio/transcriptions",
        stt_model="whisper-large-v3-turbo",
        stt_prompt=True,
        chat_url="https://api.groq.com/openai/v1/chat/completions",
        models=["llama-3.3-70b-versatile", "llama-3.1-8b-instant", "openai/gpt-oss-20b"],
        models_url="https://api.groq.com/openai/v1/models",
    ),
    Provider(
        id="mistral",
        name="Mistral AI",
        color="#FA520F",
        logo="M17.143 3.429v3.428h-3.429v3.429h-3.428V6.857H6.857V3.43H3.43v13.714H0v3.428h10.286v-3.428H6.857v-3.429h3.429v3.429h3.429v-3.429h3.428v3.429h-3.428v3.428H24v-3.428h-3.43V3.429z",
        key_hint="Paste your Mistral API key",
        stt_url="https://api.mistral.ai/v1/audio/transcriptions",
        stt_model="voxtral-mini-transcribe-latest",
        chat_url="https://api.mistral.ai/v1/chat/completions",
        models=["mistral-small-latest", "ministral-8b-latest"],
        models_url="https://api.mistral.ai/v1/models",
    ),
    Provider(
        id="elevenlabs",
        name="ElevenLabs",
        color="",
        logo="M4.6035 0v24h4.9317V0zm9.8613 0v24h4.9317V0z",
        key_hint="Paste your ElevenLabs API key",
        stt_url="https://api.elevenlabs.io/v1/speech-to-text",
        stt_model="scribe_v2",
        stt_model_field="model_id",
        stt_language_field="language_code",
        auth="xi",
        models=["scribe_v2"],
        models_url="https://api.elevenlabs.io/v1/models",
    ),
    Provider(
        id="openrouter",
        name="OpenRouter",
        color="#94A3B8",
        logo="M16.778 1.844v1.919q-.569-.026-1.138-.032-.708-.008-1.415.037c-1.93.126-4.023.728-6.149 2.237-2.911 2.066-2.731 1.95-4.14 2.75-.396.223-1.342.574-2.185.798-.841.225-1.753.333-1.751.333v4.229s.768.108 1.61.333c.842.224 1.789.575 2.185.799 1.41.798 1.228.683 4.14 2.75 2.126 1.509 4.22 2.11 6.148 2.236.88.058 1.716.041 2.555.005v1.918l7.222-4.168-7.222-4.17v2.176c-.86.038-1.611.065-2.278.021-1.364-.09-2.417-.357-3.979-1.465-2.244-1.593-2.866-2.027-3.68-2.508.889-.518 1.449-.906 3.822-2.59 1.56-1.109 2.614-1.377 3.978-1.466.667-.044 1.418-.017 2.278.02v2.176L24 6.014Z",
        key_hint="Paste your OpenRouter API key",
    ),
]

BY_ID = {p.id: p for p in PROVIDERS}


def get(provider_id: str) -> Provider:
    return BY_ID.get(provider_id) or PROVIDERS[0]


def logo_svg(p: Provider, text_color: str) -> str:
    color = p.color or text_color
    if p.logo:
        return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><path fill="{color}" d="{p.logo}"/></svg>'
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
        f'<rect width="24" height="24" rx="6" fill="{color}"/>'
        '<text x="12" y="17" text-anchor="middle" font-family="Segoe UI, Arial" font-size="14" '
        f'font-weight="700" fill="#FFFFFF">{p.name[0]}</text></svg>'
    )


def language_code(language_mode: str) -> str:
    """Language hint for speech-to-text; mixed Hinglish and auto are left to the model."""
    return {"english": "en", "hindi": "hi"}.get(language_mode, "")
