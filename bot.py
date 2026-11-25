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
CHECK_INTERVAL = 45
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


def parse_schedule_json(raw_data) -> tuple[str, str, list[tuple[datetime, str, str]]]:
    """Повертає (текст_без_часу_оновлення, повний_текст, список_(datetime_початку, час_початку, час_кінця))"""
    if not raw_data:
        return "", "Інформація відсутня", []

    core_lines = []
    updated_lines = []
    upcoming_slots = []
    items = raw_data if isinstance(raw_data, list) else [raw_data]

    for block in items:
        if not isinstance(block, dict):
            core_lines.append(str(block))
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
                        if date_str and start:
                            try:
                                dt_start = datetime.strptime(f"{date_str} {start}", "%d.%m.%Y %H:%M").replace(tzinfo=KYIV_TZ)
                                upcoming_slots.append((dt_start, start, end))
                            except ValueError:
                                pass
                else:
                    times.append(f"🔴 {slot}")
            header = f"📅 <b>{date_str}</b>" if date_str else "📅 <b>Графік:</b>"
            core_lines.append(f"{header}\n" + "\n".join(times))
        else:
            clean_dump = json.dumps(block, ensure_ascii=False)
            if len(clean_dump) > 15:
                header = f"📅 <b>{date_str}</b>: " if date_str else ""
                core_lines.append(f"{header}{clean_dump}")

        if updated:
            updated_lines.append(f"<i>Оновлено: {updated}</i>")

    core_text = "\n\n".join(core_lines) if core_lines else "Відключень не заплановано"
    full_text = core_text
    if updated_lines:
        full_text += "\n\n" + "\n".join(dict.fromkeys(updated_lines))

    return core_text, full_text, upcoming_slots


def fetch_queue_schedule(queue: str) -> tuple[str, str, list[tuple[datetime, str, str]]]:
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
        "Натисни на потрібні черги нижче — бот сповіщатиме про зміни графіка, а також нагадуватиме <b>за 15 та за 5 хвилин</b> до відключення.\n\n"
        "💡 <b>Щоб підписати адресу</b> (можна по одній або списком з нового рядка), напиши:\n"
        "<code>2.2 Дім</code>\n"
        "<code>4.2 Робота</code>",
        parse_mode="HTML",
        reply_markup=get_queues_keyboard(data["users"][uid])
    )


@bot.message_handler(func=lambda m: True)
def handle_label_text(message):
    data = load_data()
    uid = str(message.chat.id)
    user_queues = data["users"].setdefault(uid, {})
    saved = []

    for line in message.text.strip().splitlines():
        parts = line.strip().split(maxsplit=1)
        if len(parts) == 2 and parts[0] in ALL_QUEUES:
            queue, label = parts[0], parts[1]
            user_queues[queue] = label
            saved.append(f"✅ Чергу <b>{queue}</b> збережено як <b>«{label}»</b>.")

    if saved:
        save_data(data)
        bot.send_message(
            message.chat.id,
            "\n".join(saved),
            parse_mode="HTML",
            reply_markup=get_queues_keyboard(user_queues)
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
                _, full_info, _ = fetch_queue_schedule(q)
                reply.append(f"🔹 <b>Черга {q} ({label})</b>\n{full_info}\n")
            except Exception as e:
                reply.append(f"⚠️ <b>Черга {q} ({label}):</b> помилка ({e})\n")

        bot.send_message(call.message.chat.id, "\n".join(reply), parse_mode="HTML")


def background_monitor():
    while True:
        try:
            data = load_data()
            users = data.get("users", {})
            last_schedules = data.get("last_schedules", {})
            sent_alerts = data.get("sent_alerts", {})
            now = datetime.now(KYIV_TZ)

            # Очищення старих записів про нагадування (старіших за 2 дні)
            cutoff_ts = (now - timedelta(days=2)).timestamp()
            sent_alerts = {k: v for k, v in sent_alerts.items() if v > cutoff_ts}
            data["sent_alerts"] = sent_alerts

            active_queues = set()
            for u_queues in users.values():
                active_queues.update(u_queues.keys())

            for q in active_queues:
                try:
                    core_text, full_text, upcoming_slots = fetch_queue_schedule(q)
                    old_core = last_schedules.get(q)

                    # 1. Перевірка зміни самого графіка
                    if core_text and core_text != old_core:
                        last_schedules[q] = core_text
                        data["last_schedules"] = last_schedules
                        save_data(data)

                        for uid, u_queues in users.items():
                            if q in u_queues:
                                label = u_queues[q]
                                msg = (
                                    f"🚨 <b>Оновився графік для черги {q} ({label})!</b>\n\n"
                                    f"{full_text}"
                                )
                                try:
                                    bot.send_message(uid, msg, parse_mode="HTML")
                                except Exception as send_err:
                                    print(f"Помилка відправки {uid}: {send_err}")

                    # 2. Перевірка нагадувань за 15 та за 5 хвилин до відключення
                    for dt_start, start_str, end_str in upcoming_slots:
                        mins_left = (dt_start - now).total_seconds() / 60.0

                        for target_min in (15, 5):
                            if (target_min - 1.5) <= mins_left <= target_min:
                                alert_key = f"{q}_{dt_start.strftime('%Y%m%d%H%M')}_{target_min}"
                                if alert_key not in sent_alerts:
                                    sent_alerts[alert_key] = now.timestamp()
                                    data["sent_alerts"] = sent_alerts
                                    save_data(data)

                                    for uid, u_queues in users.items():
                                        if q in u_queues:
                                            label = u_queues[q]
                                            warn_msg = (
                                                f"⏳ <b>Через {target_min} хв відключення світла!</b>\n"
                                                f"🔹 Черга <b>{q} ({label})</b>\n"
                                                f"🔴 Період: <b>{start_str} — {end_str}</b>"
                                            )
                                            try:
                                                bot.send_message(uid, warn_msg, parse_mode="HTML")
                                            except Exception as send_err:
                                                print(f"Помилка нагадування {uid}: {send_err}")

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
