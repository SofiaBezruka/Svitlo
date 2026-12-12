import html, json, os, re, threading, time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import requests, telebot
from telebot import types
from flask import Flask

BOT_TOKEN = os.environ.get("BOT_TOKEN")
API_URL = "https://be-svitlo.oe.if.ua/schedule-by-queue"
CHECK_INTERVAL = 20
DATA_FILE = os.environ.get("DATA_FILE", "bot_data.json")
KYIV_TZ = ZoneInfo("Europe/Kyiv")

# Попередження: за 30 та за 5 хвилин.
# ALERT_TOLERANCE - "вікно" в хвилинах, щоб не пропустити момент між перевірками.
ALERT_MINUTES = (30, 5)
ALERT_TOLERANCE = 4

# Поставте DEBUG_API=1 в змінних середовища, щоб бачити сирі дані API в логах.
DEBUG_API = os.environ.get("DEBUG_API") == "1"

HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Origin": "https://svitlo.oe.if.ua",
    "Referer": "https://svitlo.oe.if.ua/",
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36"
}
ALL_QUEUES = ["1.1", "1.2", "2.1", "2.2", "3.1", "3.2", "4.1", "4.2", "5.1", "5.2", "6.1", "6.2"]
bot = telebot.TeleBot(BOT_TOKEN)
app = Flask(__name__)

data_lock = threading.RLock()
_debug_seen = set()


def dbg_once(key, msg):
    """Друкує діагностичне повідомлення лише один раз для кожного ключа."""
    if key not in _debug_seen:
        _debug_seen.add(key)
        print(msg, flush=True)


@app.route("/")
def home():
    return "Bot is running 24/7!"


# ---------------------------------------------------------------- дані

def load_data():
    with data_lock:
        data = {}
        if os.path.exists(DATA_FILE):
            try:
                with open(DATA_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception as e:
                print(f"load_data err: {e}", flush=True)
                data = {}
        data.setdefault("users", {})
        data.setdefault("last_schedules", {})
        data.setdefault("sent_alerts", {})
        return data


def save_data(data):
    # Атомарний запис: спершу у тимчасовий файл, потім підміна
    with data_lock:
        tmp = DATA_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, DATA_FILE)


def update_data(mutator):
    """Безпечне оновлення: завантажити -> змінити -> зберегти під блокуванням."""
    with data_lock:
        data = load_data()
        result = mutator(data)
        save_data(data)
        return result


def get_subscribers(queue):
    """Свіжий список підписників черги: {chat_id: підпис}."""
    users = load_data()["users"]
    return {uid: u_q[queue] for uid, u_q in users.items() if queue in u_q}


# ---------------------------------------------------------------- клавіатура

def get_queues_keyboard(user_queues: dict):
    markup = types.InlineKeyboardMarkup(row_width=2)
    buttons = [
        types.InlineKeyboardButton(
            f"✅ {q} ({user_queues[q]})" if q in user_queues else f"⬜️ {q}",
            callback_data=f"toggle_{q}",
        )
        for q in ALL_QUEUES
    ]
    markup.add(*buttons)
    markup.add(types.InlineKeyboardButton("🔄 Перевірити графік зараз", callback_data="check_now"))
    return markup


# ---------------------------------------------------------------- парсинг графіка

def parse_date(s):
    """Повертає (рік, місяць, день) з рядків 'ДД.ММ.РРРР', 'РРРР-ММ-ДД', 'ДД-ММ-РРРР', ISO тощо."""
    s = str(s)
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        return int(m[1]), int(m[2]), int(m[3])
    m = re.search(r"(\d{1,2})[./-](\d{1,2})[./-](\d{4})", s)
    if m:
        return int(m[3]), int(m[2]), int(m[1])
    return None


def parse_hm(s):
    """Повертає (години, хвилини) з 'HH:MM', 'HH:MM:SS', ISO-рядка. '24:00' -> None."""
    m = re.search(r"(\d{1,2}):(\d{2})", str(s))
    if not m:
        return None
    h, mi = int(m[1]), int(m[2])
    if h < 24 and mi < 60:
        return h, mi
    return None


def fmt_time(s):
    """Показує час як HH:MM, якщо вдалося розпізнати; інакше як є."""
    s = str(s)
    hm = parse_hm(s)
    if hm and not s.strip().startswith("24"):
        return f"{hm[0]:02d}:{hm[1]:02d}"
    return s


def build_start(date_str, start):
    d = parse_date(start) or parse_date(date_str)
    hm = parse_hm(start)
    if not d or not hm:
        return None
    try:
        return datetime(d[0], d[1], d[2], hm[0], hm[1], tzinfo=KYIV_TZ)
    except ValueError:
        return None


