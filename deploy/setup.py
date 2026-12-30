"""Настройка бота на сервере, запускать от root: python3 -B /opt/dab-talent/setup.py
Спрашивает токен и пароль без показа, проверяет их и только потом записывает файлы и запускает службу."""
import getpass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import crm_tasks

ETC = Path("/etc/dab-talent")
TG = "https://api.telegram.org"
CRM = "http://127.0.0.1:7777"


def telegram(token, method, **body):
    req = urllib.request.Request(f"{TG}/bot{token}/{method}", json.dumps(body).encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=40) as res:
            return json.loads(res.read())["result"]
    except urllib.error.HTTPError as e:
        raise SystemExit("Telegram отклонил токен." if e.code in (401, 404) else "Бот уже запущен в другом месте." if e.code == 409 else f"Telegram ответил {e.code}.") from None
    except OSError:
        raise SystemExit("Нет связи с Telegram.") from None


def owner_id(token, name):
    code = os.urandom(3).hex()
    print("\n" + "=" * 54)
    print(f"  Теперь откройте Telegram на телефоне или компьютере.")
    print(f"  Найдите бота:  @{name}")
    print(f"  Отправьте ему одним сообщением этот код:  {code}")
    print(f"  С того аккаунта, который будет руководить наймом.")
    print("  Терминал не трогайте, он ждёт сам. Время: 10 минут.")
    print("=" * 54, flush=True)
    end, offset, beat = time.monotonic() + 600, 0, time.monotonic() + 60
    while time.monotonic() < end:
        for ev in telegram(token, "getUpdates", offset=offset, timeout=25, allowed_updates=["message"]):
            offset = ev["update_id"] + 1
            m = ev.get("message") or {}
            if (m.get("text") or "").strip() == code and m.get("chat", {}).get("type") == "private":
                print("Код принят. Руководитель:", m["from"].get("username") or m["from"].get("first_name"))
                return str(m["from"]["id"]), offset
        if time.monotonic() > beat:
            print(f"...жду код {code} в Telegram у бота @{name} (осталось {int((end - time.monotonic()) / 60)} мин)", flush=True)
            beat = time.monotonic() + 60
    raise SystemExit("Код так и не пришёл. Запустите настройку заново и отправьте код боту в Telegram.")


def write(name, text):
    path = ETC / name
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    shutil.chown(path, "root", "dabtalent")
    os.chmod(path, 0o640)


def ask_token():
    """Токен виден при вводе, чтобы было понятно, вставился он или нет. Переспрашиваем, а не выходим."""
    for _ in range(6):
        raw = input("\nВставьте токен бота (он будет виден) и нажмите Enter: ").strip().split()
        token = raw[0] if raw else ""
        if not token:
            print("Ничего не вставилось. В PowerShell вставка это правая кнопка мыши.")
            continue
        if not re.fullmatch(r"[0-9]{6,}:[A-Za-z0-9_-]{20,}", token):
            print(f"Это не похоже на токен (получено символов: {len(token)}). Нужен вид 1234567:AA... Повторите.")
            continue
        print("Проверяю токен в Telegram...")
        try:
            name = telegram(token, "getMe")["username"]
        except SystemExit as e:
            print(str(e), "Повторите или нажмите Ctrl+C.")
            continue
        if telegram(token, "getWebhookInfo").get("url"):
            raise SystemExit("Этот бот уже подключен к другому серверу. Выключите его там и запустите настройку заново.")
        print(f"Токен принят, бот @{name}")
        return token, name
    raise SystemExit("Токен так и не ввели. Запустите настройку заново.")


def ask_crm():
    """Пароль talent-bot. Тоже переспрашиваем."""
    for _ in range(4):
        password = getpass.getpass("Пароль сотрудника talent-bot в CRM (не видно при вводе): ")
        crm = crm_tasks.CrmTasks(CRM, "talent-bot", password, print)
        try:
            return crm, crm.load()
        except crm_tasks.CrmError as e:
            print("CRM: " + str(e) + ". Повторите пароль.")
        except (OSError, ValueError, KeyError) as e:
            raise SystemExit("CRM: нет связи или неверный ответ, " + type(e).__name__) from None
    raise SystemExit("Пароль talent-bot не подошёл. Проверьте его в CRM и запустите настройку заново.")


def main():
    if (ETC / "bot.env").exists():
        raise SystemExit("Бот уже настроен. Чтобы настроить заново, сначала уберите /etc/dab-talent/bot.env")
    token, name = ask_token()
    crm, (tasks, skipped) = ask_crm()
    password = crm.password
    print(f"CRM подключена, задач для бота: {len(tasks)}")
    for s in skipped:
        print("  не взята", s)
    owner, offset = owner_id(token, name)
    telegram(token, "getUpdates", offset=offset, timeout=0)  # the code itself must not reach the bot
    write("token", token)
    write("crm.json", json.dumps({"url": CRM, "login": "talent-bot", "password": password}))
    write("bot.env", f"DAB_BOT_NAME={name}\nDAB_OWNER_ID={owner}\nDAB_TOKEN_FILE=/etc/dab-talent/token\nDAB_MODE=demo\n"
          "DAB_DB=/var/lib/dab-talent/demo.sqlite3\nDAB_CRM_FILE=/etc/dab-talent/crm.json\n")
    subprocess.run(["systemctl", "enable", "--now", "dab-talent.service"], check=True)
    time.sleep(6)
    subprocess.run(["journalctl", "-u", "dab-talent.service", "-n", "8", "--no-pager", "-o", "cat"])
    print(f"\nГотово. Отправьте боту @{name} команду /menu")


if __name__ == "__main__":
    main()
