import os
import json
import requests

BOT_TOKEN = os.environ["BOT_TOKEN"]
CHAT_ID = os.environ["CHAT_ID"]
QUEUE = "2.2"
STATE_FILE = "last_schedule.txt"

def get_schedule():
    url = f"https://be-svitlo.oe.if.ua/schedule-by-queue?queue={QUEUE}"
    headers = {"User-Agent": "Mozilla/5.0"}
    resp = requests.get(url, headers=headers, timeout=20)
    resp.raise_for_status()
    return resp.json()

def format_message(data):
    lines = [f"⚡ <b>Графік Прикарпаттяобленерго (Черга {QUEUE})</b>\n"]
    if isinstance(data, list):
        for day in data:
            date_str = day.get("eventDate", "")
            queues = day.get("queues", {}).get(QUEUE, [])
            lines.append(f"📅 <b>{date_str}</b>")
            if not queues:
                lines.append("• Відключень не заплановано")
            else:
                for slot in queues:
                    lines.append(f"• {slot.get('from')} – {slot.get('to')}")
            lines.append("")
    else:
        lines.append(json.dumps(data, ensure_ascii=False)[:3500])
    return "\n".join(lines).strip()

def send_telegram(text):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    requests.post(url, json={"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML"}, timeout=15)

def main():
    data = get_schedule()
    text = format_message(data)
    old_text = open(STATE_FILE, encoding="utf-8").read() if os.path.exists(STATE_FILE) else ""
    if text != old_text:
        send_telegram(text)
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            f.write(text)

if __name__ == "__main__":
    main()
