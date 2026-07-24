"""Core configuration loading from environment variables.

Core settings cover generic bot functionality: token, auth, Claude Code,
voice transcription, sessions, tmux, and topics. Downstream projects can layer
their own settings on top of these generic core settings.
"""

import functools

from pydantic_settings import BaseSettings, SettingsConfigDict

# Voice message size cap enforced at every ingestion point (incoming
# voice, forwarded voice, media-content router). Telegram itself caps
# voice files, but an up-front byte check avoids a pointless download
# when a relay or future bot API change lets a large payload through.
MAX_VOICE_SIZE_BYTES = 100 * 1024 * 1024  # 100 MB


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    telegram_bot_token: str
    allowed_user_ids: list[int] = []
    bot_lang: str = "en"
    # Directory where handlers download media before forwarding to CC.
    # Core-owned generic bot feature. Override via `FILE_CACHE_DIR` in .env.
    file_cache_dir: str = "/tmp/tg-agent-cache"
    project_root: str = "."
    default_cwd: str = "."
    session_timeout_sec: int = 86400
    session_cleanup_interval_sec: int = 300
    cc_query_timeout_sec: int = 21600
    deepgram_api_key: str = ""
    cc_wait_timeout_sec: int = 10
    cc_inactivity_kill_sec: float = 3600
    cc_agent_progress_throttle_sec: float = 10
    cc_max_turns: int = 100
    session_mapping_path: str = "./session_mapping.json"
    session_mapping_max_size: int = 5000  # each interaction records multiple response chunks
    shutdown_timeout_sec: int = 7  # Gives the service manager time to stop cleanly.
    topic_config_path: str = "./topic_config.json"
    notification_chat_id: int | None = None
    tmux_sessions_dir: str = "./tmux_sessions"
    # F4: set ENABLE_REACTIONS=false in .env to disable 👀 reaction in groups
    # that have reactions turned off or restricted.
    enable_reactions: bool = True
    # F6: interval between repeated send_chat_action(typing) calls.
    # Telegram chat actions expire after ~5 s; default 4 s keeps indicator alive.
    typing_interval_sec: float = 4.0
    # Prefix for tmux session names. Isolates agents sharing one host:
    # each agent uses a distinct prefix via TMUX_SESSION_PREFIX in .env
    # (e.g. nsh- for neuroshtab, cc- for coach). Neutral default tga-.
    tmux_session_prefix: str = "tga-"
    # Brand name shown in the welcome message (ui.start_welcome).
    # Set BOT_BRAND_NAME in .env so the engine code stays brand-neutral.
    bot_brand_name: str = "this bot"
    # Default agent engine for chats/topics that do not set "engine"
    # explicitly (including private chat, where /engine is unavailable).
    # "claude" or "codex". Set DEFAULT_ENGINE=codex in .env to run Codex
    # in a private chat without any topic config.
    default_engine: str = "claude"


@functools.lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
