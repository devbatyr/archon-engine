from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping


class ConfigError(Exception):
    """A setting is missing or malformed; the message is shown to the operator, never contains a secret value."""


@dataclass(frozen=True)
class Settings:
    token: str
    allowed_chats: frozenset[int]
    archon_url: str
    archon_token: str
    poll_interval: float
    job_timeout: float


def parse_allowed_chats(raw: str) -> frozenset[int]:
    """"" -> nothing allowed; "1, 2" -> {1, 2}. Anything that is not a chat id is a configuration error."""
    items = [x.strip() for x in raw.split(",") if x.strip()]
    try:
        return frozenset(int(x) for x in items)
    except ValueError as e:
        raise ConfigError("TELEGRAM_ALLOWED_CHATS must be a comma-separated list of chat ids") from e


def load_settings(env: Mapping[str, str]) -> Settings:
    token = env.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise ConfigError("TELEGRAM_BOT_TOKEN is not set: put the bot token from @BotFather into .env")
    try:
        poll = float(env.get("BOT_POLL_INTERVAL", "3"))
        timeout = float(env.get("BOT_JOB_TIMEOUT", "1800"))
    except ValueError as e:
        raise ConfigError("BOT_POLL_INTERVAL and BOT_JOB_TIMEOUT must be numbers of seconds") from e
    return Settings(
        token=token,
        allowed_chats=parse_allowed_chats(env.get("TELEGRAM_ALLOWED_CHATS", "")),
        archon_url=env.get("ARCHON_URL", "http://api:8000").rstrip("/"),
        archon_token=env.get("ARCHON_API_TOKEN", ""),
        poll_interval=poll,
        job_timeout=timeout,
    )


def is_allowed(settings: Settings, chat_id: int) -> bool:
    """Private bot: an empty allowlist means nobody is allowed (so the administrator can learn their chat id)."""
    return chat_id in settings.allowed_chats
