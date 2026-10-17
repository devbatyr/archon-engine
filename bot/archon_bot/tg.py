from __future__ import annotations

import asyncio
import io
import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import BufferedInputFile, Message, TelegramObject

from .api import ArchonClient
from .config import Settings, is_allowed
from .flows import create_project, validate_document

log = logging.getLogger("archon_bot")

START_TEXT = "Бот Archon Engine: превращает документ в архитектурные схемы.\n/help — команды."
HELP_TEXT = "Команды появятся в следующих версиях бота. Сейчас работает только /start и /help."


def denied_text(chat_id: int) -> str:
    return f"Доступ закрыт. Ваш chat_id: {chat_id}"


@dataclass
class App:
    """What the handlers share: settings, the API client, the current project per chat (in memory, see README), tasks."""

    settings: Settings
    api: ArchonClient
    current: dict[int, str] = field(default_factory=dict)
    tasks: set[asyncio.Task] = field(default_factory=set)

    def owner(self, chat_id: int) -> str:
        return f"tg:{chat_id}"

    def spawn(self, coro: Awaitable[Any]) -> None:
        """A long job runs in its own task: the update handler returns at once and polling keeps going."""
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)


class TgMessenger:
    """The flows' Messenger on top of aiogram, bound to one chat."""

    def __init__(self, bot: Bot, chat_id: int) -> None:
        self.bot = bot
        self.chat_id = chat_id

    async def send_text(self, text: str) -> Message:
        return await self.bot.send_message(self.chat_id, text)

    async def edit_text(self, handle: Message, text: str) -> None:
        try:
            await self.bot.edit_message_text(text=text, chat_id=self.chat_id, message_id=handle.message_id)
        except TelegramBadRequest:  # e.g. "message is not modified": the progress line is cosmetic
            pass

    async def send_document(self, data: bytes, filename: str, caption: str = "") -> None:
        await self.bot.send_document(self.chat_id, BufferedInputFile(data, filename=filename), caption=caption or None)


class AllowlistMiddleware(BaseMiddleware):
    """Every message from a chat outside TELEGRAM_ALLOWED_CHATS gets the denial with its chat id and goes no further."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if isinstance(event, Message) and not is_allowed(self.settings, event.chat.id):
            await event.answer(denied_text(event.chat.id))
            return None
        return await handler(event, data)


router = Router(name="archon")


@router.message(Command("start"))
async def start(message: Message) -> None:
    await message.answer(START_TEXT)


@router.message(Command("help"))
async def help_(message: Message) -> None:
    await message.answer(HELP_TEXT)


@router.message(F.document)
async def on_document(message: Message, bot: Bot, app: App) -> None:
    doc = message.document
    name = doc.file_name or "document.txt"
    bad = validate_document(name, doc.file_size or 0)
    if bad:
        await message.answer(bad)
        return
    buf = io.BytesIO()
    await bot.download(doc, destination=buf)
    chat_id = message.chat.id
    app.spawn(_create(app, TgMessenger(bot, chat_id), chat_id, name, buf.getvalue(), message.caption or ""))


async def _create(app: App, msgr: TgMessenger, chat_id: int, name: str, content: bytes, caption: str) -> None:
    try:
        pid = await create_project(
            app.api, msgr, app.owner(chat_id), name, content, caption,
            interval=app.settings.poll_interval, timeout=app.settings.job_timeout,
        )
    except Exception:  # never let a background task die silently
        log.exception("create from %s failed for chat %s", name, chat_id)
        await msgr.send_text("Не удалось обработать документ, попробуйте позже")
        return
    if pid:
        app.current[chat_id] = pid