def parse_schedule_json(raw_data, queue=None):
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
            # Якщо в відповіді є потрібна черга - беремо тільки її, інакше все (як було раніше)
            if queue and isinstance(queues_obj.get(queue), list):
                intervals.extend(queues_obj[queue])
            else:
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
                        lines.append(f"🔴{html.escape(fmt_time(start))}–{html.escape(fmt_time(end))}")
                        if start:
                            dt_start = build_start(date_str, start)
                            if dt_start:
                                upcoming_slots.append((dt_start, fmt_time(start), fmt_time(end)))
                            else:
                                dbg_once(
                                    f"badfmt_{date_str}_{start}",
                                    f"[!] НЕ ВДАЛОСЯ РОЗІБРАТИ ЧАС: date={date_str!r} start={start!r}",
                                )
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
            resp = requests.get(API_URL, params={"queue": queue}, headers=HEADERS, timeout=20)
            resp.raise_for_status()
            raw = resp.json()
            if DEBUG_API:
                dbg_once(f"raw_{queue}", f"[DEBUG] raw API queue={queue}: {resp.text[:1500]}")
            return parse_schedule_json(raw, queue)
        except Exception as err:
            last_err = err
            if attempt == 0:
                time.sleep(2)
    raise last_err


# ---------------------------------------------------------------- відправка

def safe_send(uid, text):
    """Надсилає повідомлення; видаляє користувачів, які заблокували бота; переживає ліміти Telegram."""
    for attempt in range(2):
        try:
            bot.send_message(uid, text, parse_mode="HTML")
            time.sleep(0.05)  # ~20 повідомлень/сек - безпечно для лімітів Telegram
            return True
        except telebot.apihelper.ApiTelegramException as e:
            code = getattr(e, "error_code", None)
            if code in (403, 400) and ("blocked" in str(e) or "deactivated" in str(e) or "chat not found" in str(e)):
                print(f"Remove user {uid}: {e}", flush=True)
                update_data(lambda d: d["users"].pop(str(uid), None))
                return False
            if code == 429 and attempt == 0:
                retry = 5
                try:
                    retry = int(e.result_json.get("parameters", {}).get("retry_after", 5))
                except Exception:
                    pass
                time.sleep(min(retry, 30))
                continue
            print(f"Send err {uid}: {e}", flush=True)
            return False
        except Exception as e:
            print(f"Send err {uid}: {e}", flush=True)
            return False
    return False


# ---------------------------------------------------------------- команди бота

@bot.message_handler(commands=["start", "queues"])
def cmd_start(message):
    uid = str(message.chat.id)

    def mutate(d):
        d["users"].setdefault(uid, {})
        return dict(d["users"][uid])

    user_queues = update_data(mutate)
    bot.send_message(
        message.chat.id,
        "⚡️ <b>Моніторинг світла Прикарпаттяобленерго</b>\n\nОбери черги нижче — бот сповіщатиме про зміни та нагадуватиме <b>за 30 та за 5 хв</b>.\n\n💡 <b>Щоб підписати адресу</b>, надішли:\n<code>2.1 Дім</code>",
        parse_mode="HTML",
        reply_markup=get_queues_keyboard(user_queues),
    )


@bot.message_handler(func=lambda m: True)
def handle_label_text(message):
    if not message.text:
        return
    uid = str(message.chat.id)
    saved = []
    with data_lock:
        data = load_data()
        user_queues = data["users"].setdefault(uid, {})
        for line in message.text.strip().splitlines():
            parts = line.strip().split(maxsplit=1)
            if len(parts) == 2 and parts[0] in ALL_QUEUES:
                user_queues[parts[0]] = parts[1]
                saved.append(f"✅ Чергу <b>{parts[0]}</b> збережено як <b>«{html.escape(parts[1])}»</b>")
        if saved:
            save_data(data)
        snapshot = dict(user_queues)
    if saved:
        bot.send_message(message.chat.id, "\n".join(saved), parse_mode="HTML", reply_markup=get_queues_keyboard(snapshot))


@bot.callback_query_handler(func=lambda call: True)
def handle_callbacks(call):
    uid = str(call.message.chat.id)
    if call.data.startswith("toggle_"):
        q = call.data.replace("toggle_", "")
        with data_lock:
            data = load_data()
            user_queues = data["users"].setdefault(uid, {})
            if q in user_queues:
                del user_queues[q]
            else:
                user_queues[q] = "Обрана"
            save_data(data)
            snapshot = dict(user_queues)
        try:
            bot.answer_callback_query(call.id, f"Чергу {q} оновлено")
        except Exception:
            pass
        try:
            bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=get_queues_keyboard(snapshot))
        except Exception as e:
            print(f"edit markup err: {e}", flush=True)
    elif call.data == "check_now":
        try:
            bot.answer_callback_query(call.id, "Отримую дані з сайту...")
        except Exception:
            pass
        user_queues = dict(load_data()["users"].get(uid, {}))
        if not user_queues:
            bot.send_message(call.message.chat.id, "Спочатку вибери хоча б одну чергу кнопками вище ☝️")
            return
        for q, label in user_queues.items():
            try:
                day_blocks, _ = fetch_queue_schedule(q)
                blocks = list(day_blocks.values()) if day_blocks else [("📅 <b>Графік</b>", "🟢 Без вимкнень")]
                bot.send_message(call.message.chat.id, format_queue_message(q, label, blocks), parse_mode="HTML")
            except requests.exceptions.Timeout:
                bot.send_message(call.message.chat.id, f"⏳ <b>Черга {q}:</b> сайт обленерго відповідає довго. Спробуй за хвилину.", parse_mode="HTML")
            except Exception as e:
                bot.send_message(call.message.chat.id, f"⚠️ <b>Черга {q}:</b> помилка ({html.escape(str(e))})", parse_mode="HTML")


