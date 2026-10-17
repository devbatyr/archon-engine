from __future__ import annotations

import asyncio
import logging
import os
import sys

from aiogram import Bot, Dispatcher

from .api import ArchonClient
from .config import ConfigError, load_settings
from .tg import App, AllowlistMiddleware, router


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        settings = load_settings(os.environ)
    except ConfigError as e:
        print(f"archon-bot: {e}", file=sys.stderr)
        raise SystemExit(2)
    api = ArchonClient(settings.archon_url, settings.archon_token)
    bot = Bot(token=settings.token)
    dp = Dispatcher()
    dp["app"] = App(settings=settings, api=api)
    dp.message.outer_middleware(AllowlistMiddleware(settings))
    dp.include_router(router)
    logging.getLogger("archon_bot").info("polling started; allowed chats: %d", len(settings.allowed_chats))
    try:
        await dp.start_polling(bot, handle_signals=True)
    finally:
        await api.aclose()


if __name__ == "__main__":
    asyncio.run(main())
