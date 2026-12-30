"""Runtime configuration. All values come from environment variables prefixed ``DA_`` (or ``.env``)."""

from __future__ import annotations

import json
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="DA_", env_file=".env", extra="ignore")

    # --- service
    host: str = "0.0.0.0"
    port: int = 8100
    public_base_url: str = "http://127.0.0.1:8100"
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: [
            "app://desktop",  # packaged Electron renderer (apps/desktop/electron/security.ts)
            "http://localhost:1420",  # Vite dev server / `npm run electron:dev`
            "http://127.0.0.1:1420",
        ]
    )
    log_level: str = "INFO"

    # --- auth
    client_access_tokens: Annotated[list[SecretStr], NoDecode] = Field(
        default_factory=list, description="Static access tokens for desktop clients (PoC)."
    )
    jwt_secret: SecretStr = SecretStr("")
    session_token_ttl_s: int = 900
    internal_llm_key: SecretStr = SecretStr("")

    # --- sessions / limits
    max_sessions: int = 1
    session_ttl_s: int = 900
    idle_timeout_s: int = 120
    heartbeat_interval_ms: int = 10_000
    max_events_per_second: float = 20.0
    event_burst: int = 40
    max_frames_per_minute: int = 30
    max_frame_bytes: int = 512 * 1024
    frame_max_width: int = 640
    frame_jpeg_quality: float = 0.7
    frame_cache_ttl_s: float = 3.0
    stale_event_ms: int = 5_000
    outbox_size: int = 256
    max_ws_message_bytes: int = 1_000_000

    # --- fusion
    perception_window_s: float = 30.0
    trigger_cooldown_s: float = 20.0
    trigger_ttl_s: float = 10.0
    persona_prompt: str = ""
    history_context_chars: int = Field(
        default=6000, ge=0,
        description="Earlier turns of a resumed conversation (CreateSessionRequest.history) put before the live "
                    "dialogue in every LLM request of the session: the newest within this many characters; 0 = off.")

    # --- LLM
    llm_provider: Literal["mock", "openai", "codex"] = "mock"
    llm_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    llm_api_key: SecretStr = SecretStr("")
    llm_model: str = "qwen-plus"
    llm_timeout_s: float = 30.0
    llm_clock_context: bool | None = Field(
        default=None, description="Tell the LLM the current local time each turn; empty = only for the openai "
                                  "provider (Codex already knows the date).")
    timezone: str = Field(default="Asia/Shanghai", description="IANA zone for the time given to the LLM.")
    llm_max_tokens: int = 512
    mock_llm_chunk_delay_ms: int = 30

    # --- VLM
    vlm_provider: Literal["mock", "openai", "codex", "llm"] = Field(
        default="mock", description="llm: the chat LLM's own endpoint and model (it must accept images). Only then may "
                                    "the avatar look at what a caller shares: those frames go nowhere the conversation "
                                    "itself does not already go.")
    vlm_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    vlm_api_key: SecretStr = SecretStr("")
    vlm_model: str = "qwen-vl-plus"
    vlm_timeout_s: float = 8.0
    vision_frame_timeout_ms: int = 1500
    # What a caller shares (slides, windows): small print is lost at the camera's 640 px.
    shared_screen_max_width: int = Field(default=1600, ge=640, le=1920)
    shared_screen_jpeg_quality: float = Field(default=0.8, gt=0, le=1)
    shared_screen_timeout_ms: int = Field(default=2500, ge=100, le=10_000)

    # --- skills / PPT presenter (needs an LLM provider with tool calling: openai or mock)
    presentation_enabled: bool = True
    presentation_max_bytes: int = 100 * 1024 * 1024
    presentation_file_timeout_s: float = Field(
        default=120.0, description="How long open_presentation waits for the client to upload the deck.")
    presentation_dir: str = Field(default="", description="Per-session deck files; empty = system temp dir.")
    presentation_render: bool = Field(default=True, description="Render slide images (needs soffice + pdftoppm).")
    presentation_soffice_bin: str = "soffice"
    presentation_pdftoppm_bin: str = "pdftoppm"
    presentation_render_width: int = 1600
    presentation_render_timeout_s: float = 300.0
    presentation_render_parallel: int = Field(default=4, description="pdftoppm processes rendering pages at once.")
    presentation_slide_chars: int = 1500
    presentation_tool_steps: int = 6
    presentation_history_chars: int = Field(
        default=6000, description="Conversation history kept for skill/tool turns (the deck text is added on top).")

    # --- Codex CLI (prototype only: `codex app-server` with the local Codex login, see ADR-0007)
    codex_bin: str = "codex"
    codex_model: str = Field(default="", description="Empty = Codex default model.")
    codex_effort: str = Field(default="low", description="Reasoning effort; empty = model default.")
    codex_home: str = Field(default="", description="Override CODEX_HOME; empty = inherit (~/.codex).")
    codex_workdir: str = Field(default="", description="Empty = private temp dir removed on shutdown.")
    codex_startup_timeout_s: float = 20.0
    codex_extra_args: Annotated[list[str], NoDecode] = Field(default_factory=list)
    codex_reuse_threads: bool = Field(
        default=True, description="Reuse a session's Codex thread for its next turn (skips ~2 s thread setup).")
    codex_prestart_threads: bool = Field(
        default=True, description="Keep one pre-started Codex thread for the next new conversation.")
    codex_thread_idle_s: float = Field(
        default=600.0, description="Drop a conversation's idle Codex thread after this many seconds.")
    codex_warm_persona: str = Field(
        default="你是一个友好、简洁的实时数字人助手。用两三句口语化的中文回答，并使用正常的标点符号。",
        description="System prompt OAC sends (its LLM system_prompt); the startup spare Codex thread is prepared "
                    "for it. Ignored when persona_prompt is set. A mismatch only forfeits the head start.")

    # --- avatar engine (OpenAvatarChat)
    oac_base_url: str = "https://127.0.0.1:8282"
    oac_verify_tls: bool = False
    oac_request_timeout_s: float = 10.0
    ice_servers_json: str = "[]"
    avatar_send_camera_video: bool = False

    # --- speech service (services/speech): cloned voices; empty disables them. Uses internal_llm_key as its token.
    speech_url: str = ""
    speech_timeout_s: float = 30.0

    @field_validator("client_access_tokens", "cors_origins", "codex_extra_args", mode="before")
    @classmethod
    def _split_csv(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            if stripped.startswith("["):
                return json.loads(stripped)
            return [item.strip() for item in stripped.split(",") if item.strip()]
        return value

    @property
    def shared_screen_enabled(self) -> bool:
        return self.vlm_provider == "llm"

    def validate_secrets(self) -> None:
        problems = []
        if len(self.jwt_secret.get_secret_value()) < 32:
            problems.append("DA_JWT_SECRET must be at least 32 characters")
        if not self.client_access_tokens:
            problems.append("DA_CLIENT_ACCESS_TOKENS must contain at least one token")
        if len(self.internal_llm_key.get_secret_value()) < 16:
            problems.append("DA_INTERNAL_LLM_KEY must be at least 16 characters")
        if self.llm_provider == "openai" and not self.llm_api_key.get_secret_value():
            problems.append("DA_LLM_API_KEY is required when DA_LLM_PROVIDER=openai")
        if self.vlm_provider == "openai" and not self.vlm_api_key.get_secret_value():
            problems.append("DA_VLM_API_KEY is required when DA_VLM_PROVIDER=openai")
        if self.vlm_provider == "llm" and self.llm_provider != "openai":
            problems.append("DA_VLM_PROVIDER=llm needs DA_LLM_PROVIDER=openai")
        if problems:
            raise ValueError("; ".join(problems))
