import json
import os
import threading
import time
import requests
import telebot
from telebot import types
from flask import Flask

BOT_TOKEN = os.environ.get("BOT_TOKEN")
API_URL = "https://be-svitlo.oe.if.ua/schedule-by-queue"
CHECK_INTERVAL = 45
DATA_FILE = "bot_data.json"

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
            return json.load(f)
    return {"users": {}, "last_schedules": {}}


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


def parse_schedule_json(raw_data) -> str:
    if not raw_data:
        return "Інформація відсутня"

    lines = []
    items = raw_data if isinstance(raw_data, list) else [raw_data]

    for block in items:
        if not isinstance(block, dict):
            lines.append(str(block))
            continue

        date_str = block.get("eventDate") or block.get("date") or ""
        updated = block.get("scheduleApprovedSince") or block.get("updatedAt") or ""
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

        if intervals:
            times = []
            for slot in intervals:
                if isinstance(slot, dict):
                    start = slot.get("from") or slot.get("start") or slot.get("begin") or ""
                    end = slot.get("to") or slot.get("end") or slot.get("finish") or ""
                    if start or end:
                        times.append(f"🔴 <b>{start} — {end}</b>")
                else:
                    times.append(f"🔴 {slot}")
            header = f"📅 <b>{date_str}</b>" if date_str else "📅 <b>Графік:</b>"
            lines.append(f"{header}\n" + "\n".join(times))
        else:
            clean_dump = json.dumps(block, ensure_ascii=False)
            if len(clean_dump) > 15:
                header = f"📅 <b>{date_str}</b>: " if date_str else ""
                lines.append(f"{header}{clean_dump}")

        if updated:
            lines.append(f"<i>Оновлено: {updated}</i>")

    return "\n\n".join(lines) if lines else "Відключень не заплановано"


def fetch_queue_schedule(queue: str) -> str:
    resp = requests.get(API_URL, params={"queue": queue}, headers=HEADERS, timeout=15)
    resp.raise_for_status()
    return parse_schedule_json(resp.json())


@bot.message_handler(commands=["start", "queues"])
def cmd_start(message):
    data = load_data()
    uid = str(message.chat.id)
    if uid not in data["users"]:
        data["users"][uid] = {}
        save_data(data)

    bot.send_message(
        message.chat.id,
        "⚡️ <b>Моніторинг світла Прикарпаттяобленерго</b>\n\n"
        "Натисни на потрібні черги нижче, щоб отримувати миттєві сповіщення про зміни.\n\n"
        "💡 <b>Щоб підписати адресу</b> (наприклад, Дім або Робота), напиши повідомлення у форматі:\n"
        "<code>5.2 Дім</code>\n"
        "<code>2.2 Робота</code>",
        parse_mode="HTML",
        reply_markup=get_queues_keyboard(data["users"][uid])
    )


@bot.message_handler(func=lambda m: True)
def handle_label_text(message):
    parts = message.text.strip().split(maxsplit=1)
    if len(parts) == 2 and parts[0] in ALL_QUEUES:
        queue, label = parts[0], parts[1]
        data = load_data()
        uid = str(message.chat.id)
        data["users"].setdefault(uid, {})[queue] = label
        save_data(data)

        bot.send_message(
            message.chat.id,
            f"✅ Чергу <b>{queue}</b> збережено як <b>«{label}»</b>.",
            parse_mode="HTML",
            reply_markup=get_queues_keyboard(data["users"][uid])
        )


@bot.callback_query_handler(func=lambda call: True)
def handle_callbacks(call):
    data = load_data()
    uid = str(call.message.chat.id)
    user_queues = data["users"].setdefault(uid, {})

    if call.data.startswith("toggle_"):
        q = call.data.replace("toggle_", "")
        if q in user_queues:
            del user_queues[q]
        else:
            user_queues[q] = "Обрана"
        save_data(data)

        bot.edit_message_reply_markup(
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            reply_markup=get_queues_keyboard(user_queues)
        )
        bot.answer_callback_query(call.id, f"Чергу {q} оновлено")

    elif call.data == "check_now":
        bot.answer_callback_query(call.id, "Отримую дані з сайту...")
        if not user_queues:
            bot.send_message(call.message.chat.id, "Спочатку вибери хоча б одну чергу кнопками вище ☝️")
            return

        reply = ["📊 <b>Актуальний графік по твоїх чергах:</b>\n"]
        for q, label in user_queues.items():
            try:
                info = fetch_queue_schedule(q)
                reply.append(f"🔹 <b>Черга {q} ({label})</b>\n{info}\n")
            except Exception as e:
                reply.append(f"⚠️ <b>Черга {q} ({label}):</b> помилка ({e})\n")

        bot.send_message(call.message.chat.id, "\n".join(reply), parse_mode="HTML")


def background_monitor():
    while True:
        try:
            data = load_data()
            users = data.get("users", {})
            last_schedules = data.get("last_schedules", {})

            active_queues = set()
            for u_queues in users.values():
                active_queues.update(u_queues.keys())

            for q in active_queues:
                try:
                    new_text = fetch_queue_schedule(q)
                    old_text = last_schedules.get(q)

                    if new_text and new_text != old_text:
                        last_schedules[q] = new_text
                        data["last_schedules"] = last_schedules
                        save_data(data)

                        for uid, u_queues in users.items():
                            if q in u_queues:
                                label = u_queues[q]
                                msg = (
                                    f"🚨 <b>Оновився графік для черги {q} ({label})!</b>\n\n"
                                    f"{new_text}"
                                )
                                try:
                                    bot.send_message(uid, msg, parse_mode="HTML")
                                except Exception as send_err:
                                    print(f"Помилка відправки {uid}: {send_err}")

                    time.sleep(1)
                except Exception as q_err:
                    print(f"[{time.strftime('%H:%M:%S')}] Помилка черги {q}: {q_err}")

        except Exception as e:
            print(f"[{time.strftime('%H:%M:%S')}] Загальна помилка: {e}")

        time.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    threading.Thread(target=background_monitor, daemon=True).start()
    threading.Thread(target=lambda: bot.infinity_polling(timeout=20, long_polling_timeout=20), daemon=True).start()
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
