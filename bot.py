import html, json, os, threading, time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import requests, telebot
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
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36"
}
ALL_QUEUES = ["1.1", "1.2", "2.1", "2.2", "3.1", "3.2", "4.1", "4.2", "5.1", "5.2", "6.1", "6.2"]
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
    buttons = [types.InlineKeyboardButton(f"✅ {q} ({user_queues[q]})" if q in user_queues else f"⬜️ {q}", callback_data=f"toggle_{q}") for q in ALL_QUEUES]
    markup.add(*buttons)
    markup.add(types.InlineKeyboardButton("🔄 Перевірити графік зараз", callback_data="check_now"))
    return markup

def parse_schedule_json(raw_data):
    if not raw_data:
        return {}, []
    day_blocks, upcoming_slots = {}, []
    items = raw_data if isinstance(raw_data, list) else [raw_data]
    for idx, block in enumerate(items):
        if not isinstance(block, dict):
            day_blocks[f"day_{idx}"] = ("📅 <b>Графік</b>", html.escape(str(block)))
            continue
        date_str = str(block.get("eventDate") or block.get("date") or f"day_{idx}")
        queues_obj = block.get("queues") or {}
        intervals = []
        if isinstance(queues_obj, dict):
            for val in queues_obj.values():
                if isinstance(val, list):
                    intervals.extend(val)
        elif isinstance(block.get("intervals"), list):
            intervals = block["intervals"]
        elif isinstance(block.get("schedule"), list):
            intervals = block["schedule"]
        date_header = f"📅 <b>{html.escape(date_str)}</b>" if not date_str.startswith("day_") else "📅 <b>Графік</b>"
        if intervals:
            lines = []
            for slot in intervals:
                if isinstance(slot, dict):
                    start = str(slot.get("from") or slot.get("start") or slot.get("begin") or "")
                    end = str(slot.get("to") or slot.get("end") or slot.get("finish") or "")
                    if start or end:
                        lines.append(f"🔴{html.escape(start)}–{html.escape(end)}")
                        if not date_str.startswith("day_") and start:
                            try:
                                dt_start = datetime.strptime(f"{date_str} {start}", "%d.%m.%Y %H:%M").replace(tzinfo=KYIV_TZ)
                                upcoming_slots.append((dt_start, start, end))
                            except ValueError:
                                pass
                else:
                    lines.append(f"🔴{html.escape(str(slot))}")
            body_text = "Світла не буде:\n" + "\n".join(lines)
        else:
            body_text = "🟢 Без вимкнень"
        day_blocks[date_str] = (date_header, body_text)
    return day_blocks, upcoming_slots

def format_queue_message(queue: str, label: str, blocks: list) -> str:
    safe_label = html.escape(label) if label else ""
    q_title = f"⚡️Черга: <b>{queue} ({safe_label})</b>" if safe_label and safe_label != "Обрана" else f"⚡️Черга: <b>{queue}</b>"
    sections = [f"{dh}\n{q_title}\n\n{bt}" for dh, bt in blocks]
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

@bot.message_handler(commands=["start", "queues"])
def cmd_start(message):
    data = load_data()
    uid = str(message.chat.id)
    if uid not in data["users"]:
        data["users"][uid] = {}
        save_data(data)
    bot.send_message(
        message.chat.id,
        "⚡️ <b>Моніторинг світла Прикарпаттяобленерго</b>\n\nОбери черги нижче — бот сповіщатиме про зміни та нагадуватиме <b>за 15 та за 5 хв</b>.\n\n💡 <b>Щоб підписати адресу</b>, надішли:\n<code>2.1 Дім</code>",
        parse_mode="HTML",
        reply_markup=get_queues_keyboard(data["users"][uid])
    )

