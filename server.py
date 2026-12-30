"""Server entry point and offline database tools. Python 3.9+ on Linux/macOS."""
import argparse
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import sys
import tempfile

import crm_tasks
from workflow import BOT, VERSION, DatabaseLock, StorageError, Session, validate_database


def report(text):
    print(text, file=sys.stderr, flush=True)


def read_only(path):
    if not path.is_file() or path.is_symlink():
        raise StorageError("Файл базы не найден.")
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15)


def inspect_db(path):
    db = read_only(path)
    try:
        meta = validate_database(db)
        state = json.loads(db.execute("SELECT content FROM state WHERE id=1").fetchone()[0])
        count = len(state["people"])
        failed = db.execute("SELECT count(*) FROM jobs WHERE tries>=5").fetchone()[0]
        report(f"SQLite OK · {meta['mode']} · кандидатов {count} · недоставленных сообщений после повторов {failed}")
    finally:
        db.close()


def backup(source, dest):
    """SQLite online snapshot. Publish atomically without replacing an existing file."""
    dest.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    if dest.exists():
        raise StorageError("Файл уже существует. Укажите другое имя.")
    src = read_only(source)
    try:
        validate_database(src)
        with tempfile.TemporaryDirectory(dir=str(dest.parent)) as folder:
            temp = Path(folder) / "snapshot.sqlite3"
            dst = sqlite3.connect(temp)
            try:
                src.backup(dst, pages=128)
                validate_database(dst)
            finally:
                dst.close()
            os.chmod(temp, 0o600)
            os.link(temp, dest)
    finally:
        src.close()


def catalog(path):
    """Validate the initial live catalogue, never reset it on a restart."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise StorageError("Нужен список заданий JSON.")
    result = {}
    for task in data:
        if not isinstance(task, dict):
            raise StorageError("Неверная запись задания.")
        key = task.get("id", "")
        if not isinstance(key,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,30}",key) or key in result or key=="extra":
            raise StorageError("ID должен быть уникальным и коротким. extra зарезервирован.")
        if type(task.get("group")) is not int or task["group"] not in range(3):
            raise StorageError("Направление должно быть числом 0, 1 или 2.")
        item = {"id":key, "group":task["group"], "live":True}
        for field, limit in [("title",48),("goal",170),("brief",900),("result",400)]:
            val = task.get(field)
            if not isinstance(val,str) or not val.strip() or len(val.encode("utf-16-le"))//2 > limit:
                raise StorageError("Проверьте поле задания "+field)
            item[field]=val.strip()
        result[key]=item
    if {v["group"] for v in result.values()}!={0,1,2}:
        raise StorageError("Нужно минимум одно задание на каждое направление.")
    return result


def config(db):
    owners=[x for x in re.split(r"[,\s]+",os.getenv("DAB_OWNER_ID","").strip()) if x]
    if not owners or not all(re.fullmatch("[1-9][0-9]{0,18}",x) for x in owners):
        raise StorageError("Укажите числовой DAB_OWNER_ID (можно несколько через запятую).")
    owner=",".join(owners)
    mode=os.getenv("DAB_MODE","demo")
    if mode not in ("demo","live"):
        raise StorageError("Укажите DAB_MODE=demo или live.")
    name=os.getenv("DAB_BOT_NAME",BOT).lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9_]{5,32}",name):
        raise StorageError("Проверьте DAB_BOT_NAME.")
    tasks=None
    if db.exists() and db.stat().st_size==0:
        raise StorageError("Файл пуст. Перед запуском проверьте путь и резервные копии.")
    if mode=="live" and not db.exists():
        path=os.getenv("DAB_TASKS_FILE","")
        if not path:
            raise StorageError("Для первого запуска live подготовьте DAB_TASKS_FILE.")
        tasks=catalog(path)
    return dict(path=db,owner_id=owner,bot_name=name,mode=mode,tasks=tasks)


def configured_ai():
    # An unrelated OPENAI_API_KEY in the service environment must never opt users in.
    mode = os.getenv("DAB_AI", "off").strip().lower()
    if mode == "off":
        return None
    if mode != "openai":
        raise StorageError("Допустимые значения DAB_AI — off и openai.")
    from server_ai import OpenAIReview
    return OpenAIReview.from_env()


def run(path):
    cfg=config(path)
    token_path=os.getenv("DAB_TOKEN_FILE")
    token=Path(token_path).read_text(encoding="utf-8").strip() if token_path else os.getenv("DAB_BOT_TOKEN","").strip()
    if not token:
        raise StorageError("Задайте DAB_TOKEN_FILE или DAB_BOT_TOKEN.")
    try:
        crm=crm_tasks.from_env(report)
    except (OSError, ValueError, KeyError) as exc:
        raise StorageError("Проверьте файл DAB_CRM_FILE.") from None
    try:
        assistant = configured_ai()
    except (StorageError, ImportError) as exc:
        report("ИИ отключён. " + (str(exc) if isinstance(exc, StorageError) else "Проверьте установку серверных модулей."))
        assistant = None
    worker=Session(token,assistant=assistant,**cfg)
    report("ИИ · " + ("OpenAI API · " + assistant.model if assistant else "выключен"))
    exiting=False
    def stop(*_):
        nonlocal exiting
        exiting=True
    signal.signal(signal.SIGTERM,stop)
    signal.signal(signal.SIGINT,stop)
    try:
        previous=None
        while not exiting:
            if crm:
                crm.sync(worker.p.e)
            status=worker.tick()
            kind,_,message=status.partition("|")
            if kind=="error":
                report(message)
                return 1
            if kind!=previous:
                report("Telegram · "+kind+" · "+cfg["mode"])
                previous=kind
        return 0
    finally:
        worker.close()


def main():
    os.umask(0o077)
    parser=argparse.ArgumentParser(description="DAB Talent "+VERSION)
    parser.add_argument("--db",type=Path,default=os.getenv("DAB_DB","data/demo.sqlite3"))
    commands=parser.add_subparsers(dest="action",required=True)
    commands.add_parser("run")
    commands.add_parser("check")
    commands.add_parser("check-ai", help="Один запрос к OpenAI на вымышленном примере без Telegram и базы")
    commands.add_parser("backup").add_argument("output",type=Path)
    commands.add_parser("restore").add_argument("snapshot",type=Path)
    commands.add_parser("validate-tasks").add_argument("catalogue",type=Path)
    args=parser.parse_args()
    try:
        if args.action=="run":
            return run(args.db)
        if args.action=="check-ai":
            assistant = configured_ai()
            if not assistant:
                raise StorageError("ИИ выключен. Для проверки задайте DAB_AI=openai.")
            assistant.check()
            report("OpenAI API · проверка пройдена · " + assistant.model)
        elif args.action=="check":
            inspect_db(args.db)
        elif args.action=="backup":
            backup(args.db,args.output)
            inspect_db(args.output)
        elif args.action=="restore":
            lock=DatabaseLock(args.db)
            try:
                backup(args.snapshot,args.db)
                inspect_db(args.db)
            finally:
                lock.close()
        elif args.action=="validate-tasks":
            report(f"Проверено заданий — {len(catalog(args.catalogue))}")
        return 0
    except StorageError as exc:
        report(str(exc))
    except Exception as exc:
        # Never print URLs, tokens, message bodies or complete Telegram exceptions.
        report("Ошибка "+type(exc).__name__+". Проверьте настройки, базу, доступ к файлам и сеть.")
    return 1


if __name__=="__main__":
    sys.exit(main())
