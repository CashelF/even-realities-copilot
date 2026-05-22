from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    version: str = "0.1.0"

    host: str = Field("0.0.0.0", alias="CONTEXT_ASSISTANT_HOST")
    port: int = Field(8765, alias="CONTEXT_ASSISTANT_PORT")
    auth_token: str = Field("change-me", alias="CONTEXT_ASSISTANT_AUTH_TOKEN")

    deep_provider: str = Field("local", alias="DEEP_PROVIDER")
    deep_base_url: str = Field("http://127.0.0.1:8081/v1", alias="DEEP_BASE_URL")
    deep_model: str = Field("Qwen3.6-35B-A3B", alias="DEEP_MODEL")
    deep_timeout_seconds: float = Field(45.0, alias="DEEP_TIMEOUT_SECONDS")
    deep_max_tokens: int = Field(300, alias="DEEP_MAX_TOKENS")
    deep_temperature: float = Field(0.2, alias="DEEP_TEMPERATURE")
    deep_evaluation_interval_seconds: float = Field(8.0, alias="DEEP_EVALUATION_INTERVAL_SECONDS")
    deep_silence_evaluation_seconds: float = Field(0.30, alias="DEEP_SILENCE_EVALUATION_SECONDS")
    deep_recent_transcript_seconds: int = Field(30, alias="DEEP_RECENT_TRANSCRIPT_SECONDS")
    deep_incomplete_grace_seconds: float = Field(6.5, alias="DEEP_INCOMPLETE_GRACE_SECONDS")
    deep_incomplete_max_wait_seconds: float = Field(8.0, alias="DEEP_INCOMPLETE_MAX_WAIT_SECONDS")
    deepseek_base_url: str = Field("https://api.deepseek.com", alias="DEEPSEEK_BASE_URL")
    deepseek_model: str = Field("deepseek-v4-flash", alias="DEEPSEEK_MODEL")
    deepseek_api_key: str = Field("", alias="DEEPSEEK_API_KEY")

    stt_enabled: bool = Field(True, alias="STT_ENABLED")
    stt_provider: str = Field("local", alias="STT_PROVIDER")
    openai_api_key: str = Field("", alias="OPENAI_API_KEY")
    stt_model_size: str = Field("small.en", alias="STT_MODEL_SIZE")
    stt_device: str = Field("cpu", alias="STT_DEVICE")
    stt_compute_type: str = Field("int8", alias="STT_COMPUTE_TYPE")
    stt_model_dir: str = Field("./models/whisper", alias="STT_MODEL_DIR")
    stt_language: str | None = Field("en", alias="STT_LANGUAGE")
    stt_beam_size: int = Field(5, alias="STT_BEAM_SIZE")
    stt_hosted_base_url: str = Field("https://api.openai.com/v1", alias="STT_HOSTED_BASE_URL")
    stt_hosted_model: str = Field("gpt-4o-mini-transcribe", alias="STT_HOSTED_MODEL")
    stt_hosted_api_key: str = Field("", alias="STT_HOSTED_API_KEY")
    stt_hosted_timeout_seconds: float = Field(20.0, alias="STT_HOSTED_TIMEOUT_SECONDS")
    stt_hosted_prompt: str = Field("", alias="STT_HOSTED_PROMPT")
    openai_realtime_base_url: str = Field(
        "wss://api.openai.com/v1/realtime",
        alias="OPENAI_REALTIME_BASE_URL",
    )
    openai_realtime_model: str = Field("gpt-realtime-2", alias="OPENAI_REALTIME_MODEL")
    openai_realtime_api_key: str = Field("", alias="OPENAI_REALTIME_API_KEY")
    openai_realtime_timeout_seconds: float = Field(
        20.0, alias="OPENAI_REALTIME_TIMEOUT_SECONDS"
    )
    openai_realtime_max_tokens: int = Field(180, alias="OPENAI_REALTIME_MAX_TOKENS")
    openai_realtime_temperature: float = Field(0.2, alias="OPENAI_REALTIME_TEMPERATURE")
    openai_realtime_reasoning_effort: str = Field(
        "low", alias="OPENAI_REALTIME_REASONING_EFFORT"
    )
    stt_fallback_to_local: bool = Field(False, alias="STT_FALLBACK_TO_LOCAL")
    stt_max_audio_mb: int = Field(8, alias="STT_MAX_AUDIO_MB")
    stt_debug_save_audio_uploads: bool = Field(False, alias="STT_DEBUG_SAVE_AUDIO_UPLOADS")
    stt_debug_audio_dir: str = Field(
        "/tmp/context_assistant_audio_debug", alias="STT_DEBUG_AUDIO_DIR"
    )

    user_name: str = Field("Cashel", alias="USER_NAME")
    default_push_cooldown_seconds: int = Field(90, alias="DEFAULT_PUSH_COOLDOWN_SECONDS")
    min_push_urgency: int = Field(3, alias="MIN_PUSH_URGENCY")
    max_push_chars: int = Field(500, alias="MAX_PUSH_CHARS")
    preferred_push_chars: int = Field(220, alias="PREFERRED_PUSH_CHARS")
    raw_transcript_buffer_seconds: int = Field(120, alias="RAW_TRANSCRIPT_BUFFER_SECONDS")

    allow_raw_transcript_persistence: bool = Field(False, alias="ALLOW_RAW_TRANSCRIPT_PERSISTENCE")
    sqlite_path: str = Field("./context_assistant.sqlite", alias="SQLITE_PATH")

    trusted_tailscale_cidr: str = Field("100.64.0.0/10", alias="TRUSTED_TAILSCALE_CIDR")
    enforce_tailscale_clients: bool = Field(False, alias="ENFORCE_TAILSCALE_CLIENTS")

    transcript_queue_size: int = 128
    max_pushes_per_10_minutes: int = 3
    push_default_ttl_seconds: int = 20


def get_settings() -> Settings:
    return Settings()
