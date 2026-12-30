"""Tasks from DAB CRM. The CRM itself is not modified.

The bot signs in as an ordinary employee whose only task right is "view". The manager sees in the bot the
catalog of all open tasks (full text, phones and emails removed) and chooses which one to hand to a candidate
by a link. A task also joins the candidates' self-select pool when it carries a block
(Название/Направление/Цель/Условие/Результат). Every minute the bot reads its CRM notifications (a tiny
request); the task list is loaded on a new notification and once an hour.
Setup: python3 crm_tasks.py setup /etc/dab-talent/crm.json
"""
import getpass
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

LIMITS = [("title", 48, "название"), ("goal", 170, "Цель"), ("brief", 900, "Условие"), ("result", 400, "Результат")]
GROUPS = {"аналитика": 0, "практика": 1, "инициатива": 2}
PARTS = {"название": "title", "направление": "group", "цель": "goal", "условие": "brief", "результат": "result"}
CONTACT = re.compile(r"(?:\+?\d[\s()\-.]*){10,}|[^\s@]+@[^\s@]+\.[^\s@]+")
SECTIONS = ("clients", "deals", "leads", "messages", "prices", "settings", "adminTools", "dashboard")


class CrmError(Exception):
    """Safe to print: no passwords, no task text."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def convert(task):
    """CRM task -> (bot task, "") or (None, reason). Candidates are outsiders: anything doubtful stays in the CRM."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,26}", str(task.get("id"))):
        return None, "неподходящий номер"
    parts, key = {}, ""
    for line in str(task.get("notes") or "").splitlines():
        m = re.match(r"\s*(название|направление|цель|условие|результат)\s*:\s*(.*)$", line, re.I)
        if m:
            key = PARTS[m[1].lower()]
            parts[key] = m[2]
        elif key:
            parts[key] += "\n" + line
    group = GROUPS.get(parts.get("group", "").strip(" .\n").lower())
    if group is None:
        return None, "нет направления: Аналитика, Практика или Инициатива"
    item = {"id": "crm_" + task["id"], "group": group, "live": True}
    for field, limit, label in LIMITS:
        val = parts.get(field, "").strip()
        if not val:
            return None, "не заполнено: " + label
        if len(val.encode("utf-16-le")) // 2 > limit:
            return None, f"длиннее {limit} знаков: {label}"
        item[field] = val
    if any(CONTACT.search(item[f]) for f, _, _ in LIMITS):
        return None, "в тексте телефон или почта"
    return item, ""


def visible(task):
    """All open tasks for the manager to browse. Full task text; phones and emails removed. Other guest data
    (client, deal, links) is the manager's to judge: nothing reaches a candidate until the manager picks a task."""
    tid = str(task.get("id"))
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,26}", tid):
        return None
    title = " ".join(str(task.get("title") or "").split()) or "Задача"
    body = str(task.get("notes") or "").strip()
    text = CONTACT.sub("[скрыто]", (title + "\n\n" + body).strip() if body else title)
    return {"id": "crm_" + tid, "title": title[:80], "text": text[:3500]}


def read_tasks(res):
    """Read the state only up to the end of "tasks" and hang up: calls and chats that follow are not downloaded."""
    dec, buf, raw, pos, key = json.JSONDecoder(), "", b"", 0, None
    while True:
        chunk = res.read(65536)
        raw += chunk
        if len(raw) > 32_000_000:
            raise CrmError("ответ CRM слишком большой")
        buf = raw.decode("utf-8", "ignore")
        while True:
            m = re.compile(r'[\s{,:]*').match(buf, pos)
            try:
                val, end = dec.raw_decode(buf, m.end())
            except ValueError:
                break
            if end >= len(buf) and chunk:
                break  # a number may continue in the next chunk
            pos = end
            if key is None:
                key = val
                continue
            if key == "clients" and val:
                raise CrmError("у сотрудника бота слишком широкие права: видна база клиентов")
            if key == "tasks":
                if not isinstance(val, list):
                    raise CrmError("неверный ответ CRM")
                return val
            key = None
        if not chunk:
            raise CrmError("неполный ответ CRM")


