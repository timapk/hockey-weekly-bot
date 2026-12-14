import asyncio
import logging

from aiogram import Bot
from main import TOKEN, CHAT_ID, build_report


async def main():
    if not TOKEN:
        raise RuntimeError("Не задан BOT_TOKEN")
    if not CHAT_ID:
        raise RuntimeError("Не задан CHAT_ID")

    bot = Bot(TOKEN)
    try:
        report, count = await build_report()
        await bot.send_message(chat_id=CHAT_ID, text=report)
        logging.info("Сводка отправлена. Матчей найдено: %s", count)
    finally:
        await bot.session.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
