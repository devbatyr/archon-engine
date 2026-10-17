from __future__ import annotations

import asyncio
import io
import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.types import BufferedInputFile, Message, TelegramObject

from .api import ArchonClient, ArchonError
from .config import Settings, is_allowed
from .flows import (
    create_project,
    history_text,
    projects_text,
    refine_flow,
    resolve_current,
    revert_flow,
    status_text,
    use_project,
    validate_document,
)

log = logging.getLogger("archon_bot")

START_TEXT = (
    "Бот Archon Engine: превращает архитектурный документ в 5 схем.\n"
    "Пришлите файл .md или .txt (до 1 МБ) — подпись к файлу станет описанием задачи. "
    "Список команд — /help."
)
HELP_TEXT = """Команды:
документ .md/.txt — новый проект и 5 схем PNG
/status — статус текущего проекта и активная задача
/refine <текст> или просто текст — правка проекта
/history — последние 10 версий модели
/revert <номер> — откат модели к версии
/projects — последние 10 ваших проектов
/use <id> — выбрать проект текущим
/help — этот список"""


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


# ---------------------------------------------------------------- 8.5: commands on the current project
def _timing(app: App) -> dict[str, Any]:
    return {"interval": app.settings.poll_interval, "timeout": app.settings.job_timeout}


async def _in_project(app: App, bot: Bot, chat_id: int, action: Callable[[TgMessenger, str], Awaitable[Any]]) -> None:
    """Run an action on the chat's current project (or the newest one of the owner). Errors become chat messages."""
    msgr = TgMessenger(bot, chat_id)
    try:
        pid = await resolve_current(app.api, app.owner(chat_id), app.current.get(chat_id))
        if pid is None:
            await msgr.send_text("Сначала пришлите документ .md")
            return
        app.current[chat_id] = pid
        await action(msgr, pid)
    except ArchonError as e:
        await msgr.send_text(e.user_message)
    except Exception:
        log.exception("command failed for chat %s", chat_id)
        await msgr.send_text("Не удалось выполнить команду, попробуйте позже")


@router.message(Command("refine"))
async def refine_cmd(message: Message, command: CommandObject, bot: Bot, app: App) -> None:
    text = (command.args or "").strip()
    if not text:
        await message.answer("Использование: /refine <что изменить>")
        return
    chat = message.chat.id
    app.spawn(_in_project(app, bot, chat, lambda m, pid: refine_flow(app.api, m, app.owner(chat), pid, text, **_timing(app))))


@router.message(F.text, ~F.text.startswith("/"))
async def refine_text(message: Message, bot: Bot, app: App) -> None:
    text = message.text.strip()
    chat = message.chat.id
    app.spawn(_in_project(app, bot, chat, lambda m, pid: refine_flow(app.api, m, app.owner(chat), pid, text, **_timing(app))))


@router.message(Command("revert"))
async def revert_cmd(message: Message, command: CommandObject, bot: Bot, app: App) -> None:
    chat = message.chat.id
    arg = (command.args or "").strip()
    app.spawn(_in_project(app, bot, chat, lambda m, pid: revert_flow(app.api, m, app.owner(chat), pid, arg, **_timing(app))))


@router.message(Command("history"))
async def history_cmd(message: Message, bot: Bot, app: App) -> None:
    chat = message.chat.id

    async def action(m: TgMessenger, pid: str) -> None:
        await m.send_text(await history_text(app.api, app.owner(chat), pid))

    app.spawn(_in_project(app, bot, chat, action))


@router.message(Command("status"))
async def status_cmd(message: Message, bot: Bot, app: App) -> None:
    chat = message.chat.id

    async def action(m: TgMessenger, pid: str) -> None:
        await m.send_text(await status_text(app.api, app.owner(chat), pid))

    app.spawn(_in_project(app, bot, chat, action))


@router.message(Command("projects"))
async def projects_cmd(message: Message, bot: Bot, app: App) -> None:
    chat = message.chat.id
    msgr = TgMessenger(bot, chat)

    async def run() -> None:
        try:
            await msgr.send_text(await projects_text(app.api, app.owner(chat), app.current.get(chat)))
        except ArchonError as e:
            await msgr.send_text(e.user_message)

    app.spawn(run())


@router.message(Command("use"))
async def use_cmd(message: Message, command: CommandObject, bot: Bot, app: App) -> None:
    chat = message.chat.id
    pid = (command.args or "").strip()
    if not pid:
        await message.answer("Использование: /use <id проекта>")
        return
    msgr = TgMessenger(bot, chat)

    async def run() -> None:
        chosen = await use_project(app.api, msgr, app.owner(chat), pid)
        if chosen:
            app.current[chat] = chosen

    app.spawn(run())
