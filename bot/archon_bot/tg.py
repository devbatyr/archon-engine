from __future__ import annotations

from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, Router
from aiogram.filters import Command
from aiogram.types import Message, TelegramObject

from .config import Settings, is_allowed

START_TEXT = "Бот Archon Engine: превращает документ в архитектурные схемы.\n/help — команды."
HELP_TEXT = "Команды появятся в следующих версиях бота. Сейчас работает только /start и /help."


def denied_text(chat_id: int) -> str:
    return f"Доступ закрыт. Ваш chat_id: {chat_id}"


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