class CrmTasks:
    def __init__(self, url, login, password, report, every=60, full=3600):
        host = urllib.parse.urlsplit(url)
        if host.scheme != "https" and host.hostname not in ("127.0.0.1", "localhost"):
            raise ValueError("Адрес CRM должен начинаться с https://")
        self.url, self.login, self.password, self.report = url.rstrip("/"), login, password, report
        self.every, self.full = every, full
        self.token = self.last = self.seen = None
        self.next = self.next_full = 0
        self.off = False
        self.open = urllib.request.build_opener(NoRedirect()).open

    def request(self, path, body=None):
        head = {"Accept": "application/json", "User-Agent": "DAB Talent"}
        if self.token:
            head["X-Session-Token"] = self.token
        if body is not None:
            head["Content-Type"] = "application/json"
        return self.open(urllib.request.Request(self.url + path, None if body is None else json.dumps(body).encode(), head), timeout=20)

    def get(self, path, body=None):
        with self.request(path, body) as res:
            return json.loads(res.read(2_000_000))

    def sign_in(self):
        # Never open a locked vault instead of a person.
        if not self.get("/api/auth/status").get("unlocked"):
            raise CrmError("CRM закрыта до входа сотрудника")
        try:
            self.token = self.get("/api/auth/login", {"login": self.login, "password": self.password})["token"]
        except urllib.error.HTTPError as e:
            if e.code != 401:
                raise
            self.off = True  # repeated attempts would block the address for everybody
            raise CrmError("логин или пароль бота не подошёл, больше не пробую до перезапуска") from None
        me = self.get("/api/auth/me")["user"]
        perms = me.get("perms") or {}
        if me.get("role") != "employee" or perms.get("tasks") not in (1, 3) or any(perms.get(s) for s in SECTIONS):
            self.off = True
            raise CrmError("у сотрудника бота должно быть Задачи: Просмотр или Только свои, остальные разделы: Запрещено")

    def load(self):
        """All tasks for the bot and the reasons for the rest."""
        if not self.token:
            self.sign_in()
        fresh = {n["id"] for n in self.get("/api/notifs")["notifs"] if (n.get("link") or {}).get("entity") == "tasks"}
        if self.seen is not None and fresh <= self.seen and time.monotonic() < self.next_full:
            return None
        with self.request("/api/state") as res:
            rows = read_tasks(res)
        tasks, pool, skipped = {}, {}, []
        for t in rows:
            if t.get("done"):
                continue
            item, why = convert(t)
            if item:
                tasks[item["id"]] = item
            else:
                skipped.append(str(t.get("id")) + ": " + why)
            entry = visible(t)
            if entry:
                pool[entry["id"]] = entry
        self.seen, self.next_full = fresh, time.monotonic() + self.full
        return tasks, pool, skipped

    def note(self, text):
        if text != self.last:
            self.report("CRM · " + text)
            self.last = text

    def sync(self, engine):
        if self.off or time.monotonic() < self.next:
            return
        self.next = time.monotonic() + self.every
        try:
            got = self.load()
        except CrmError as e:
            return self.note(str(e) + ". Список прежний")
        except urllib.error.HTTPError as e:
            e.close()
            if e.code == 401:
                self.token = None
            return self.note(("CRM закрыта до входа сотрудника" if e.code == 503 else "ответ " + str(e.code)) + ". Список прежний")
        except (OSError, ValueError, KeyError, TypeError, AttributeError, http.client.HTTPException) as e:
            return self.note("нет связи или неверный ответ (" + type(e).__name__ + "). Список прежний")
        if got is None:
            return
        tasks, pool, skipped = got
        state = engine.read()
        old = state["tasks"]
        for k, t in tasks.items():
            if k in old:
                t["live"] = old[k]["live"]  # the manager may have hidden it in the bot
        if tasks != {k: v for k, v in old.items() if k.startswith("crm_")}:
            engine.run("sync", tasks)
        if pool != (state.get("pool") or {}):
            engine.run("syncpool", pool)
        self.note(f"в каталоге задач {len(pool)}, для выбора кандидатом {len(tasks)}")


def from_env(report):
    path = os.getenv("DAB_CRM_FILE", "").strip()
    if not path:
        return None
    with open(path, encoding="utf-8") as f:
        c = json.load(f)
    return CrmTasks(c["url"], c["login"], c["password"], report)


def setup(path):
    url = input("Адрес CRM [https://136.234.81.203.sslip.io]: ").strip() or "https://136.234.81.203.sslip.io"
    login = input("Логин сотрудника бота [talent-bot]: ").strip() or "talent-bot"
    crm = CrmTasks(url, login, getpass.getpass("Пароль (не видно при вводе): "), print)
    tasks, pool, skipped = crm.load()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"url": url, "login": login, "password": crm.password}, f)
    print(f"Связь есть, настройки записаны в {path}.")
    print(f"  всего открытых задач в каталоге: {len(pool)}")
    print(f"  с блоком для выбора кандидатом: {len(tasks)}")


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "setup":
        sys.exit("python3 crm_tasks.py setup <файл настроек>")
    try:
        setup(sys.argv[2])
    except CrmError as e:
        sys.exit("Не получилось: " + str(e))
    except (OSError, ValueError, KeyError) as e:
        sys.exit("Не получилось: " + type(e).__name__)
