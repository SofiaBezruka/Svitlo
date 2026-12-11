import html
import json
import os
import threading
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import requests
import telebot
from telebot import types
from flask import Flask

BOT_TOKEN = os.environ.get("BOT_TOKEN")
API_URL = "https://be-svitlo.oe.if.ua/schedule-by-queue"
CHECK_INTERVAL = 20
DATA_FILE = "bot_data.json"
KYIV_TZ = ZoneInfo("Europe/Kyiv")

HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Origin": "https://svitlo.oe.if.ua",
    "Referer": "https://svitlo.oe.if.ua/",
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
}

ALL_QUEUES = [
    "1.1", "1.2", "2.1", "2.2",
    "3.1", "3.2", "4.1", "4.2",
    "5.1", "5.2", "6.1", "6.2"
]

bot = telebot.TeleBot(BOT_TOKEN)
app = Flask(__name__)


@app.route("/")
def home():
    return "Bot is running 24/7!"


def load_data():
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            data.setdefault("users", {})
            data.setdefault("last_schedules", {})
            data.setdefault("sent_alerts", {})
            return data
    return {"users": {}, "last_schedules": {}, "sent_alerts": {}}


def save_data(data):
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def get_queues_keyboard(user_queues: dict):
    markup = types.InlineKeyboardMarkup(row_width=2)
    buttons = []
    for q in ALL_QUEUES:
        label = user_queues.get(q)
        btn_text = f"✅ {q} ({label})" if label else f"⬜️ {q}"
        buttons.append(types.InlineKeyboardButton(btn_text, callback_data=f"toggle_{q}"))
    markup.add(*buttons)
    markup.add(types.InlineKeyboardButton("🔄 Перевірити графік зараз", callback_data="check_now"))
    return markup


def parse_schedule_json(raw_data) -> tuple[dict[str, tuple[str, str]], list[tuple[datetime, str, str]]]:
    if not raw_data:
        return {}, []

    day_blocks = {}
    upcoming_slots = []
    items = raw_data if isinstance(raw_data, list) else [raw_data]

    for idx, block in enumerate(items):
        if not isinstance(block, dict):
            key = f"day_{idx}"
            day_blocks[key] = ("📅 <b>Графік</b>", html.escape(str(block)))
            continue

        date_str = block.get("eventDate") or block.get("date") or f"day_{idx}"
        queues_obj = block.get("queues") or {}

        intervals = []
        if isinstance(queues_obj, dict):
            for _, val in queues_obj.items():
                if isinstance(val, list):
                    intervals.extend(val)
        elif isinstance(block.get("intervals"), list):
            intervals = block["intervals"]
        elif isinstance(block.get("schedule"), list):
            intervals = block["schedule"]

        date_header = f"📅 <b>{html.escape(str(date_str))}</b>" if not str(date_str).startswith("day_") else "📅 <b>Графік</b>"

        if intervals:
            lines = []
            for slot in intervals:
                if isinstance(slot, dict):
                    start = slot.get("from") or slot.get("start") or slot.get("begin") or ""
                    end = slot.get("to") or slot.get("end") or slot.get("finish") or ""
                    if start or end:
                        lines.append(f"🔴{html.escape(str(start))}–{html.escape(str(end))}")
                        if not str(date_str).startswith("day_") and start:
                            try:
                                dt_start = datetime.strptime(f"{date_str} {start}", "%d.%m.%Y %H:%M").replace(tzinfo=KYIV_TZ)
                                upcoming_slots.append((dt_start, str(start), str(end)))
                            except ValueError:
                                pass
                else:
                    lines.append(f"🔴{html.escape(str(slot))}")
            body_text = "Світла не буде:\n" + "\n".join(lines)
        else:
            body_text = "🟢 Без вимкнень"

        day_blocks[str(date_str)] = (date_header, body_text)

    return day_blocks, upcoming_slots


def format_queue_message(queue: str, label: str, blocks: list[tuple[str, str]]) -> str:
    safe_label = html.escape(label) if label else ""
    queue_title = f"⚡️Черга: <b>{queue} ({safe_label})</b>" if safe_label and safe_label != "Обрана" else f"⚡️Черга: <b>{queue}</b>"
    sections = []
    for date_header, body_text in blocks:
        sections.append(f"{date_header}\n{queue_title}\n\n{body_text}")
    return "\n\n".join(sections) + "\n\n✨ Плануй свій день заздалегідь. Ми повідомимо, якщо графік зміниться!"


def fetch_queue_schedule(queue: str):
    last_err = None
    for attempt in range(2):
        try:
            resp = requests.get(API_URL, params={"queue": queue}, headers=HEADERS, timeout=30)
            resp.raise_for_status()
            return parse_schedule_json(resp.json())
        except Exception as err:
            last_err = err
            if attempt == 0:
                time.sleep(2)
    raise last_err


@bot.message_handler(commands=["start",
