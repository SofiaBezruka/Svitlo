import os
import json
import requests

ALL_QUEUES = ["1.1", "1.2", "2.1", "2.2", "3.1", "3.2", "4.1", "4.2", "5.1", "5.2", "6.1", "6.2"]
CACHE_FILE = "schedule_cache.json"

def fetch_all():
    result = {}
    if os.path.exists(CACHE_FILE):
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                result = json.load(f)
        except Exception:
            result = {}

    headers = {"User-Agent": "Mozilla/5.0"}
    for q in ALL_QUEUES:
        try:
            url = f"https://be-svitlo.oe.if.ua/schedule-by-queue?queue={q}"
            resp = requests.get(url, headers=headers, timeout=15)
            if resp.status_code == 200:
                result[q] = resp.json()
        except Exception:
            pass
    return result

def main():
    data = fetch_all()
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

if __name__ == "__main__":
    main()
