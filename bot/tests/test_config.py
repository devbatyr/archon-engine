from __future__ import annotations

import pytest

from archon_bot.config import ConfigError, is_allowed, load_settings, parse_allowed_chats

BASE = {"TELEGRAM_BOT_TOKEN": "123:abc"}


def test_allowed_chats_parsing():
    assert parse_allowed_chats("") == frozenset()
    assert parse_allowed_chats("   ") == frozenset()
    assert parse_allowed_chats("1, 2") == frozenset({1, 2})
    assert parse_allowed_chats("-100123,7") == frozenset({-100123, 7})


@pytest.mark.parametrize("raw", ["abc", "1, two", "1;2", "1 2"])
def test_allowed_chats_garbage_is_configuration_error(raw):
    with pytest.raises(ConfigError) as e:
        parse_allowed_chats(raw)
    assert "TELEGRAM_ALLOWED_CHATS" in str(e.value)


def test_empty_allowlist_denies_everyone():
    s = load_settings(BASE)
    assert not is_allowed(s, 1) and not is_allowed(s, 0)


def test_listed_chat_is_allowed_others_are_not():
    s = load_settings({**BASE, "TELEGRAM_ALLOWED_CHATS": "1, 2"})
    assert is_allowed(s, 1) and is_allowed(s, 2)
    assert not is_allowed(s, 3)


def test_missing_token_is_clear_error_without_leaking_anything():
    with pytest.raises(ConfigError) as e:
        load_settings({"TELEGRAM_BOT_TOKEN": "   "})
    assert "TELEGRAM_BOT_TOKEN is not set" in str(e.value)


def test_defaults_and_overrides():
    s = load_settings(BASE)
    assert (s.archon_url, s.archon_token, s.poll_interval, s.job_timeout) == ("http://api:8000", "", 3.0, 1800.0)
    s = load_settings({**BASE, "ARCHON_URL": "http://x:9/", "BOT_POLL_INTERVAL": "0.5", "BOT_JOB_TIMEOUT": "60"})
    assert (s.archon_url, s.poll_interval, s.job_timeout) == ("http://x:9", 0.5, 60.0)


def test_non_numeric_interval_is_configuration_error():
    with pytest.raises(ConfigError):
        load_settings({**BASE, "BOT_POLL_INTERVAL": "fast"})
