Last login: Fri Dec 11 20:06:41 on ttys000
(base) sofiabezruka@MacBook-Pro-Sofia ~ % >....                                 

        except Exception as e:
            print(f"[{time.strftime('%H:%M:%S')}] Загальна помилка: {e}")

        time.sleep(CHECK_INTERVAL)


def start_bot_polling():
    time.sleep(3)
    while True:
        try:
            bot.remove_webhook()
            bot.infinity_polling(timeout=20, long_polling_timeout=20)
        except Exception as poll_err:
            print(f"Polling error: {poll_err}")
            time.sleep(5)


if __name__ == "__main__":
    threading.Thread(target=background_monitor, daemon=True).start()
    threading.Thread(target=start_bot_polling, daemon=True).start()
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
