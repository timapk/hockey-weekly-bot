import asyncio
import csv
import logging
import os
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
from aiogram import Bot, Dispatcher, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from dotenv import load_dotenv

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("hockey-weekly-bot")

TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("CHAT_ID", "").strip()
TIMEZONE = os.getenv("TIMEZONE", "Europe/Moscow")
TZ = ZoneInfo(TIMEZONE)
BIRTHDAYS_FILE = Path(os.getenv("BIRTHDAYS_FILE", "birthdays.csv"))

TEAM_SOURCES = {
    "Ак Барс": "https://www.sports.ru/hockey/club/ak-bars/calendar/",
    "Барс": "https://www.sports.ru/hockey/club/hc-bars/calendar/",
    "Ирбис": "https://www.sports.ru/hockey/club/irbis/calendar/",
}
WEEKDAYS = ["Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье"]
MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня",
          "июля", "августа", "сентября", "октября", "ноября", "декабря"]

router = Router()


def load_birthdays():
    result = []
    if not BIRTHDAYS_FILE.exists():
        return result
    with BIRTHDAYS_FILE.open("r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            try:
                d, m = map(int, row["birthday"].strip().split("."))
                result.append({
                    "name": row["name"].strip(),
                    "birthday": (d, m),
                    "team": row.get("team", "").strip(),
                    "role": row.get("role", "сотрудник").strip(),
                })
            except Exception:
                log.warning("Пропущена некорректная строка в birthdays.csv: %s", row)
    return result


def week_range(today=None):
    today = today or datetime.now(TZ).date()
    monday = today - timedelta(days=today.weekday())
    return monday, monday + timedelta(days=6)


def parse_schedule_page(url, team, start, end):
    """Читает календарь Sports.ru. Если сайт изменит разметку, бот не выдумывает матчи."""
    try:
        tables = pd.read_html(url)
    except Exception as exc:
        log.warning("Не удалось прочитать календарь %s: %s", team, exc)
        return []

    events = []
    for table in tables:
        for _, row in table.iterrows():
            cells = [str(x).strip() for x in row.tolist() if str(x).strip() not in ("", "nan", "None")]
            joined = " | ".join(cells)
            dm = re.search(r"(\d{2})\.(\d{2})\.(\d{4})", joined)
            if not dm:
                continue
            try:
                match_date = date(int(dm.group(3)), int(dm.group(2)), int(dm.group(1)))
            except ValueError:
                continue
            if not (start <= match_date <= end):
                continue
            tm = re.search(r"\b([0-2]\d):([0-5]\d)\b", joined)
            if not tm:
                continue

            # Таблицы Sports.ru обычно содержат дату/время, турнир, соперника и место игры.
            # Определяем соперника по текстовым ячейкам, не включая дату, время и статус матча.
            cleaned = []
            for cell in cells:
                if re.search(r"\d{2}\.\d{2}\.\d{4}", cell) or re.search(r"\b[0-2]\d:[0-5]\d\b", cell):
                    continue
                if any(x in cell.lower() for x in ["вхл", "мхл", "чемпионат", "превью", "завершен", "дома", "в гостях"]):
                    continue
                if re.fullmatch(r"[\d\s:–—-]+", cell):
                    continue
                cleaned.append(cell)
            opponent = cleaned[-1] if cleaned else ""
            if not opponent or opponent.lower() == team.lower():
                continue

            is_home = "дома" in joined.lower()
            home, away = (team, opponent) if is_home else (opponent, team)
            events.append({
                "date": match_date,
                "time": f"{tm.group(1)}:{tm.group(2)}",
                "team": team,
                "opponent": opponent,
                "home": home,
                "away": away,
            })
    # Убираем возможные дубли из нескольких таблиц
    unique = {}
    for e in events:
        unique[(e["date"], e["time"], e["team"], e["opponent"])] = e
    return list(unique.values())


async def collect_matches(start, end):
    all_events = []
    for team, url in TEAM_SOURCES.items():
        events = await asyncio.to_thread(parse_schedule_page, url, team, start, end)
        all_events.extend(events)
    return sorted(all_events, key=lambda x: (x["date"], x["time"], x["team"]))


def render_week(matches, birthdays, start, end):
    lines = [f"Расписание на неделю {start.day}-{end.day} {MONTHS[end.month - 1]}"]
    for offset in range(7):
        day = start + timedelta(days=offset)
        lines += ["", f"{day.day} {WEEKDAYS[offset]}"]
        day_birthdays = [b for b in birthdays if b["birthday"] == (day.day, day.month)]
        for b in day_birthdays:
            suffix = f" ({b['team']})" if b["team"] else ""
            lines.append(f"ДР {b['name']}{suffix}")
        day_matches = [m for m in matches if m["date"] == day]
        for m in sorted(day_matches, key=lambda x: x["time"]):
            lines.append(f"{m['time']} «{m['home']}» - «{m['away']}»")
    return "\n".join(lines)


async def build_report():
    start, end = week_range()
    matches = await collect_matches(start, end)
    birthdays = load_birthdays()
    return render_week(matches, birthdays, start, end), len(matches)


async def publish_weekly(bot: Bot):
    chat_id = CHAT_ID
    if not chat_id:
        log.error("CHAT_ID не задан. Установите переменную окружения CHAT_ID.")
        return
    report, count = await build_report()
    try:
        await bot.send_message(chat_id=chat_id, text=report)
        log.info("Еженедельная сводка опубликована. Матчей найдено: %s", count)
    except Exception:
        log.exception("Ошибка публикации в Telegram")


async def is_admin(message: Message, bot: Bot):
    if message.chat.type == "private":
        return True
    member = await bot.get_chat_member(message.chat.id, message.from_user.id)
    return member.status in ("creator", "administrator")


@router.message(CommandStart())
async def start_cmd(message: Message):
    await message.answer(
        "Бот еженедельного календаря хоккейных команд.\n\n"
        "Добавьте бота в группу и назначьте администратором. "
        "Укажите CHAT_ID в настройках запуска.\n"
        "/preview — предварительный просмотр недели\n"
        "/birthdays — список дней рождения\n"
        "/addbirthday ДД.ММ Имя Фамилия; команда; роль — добавить день рождения\n"
        "/help — справка"
    )


@router.message(Command("help"))
async def help_cmd(message: Message):
    await start_cmd(message)


@router.message(Command("preview"))
async def preview_cmd(message: Message):
    report, _ = await build_report()
    await message.answer(report)


@router.message(Command("birthdays"))
async def birthdays_cmd(message: Message):
    items = load_birthdays()
    if not items:
        await message.answer("Список дней рождения пока пуст. Добавьте запись командой /addbirthday.")
        return
    lines = ["Дни рождения:"]
    for b in sorted(items, key=lambda x: (x["birthday"][1], x["birthday"][0], x["name"])):
        lines.append(f"{b['birthday'][0]:02d}.{b['birthday'][1]:02d} — {b['name']} — {b['team'] or b['role']}")
    await message.answer("\n".join(lines))


@router.message(Command("addbirthday"))
async def add_birthday_cmd(message: Message, bot: Bot):
    if not await is_admin(message, bot):
        await message.answer("Добавлять дни рождения могут только администраторы.")
        return
    payload = (message.text or "").partition(" ")[2].strip()
    parts = [p.strip() for p in payload.split(";")]
    if len(parts) < 2:
        await message.answer("Формат: /addbirthday ДД.ММ Имя Фамилия; команда; роль")
        return
    try:
        d, m = map(int, parts[0].split("."))
        date(2024, m, d)
    except Exception:
        await message.answer("Дата должна быть в формате ДД.ММ, например 18.12.")
        return
    name = parts[1]
    team = parts[2] if len(parts) > 2 else ""
    role = parts[3] if len(parts) > 3 else "сотрудник"
    exists = BIRTHDAYS_FILE.exists()
    with BIRTHDAYS_FILE.open("a", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        if not exists:
            writer.writerow(["name", "birthday", "team", "role"])
        writer.writerow([name, f"{d:02d}.{m:02d}", team, role])
    await message.answer(f"Добавлено: {name}, {d:02d}.{m:02d}.")


@router.message(Command("publish_now"))
async def publish_now_cmd(message: Message, bot: Bot):
    if not await is_admin(message, bot):
        await message.answer("Публиковать сводку могут только администраторы.")
        return
    report, _ = await build_report()
    target = CHAT_ID or str(message.chat.id)
    await bot.send_message(target, report)
    await message.answer("Сводка отправлена.")


async def main():
    if not TOKEN:
        raise RuntimeError("Не задан BOT_TOKEN. Скопируйте .env.example в .env и укажите токен BotFather.")
    bot = Bot(TOKEN)
    dp = Dispatcher()
    dp.include_router(router)

    scheduler = AsyncIOScheduler(timezone=TZ)
    scheduler.add_job(
        publish_weekly, CronTrigger(day_of_week="mon", hour=9, minute=0, timezone=TZ),
        args=[bot], id="weekly_hockey_report", replace_existing=True
    )
    scheduler.start()
    log.info("Бот запущен. Еженедельная публикация: понедельник, 09:00 %s", TIMEZONE)
    try:
        await dp.start_polling(bot)
    finally:
        scheduler.shutdown(wait=False)
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