# ---------------------------------------------------------------- фоновий моніторинг

def _fetch_safe(q):
    try:
        return q, fetch_queue_schedule(q), None
    except Exception as e:
        return q, None, e


def process_changes(q, day_blocks):
    """Порівнює графік черги з попереднім і розсилає підписникам тільки змінені дні."""
    if not day_blocks:
        return  # порожня відповідь - не затираємо збережений стан
    new_state = {k: t for k, (h, t) in day_blocks.items()}
    with data_lock:
        data = load_data()
        stored = data["last_schedules"].get(q)
        first_run = not isinstance(stored, dict)
        old_days = {} if first_run else stored
        changed = [(h, t) for k, (h, t) in day_blocks.items() if old_days.get(k) != t]
        if first_run or new_state != old_days:
            data["last_schedules"][q] = new_state
            save_data(data)
    # Перший прохід по черзі лише запам'ятовує графік (без розсилки всім після перезапуску)
    if changed and not first_run:
        for uid, label in get_subscribers(q).items():
            safe_send(uid, format_queue_message(q, label, changed))


def process_alerts(q, upcoming_slots, now):
    seen = set()
    for dt_start, s_str, e_str in upcoming_slots:
        if dt_start in seen:
            continue
        seen.add(dt_start)
        mins_left = (dt_start - now).total_seconds() / 60.0
        for t_min in ALERT_MINUTES:
            if (t_min - ALERT_TOLERANCE) < mins_left <= t_min:
                a_key = f"{q}_{dt_start.strftime('%Y%m%d%H%M')}_{t_min}"
                with data_lock:
                    data = load_data()
                    if a_key in data["sent_alerts"]:
                        continue
                    data["sent_alerts"][a_key] = now.timestamp()
                    save_data(data)
                for uid, label in get_subscribers(q).items():
                    sl = html.escape(label) if label else ""
                    qt = f"⚡️Черга: <b>{q} ({sl})</b>" if sl and sl != "Обрана" else f"⚡️Черга: <b>{q}</b>"
                    warn = (
                        f"⏳ <b>Через {t_min} хв вимкнення світла!</b>\n{qt}\n\n"
                        f"🔴{html.escape(s_str)}–{html.escape(e_str)}"
                    )
                    safe_send(uid, warn)


def background_monitor():
    while True:
        try:
            now = datetime.now(KYIV_TZ)
            cutoff_ts = (now - timedelta(days=2)).timestamp()

            def cleanup(d):
                d["sent_alerts"] = {k: v for k, v in d["sent_alerts"].items() if v > cutoff_ts}
                return {q for u_q in d["users"].values() for q in u_q}

            active_queues = update_data(cleanup)

            if active_queues:
                with ThreadPoolExecutor(max_workers=4) as ex:
                    results = list(ex.map(_fetch_safe, sorted(active_queues)))
                now = datetime.now(KYIV_TZ)
                for q, res, err in results:
                    if err is not None:
                        print(f"Queue {q} err: {err}", flush=True)
                        continue
                    day_blocks, upcoming_slots = res
                    try:
                        process_changes(q, day_blocks)
                        process_alerts(q, upcoming_slots, now)
                    except Exception as q_err:
                        print(f"Queue {q} process err: {q_err}", flush=True)
        except Exception as e:
            print(f"Loop err: {e}", flush=True)
        time.sleep(CHECK_INTERVAL)


def start_bot_polling():
    time.sleep(3)
    while True:
        try:
            bot.remove_webhook()
            bot.infinity_polling(timeout=20, long_polling_timeout=20)
        except Exception as e:
            print(f"Polling err: {e}", flush=True)
            time.sleep(5)


if __name__ == "__main__":
    if not BOT_TOKEN:
        raise SystemExit("Не задано змінну середовища BOT_TOKEN")
    threading.Thread(target=background_monitor, daemon=True).start()
    threading.Thread(target=start_bot_polling, daemon=True).start()
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