@bot.message_handler(func=lambda m: True)
def handle_label_text(message):
    if not message.text:
        return
    data = load_data()
    uid = str(message.chat.id)
    user_queues = data["users"].setdefault(uid, {})
    saved = []
    for line in message.text.strip().splitlines():
        parts = line.strip().split(maxsplit=1)
        if len(parts) == 2 and parts[0] in ALL_QUEUES:
            user_queues[parts[0]] = parts[1]
            saved.append(f"✅ Чергу <b>{parts[0]}</b> збережено як <b>«{html.escape(parts[1])}»</b>")
    if saved:
        save_data(data)
        bot.send_message(message.chat.id, "\n".join(saved), parse_mode="HTML", reply_markup=get_queues_keyboard(user_queues))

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
        bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=get_queues_keyboard(user_queues))
        bot.answer_callback_query(call.id, f"Чергу {q} оновлено")
    elif call.data == "check_now":
        bot.answer_callback_query(call.id, "Отримую дані з сайту...")
        if not user_queues:
            bot.send_message(call.message.chat.id, "Спочатку вибери хоча б одну чергу кнопками вище ☝️")
            return
        for q, label in list(user_queues.items()):
            try:
                day_blocks, _ = fetch_queue_schedule(q)
                blocks = list(day_blocks.values()) if day_blocks else [("📅 <b>Графік</b>", "🟢 Без вимкнень")]
                bot.send_message(call.message.chat.id, format_queue_message(q, label, blocks), parse_mode="HTML")
            except requests.exceptions.Timeout:
                bot.send_message(call.message.chat.id, f"⏳ <b>Черга {q}:</b> сайт обленерго відповідає довго. Спробуй за хвилину.", parse_mode="HTML")
            except Exception as e:
                bot.send_message(call.message.chat.id, f"⚠️ <b>Черга {q}:</b> помилка ({html.escape(str(e))})", parse_mode="HTML")

def background_monitor():
    while True:
        try:
            data = load_data()
            users, last_schedules, sent_alerts = data.get("users", {}), data.get("last_schedules", {}), data.get("sent_alerts", {})
            now = datetime.now(KYIV_TZ)
            cutoff_ts = (now - timedelta(days=2)).timestamp()
            sent_alerts = {k: v for k, v in sent_alerts.items() if v > cutoff_ts}
            data["sent_alerts"] = sent_alerts
            active_queues = {q for u_q in users.values() for q in u_q}
            for q in active_queues:
                try:
                    day_blocks, upcoming_slots = fetch_queue_schedule(q)
                    old_days = last_schedules.get(q) if isinstance(last_schedules.get(q), dict) else {}
                    changed_blocks, new_days_state = [], {}
                    for d_key, (d_head, b_txt) in day_blocks.items():
                        new_days_state[d_key] = b_txt
                        if old_days.get(d_key) != b_txt:
                            changed_blocks.append((d_head, b_txt))
                    if changed_blocks:
                        last_schedules[q] = new_days_state
                        data["last_schedules"] = last_schedules
                        save_data(data)
                        for uid, u_q in users.items():
                            if q in u_q:
                                try:
                                    bot.send_message(uid, format_queue_message(q, u_q[q], changed_blocks), parse_mode="HTML")
                                except Exception as e:
                                    print(f"Send err {uid}: {e}")
                    elif new_days_state != old_days:
                        last_schedules[q] = new_days_state
                        data["last_schedules"] = last_schedules
                        save_data(data)
                    for dt_start, s_str, e_str in upcoming_slots:
                        mins_left = (dt_start - now).total_seconds() / 60.0
                        for t_min in (15, 5):
                            if (t_min - 1.5) <= mins_left <= t_min:
                                a_key = f"{q}_{dt_start.strftime('%Y%m%d%H%M')}_{t_min}"
                                if a_key not in sent_alerts:
                                    sent_alerts[a_key] = now.timestamp()
                                    data["sent_alerts"] = sent_alerts
                                    save_data(data)
                                    for uid, u_q in users.items():
                                        if q in u_q:
                                            sl = html.escape(u_q[q]) if u_q[q] else ""
                                            qt = f"⚡️Черга: <b>{q} ({sl})</b>" if sl and sl != "Обрана" else f"⚡️Черга: <b>{q}</b>"
                                            warn = f"⏳ <b>Через {t_min} хв вимкнення світла!</b>\n{qt}\n\n🔴{html.escape(s_str)}–{html.escape(e_str)}"
                                            try:
                                                bot.send_message(uid, warn, parse_mode="HTML")
                                            except Exception as e:
                                                print(f"Warn err {uid}: {e}")
                    time.sleep(1)
                except Exception as q_err:
                    print(f"Queue {q} err: {q_err}")
        except Exception as e:
            print(f"Loop err: {e}")
        time.sleep(CHECK_INTERVAL)

def start_bot_polling():
    time.sleep(3)
    while True:
        try:
            bot.remove_webhook()
            bot.infinity_polling(timeout=20, long_polling_timeout=20)
        except Exception as e:
            print(f"Polling err: {e}")
            time.sleep(5)

if __name__ == "__main__":
    threading.Thread(target=background_monitor, daemon=True).start()
    threading.Thread(target=start_bot_polling, daemon=True).start()
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
