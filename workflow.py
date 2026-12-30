"""DAB Talent 1.8.1. One polling worker, SQLite and Telegram inline menus."""
import os, fcntl, importlib.util
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import json, time, secrets, re, sqlite3
import urllib.error, urllib.request as net
from contextlib import contextmanager
from pathlib import Path

VERSION="1.8.1"
REVIEW_PATH=Path(__file__).resolve().with_name("review.py")
SCHEMA=1
class StorageError(Exception): pass

class DatabaseLock:
    """Advisory lock on a sidecar, held for the worker's lifetime."""
    def __init__(self, path):
        path=Path(path)
        path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        self.file=os.open(str(path)+".lock",os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
        try:
            fcntl.flock(self.file,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            self.close()
            raise StorageError("База уже открыта другим процессом бота.") from None
    def close(self):
        if self.file is not None:
            os.close(self.file)
            self.file=None

@contextmanager
def transaction(db):
    # Each nested operation has its own savepoint. The outer update also
    # commits the poll checkpoint, so a replay cannot append a second answer.
    nested=db.in_transaction
    db.execute("SAVEPOINT part" if nested else "BEGIN IMMEDIATE")
    try:
        yield
        db.execute("RELEASE part" if nested else "COMMIT")
    except BaseException:
        if db.in_transaction:
            if nested:
                db.execute("ROLLBACK TO part")
                db.execute("RELEASE part")
            else:db.rollback()
        raise

def validate_database(db):
    if db.execute("PRAGMA user_version").fetchone()[0]!=SCHEMA:
        raise StorageError("Неизвестная версия базы. Обновление остановлено.")
    if db.execute("PRAGMA quick_check").fetchone()[0]!="ok":
        raise StorageError("Ошибка проверки SQLite. Проверьте резервную копию.")
    raw=db.execute("SELECT content FROM state WHERE id=1").fetchone()
    meta=dict(db.execute("SELECT name,value FROM runtime"))
    if not raw or not {"bot","owner","prefix","mode","offset"}<=set(meta):
        raise StorageError("База неполная. Восстановите её из копии.")
    data=json.loads(raw[0])
    if not isinstance(data,dict) or not isinstance(data.get("people"),dict) or not data.get("invite") or not {"tasks","settings"}<=set(data):
        raise StorageError("Не удалось прочитать сохранённые анкеты.")
    db.execute("SELECT id,data,tries,due FROM jobs LIMIT 1")
    return meta

INTRO="""Привет! 👋 Давай знакомиться.

Мы ищем маркетолога, который умеет самостоятельно принимать решения, замечать возможности и предлагать новые идеи.

Впереди несколько вопросов о тебе и пара рабочих ситуаций.

Нам интересно, как ты мыслишь. Отвечай своими словами, без шаблонов."""
QUESTIONS=[
"Как вас зовут? Укажите имя и фамилию.",
"""Теперь давай посмотрим на твой профессиональный опыт.

Отправь актуальное резюме файлом в формате PDF, DOC или DOCX до 15 МБ.""",
"""Расскажи о своей текущей занятости. Есть ли у тебя постоянная работа, фриланс, собственный бизнес или другие проекты?

Если да, сколько часов в день они занимают и как ты планируешь совмещать их с полноценным восьмичасовым рабочим днём у нас?""",
"""Представь, что тебе нужно доказать свою эффективность как маркетолога на примере одного реального проекта.

Расскажи, с какой проблемой ты столкнулся, какое решение предложил, что реализовал самостоятельно и какой результат получил бизнес в цифрах.""",
"""Руководитель поставил тебе задачу подобрать площадки для рекламы в Telegram. Ты собрал список из 30 каналов, но бюджет позволяет разместиться только в пяти.

Как ты определишь, какие пять каналов выбрать? Какие данные будешь анализировать, какими инструментами пользоваться и как обоснуешь свой выбор перед руководителем?""",
"""Представь, что ты работаешь в компании уже две недели. Все поставленные задачи выполнены, а руководитель занят и новых задач пока нет.

Чем ты займёшься? Опиши свои действия."""]
RECEIVED="""Отлично, первый этап завершён! 🚀

Теперь наша очередь познакомиться с твоим опытом и ответами.

Если всё сложится, следующим шагом будет небольшой созвон. Мы сообщим о решении прямо здесь.

Оставайся на связи!"""
INVITE="""Привет! Мы познакомились с твоей анкетой и хотим пообщаться лично 🤝

На созвоне обсудим твой опыт, расскажем подробнее о задачах и ответим на твои вопросы.

Звонок займёт до 30 минут.

Когда тебе будет удобно?"""
PICK_TIME="""Выбери удобное время для созвона 👇

Всё время указано по Москве."""
REQUEST="""Твой выбор отправлен руководителю! 🙌

📅 {when} МСК

Как только руководитель подтвердит время, мы сообщим тебе здесь."""
CONFIRMED="""Всё согласовано! 🤝

Ждём тебя на собеседовании {when} по московскому времени.

Пожалуйста, будь на связи. Мы дополнительно напомним тебе о звонке."""
PROPOSE="""Давай немного скорректируем время нашего созвона 🤝

Сможешь пообщаться {when} МСК?"""
OTHER="""Ничего страшного, найдём удобное для обоих время 🤝

Ожидай нового предложения в этом чате."""
REMIND={60:"""Привет! 👋

Уже через час состоится наш созвон. Надеемся, что всё в силе!

🕐 Начало в {hour} МСК.""",15:"""🔔 Собеседование начнётся через 15 минут.

Руководитель свяжется с тобой в назначенное время."""}
TRACKER="""Отличные новости! Мы готовы пригласить тебя в нашу команду 🤝

В ближайшее время с тобой свяжется Илья и поможет установить тайм-трекер.

После подключения тебе откроется доступ к первым рабочим задачам. Ты сможешь самостоятельно выбрать задания и показать свои навыки на практике.

Работа оплачивается с первого дня. По результатам первых выполненных задач мы примем решение о дальнейшем сотрудничестве."""
OPEN_TEST="""Твои стартовые задачи уже доступны 👋

Перед началом работы включи тайм-трекер. Затем выбери по одной задаче из каждого направления.

Когда закончишь, отправь результаты на проверку прямо здесь."""
MORE_TASKS="""Мы подготовили для тебя ещё один набор задач.

Включи тайм-трекер и выбери по одной задаче из каждого направления. Когда закончишь, отправь результаты на проверку здесь."""
PICK="""Выбор задач · {count} из 3

Выбери по одной задаче в каждом разделе. До начала работы выбор можно изменить."""
ICONS=['📊','🛠','💡']
DIRECTIONS=[
"В этом разделе мы хотим посмотреть, как ты работаешь с данными, находишь закономерности и делаешь выводы.",
"Здесь нам важно увидеть, как ты организуешь свою работу, какими инструментами пользуешься и насколько качественно доводишь задачу до результата.",
"Здесь нам важно увидеть, как ты мыслишь за пределами поставленной задачи, замечаешь новые возможности для бизнеса и превращаешь идеи в конкретные решения."]
GOALS=dict(crm="Выяснить, где теряются данные об обращениях.",form="Считать только успешно отправленные заявки.",traffic="Определить, какой канал выгоднее для привлечения гостей.",geo="Помочь гостям найти салон и получить актуальную информацию.",site="Упростить запись с телефона.",utm="Различать источники заявок в аналитике.",channel="Выбрать площадку для привлечения новых гостей.",content="Сделать условия покупки сертификата понятными.",partner="Проверить, может ли партнёрство с отелем приводить гостей.")
READY="""Отлично, с задачами определились! 🤝

Твои задачи

{tasks}

Если хочешь изменить выбор, сейчас самое время это сделать. После подтверждения изменить задачи уже не получится."""
DESK="""Выполнено — {count} из 3

Открой задачу, чтобы добавить или изменить ответ. Задачу со звёздочкой можно пропустить."""
ANSWER="""📎 Твой результат

Прикрепи результат и кратко поясни, как ты пришёл к своему решению.

Нам важно понимать не только конечный результат, но и ход твоих мыслей.

Если прикладываешь ссылку, не забудь проверить доступ."""
EXTRA="""⭐ Свободная задача

Представь, что у тебя есть возможность самостоятельно поставить себе задачу, которая принесёт пользу нашей компании.

Что бы ты сделал и почему?

Можешь предложить новую рекламную связку, нестандартный канал привлечения клиентов, улучшение существующих процессов или собственную идею.

Формат ответа свободный. Выполнение задания необязательно."""
SEND_CHECK="""Готов отправить работу на проверку?

Рекомендуем ещё раз внимательно проверить свои ответы, файлы и ссылки.

После отправки внести изменения уже не получится."""
SUBMITTED="""Отлично, всё готово! 🙌

Спасибо за работу! Мы проверим результаты и напишем тебе в этом чате."""
EXPIRED="""⏳ Срок сдачи задач истёк.

Выполнено — {count} из 3.

Все сохранённые ответы доступны руководителю для проверки. О дальнейшем решении мы сообщим тебе в этом чате."""
ACCEPT="""Спасибо за работу! Продолжаем работать вместе 🤝

В ближайшее время руководитель свяжется с тобой и расскажет, что делать дальше."""
REJECT=["""Спасибо, что откликнулся на нашу вакансию и заполнил анкету!

К сожалению, сейчас мы не готовы перейти к следующему этапу отбора.

Желаем тебе интересных проектов и профессиональных успехов!""",
"""Спасибо за знакомство и уделённое время!

По итогам собеседования мы приняли решение продолжить поиск кандидата на эту позицию.

Желаем тебе успехов в поиске работы и профессиональном развитии!""",
"""Спасибо за проделанную работу!

Мы посмотрели результаты первых задач и решили не продолжать сотрудничество.

Руководитель свяжется с тобой по поводу оплаты отработанного времени."""]
# Version 1.7.0 saved this default in SQLite. Preserve user-edited templates.
LEGACY_OUTCOME="""Благодарим тебя за участие в тестовом периоде!

К сожалению, по результатам выполненных заданий мы не готовы предложить тебе дальнейшее сотрудничество.

Мы ценим твоё время и усилия. По вопросам оплаты отработанного времени с тобой свяжется руководитель."""
MONTHS="января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
def full_date(t):
    d=local(t)
    return f"{d.day} {MONTHS[d.month-1]}"
def when(t):return full_date(t)+" в "+clock(t)
def day_label(t):
    diff=(local(t).date()-local(time.time()).date()).days
    return {0:"Сегодня, ",1:"Завтра, "}.get(diff,"")+full_date(t)
# The bundled Mac runtime can return empty output for strftime with Cyrillic literals.
def numeric_day(d):return f"{d.day:02d}.{d.month:02d}"
def clock(t):
    d=local(t)
    return f"{d.hour:02d}:{d.minute:02d}"
def compact_time(t,space="  "):return numeric_day(local(t))+space+clock(t)
def span(t):return clock(t)+"–"+clock(t+1800)+" МСК"
def done_count(p):return sum(k in p["results"] for k in p["picked"])
def deadline(p):
    end=p.get("end")
    if not end:return ""
    return "\n\n⏳ Срок сдачи — "+full_date(end)+", "+clock(end)+" МСК"
# Show old built-in tasks without labels, including previously picked copies.
# Keep the stored briefs intact so task reservations remain valid.
def task_brief(t):
    brief=t["brief"]
    return LEGACY_BRIEFS.get(brief,brief)

def task_body(k,t):
    goal=t.get("goal") or GOALS.get(k) or t["category"]
    return f'📋 {t["title"]}\n\nЦель\n{goal}\n\nЗадача\n{task_brief(t)}\n\nРезультат\n{t["result"]}'
def handle(p):return p['name']+(' · @'+p['username'] if p.get('username') else '')
def confirmed_slot(p):
    if p["stage"]=="interview":return p["slot"]
    if p["stage"]=="offered" and p.get("prior_stage")=="interview":return p["prior_slot"]
    return 0



MSK=dt.timezone(dt.timedelta(hours=3))
def local(t): return dt.datetime.fromtimestamp(t,MSK)
def fmt(t): return compact_time(t," в ")+" МСК" if t else "—"
def dump(v): return json.dumps(v,ensure_ascii=False)
def check(ok,why="Данные изменились. Выбери действие заново."):
    if not ok: raise ValueError(why)

STAGES=dict(form="Заполняет анкету", review="Новая анкета", invited="Выбирает время",
 offered="Ждём ответа кандидата", reschedule="Нужно предложить время", pending="Подтвердить время", interview="Собеседование", tracker="Установка трекера",
 select="Выбирает задачи",work="Выполняет задачи",submitted="Работа сдана",expired="Время истекло",
 accepted="Предложена работа",rejected="Отказ")
SETTINGS=dict(open=True,closed=[],groups=["Аналитика","Практика","Инициатива"],questions=QUESTIONS,reject=REJECT,
 intro=INTRO,notice="",ai_hint="Отдельно отметь, как проверены аудитория, бюджет и стоимость визита, когда это относится к ответу.")
def blank(): return dict(people={},tasks={},settings=json.loads(dump(SETTINGS)),pool={},handouts={},offset=0,seq=0)
def datekey(t):return local(t).date().isoformat()
def dayname(day,now):
    d=dt.date.fromisoformat(day)
    delta=(d-local(now).date()).days
    title={0:"Сегодня",1:"Завтра"}.get(delta,("Пн","Вт","Ср","Чт","Пт","Сб","Вс")[d.weekday()])
    return title if delta in (0,1) else title+" · "+numeric_day(d)
def slots(now,settings,people,anchor=None):
    if not settings["open"]:return []
    busy=set()
    for p in people.values():
        if p["stage"] in ("pending","interview","offered"):
            busy.add(p["slot"])
            if p["stage"]=="offered":busy.add(p.get("prior_slot",0))
    day=local(now if anchor is None else anchor).date()
    closed=set(settings["closed"])
    usable=lambda d:d.weekday()<5 and d.isoformat() not in closed
    remaining=5 if anchor is None else (2 if usable(day) else 1)
    out=[]
    while remaining:
        if usable(day):
            remaining-=1
            for i in range(12):
                t=int(dt.datetime.combine(day,dt.time(10),MSK).timestamp())+1800*i
                if t>now and t not in busy:out.append(t)
        day+=dt.timedelta(days=1)
    return out
def start_label(p):
    return dt.date.fromisoformat(p['start_date']).strftime('%d.%m.%Y') if p.get('start_date') else 'Указать дату'
def call_info(p):
    stage=p["stage"]
    if stage=="pending":return "Кандидат выбрал "+fmt(p["slot"])
    if stage=="interview":return "Звонок подтверждён на "+fmt(p["slot"])
    if stage=="offered":
        desc="Ты предложил "+fmt(p["slot"])+" · ждём ответа"
        if p.get("prior_slot"):
            desc+="\n"+("Звонок пока назначен на " if p["prior_stage"]=="interview" else "Кандидат выбрал ")+fmt(p["prior_slot"])
        return desc
    return STAGES[stage]
def seed_tasks():
    return {'channel': {'brief': 'Размещение А стоит 12 000 ₽ при среднем охвате 8 000. Б стоит 9 000 ₽ '
                      'при охвате 5 000. Цель — первые визиты в московский салон.',
             'category': 'Telegram',
             'group': 2,
             'id': 'channel',
             'live': True,
             'result': 'Сравните стоимость тысячи просмотров. Какие два факта нужно запросить у площадок и '
                       'как вы свяжете визиты с публикацией?',
             'title': 'Выбор канала для размещения'},
 'content': {'brief': 'Есть электронный сертификат на 5 500 ₽. Для заказа на сайте оставляют '
                      'телефон. Другие условия пока неизвестны.',
             'category': 'Контент',
             'group': 2,
             'id': 'content',
             'live': True,
             'result': 'Напишите короткий пост с призывом к действию. Укажите какие условия нужно уточнить и '
                       'по какому показателю оцените пост.',
             'title': 'Анонс подарочного сертификата'},
 'crm': {'brief': 'За день сайт зарегистрировал 40 успешных отправок формы. В CRM за этот '
                  'период видно 32 новые заявки. Команда считает оставшиеся обращения потерянными.',
         'category': 'CRM',
         'group': 0,
         'id': 'crm',
         'live': True,
         'result': 'Дайте три проверяемые причины расхождения. Для каждой укажите нужные данные и как '
                   'подтвердить или исключить причину.',
         'title': 'Где пропадают обращения'},
 'form': {'brief': 'Заявка должна учитываться только после успешного сохранения контактов. Сейчас событие '
                   'срабатывает при нажатии кнопки «Получить сертификат».',
          'category': 'Аналитика',
          'group': 0,
          'id': 'form',
          'live': True,
          'result': 'Составьте короткое ТЗ разработчику. Дайте три проверки с ожидаемым числом срабатываний '
                    'для ошибки и успеха с учётом повторного клика.',
          'title': 'Цель для формы сертификата'},
 'geo': {'brief': 'В описании указана старая цена. Главный снимок показывает фасад без '
                  'вывески. В отзывах дважды спрашивают про вход со двора. Что исправить в первую очередь?',
         'category': 'Геосервисы',
         'group': 1,
         'id': 'geo',
         'live': True,
         'result': 'Расставьте правки по приоритету. Объясните выбор и укажите способ проверить результат.',
         'title': 'Карточка салона на карте'},
 'partner': {'brief': 'Салон хочет проверить обмен рекомендациями с ближайшим отелем. Оплата предполагается '
                      'только за подтверждённые первые визиты. Никаких сообщений отправлять не нужно.',
             'category': 'Партнёрства',
             'group': 2,
             'id': 'partner',
             'live': True,
             'result': 'Напишите черновик первого сообщения управляющему и предложите способ учитывать '
                       'пришедших гостей без передачи их контактов отелю.',
             'title': 'Предложение для отеля'},
 'site': {'brief': 'На мобильном сайте кнопка «Записаться» ведёт на общую страницу '
                   'контактов. Там нужно выбрать салон заново. Как проверить влияние этого шага на запись?',
          'category': 'Сайты',
          'group': 1,
          'id': 'site',
          'live': True,
          'result': 'Опишите одно изменение и способ проверки. Укажите основную метрику и что может исказить '
                    'вывод.',
          'title': 'Путь до записи'},
 'traffic': {'brief': 'За один период канал А — 30 000 ₽ и 60 обращений и 6 первых визитов. '
                      'Канал Б — 24 000 ₽ и 30 обращений и 8 первых визитов. Что стоит проверить до '
                      'изменения бюджета?',
             'category': 'Реклама',
             'group': 0,
             'id': 'traffic',
             'live': True,
             'result': 'Покажите расчёт стоимости обращения и первого визита для каждого канала. Предложите '
                       'следующий тест и объясните выбор.',
             'title': 'Какой канал приводит гостей'},
 'utm': {'brief': 'Для одного Telegram-канала подготовлены два варианта поста одной кампании. Оба ведут на '
                  'https://example.org/spa?city=msk. Нужно различить результаты и сохранить параметр города.',
         'category': 'Аналитика',
         'group': 1,
         'id': 'utm',
         'live': True,
         'result': 'Пришлите две готовые ссылки и объясните как проверить их до публикации и сравнить визиты '
                   'после неё.',
         'title': 'Разметка двух публикаций'}}

def legacy_briefs():
    labels={'channel':'Учебные данные. ', 'content':'Учебный пример. ',
            'crm':'Учебный пример. ', 'geo':'Учебная карточка. ', 'site':'Учебный пример. '}
    tasks=seed_tasks()
    mapping={label+tasks[k]['brief']:tasks[k]['brief'] for k,label in labels.items()}
    traffic=tasks['traffic']['brief']
    mapping[traffic.replace('За один период канал А','Учебные данные за один период. Канал А')]=traffic
    return mapping

LEGACY_BRIEFS=legacy_briefs()

def ai_for(p):
    return p.get("ai_review",p.get("ai_opt_in",False))

class Engine:
    def __init__(self,path,bot_id,owner_id=None,mode="demo",tasks=None):
        self.hr="-1"
        self.ai=self.voice=False
        self.mode=mode
        self.lockfile=None
        self.db=None
        if mode not in ("demo","live"):raise StorageError("Проверьте режим запуска.")
        ids=[x for x in re.split(r"[,\s]+",str(owner_id or "")) if x]
        for x in ids:
            if not re.fullmatch("[1-9][0-9]{0,18}",x):raise StorageError("Нужен числовой ID руководителя.")
        owner=ids[0] if ids else ""
        if mode=="live" and not owner:raise StorageError("В рабочем режиме нужен ID руководителя.")
        try:
            if str(path)==":memory:":raise StorageError("Укажите постоянный файл базы.")
            if not path:raise StorageError("Укажите путь базы.")
            path=Path(path)
            self.lockfile=DatabaseLock(path)
            if path.is_symlink() or (path.exists() and not path.is_file()):raise StorageError("Символическая ссылка вместо базы.")
            fresh=not path.exists()
            if fresh:
                fd=os.open(path,os.O_RDWR|os.O_CREAT|os.O_EXCL,0o600)
                os.close(fd)
            os.chmod(path,0o600)
            self.db=sqlite3.connect(str(path),timeout=10,isolation_level=None)
            db=self.db
            db.execute("PRAGMA synchronous=FULL")
            if fresh:
                data=blank()
                data["invite"]=secrets.token_urlsafe(16)
                data["tasks"]=seed_tasks() if mode=="demo" else (tasks or {})
                data["created_at"]=int(time.time())
                with transaction(db):
                    db.execute("CREATE TABLE state(id INTEGER PRIMARY KEY CHECK(id=1), content TEXT NOT NULL)")
                    db.execute("CREATE TABLE jobs(id INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT NOT NULL, tries INTEGER NOT NULL DEFAULT 0,due INTEGER NOT NULL DEFAULT 0)")
                    db.execute("CREATE TABLE runtime(name TEXT PRIMARY KEY,value TEXT NOT NULL)")
                    db.execute("INSERT INTO state VALUES(1,?)",(dump(data),))
                    for k,v in dict(bot=str(bot_id),owner=owner,owners=",".join(ids),mode=mode,prefix=secrets.token_hex(4)+".",offset="0").items():self.set_meta(k,v)
                    db.execute("PRAGMA user_version=1")
            meta=validate_database(db)
            if meta["bot"]!=str(bot_id) or meta["mode"]!=mode:
                raise StorageError("Эта база относится к другому боту или режиму.")
            if owner and meta["owner"] and meta["owner"]!=owner:
                raise StorageError("ID руководителя отличается от сохранённого. Доступ не изменён.")
            if not fresh:
                state=self.read()
                rejection=state["settings"].get("reject",[])
                if len(rejection)==3 and rejection[2]==LEGACY_OUTCOME:
                    rejection[2]=REJECT[2]
                    with transaction(db):
                        db.execute("UPDATE state SET content=? WHERE id=1",(dump(state),))
            self.owner=meta["owner"] or owner
            if owner and not meta["owner"]:
                with transaction(db):self.set_meta("owner",owner)
            src=ids if ids else [x for x in (meta.get("owners") or meta["owner"] or "").split(",") if x]
            self.owners=[]
            for x in src:
                if x and x not in self.owners:self.owners.append(x)
            if self.owner and self.owner not in self.owners:self.owners.insert(0,self.owner)
            if self.owner and ",".join(self.owners)!=(meta.get("owners") or ""):
                with transaction(db):self.set_meta("owners",",".join(self.owners))
        except BaseException:
            self.close()
            raise
    def close(self):
        if self.db is not None:
            self.db.close()
            self.db=None
        if self.lockfile:self.lockfile.close()
    def set_meta(self,key,value):
        self.db.execute("INSERT OR REPLACE INTO runtime(name,value) VALUES(?,?)",(key,str(value)))
    def meta(self,key,default=None):
        row=self.db.execute("SELECT value FROM runtime WHERE name=?",(key,)).fetchone()
        return row[0] if row else default
    def read(self):return json.loads(self.db.execute("SELECT content FROM state WHERE id=1").fetchone()[0])
    def run(self,kind="tick",arg=None,now=None):
        with transaction(self.db):
            raw=self.db.execute("SELECT content FROM state WHERE id=1").fetchone()[0]
            self.s=json.loads(raw)
            self.now=int(time.time()) if now is None else now
            self.people=self.s["people"];self.cfg=self.s["settings"]
            self.expire()
            arg=arg or {}
            if kind=="in":
                if "update" in arg:
                    if arg["update"]<self.s["offset"]:return
                    self.s["offset"]=arg["update"]+1
                self.receive(str(arg["uid"]),arg)
            elif kind=="admin":self.admin(arg)
            elif kind=="finish":
                self.finish(arg)
                self.db.execute("DELETE FROM jobs WHERE id=?",(arg["job"],))
            elif kind=="seed":self.s["tasks"].update(seed_tasks())
            elif kind=="sync":
                keep={k:v for k,v in self.s["tasks"].items() if not k.startswith("crm_")}
                keep.update(arg)
                self.s["tasks"]=keep
            elif kind=="syncpool":
                self.s["pool"]=arg
            elif kind=="handout":
                hs=self.s.setdefault("handouts",{})
                hs[arg["tok"]]=dict(title=arg["title"],text=arg["text"],created=self.now,by=str(arg.get("by","")))
                if len(hs)>300:
                    for k in sorted(hs,key=lambda k:hs[k].get("created",0))[:len(hs)-300]:del hs[k]
            content=dump(self.s)
            if content!=raw:self.db.execute("UPDATE state SET content=? WHERE id=1",(content,))
    def job(self,kind,uid,**kw):
        self.db.execute("INSERT INTO jobs(data) VALUES(?)",(dump(dict(kind=kind,uid=str(uid),**kw)),))
    def say(self,u,body,buttons=(),**kw):
        self.job("send",u,text=body[:3900],buttons=buttons,**kw)
    def tell(self,body,buttons=(),**kw):
        for o in self.owners:self.say(o,body,buttons,**kw)
    def move(self,p,stage):
        p.setdefault("reached",{})[stage]=self.now
        if stage=="interview":p["confirmed_at"]=self.now
        p.pop("choosing_day",None)
        p.update(stage=stage,field="",rev=p["rev"]+1)
        p["history"].append([self.now,STAGES[stage]])
    def choose_day(self,u,p,a="days",notice=""):
        times=slots(self.now,self.cfg,self.people,p["window"])
        dates=sorted({datekey(t) for t in times})
        chosen=p.pop("choosing_day","")
        if a.startswith("slot:") and a[5:].isdigit():
            t=int(a[5:])
            if t in times and datekey(t)==chosen:
                p.update(slot=t,hold=t,call_note="")
                self.move(p,"pending")
                self.tell(call_info(p),panel=True,profile=u)
                return self.call_status(u,p)
            notice="Это время недоступно. Выбери день ещё раз."
        if a.startswith("day:") and a[4:] in dates:
            day=a[4:];p["choosing_day"]=day
            keys=[[clock(t),"slot:"+str(t)] for t in times if datekey(t)==day]
            return self.say(u,PICK_TIME+"\n\n📅 "+day_label(next(t for t in times if datekey(t)==day)),keys+[["← Другой день","days"]])
        if not dates:
            self.move(p,"reschedule")
            self.tell("Нужно предложить время",panel=True,profile=u)
            return self.say(u,"Свободных мест на эти даты уже нет. Руководитель предложит другое время здесь.")
        title=INVITE if a=="first" else "Когда тебе будет удобно?"
        if notice:title+="\n\n"+notice
        return self.say(u,title,[[dayname(day,self.now),"day:"+day] for day in dates])
    def call_status(self,u,p,notice=""):
        stage=p["stage"];t=p["slot"];rev=str(p["rev"])
        prefix=notice+"\n\n" if notice else ""
        if stage=="offered":
            body=PROPOSE.format(when=when(t))
            if confirmed_slot(p):body+="\n\nПока остаётся в силе звонок "+fmt(confirmed_slot(p))+"."
            return self.say(u,prefix+body,[["✅ Мне подходит","yes:"+rev],["Предложить другое время","no:"+rev]])
        if stage=="reschedule":return self.say(u,notice if notice==OTHER else prefix+"Руководитель предложит время звонка в этом чате.")
        body=(REQUEST if stage=="pending" else CONFIRMED).format(when=when(t))
        if notice:body="Текущее время звонка — "+fmt(t)+"." if stage=="interview" else "Твой запрос на "+fmt(t)+" ещё на рассмотрении."
        label="Изменить время" if stage=="pending" else "Перенести собеседование"
        return self.say(u,prefix+body,[[label,"change:"+rev]] if t>self.now else [])
    def decline_offer(self,u,p,reason):
        old=p.pop("prior_slot",0);stage=p.pop("prior_stage","")
        if stage not in ("pending","interview") or (stage=="pending" and old<=self.now):
            stage="reschedule";old=0
        p.update(slot=old,hold=old,call_note=reason+" · "+fmt(p["slot"]))
        self.move(p,stage)
        self.tell(reason,panel=True,profile=u)
        self.call_status(u,p,"Время предложения истекло." if reason=="Предложение истекло" else OTHER)
    def expire(self):
        for u,p in self.people.items():
            if p["stage"]=="offered" and p["prior_stage"]=="interview" and self.now>=p["prior_slot"]:
                self.decline_offer(u,p,"Предложение истекло")
            if p["stage"]=="offered" and p["slot"]<=self.now:
                self.decline_offer(u,p,"Предложение истекло")
            if p["stage"]=="pending" and p["slot"]<=self.now:
                p.update(slot=0,call_note="Время запроса истекло");self.move(p,"reschedule")
                self.call_status(u,p,"Время не было подтверждено.")
                self.tell("Время запроса истекло",panel=True,profile=u)
            t=confirmed_slot(p)
            if t:
                for minutes in (60,15):
                    left=t-self.now
                    if 0<left<=minutes*60 and str(minutes) not in p["reminded"]:
                        p["reminded"].append(str(minutes))
                        if left<=(minutes-1)*60:continue
                        reminder=REMIND[minutes].format(hour=clock(t))
                        if minutes==15:reminder+="\n\n🕐 Начало в "+clock(t)+" МСК."
                        if self.now-p.get("confirmed_at",0)<10:
                            reminder=CONFIRMED.format(when=when(t))+"\n\n"+reminder
                        if p["stage"]=="offered":self.call_status(u,p,reminder)
                        else:self.say(u,reminder,[["Перенести собеседование","change:"+str(p["rev"])]])
                        self.tell("🔔 Звонок через "+("час" if minutes==60 else "15 минут")+" · "+clock(t)+" МСК",panel=True,profile=u)
            if p["stage"] in ("work","select") and self.now>=p["end"]:
                self.move(p,"expired")
                self.say(u,EXPIRED.format(count=done_count(p)))
                self.tell(p["name"]+" · срок вышел, работа не сдана.",panel=True,profile=u)
    def available(self):
        busy={k for p in self.people.values() if p["stage"]=="work" for k in p["picked"]}
        return {k:v for k,v in self.s["tasks"].items() if v["live"] and k not in busy}
    def receive(self,u,m):
        a=m.get("a","");text=m.get("text","").strip()
        if text=="/id":return self.say(u,u)
        if u in self.owners or u==self.hr:
            return self.say(u,"Подбор маркетологов · "+("HR" if u==self.hr else "Руководитель"),panel=True,profile=u)
        if text.startswith("/start "):
            h=(self.s.get("handouts") or {}).get(text[7:])
            if h:return self.say(u,"📋 "+h["title"]+"\n\n"+h["text"],open=True)
        if u not in self.people:
            if text!="/start "+self.s.get("invite","-") or "invite" not in self.s:
                return self.say(u,"Для входа используйте ссылку от HR.")
            self.people[u]=dict(uid=u,name="Новый кандидат",username="",stage="form",rev=1,created=self.now,
             started=False,questions=self.cfg["questions"][:],answers=[],field="",history=[[self.now,"Открыта анкета"]],
             slot=0,reminded=[],picked={},results={},end=0,reasons=[],reports=[],voices={},attempt=0)
        p=self.people[u];p["username"]=m.get("username",p["username"])
        if text=="/start" or text.startswith("/start "):text=""
        stage=p["stage"]
        if stage=="form":
            if not p["started"]:
                if a not in ("agree","agree_form"):
                    p.pop("ai_notice",None)
                    p.pop("ai_intro_shown",None)
                    p["review_available"]=bool(self.ai)
                    notice="" if self.ai else "Резюме и ответы видит руководитель."
                    if self.voice:notice+=" Голосовые обрабатывает Yandex SpeechKit."
                    body="\n\n".join(x for x in (self.cfg["intro"],notice,self.cfg["notice"]) if x)
                    return self.say(u,body,[["Заполнить анкету","agree_form" if self.ai else "agree"]],
                                    refresh_intro=bool(m.get("refresh_intro")))
                # Old "agree" buttons meant no AI. Never reinterpret them as enabling review.
                p["ai_review"]=bool(a=="agree_form" and self.ai and p.get("review_available",p.get("ai_intro_shown",False)))
                p["started"]=True
            idx=len(p["answers"])
            if p.get("thinking"):
                if a=="skip_follow":
                    p.pop("thinking",None)
                    return self.complete(u,p)
                return self.say(u,"Ответы сохранены. Уточняем детали.",[["Завершить сейчас","skip_follow"]])
            if idx>=len(p["questions"]):return
            if p.get("transcript"):
                if a=="voice_ok":
                    text=p.pop("transcript");p["voices"][str(idx)]=p.pop("record")
                elif a=="voice_edit":
                    p.pop("transcript");p.pop("record",None)
                    return self.say(u,"Отправьте исправленный ответ текстом.")
                else:return self.preview(u,p)
            if idx==1 and m.get("doc") and m['doc']!=FAKE:
                if not re.search(r'\.(pdf|docx?)$',m.get("filename",""),re.I) or m.get("bytes",0)>15*1024**2:
                    return self.say(u,"Нужен PDF, DOC или DOCX до 15 МБ.")
                p["resume"]=m["doc"];text="Резюме прикреплено"
            elif idx==1:text=""
            elif idx>=2 and m.get("voice"):
                if not self.voice:return self.say(u,"Голосовой ввод не подключён. Ответь текстом.")
                if not p.get("record"):
                    p["record"]=m["voice"];self.job("voice",u,file=m["voice"],idx=idx)
                return self.say(u,"Расшифровываю. Можно ответить текстом.")
            if text:
                if len(text)>(100 if idx==0 else 2000):return self.say(u,"Сократи ответ до "+("100" if idx==0 else "2000")+" знаков.")
                p.pop("record",None)
                if not idx:p["name"]=" ".join(text.split())
                p["answers"].append(text);idx+=1
                if idx==len(p["questions"]):
                    if idx==6 and self.ai and ai_for(p):
                        p["thinking"]=True;self.job("follow",u,until=self.now+25)
                        return self.say(u,"Ответы получены. Проверяю, нужны ли уточнения.",[["Завершить сейчас","skip_follow"]])
                    return self.complete(u,p)
            q=p["questions"][idx]
            return self.say(u,(f"Анкета · {idx+1} из 6   "+("●"*(idx+1)+"○"*(5-idx)) if idx<6 else "Короткое уточнение")+f"\n\n{q}"+("\n\nМожно текстом или голосом." if self.voice and idx>=2 else ""))
        if stage=="invited":return self.choose_day(u,p,a)
        if stage=="offered":
            if a=="yes:"+str(p["rev"]):
                p.update(reminded=[],prior_slot=0,call_note="Кандидат принял ваше предложение")
                self.move(p,"interview")
                self.tell(call_info(p),panel=True,profile=u)
            elif a=="no:"+str(p["rev"]):return self.decline_offer(u,p,"Кандидату не подходит")
            return self.call_status(u,p)
        if stage in ("pending","interview","reschedule"):
            if a=="change:"+str(p["rev"]) and p["slot"]>self.now:
                p.update(slot=0,call_note="Кандидат меняет время");self.move(p,"invited")
                self.tell("Кандидат меняет время",panel=True,profile=u)
                return self.choose_day(u,p)
            return self.call_status(u,p)
        if stage in ("select","work"):return self.testday(u,p,m,a,text)
        return self.say(u,{"review":RECEIVED,"tracker":TRACKER,"accepted":ACCEPT,"submitted":SUBMITTED,"expired":EXPIRED.format(count=done_count(p)),"rejected":p.get("outcome","Отбор завершён.")}.get(stage,STAGES[stage]))
    def preview(self,u,p):
        self.say(u,"Проверьте расшифровку\n\n"+p["transcript"],[["Подтвердить","voice_ok"],["Исправить","voice_edit"]])
    def complete(self,u,p):
        p["completed_at"]=self.now
        self.move(p,"review")
        self.say(u,RECEIVED)
        self.tell("Новая анкета · "+p["name"],panel=True,profile=u)
        self.queue_review(u,p,"form")
    def queue_review(self,u,p,part):
        if self.ai and ai_for(p):
            p.setdefault("analysis",{})[part]="Готовлю разбор…"
            self.job("report",u,part=part,attempt=p["attempt"])
    def finish(self,m):
        u=m["uid"];p=self.people.get(u);result=m.get("result","")
        if not p:return
        if m["kind"]=="voice":
            if p["stage"]!="form" or len(p["answers"])!=m["idx"] or p.get("record")!=m["file"]:return
            if not result or len(result)>2000:
                p.pop("record",None);return self.say(u,"Не удалось получить короткую расшифровку. Ответь текстом.")
            p["transcript"]=result;return self.preview(u,p)
        if not ai_for(p):return
        if m["kind"]=="follow" and p.pop("thinking",False):
            if p["stage"]!="form":return
            extra=[q.strip() for q in result if isinstance(q,str) and 4<len(q)<400][:2] if isinstance(result,list) else []
            if not extra:return self.complete(u,p)
            p["questions"].extend(extra);return self.receive(u,{})
        if m["kind"]=="report":
            if m["part"]=="work" and m["attempt"]!=p["attempt"]:return
            p.setdefault("analysis",{})[m["part"]]=result or "Разбор недоступен. Проверь исходные ответы."
            p["progress_rev"]=p.get("progress_rev",0)+1
    def testday(self,u,p,m,a,text):
        picked=p["picked"]
        if p["stage"]=="select":
            free=self.available()
            for k in list(picked):
                if free.get(k)!=picked[k]:del picked[k]
            selected={t["group"]:t for t in picked.values()}
            if a.startswith("card:") and a[5:] in free:
                t=free[a[5:]]
                return self.say(u,task_body(a[5:],t),[["Выбрать задачу","pick:"+a[5:]],["← К списку задач","group:"+str(t["group"])]])
            if re.fullmatch("group:[0-2](:[0-9]+)?",a):
                g=int(a[6]);start=int(a[8:] or "0")
                choices=[[t["title"],"card:"+k] for k,t in free.items() if t["group"]==g]
                btns=choices[start:start+7]
                if start:btns.append(["← Предыдущие",f"group:{g}:{max(0,start-7)}"])
                if len(choices)>start+7:btns.append(["Следующие →",f"group:{g}:{start+7}"])
                title=ICONS[g]+" "+self.cfg["groups"][g]+"\n\n"+DIRECTIONS[g]+"\n\n"
                return self.say(u,title+("Выбери одну задачу." if choices else "Пока нет свободных задач. Загляни позже."),btns+[["← К направлениям","menu"]])
            if a.startswith("pick:") and a[5:] in free:
                t=free[a[5:]]
                for k in list(picked):
                    if picked[k]["group"]==t["group"]:del picked[k]
                picked[a[5:]]=t;selected[t["group"]]=t
                p["progress_rev"]=p.get("progress_rev",0)+1
            if a=="begin" and len(selected)==3:
                p["start"]=self.now;self.move(p,"work")
                self.tell("Задачи выбраны",panel=True,profile=u)
            else:
                chosen="\n".join(ICONS[i]+" "+selected[i]["title"] for i in sorted(selected))
                if len(selected)==3 and a!="edit" and a!="menu":
                    return self.say(u,READY.format(tasks=chosen)+deadline(p),[["Приступить к работе","begin"],["Изменить выбор","edit"]])
                btns=[[("✓ " if i in selected else str(i+1)+". ")+g,"group:"+str(i)] for i,g in enumerate(self.cfg["groups"])]
                if len(selected)==3:btns.append(["К подтверждению","preview"])
                notice="Одну из задач уже заняли. Выбери замену.\n\n" if a=="begin" or (a.startswith(("pick:","card:")) and a[5:] not in free) else ""
                return self.say(u,notice+PICK.format(count=len(selected))+("\n\n"+chosen if chosen else "")+deadline(p)+"\nНе запускай рекламу и не трать деньги.",btns)
        r=p["results"]
        if a:p["field"]=""
        if a.startswith("ans:") and (a[4:] in picked or a[4:]=="extra"):
            k=a[4:];p["field"]=k
            body=EXTRA if k=="extra" else task_body(k,picked[k])+"\n\n"+ANSWER
            return self.say(u,body+"\n\nПришли одно сообщение до 3000 знаков или файл с подписью."+
             ("\nСохранено • "+(r[k]["text"] or "файл")[:500]+"\nНовый ответ заменит предыдущий." if k in r else ""),[["← К задачам","menu"]])
        if p["field"] and (text or m.get("doc")):
            if len(text)>3000:return self.say(u,"Сократи ответ до 3000 знаков.")
            r[p["field"]]=dict(text=text,file=m.get("doc",""));p["field"]=""
            p["progress_rev"]=p.get("progress_rev",0)+1
        ready=all(k in r for k in picked)
        if ready and a=="submit":
            return self.say(u,SEND_CHECK,[["Отправить на проверку","done"],["← К задачам","menu"]])
        if ready and a=="done":
            p["sent"]=self.now;self.move(p,"submitted")
            self.tell(p["name"]+" · работа получена",panel=True,profile=u)
            self.queue_review(u,p,"work")
            return self.say(u,SUBMITTED)
        btns=[[("✓ " if k in r else str(t["group"]+1)+". ")+t["title"],"ans:"+k] for k,t in sorted(picked.items(),key=lambda kv:kv[1]["group"])]
        btns.append([("✓ " if "extra" in r else "")+"☆  Своя идея · по желанию","ans:extra"])
        if ready:btns.insert(0,["Сдать работу","submit"])
        self.say(u,DESK.format(count=done_count(p))+deadline(p),btns)
    def admin(self,d):
        op=d["op"];v=d.get("value","")
        if op=="settings":
            z={**self.cfg,**{k:v[k] for k in self.cfg if k in v}}
            check(isinstance(z["open"],bool))
            check(isinstance(z["closed"],list) and all(dt.date.fromisoformat(t) for t in z["closed"]))
            for key,n,limit in [("groups",3,24),("questions",6,500),("reject",3,1000)]:
                check(isinstance(z[key],list) and len(z[key])==n and all(isinstance(s,str) and 0<len(s.strip())<=limit for s in z[key]),"Проверьте заполнение полей.")
            check(len(set(z["groups"]))==3,"Названия направлений должны отличаться.")
            check(all(isinstance(z[k],str) and len(z[k])<=1200 for k in ["notice","intro","ai_hint"]))
            self.cfg.update(z);return
        if op=="toggle":
            check(v in self.s["tasks"])
            task=self.s["tasks"][v]
            task["live"]=not task["live"]
            return
        if op=="task":
            k=v.get("id") or "local_"+secrets.token_hex(6)
            check(k.startswith("local_") and re.fullmatch("[A-Za-z0-9_-]{1,30}",k))
            check(v["group"] in (0,1,2) and isinstance(v["live"],bool))
            for field,size in zip(("title","brief","result"),(48,1200,800)):
                check(isinstance(v[field],str) and 0<len(v[field].strip())<=size,"Проверьте текст задачи.")
            self.s["tasks"][k]=dict(id=k,**{i:v[i] for i in ("group","title","brief","result","live")});return
        if op=="invitecode":
            if "invite" not in self.s:self.s["invite"]=secrets.token_urlsafe(16)
            return
        u=str(d["uid"]);p=self.people[u];stage=p["stage"]
        check(d.get("rev")==p["rev"])
        if op=="start_date":
            check(stage=="accepted")
            p["start_date"]=dt.date.fromisoformat(v).isoformat()
            p["rev"]+=1
            return
        check(stage not in ("accepted","rejected","form"))
        if op=="reject":
            check(isinstance(v,list) and all(isinstance(x,str) and 0<len(x)<600 for x in v) and 0<len(v)<=10,"Выберите внутреннюю причину.")
            p["reasons"]=v
            p["outcome"]=self.cfg["reject"][2 if p["attempt"] else 1 if p.get("interviewed") or (confirmed_slot(p) and confirmed_slot(p)<=self.now) else 0]
            self.move(p,"rejected")
            return self.say(u,p["outcome"])
        if op=="invite":
            check(stage=="review")
            p.update(slot=0,window=p["completed_at"]);self.move(p,"invited")
            return self.choose_day(u,p,"first")
        if op=="offer":
            check(stage in ("invited","pending","interview","reschedule","offered"))
            check(v in slots(self.now,self.cfg,self.people),"Это время уже занято или прошло.")
            if stage!="offered":p.update(prior_stage=stage,prior_slot=p["slot"])
            p.update(slot=v,call_note="")
            self.move(p,"offered")
            return self.call_status(u,p)
        if op=="confirm":
            check(stage=="pending" and p["slot"]>self.now)
            self.move(p,"interview");p.update(reminded=[],call_note="")
            return self.call_status(u,p)
        if op=="tracker":
            check(stage=="interview");p["interviewed"]=True;self.move(p,"tracker")
            return self.say(u,TRACKER)
        if op=="test":
            check(stage in ("tracker","submitted","expired"))
            check({t["group"] for t in self.available().values()}=={0,1,2},"Нет свободной задачи в одном из трёх направлений.")
            end=int(v)
            check(self.now<end and local(end).date()==local(self.now).date(),"Укажите время позже текущего, до конца сегодняшнего дня по Москве.")
            if p["attempt"]:p.setdefault("previous",[]).append({k:p.get(k) for k in ("attempt","end","start","sent","picked","results")})
            p.get("analysis",{}).pop("work",None)
            p.update(attempt=p["attempt"]+1,end=end,picked={},results={},sent=0,start=0)
            self.move(p,"select")
            return self.say(u,(MORE_TASKS if p["attempt"]>1 else OPEN_TEST)+deadline(p),[["Выбрать задачи","menu"]])
        if op=="accept":
            check(stage in ("submitted","expired"))
            self.move(p,"accepted");return self.say(u,ACCEPT)
        raise ValueError("Неизвестное действие.")
    def snapshot(self,role):
        s=self.read();people=list(s["people"].values())
        if role=="hr":
            people=[{k:p[k] for k in ("uid","name","created","stage","slot")} for p in people]
        else:
            people=[{k:v for k,v in p.items() if k not in ("resume","voices","record","transcript")} for p in people]
        response=dict(people=people,role=role,stages=STAGES,invite=s["invite"])
        if role=="owner":
            response.update(tasks=s["tasks"],settings=s["settings"],ai=self.ai,voice=self.voice,
                            dead=self.db.execute("SELECT COUNT(*) FROM jobs WHERE tries>=5").fetchone()[0])
        return response


ADMIN_NAME="bood_project"
BOT="DABTalentBot"
FAKE="sample-resume-only"
REASONS=["Опыт","Условия работы","Стартовые задачи","Другая причина"]
CALL_STAGES=("pending","offered","reschedule","interview","invited")
BUTTONS={
 "review":[("Пригласить","invite")],
 "invited":[("Предложить другое время","offer")],
 "pending":[("Подтвердить время","confirm"),("Предложить другое время","offer")],
 "offered":[("Изменить предложение","offer")],
 "reschedule":[("Предложить время","offer")],
 "interview":[("Перейти к трекеру","tracker"),("Предложить другое время","offer")],
 "tracker":[("Открыть стартовые задачи","test")],
}
CHECK_STAGE=("submitted","expired")

class Pair:
    def __init__(self,engine,bot_name):
        self.e=engine
        self.bot_name=bot_name
        self.owner=engine.owner or None
        self.owners=list(engine.owners)
        self.acting=self.owner
        self.owner_code=None if self.owner else "owner_"+secrets.token_urlsafe(16)
        self.prefix=engine.meta("prefix")
        self.candidate=next(iter(engine.read()["people"]),None)
    def bind(self,u):
        self.e.set_meta("owner",u)
        self.e.set_meta("owners",u)
        self.e.owner=self.owner=u
        self.e.owners=self.owners=[u]
        self.acting=u
        self.owner_code=None
        self.menu()
    def link(self):
        return "https://t.me/"+self.bot_name+"?start="+self.e.read()["invite"]
    def person(self):
        return self.e.read()["people"].get(self.candidate)
    def render(self,p,mode='home',page=0,note=''):
        stage=p['stage']
        rev=':'+str(p['rev'])
        name=handle(p)
        subtitle=call_info(p)
        if stage=='review':
            name=p['name']+' · Новая анкета'
            subtitle=('@'+p['username'] if p['username'] else 'ник не указан')
        if stage=='pending':
            name=handle(p)
            subtitle='Кандидат выбрал время\n\n'+day_label(p['slot'])+'\n'+span(p['slot'])
        if stage in CALL_STAGES and p.get('call_note'):subtitle+='\n'+p['call_note']
        if stage in ('work','select'):
            if stage=='select':subtitle+=f" · выбрано {len(p['picked'])} из 3"
            else:subtitle+=f" · выполнено {done_count(p)} из 3"
            subtitle+=deadline(p)
            if 'extra' in p['results']:subtitle+='\n⭐ Есть дополнительная задача'
        if stage in CHECK_STAGE:
            subtitle=('Работа сдана' if stage=='submitted' else 'Срок сдачи истёк')
            subtitle+=f" · {done_count(p)} из 3"
            if 'extra' in p['results']:subtitle+='\n⭐ Есть ответ на дополнительную задачу'
            if not p['results']:subtitle+='\nНет сохранённых ответов'
        if stage=='accepted':
            subtitle='Выход на работу · '+(start_label(p) if p.get('start_date') else 'дата не указана')
        if note:subtitle+='\n'+note
        sections=[];rows=[];files={}
        if mode=='analysis':
            for part,heading in [('work','Сданные задания'),('form','Анкета и опыт')]:
                if p.get('analysis',{}).get(part):sections.append((heading,p['analysis'][part]))
            sections.append(('Перед решением','ИИ может ошибаться. Сверь выводы с исходными ответами и файлами.'))
            rows.append([('← К карточке','home')])
        elif mode=='work':
            for k,t in sorted(p['picked'].items(),key=lambda kv:kv[1]['group']):
                v=p['results'].get(k)
                title=t['title']
                sections.append((title,task_brief(t)+'\n\n'+t['result']+'\n\nОтвет кандидата\n'+((v['text'] or 'Ответ в файле') if v else 'Пока нет ответа')))
            if 'extra' in p['results']:
                sections.append(('⭐ Свободная задача',p['results']['extra']['text'] or 'Ответ в файле'))
            order=sorted(p['picked'],key=lambda k:p['picked'][k]['group'])+['extra']
            for i,(k,v) in enumerate(p['results'].items()):
                if v.get('file') and k in order:files[order.index(k)]=i
            rows.append([('← К карточке','home')])
        else:
            labels=['Занятость','Опыт и результаты','Ситуационная задача','Самостоятельность']
            if stage=='form':sections.append(('Анкета в работе',f"Заполнено {len(p['answers'])} из 6"))
            if stage=='review' or mode=='answers':
                for j,ans in enumerate(p['answers'][2:]):
                    sections.append((labels[j] if j<len(labels) else p['questions'][j+2],ans))
                if p.get('resume') and p['resume']!=FAKE:rows.append([('Резюме','resume'+rev)])
                elif p.get('resume')==FAKE:subtitle+='\nРезюме не прикреплено'
            if p['reasons']:sections.append(('Причина отказа · только для тебя',', '.join(p['reasons'])))
            if mode=='answers':
                if stage=='pending':rows.append([('Отказать','refuse'+rev)])
                rows.append([('← К карточке','home')])
            elif stage=='review':
                rows.insert(0,[('Пригласить на звонок','invite'+rev)])
                if rows[-1][0][1].startswith('resume'):rows[-1].append(('Отказать','refuse'+rev))
                else:rows.append([('Отказать','refuse'+rev)])
            elif stage in CHECK_STAGE:
                if p['results']:rows.append([('Проверить работу','work')])
                else:rows.append([('Принять решение','decide'+rev)])
                rows.append([('Анкета','answers'),('Главное меню','!main')])
            elif stage!='form':
                if stage=='accepted':
                    rows.append([('Изменить дату выхода' if p.get('start_date') else 'Указать дату выхода','startdate'+rev)])
                if p['picked']:rows.append([('Посмотреть работу','work')])
                for label,op in BUTTONS.get(stage,[]):rows.append([(label,op+rev)])
                rows.append([('Анкета','answers')])
                if stage not in ('accepted','rejected','pending'):rows[-1].append(('Отказать','refuse'+rev))

        if mode=='home' and p.get('analysis'):
            rows.insert(0,[('Разбор ИИ','analysis')])
        # Telegram text entities use UTF-16 offsets. Keep raw answers as plain text.
        units=lambda s:len(s.encode('utf-16-le'))//2
        blocks=[[]];left=2900
        by_page={}
        for index,(heading,body) in enumerate(sections):
            if mode=='work' and blocks[-1]:
                blocks.append([]);left=2900
            while True:
                size=units(heading)+3+units(body)
                if size>left and blocks[-1]:
                    blocks.append([]);left=2900
                by_page[len(blocks)-1]=index
                if size<=left:
                    blocks[-1].append((heading,body));left-=size
                    break
                length=0
                for i,ch in enumerate(body):
                    length+=units(ch)
                    if length>left-units(heading)-5:break
                if i<1:raise ValueError('Заголовок слишком длинный')
                blocks[-1].append((heading,body[:i]))
                body=body[i:];heading=heading.removesuffix(' · продолжение')+' · продолжение'
                blocks.append([]);left=2900
        page=max(0,min(page,len(blocks)-1))
        if mode=='work' and page in by_page:
            section=by_page[page]
            subtitle='Проверка работы · '+str(section+1)+' из '+str(len(sections))
            if section in files:rows.insert(0,[('Открыть файл ответа','file'+str(files[section])+rev)])
        if len(blocks)>1:
            if mode!='work':subtitle+=f'  ·  {page+1}/{len(blocks)}'
            elif len(blocks)>len(sections):subtitle+=f'  ·  стр. {page+1}/{len(blocks)}'
            nav=[]
            if page:nav.append(('‹ Назад',mode+'@'+str(page-1)))
            if page+1<len(blocks):nav.append(('Далее ›',mode+'@'+str(page+1)))
            rows.insert(0,nav)
        if mode=='work' and stage in CHECK_STAGE and page==len(blocks)-1:
            rows.insert(-1,[('Принять решение','decide'+rev)])
        text=name+'\n'+subtitle
        bold=lambda start,s:dict(type='bold',offset=start,length=units(s))
        entities=[bold(0,name)]
        if stage=='pending':
            line=span(p['slot'])
            entities.append(bold(units(text[:text.index('\n'+line)+1]),line))
        for h,value in blocks[page]:
            text+='\n\n'
            entities.append(bold(units(text),h))
            if mode=='work' and '\n\nОтвет кандидата\n' in value:
                before=value.split('\n\nОтвет кандидата\n',1)[0]
                entities.append(bold(units(text+h+'\n'+before+'\n\n'),'Ответ кандидата'))
            text+=h+'\n'+value
        return text,rows,entities

    def ack(self,idx,ok=True,routing=None):
        with transaction(self.e.db):
            if routing is not None:self.e.set_meta("routing",routing)
            if ok:self.e.db.execute("DELETE FROM jobs WHERE id=?",(idx,))
            else:self.e.db.execute("UPDATE jobs SET tries=tries+1,due=? WHERE id=?",(int(time.time()+12),idx))

    def tile(self,txt,rows,who='',entities=None,watch=None):
        if entities is None:
            entities=[dict(type='bold',offset=0,length=len(txt.split('\n')[0].encode('utf-16-le'))//2)]
        with transaction(self.e.db):
            self.e.job('tile',self.acting or self.owner,text=txt,rows=rows,profile=who,entities=entities,watch=watch)
    def menu(self,view='main',page=0,focus=None):
        self.e.set_meta('list_origin','null')
        state=self.e.read()
        now=int(time.time())
        people=sorted(state['people'].values(),key=lambda p:-p.get('completed_at',p['created']))
        calls=sorted([p for p in people if p['stage'] in CALL_STAGES],key=lambda p:confirmed_slot(p) or p['slot'] or 2**40)
        tests=[p for p in people if p['stage'] in ('tracker','select','work','submitted','expired')]
        review=[p for p in people if p['stage']=='review']
        ready=[p for p in tests if p['stage'] in ('submitted','expired')]
        requests=[p for p in calls if p['stage'] in ('pending','reschedule')]
        back=[('← Главное меню','!main')]
        if view=='link':
            return self.tile('Ссылка для кандидатов\n\nОтправь эту ссылку кандидату. Для начала анкеты ему нужно нажать «Старт».\n\n'+self.link(),[[('Скопировать ссылку','!copy')],back])
        if view=='stats':
            lines=['Статистика найма','За всё время','',f'Открыли анкету — {len(people)}']
            for key,label in [('review','Заполнили анкету'),('invited','Приглашены на звонок'),('interview','Согласовали звонок'),('tracker','Перешли к трекеру'),('select','Получили задачи'),('work','Начали работу'),('submitted','Отправили на проверку'),('accepted','Продолжили работу'),('rejected','Получили отказ')]:
                lines.append(label+' — '+str(sum(key in p.get('reached',{}) for p in people)))
            lines+=['','Каждый кандидат учитывается один раз на каждом пройденном этапе.']
            return self.tile('\n'.join(lines),[[('Все кандидаты','!all')],back])
        if view=='tasks':
            return self.tile('Стартовые задачи\n\nЖдут проверки — '+str(len(ready))+'\nВыбирают или выполняют задачи — '+str(sum(p['stage'] in ('select','work') for p in tests))+'\nЖдут установки трекера — '+str(sum(p['stage']=='tracker' for p in tests)),[[('На проверке','!ready'),('Все этапы','!tests')],[('Управление задачами','!catalog')],back])
        if view=='catalog':
            groups=state['settings']['groups']
            return self.tile('Каталог задач\n\nВыбери направление, чтобы посмотреть задачи или изменить их доступность.',[[(ICONS[i]+' '+g,'!pool'+str(i))] for i,g in enumerate(groups)]+[[('← К стартовым задачам','!tasks')]])
        if view=='crm':
            items=list((state.get('pool') or {}).items())
            page=min(page,max(0,(len(items)-1)//8))
            rows=[[(t['title'][:60],'!crmitem:'+k)] for k,t in items[page*8:page*8+8]]
            nav=[]
            if page:nav.append(('← Назад','!crm:'+str(page-1)))
            if len(items)>page*8+8:nav.append(('Далее →','!crm:'+str(page+1)))
            if nav:rows.append(nav)
            rows.append(back)
            desc='Все открытые задачи из CRM. Выбери задачу, чтобы получить ссылку для кандидата. Телефоны и почта в тексте убираются.' if items else 'Пока нет открытых задач в CRM.'
            return self.tile('Задачи из CRM · '+str(len(items))+'\n\n'+desc,rows)
        starts=sorted((p for p in people if p['stage']=='accepted'),
                      key=lambda p:(p.get('start_date',''),-p['reached']['accepted']))
        if view=='starts' and focus:
            page=next((i//6 for i,p in enumerate(starts) if p['uid']==focus),0)
        subsets={'starts':('Выход на работу',starts),'all':('Все кандидаты',people),'calls':('Звонки · МСК',calls),'wait':('Согласование звонка',requests),'new':('Анкеты на проверку',review),'tests':('Начало работы',tests),'ready':('На проверке',ready)}
        subsets['inbox']=('Требуют внимания',requests+review+ready)
        if view in subsets:
            title,subset=subsets[view]
            page=min(page,max(0,(len(subset)-1)//6))
            rows=[]
            for p in subset[page*6:page*6+6]:
                label=p['name'][:20] if p['name']!='Новый кандидат' or not p['username'] else '@'+p['username']
                if view=='starts':
                    rows.append([(label+'  ·  '+start_label(p),'!p'+p['uid']+'|startdate:'+str(p['rev']))])
                    continue
                info=STAGES[p['stage']]
                if p['stage']=='accepted' and p.get('start_date'):info='Выход '+start_label(p)
                if p['stage'] in ('pending','offered','interview'):
                    label=label[:14]
                    info={'pending':'Запрос','interview':'✓','offered':'Предложено'}[p['stage']]+' '+compact_time(p['slot'])
                    if p['stage']=='offered' and confirmed_slot(p):info+=' · ✓ '+compact_time(confirmed_slot(p),' ')
                if p['stage']=='pending' and view in ('inbox','wait'):info=compact_time(p['slot'])
                if p['stage']=='work':info=f"В работе · {done_count(p)}/3"
                if view in ('new','ready'):info='Анкета' if view=='new' else 'Проверить' if p['stage']=='submitted' else 'Срок истёк'
                rows.append([(label+'  ·  '+info,'!p'+p['uid']+'|home~'+view+':'+str(page))])
            nav=[]
            if page:nav.append(('← Назад','!'+view+':'+str(page-1)))
            if len(subset)>page*6+6:nav.append(('Далее →','!'+view+':'+str(page+1)))
            if nav:rows.append(nav)
            if view=='calls' and requests:rows.insert(0,[('Согласовать · '+str(len(requests)),'!wait')])
            if not subset and view in ('new','all'):rows.append([('Ссылка для кандидатов','!link')])
            if view=='all' and page==0 and 0<len(review)<len(people):rows.insert(0,[('Ждут проверки · '+str(len(review)),'!new')])
            rows.append([('← К задачам','!tasks'),('Главное меню','!main')] if view in ('tests','ready') else back)
            desc=('Звонки указаны по Москве.' if view=='inbox' else 'Выбери кандидата.') if subset else {'new':'Новых анкет пока нет.','calls':'Звонков пока нет.','ready':'Все работы проверены.'}.get(view,'Список пока пуст.')
            if view=='starts' and subset:desc='Нажми на имя, чтобы указать или изменить дату выхода.'
            return self.tile(title+' · '+str(len(subset))+'\n\n'+desc,rows)
        today=[p for p in calls if confirmed_slot(p) and datekey(confirmed_slot(p))==datekey(now)]
        upcoming=sorted((confirmed_slot(p),p['name']) for p in today if confirmed_slot(p)>=now)
        lines=['Панель управления · '+full_date(now),'']
        groups=[('wait','Согласовать время',requests),('new','Проверить анкету' if len(review)==1 else 'Проверить анкеты',review),('ready','Проверить работы',ready)]
        active=[(key,label,len(items)) for key,label,items in groups if items]
        count=sum(n for _,_,n in active)
        buttons=[]
        if active:
            if len(active)>1 and (review or ready):
                lines.append('   ·   '.join(title+' — '+str(len(items)) for title,items in [('Анкеты',review),('Работы',ready)] if items))
            if requests:
                if review or ready:lines.append('')
                lines.append('Согласовать время — '+str(len(requests)))
            for p in requests[:2]:
                lines.append(p['name'][:22]+' · '+(fmt(p['slot']) if p['stage']=='pending' else 'нужен перенос'))
            key,label,_=active[0] if len(active)==1 else ('inbox','Требуют внимания',count)
            buttons.append([(label+'  ·  '+str(count),'!'+key)])
        else:
            lines.append('Все входящие разобраны.' if people else 'Пригласи первого кандидата по ссылке.')
        if today:
            lines+=['',f'Собеседования сегодня — {len(today)}']
            if upcoming:
                t,name=upcoming[0]
                lines.append('Ближайшее в '+clock(t)+' МСК · '+name[:32])
        elif not count and people:lines.append('На сегодня звонков нет.')
        buttons.extend([[('Все кандидаты','!all'),('Звонки','!calls')],[('Стартовые задачи','!tasks'),('Статистика','!stats')],[('Задачи из CRM','!crm')],[('Ссылка для кандидатов','!link')]])
        if starts:buttons.insert(-1,[('Выход на работу  ·  '+str(len(starts)),'!starts')])
        text='\n'.join(lines).rstrip()
        entities=[]
        for i,line in enumerate(lines):
            if i==0 or line.startswith(('Согласовать время —','Собеседования сегодня —')):
                off=sum(len(v.encode('utf-16-le'))//2+1 for v in lines[:i])
                entities.append(dict(type='bold',offset=off,length=len(line.encode('utf-16-le'))//2))
        self.tile(text,buttons,entities=entities)
    def catalog(self,a):
        state=self.e.read()
        busy={k for p in state['people'].values() if p['stage']=='work' for k in p['picked']}
        def label(k,t):return 'Скрыто' if not t['live'] else 'Занято' if k in busy else 'Свободно'
        if re.fullmatch('pool[012]',a):
            g=int(a[-1])
            rows=[[(('⚪' if not t['live'] else '🔒' if k in busy else '🟢')+' '+t['title'],'!item:'+k)] for k,t in state['tasks'].items() if t['group']==g]
            return self.tile(ICONS[g]+' '+state['settings']['groups'][g]+'\n\n🟢 Свободно    🔒 Занято    ⚪ Скрыто',rows+[[('← К направлениям','!catalog')]])
        op,k=a.split(':',1)
        if k not in state['tasks']:return self.menu('catalog')
        t=state['tasks'][k]
        if op in ('hide','restore') and t['live']==(op=='hide'):
            self.e.run('admin',dict(op='toggle',value=k));t=self.e.read()['tasks'][k]
        toggle=('Скрыть из выбора','!hide:'+k) if t['live'] else ('Вернуть в список','!restore:'+k)
        return self.tile(task_body(k,t)+'\n\n'+label(k,t)+' · Изменения не затронут уже начатую работу.',[[toggle],[('← К списку','!pool'+str(t['group']))]])
    def crm_task(self,a):
        op,k=a.split(':',1)
        t=(self.e.read().get('pool') or {}).get(k)
        if not t:return self.menu('crm')
        preview='📋 '+t['title']+'\n\n'+t['text']
        if op=='crmitem':
            return self.tile(preview+'\n\nЭто увидит кандидат по ссылке (телефоны и почта убраны).',[[('Получить ссылку для кандидата','!handout:'+k)],[('← К задачам из CRM','!crm')]])
        tok=secrets.token_urlsafe(9)
        self.e.run('handout',dict(tok=tok,title=t['title'],text=t['text'],by=self.acting or ''))
        url='https://t.me/'+self.bot_name+'?start='+tok
        with transaction(self.e.db):self.e.set_meta('handout_link',url)
        self.tile('Ссылка для кандидата готова\n\nОтправь её кандидату. Он откроет бота и сразу увидит задачу.\n\n'+url+'\n\nЧто увидит кандидат:\n\n'+preview,[[('Скопировать ссылку','!copyhandout')],[('← К задачам из CRM','!crm')],[('← Главное меню','!main')]])
    def card(self,p,mode='home',page=0,note=''):
        t,r,e=self.render(p,mode,page,note)
        if mode=='home' and p['stage'] not in CHECK_STAGE:r.append([('← Главное меню','!main')])
        origin=json.loads(self.e.meta('list_origin','null'))
        if mode=='home' and origin and origin[0]==p['uid']:
            _,view,page=origin
            target=('← К списку','!'+view+':'+page)
            if len(r[-1])==1:r[-1]=[target,('Главное меню','!main')]
            else:r[-1][-1]=target
        return t,r,e
    def show(self,p,mode='home',page=0,note=''):
        t,r,e=self.card(p,mode,page,note)
        watch=None
        if mode in ('home','work','analysis') and (p['stage'] in ('select','work') or p.get('analysis')) and not note:
            watch=[p['uid'],mode,page,p.get('progress_rev',0)]
        self.tile(t,r,p['uid'],e,watch)
    def start_picker(self,p,first=None):
        today=local(time.time()).date()
        selected=dt.date.fromisoformat(p['start_date']) if p.get('start_date') else None
        first=first or selected or today
        rev=':'+str(p['rev'])
        days=[]
        for i in range(7):
            day=first+dt.timedelta(days=i)
            title={0:'Сегодня',1:'Завтра'}.get((day-today).days,('Пн','Вт','Ср','Чт','Пт','Сб','Вс')[day.weekday()])
            label=('✓ ' if day==selected else '')+title+' · '+day.strftime('%d.%m')
            days.append((label,'setdate'+day.isoformat()+rev))
        rows=[days[:1]]+[days[i:i+2] for i in (1,3,5)]
        rows.append([(label,'week'+(first+dt.timedelta(days=k)).isoformat()+rev)
                     for label,k in [('‹ Неделей раньше',-7),('Неделей позже ›',7)]])
        rows.append([('← К списку','!startsfor'+p['uid'])])
        header='Дата выхода · '+handle(p)
        if selected:header+='\nСейчас указано '+start_label(p)
        interval=first.strftime('%d.%m.%Y')+' — '+(first+dt.timedelta(days=6)).strftime('%d.%m.%Y')
        return self.tile(header+'\n\n'+interval+'\nДату видит только руководитель.',rows,p['uid'])
    def manager(self,a,text):
        if text=='/id':
            return self.tile('Telegram ID руководителя\n\n'+'\n'.join(self.owners),[[('← Главное меню','!main')]])
        if text=='/reset' or a in ('reset','clear'):
            return self.tile('Данные сохранены\n\nСброс базы из чата отключён. Чтобы пройти анкету заново, используй другой аккаунт кандидата.',[[('← Главное меню','!main')]])
        if not a or a=='main':return self.menu()
        if a in ('link','tasks','stats','catalog'):return self.menu(a)
        if a=='crm' or re.fullmatch(r'crm:\d+',a):return self.menu('crm',int(a[4:]) if ':' in a else 0)
        if re.fullmatch(r'(?:crmitem|handout):[\w-]+',a):return self.crm_task(a)
        if a=='new':
            waiting=[p for p in self.e.read()['people'].values() if p['stage']=='review']
            if len(waiting)==1:return self.show(waiting[0])
        if re.fullmatch(r'pool[012]|(?:item|hide|restore):[\w-]+',a):return self.catalog(a)
        if re.fullmatch(r'startsfor[0-9]+',a):return self.menu('starts',focus=a[9:])
        match=re.fullmatch(r'(inbox|all|calls|wait|new|ready|tests|starts)(?::(\d+))?',a)
        if match:return self.menu(match[1],int(match[2] or 0))
        scoped=re.fullmatch(r'p([0-9]+)\|(.+)',a)
        if not scoped:return self.menu()
        uid,key=scoped.groups()
        p=self.e.read()['people'].get(uid)
        if not p:return self.menu()
        source=re.fullmatch(r'home~(inbox|all|calls|wait|new|ready|tests):([0-9]{1,8})',key)
        if source:
            self.e.set_meta("list_origin",dump([uid,source[1],source[2]]))
            key='home'
        mode,_,page=key.partition('@')
        if mode in ('home','work','answers','analysis'):return self.show(p,mode,int(page) if page.isdecimal() else 0)
        op,_,rev=key.partition(':')
        if rev!=str(p['rev']):return self.show(p)
        if p['stage']=='accepted':
            if op=='startdate':return self.start_picker(p)
            date_action=re.fullmatch(r'(week|setdate)([0-9]{4}-[0-9]{2}-[0-9]{2})',op)
            if date_action:
                try:day=dt.date.fromisoformat(date_action[2])
                except ValueError:return self.start_picker(p)
                if not 2<=day.year<=9998:return self.start_picker(p)
                if date_action[1]=='week':return self.start_picker(p,day)
                self.e.run('admin',dict(op='start_date',uid=uid,rev=p['rev'],value=day.isoformat()))
                return self.menu('starts',focus=uid)
        if op=='resume' or re.fullmatch('file[0-9]+',op):
            if op=='resume':doc,caption=p.get('resume'),'Резюме'
            elif int(op[4:])<len(p['results']):
                doc=list(p['results'].values())[int(op[4:])].get('file')
                caption='Ответ '+str(int(op[4:])+1)
            else:return self.show(p)
            if doc and doc!=FAKE:
                with transaction(self.e.db):self.e.job('doc',self.acting or self.owner,file=doc,caption=caption+' · '+p['name'])
            return
        checking=p['stage'] in CHECK_STAGE
        decision='decide:'+rev
        if op in ('decide','hire','retry'):
            if not checking:return self.show(p)
            cancel=[('← Назад',decision)]
            if op=='decide':
                rows=[[('Продолжить работу','hire:'+rev)],
                      [('Ещё задачи','retry:'+rev),('Отказать','refuse:'+rev)]]
                rows.append([('← К работе','work@99999')] if p['results'] else [('← К карточке','home')])
                return self.tile(handle(p)+'\n\nКакое решение сообщить по итогам работы?',rows,uid)
            if op=='hire':
                return self.tile('Продолжить работу?\n\n'+handle(p)+' получит сообщение о продолжении работы.',[[('Подтвердить','accept:'+rev)],cancel],uid)
            return self.tile('Дать ещё задачи?\n\n'+handle(p)+' получит новый набор задач на выбор. Срок сдачи — сегодня в 23:59 МСК.',[[('Открыть новые задачи','repeat:'+rev)],cancel],uid)
        back=[('← Назад',decision if checking else 'home')]
        if op in ('offer','more') or re.fullmatch(r'(?:date\d{4}-\d{2}-\d{2}|picktime\d+|propose\d+)',op):
            if p['stage'] not in CALL_STAGES:return self.show(p)
            now=int(time.time())
            state=self.e.read()
            times=slots(now,state['settings'],state['people'])
            dates=sorted({datekey(t) for t in times})
            head="📞 Согласование звонка\n\n👤 "+handle(p)+"\n\n"
            if p["slot"]:
                label={"pending":"Кандидат выбрал","offered":"Ты предложил","interview":"Звонок назначен на"}[p["stage"]]
                head+=label+" "+fmt(p["slot"])+"\n\n"
            def grid(items,n):return [items[i:i+n] for i in range(0,len(items),n)]
            if op.startswith(('picktime','propose')):
                t=int(re.search(r'\d+',op)[0])
                if t not in times:
                    head+='Это время уже недоступно.\n'
                elif op.startswith('picktime'):
                    return self.tile(head+'Предложить звонок '+fmt(t)+'?',[[('Отправить предложение','propose'+str(t)+':'+rev)],[('‹ Другое время','date'+datekey(t)+':'+rev),('Отмена','home')]],uid)
                else:
                    try:self.e.run('admin',dict(uid=uid,op='offer',value=t,rev=p['rev']))
                    except ValueError:return self.show(self.e.read()['people'][uid],note='Время недоступно. Выберите другое.')
                    return self.show(self.e.read()['people'][uid])
            if op.startswith('date') and op[4:] in dates:
                day=op[4:]
                options=[(clock(t),'picktime'+str(t)+':'+rev) for t in times if datekey(t)==day]
                selected=next(t for t in times if datekey(t)==day)
                return self.tile('📞 '+handle(p)+'\n\n📅 '+day_label(selected)+'\n⏱ Продолжительность — 30 минут\n\nВыбери свободное время (МСК).',grid(options,3)+[[('← Другой день','offer:'+rev),('Отмена','home')]],uid)
            options=[(dayname(day,now),'date'+day+':'+rev) for day in dates]
            quick=[x for x in options if x[0] in ('Сегодня','Завтра')]
            rows=grid(options if op=='more' or not quick else quick,2)
            if quick and len(options)>len(quick) and op!='more':rows.append([('📅 Выбрать другую дату','more:'+rev)])
            return self.tile(head+('Выбери день, а затем удобное для тебя время. Кандидату придёт предложение подтвердить новый вариант.' if dates else 'Свободного времени пока нет.'),rows+[[('← Назад','home')]],uid)
        if op=='refuse':
            reasons=[(r,'why'+str(i)+':'+rev) for i,r in enumerate(REASONS)]
            return self.tile('Причина отказа\n\n'+p['name']+' · причину видишь только ты.',[reasons[:2],reasons[2:],back],uid)
        if re.fullmatch('why[0-3]',op):
            return self.tile('Отправить отказ?\n\n'+p['name']+' получит стандартный ответ без причины отказа.',[[('Отмена',decision if checking else 'home'),('Отправить отказ','no'+op[-1]+':'+rev)]],uid)
        value=''
        if re.fullmatch('no[0-3]',op):
            value=[REASONS[int(op[-1])]];op='reject'
        elif checking and op in ('accept','repeat'):
            if op=='repeat':op='test'
        elif op not in {k for _,k in BUTTONS.get(p['stage'],[])}:return self.show(p)
        if op=='test':value=int(local(time.time()).replace(hour=23,minute=59,second=59).timestamp())
        try:self.e.run('admin',dict(op=op,uid=uid,rev=p['rev'],value=value))
        except ValueError as err:return self.show(self.e.read()['people'][uid],note=str(err))
        if op=='accept':return self.menu('starts',focus=uid)
        self.show(self.e.read()['people'][uid])
    def receive(self,ev):
        cb=ev.get('callback_query') or {}
        msg=cb.get('message') or ev.get('message') or {}
        user=cb.get('from') or msg.get('from',{})
        chat=msg.get('chat',{})
        uid=user.get('id')
        if not uid or user.get('is_bot') or chat.get('type')!='private' or chat.get('id')!=uid:return
        u=str(uid);username=user.get('username','')
        text='' if cb else (msg.get('text') or msg.get('caption','')).strip()
        raw=cb.get('data','')
        if cb and not raw.startswith(self.prefix):return
        a=raw[len(self.prefix):]
        if not self.owner:
            if username.lower()!=ADMIN_NAME or text!='/start '+self.owner_code:return
            self.bind(u)
            return 'command'
        if u in self.owners:
            self.acting=u
            self.manager(a,text)
            return 'command' if text in ('/menu','/start','/reset','/id') else None
        # Manager profile buttons must never be routed to a candidate's form.
        if cb and re.match(r'p[0-9]+[|]',a):return
        state=self.e.read()
        people=state['people']
        prev=people.get(u)
        handout=text.startswith('/start ') and text[7:] in (state.get('handouts') or {})
        if not prev and not handout and (text!='/start '+state['invite'] or username.lower()==ADMIN_NAME):return
        if prev and text.startswith('/start ') and not handout:text='/start'
        doc=msg.get('document',{})
        data=dict(uid=u,username=username,a=a,text=text,filename=doc.get('file_name',''),doc=doc.get('file_id'),bytes=doc.get('file_size',0))
        self.e.run('in',data)
        self.candidate=u
        now=self.person()
        if not prev or (text=='/start' and not doc):return 'command'
        # Clean up rejected uploads and non-file replies too, without advancing the form.
        if not cb and prev['stage']=='form' and len(prev['answers'])==1 and not now.get('resume'):
            return 'invalid_resume'
        if not cb and (len(now['answers'])>len(prev['answers']) or (prev['field'] and prev['stage']=='work' and not now['field'] and prev['field'] in now['results'])):return 'answer'
    def keyboard(self,rows,profile):
        keyboard=[]
        # Keep at most one accent. Navigation and equivalent choices stay neutral.
        primary={'yes','agree','agree_form','confirm','begin','done','accept','test','submit','decide','repeat','invite','pick','tracker','work','preview','voice_ok'}
        if any(a=='!stats' for row in rows for _,a in row):
            primary.update(('inbox','wait','new','ready') if rows[0][0][1] in ('!inbox','!wait','!new','!ready') else ('link',))
        if len(rows)==1 and rows[0][0][0]=='Выбрать задачи':primary.add('menu')
        accented=False
        for row in rows:
            buttons=[]
            for label,act in row:
                if act=='!copy':
                    buttons.append(dict(text=label,style='primary',copy_text=dict(text=self.link())))
                    continue
                if act=='!copyhandout':
                    buttons.append(dict(text=label,style='primary',copy_text=dict(text=self.e.meta('handout_link',''))))
                    continue
                payload=act[1:] if act.startswith('!') else ('p'+profile+'|' if profile else '')+act
                btn={'text':label,'callback_data':self.prefix+payload}
                code=act.lstrip('!').split(':',1)[0]
                if not accented and (code in primary or code.startswith('propose') or re.fullmatch('no[0-3]',code)):
                    btn['style']='danger' if code.startswith('no') else 'primary'
                    accented=True
                buttons.append(btn)
            if buttons:keyboard.append(buttons)
        return keyboard
    def messages(self):
        if not self.owner:return []
        self.e.run()
        people=self.e.read()['people'];out=[]
        for idx,data in self.e.db.execute('SELECT id,data FROM jobs WHERE tries<5 AND due<=? ORDER BY id',(int(time.time()),)):
            j=json.loads(data);u=j['uid']
            if u not in self.owners and u not in people and not j.get('open'):raise ValueError('Некорректный адресат')
            if j['kind'] in ('follow','report'):continue
            if j['kind']=='doc':
                if u not in self.owners:raise ValueError('Некорректный адресат файла')
                out.append((idx,'sendDocument',dict(chat_id=int(u),document=j['file'],caption=j['caption'])))
                continue
            body=dict(chat_id=int(u),link_preview_options={'is_disabled':True})
            profile=j.get('profile','')
            if u in self.owners:
                if j['kind']=='tile':
                    text,rows,entities=j['text'],j['rows'],j['entities']
                elif profile in people:
                    msg=j['text']
                    note=msg if msg.startswith('🔔 Звонок') else ''
                    text,rows,entities=self.card(people[profile],note=note)
                else:continue
            else:
                profile=''
                text=j['text'];entities=[]
                rows=[]
                for label,act in j['buttons']:
                    if act.startswith('slot:') and rows and rows[-1][0][1].startswith('slot:') and len(rows[-1])<3:rows[-1].append((label,act))
                    elif act.startswith('day:') and rows and rows[-1][0][1].startswith('day:') and len(rows[-1])<2:rows[-1].append((label,act))
                    else:rows.append([(label,act)])
                if '\n' in text and len(text.split('\n')[0])<90:
                    entities=[dict(type='bold',offset=0,length=len(text.split('\n')[0].encode('utf-16-le'))//2)]
                if text.startswith('📋 ') and '\n\nЦель\n' in text:
                    for title in ('Цель','Задача','Результат'):
                        pos=text.find('\n\n'+title+'\n')
                        if pos>=0:entities.append(dict(type='bold',offset=len(text[:pos+2].encode('utf-16-le'))//2,length=len(title)))
            body['text']=text
            if entities:body['entities']=entities
            body['reply_markup']={'inline_keyboard':self.keyboard(rows,profile)}
            out.append((idx,'sendMessage',body))
        return out

class NoRedirect(net.HTTPRedirectHandler):
    def redirect_request(self,*args):return None
class Stop(Exception): pass
class Session:
    def __init__(self,key,*,path,owner_id=None,mode="demo",bot_name=BOT,tasks=None,chatgpt=False,assistant=None):
        self.assistant=assistant
        self.pending={}
        self.workers=None
        if chatgpt:
            spec=importlib.util.spec_from_file_location('dab_review',str(REVIEW_PATH))
            self.assistant=importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self.assistant)
        self.key=key.strip()
        if not re.fullmatch(r'[0-9]{6,}:[a-zA-Z0-9_-]{20,}',self.key):
            raise StorageError("Проверьте ключ подключения.")
        self.bot_id=self.key.split(":",1)[0]
        self.client=net.build_opener(NoRedirect())
        engine=Engine(path,self.bot_id,owner_id,mode,tasks)
        try:
            self.p=Pair(engine,bot_name)
            self.offset=int(engine.meta("offset"))
            self.ready=False
            self.retries=self.conflicts=0
            self.delivered=bool(self.p.owner)
            routing=json.loads(engine.meta("routing","{}"))
            self.current={int(k):v for k,v in routing.get("messages",{}).items()}
            self.preview={int(k):v for k,v in routing.get("previews",{}).items()}
            self.watch=routing.get('watch')
            self.cleanup={}
            self.redraw=set()
        except BaseException:
            engine.close()
            raise
    def close(self):
        if self.workers:self.workers.shutdown(wait=False,cancel_futures=True)
        self.p.e.close()
    def pump_ai(self):
        engine=self.p.e
        for idx,(j,future) in list(self.pending.items()):
            if not future.done():continue
            try:
                expired = j["kind"] == "follow" and time.time() >= j["until"]
                result = future.result() if engine.ai and not expired else None
            except Exception:result=None
            engine.run('finish',dict(j,job=idx,result=result))
            del self.pending[idx]
        jobs=[(idx,json.loads(raw)) for idx,raw in engine.db.execute('SELECT id,data FROM jobs ORDER BY id')]
        for idx,j in sorted(jobs,key=lambda row:row[1]['kind']!='follow'):
            if j['kind'] not in ('follow','report'):continue
            p=engine.people.get(j['uid'],{})
            if (not engine.ai or not ai_for(p) or
                (j['kind']=='follow' and (not p.get('thinking') or time.time()>=j['until'])) or
                (j.get('part')=='work' and j['attempt']!=p['attempt'])):
                if idx in self.pending:self.pending.pop(idx)[1].cancel()
                engine.run('finish',dict(j,job=idx,result=None))
                continue
            if idx in self.pending or len(self.pending)>=2:continue
            if not self.workers:self.workers=ThreadPoolExecutor(max_workers=2)
            assistant=self.assistant
            def load(ref,label,limit):
                return assistant.attachment(net.build_opener(NoRedirect()),self.key,self.call,ref,label,limit)
            inputs=assistant.snapshot(p,j,task_body,EXTRA)
            self.pending[idx]=(j,self.workers.submit(assistant.run,inputs,load))
    def dispatch(self,ev):
        p=self.p
        cb=ev.get('callback_query') or {}
        msg=cb.get('message') or ev.get('message') or {}
        chat=msg.get('chat',{}).get('id')
        mid=msg.get('message_id')
        stale=bool(cb and (not cb.get("data","").startswith(p.prefix) or (chat in self.current and mid!=self.current[chat])))
        if cb:
            try:self.call("answerCallbackQuery",callback_query_id=cb["id"],**({"text":"Открой последнее сообщение бота."} if stale else {}))
            except OSError:pass
        handled=None
        with transaction(p.e.db):
            if not stale:
                try:
                    with transaction(p.e.db):handled=p.receive(ev)
                except (KeyError,TypeError,ValueError):
                    if p.owner and str(chat)==p.owner:p.menu()
            p.e.set_meta("offset",ev["update_id"]+1)
            p.e.set_meta("last_update",int(time.time()))
        self.offset=ev["update_id"]+1
        if handled in ("answer","command","invalid_resume") and mid and not cb:
            self.cleanup.setdefault(chat,set()).add(mid)
            if handled=="command":self.redraw.add(chat)
        return chat
    def call(self,method,**params):
        req=net.Request('https://api.telegram.org/bot'+self.key+'/'+method,data=dump(params).encode(),headers={'Content-Type':'application/json'})
        with self.client.open(req,timeout=14) as resp:
            return json.load(resp)['result']

    def remove(self,chat,mid):
        if not mid or mid==self.current.get(chat):return
        try:self.call('deleteMessage',chat_id=chat,message_id=mid)
        except OSError:pass
    def deliver(self,method,data):
        chat=data['chat_id']
        if method!='sendMessage':
            result=self.call(method,**data)
            if method=='sendDocument' and isinstance(result,dict) and result.get('message_id'):
                self.remove(chat,self.preview.get(chat))
                self.preview[chat]=result['message_id']
            return result
        if chat in self.preview:self.remove(chat,self.preview.pop(chat))
        old=self.current.get(chat)
        if old and chat not in self.redraw:
            try:
                return self.call('editMessageText',message_id=old,**data)
            except urllib.error.HTTPError as err:
                if err.code!=400:raise
                try:desc=json.load(err)['description'].lower()
                except (ValueError,KeyError):raise err
                if 'message is not modified' in desc:return
                if 'message to edit not found' not in desc and "message can't be edited" not in desc:raise err
        response=self.call('sendMessage',**data)
        if isinstance(response,dict) and response.get('message_id'):
            self.current[chat]=response['message_id']
            self.redraw.discard(chat)
            if old:self.remove(chat,old)
    def routing(self):
        return dump(dict(messages=self.current,previews=self.preview,watch=self.watch))
    def refresh_progress(self):
        # Only update the manager's currently displayed card. Never send a
        # replacement message or interrupt another screen for partial results.
        if not self.watch or not self.p.owner:return
        uid,mode,page,seen=self.watch
        p=self.p.e.people.get(uid)
        chat=int(self.p.owner)
        mid=self.current.get(chat)
        if not mid or not p or (p['stage'] not in ('work','select') and not p.get('analysis')):return
        rev=p.get('progress_rev',0)
        if seen==rev:return
        text,rows,entities=self.p.card(p,mode,page)
        try:
            self.call('editMessageText',chat_id=chat,message_id=mid,text=text,entities=entities,
                      link_preview_options={'is_disabled':True},
                      reply_markup={'inline_keyboard':self.p.keyboard(rows,uid)})
        except urllib.error.HTTPError as err:
            if err.code not in (400,403):raise
            try:unchanged='message is not modified' in json.load(err)['description'].lower()
            except (ValueError,KeyError,TypeError):unchanged=False
            if not unchanged:self.watch=None
        if self.watch:self.watch=[uid,mode,page,rev]
        with transaction(self.p.e.db):self.p.e.set_meta('routing',self.routing())
    def poll(self):
        if not self.ready:
            if not re.fullmatch(r'[0-9]{6,}:[a-zA-Z0-9_-]{20,}',self.key):
                raise Stop('Проверьте, что скопировали токен целиком.')
            me=self.call('getMe')
            if me['username'].lower()!=self.p.bot_name.lower() or str(me.get('id',self.bot_id))!=self.bot_id:
                raise Stop('Ключ принадлежит другому боту.')
            if self.call('getWebhookInfo')['url']:
                raise Stop('Бот уже подключён к серверу. Настройки не изменены.')
            self.ready=True
        # Telegram may assign a new random update_id after a week of silence.
        since=int(self.p.e.meta("last_update","0"))
        if since and time.time()-since>=7*86400:self.offset=0
        batch=self.call('getUpdates',offset=self.offset,timeout=3 if self.offset else 1,allowed_updates=['message','callback_query'])
        p=self.p

        p.e.ai=bool(self.assistant and self.assistant.enabled())
        participants=set()
        for ev in batch:
            if ev["update_id"]<self.offset:continue
            chat=self.dispatch(ev)
            if chat:participants.add(chat)
        if self.assistant or self.pending:
            p.e.run()
            self.pump_ai()
        else:
            # Resume unfinished forms even on a host with AI disabled.
            for idx,raw in p.e.db.execute('SELECT id,data FROM jobs').fetchall():
                j=json.loads(raw)
                if j['kind'] in ('follow','report'):p.e.run('finish',dict(j,job=idx,result=None))
        jobs=p.messages()
        latest={}
        priority=set()
        for i,method,params in jobs:
            if method!='sendMessage':continue
            chat=params['chat_id']
            if str(chat)==p.owner:
                j=json.loads(p.e.db.execute('SELECT data FROM jobs WHERE id=?',(i,)).fetchone()[0])
                if j.get('panel'):priority.add(chat)
                elif chat in priority:continue
            latest[chat]=i
        for i,method,params in jobs:
            chat=params['chat_id']
            if method=='sendMessage' and i!=latest[chat]:
                p.ack(i);continue
            if method=='sendMessage' and str(chat)==p.owner:
                j=json.loads(p.e.db.execute('SELECT data FROM jobs WHERE id=?',(i,)).fetchone()[0])
                if j.get('panel'):self.redraw.add(chat)
            if method=='sendMessage' and str(chat)!=p.owner and chat not in participants:
                item=json.loads(p.e.db.execute('SELECT data FROM jobs WHERE id=?',(i,)).fetchone()[0])
                if not item.get('refresh_intro'):self.redraw.add(chat)
            try:self.deliver(method,params)
            except urllib.error.HTTPError as e:
                if e.code in (401,409,429):raise
                p.ack(i,False)
                continue
            if method=='sendMessage' and str(chat)==p.owner:
                self.watch=j.get('watch')
                person=p.e.people.get(j.get('profile'))
                if j.get('panel') and person and (person['stage'] in ('select','work') or person.get('analysis')):
                    self.watch=[person['uid'],'home',0,person.get('progress_rev',0)]
            p.ack(i,routing=self.routing())
            if method=='sendMessage':
                for mid in self.cleanup.pop(chat,()):self.remove(chat,mid)
            if str(chat)==p.owner:self.delivered=True
        if p.owner:self.refresh_progress()
        self.retries=0
        if not p.owner:return 'login|'+p.owner_code
        if not self.delivered:return 'wait|Жду доставки сообщения руководителю…'
        if not p.candidate:return 'admin|Руководитель подключён. В Telegram откройте «Ссылка для кандидатов».'
        return 'pair|Откройте чат с ботом. Команда /menu возвращает в меню руководителя.'
    def tick(self):
        try:return self.poll()
        except Stop as e:return 'error|'+str(e)
        except urllib.error.HTTPError as e:
            if e.code in (401,404):return 'error|Telegram отклонил ключ. Нужен последний токен из BotFather.'
            if e.code==409:
                self.conflicts+=1
                if self.conflicts>2:return 'error|Бот уже запущен в другом приложении.'
                time.sleep(2)
                return 'wait|Восстанавливаю подключение…'
            if e.code==429:
                try:delay=int(json.load(e)['parameters']['retry_after'])
                except Exception:delay=15
                time.sleep(max(1,min(120,delay)))
                return 'wait|Повторное подключение к Telegram…'
        except (OSError,ValueError,KeyError):pass
        self.retries+=1
        if self.retries>3 and not self.ready:return 'error|Нет соединения с Telegram. Проверьте доступ к сети.'
        time.sleep(min(8,2*self.retries))
        return 'wait|Нет связи с Telegram. Повторяю попытку…'
session=None
storage_error=None
def connect(key):
    global session,storage_error
    if session:session.close()
    session=None
    storage_error=None
    try:
        folder=Path.home()/"Library"/"Application Support"/"DAB Talent"
        session=Session(key,path=folder/"demo.sqlite3",chatgpt=True)
    except StorageError as e:storage_error=str(e)
    except (OSError,sqlite3.Error,ValueError):storage_error="База недоступна. Проверьте права и свободное место."
    return 'ok'
def tick():
    global session
    if session is None:return 'error|'+(storage_error or 'Не удалось открыть базу.')
    try:result=session.tick()
    except sqlite3.Error:result='error|Ошибка сохранения базы. Проверьте диск и резервную копию.'
    if result.startswith('error|'):
        session.close()
        session=None
    return result
def check_local():
    import locale
    old=locale.setlocale(locale.LC_ALL)
    try:
        locale.setlocale(locale.LC_ALL,'C')
        stamp=int(dt.datetime(2026,12,30,14,30,tzinfo=MSK).timestamp())
        assert deadline({"end":stamp})=="\n\n⏳ Срок сдачи — 30 декабря, 14:30 МСК"
        assert fmt(stamp)=="30.12 в 14:30 МСК"
        assert PROPOSE.format(when=when(stamp)).endswith("30 декабря в 14:30 МСК?")
        assert span(stamp)=="14:30–15:00 МСК"
    finally:
        locale.setlocale(locale.LC_ALL,old)
    import tempfile
    temp=tempfile.TemporaryDirectory()
    file=Path(temp.name)/'selftest.sqlite3'
    fake='111111:'+'a'*35
    s=Session(fake,path=file,chatgpt=True)
    updates=[]
    sent=[]
    def mock(method,**body):
        if method=='getMe':return dict(username=BOT)
        if method=='getWebhookInfo':return dict(url='')
        if method=='getUpdates':
            v=updates[:];updates.clear();return v
        sent.append(body['chat_id'])
    def send(uid,user,code):
        updates.append(dict(update_id=s.offset+1,message={'from':dict(id=uid,username=user),'chat':dict(id=uid,type='private'),'text':'/start '+code}))
    s.call=mock
    assert s.tick().startswith('login|')
    send(99,'other',s.p.owner_code)
    assert s.tick().startswith('login|') and not sent
    send(1,ADMIN_NAME,s.p.owner_code)
    assert s.tick().startswith('admin|') and sent==[1]
    send(2,'applicant',s.p.e.read()['invite'])
    assert s.tick().startswith('pair|') and 2 in sent
    assert s.p.owner=='1' and s.p.candidate=='2'
    original=s.p.e.read()
    prefix=s.p.prefix
    s.close()
    reopened=Session(fake,path=file)
    try:
        assert reopened.p.owner=='1'
        assert reopened.p.e.read()==original
        assert reopened.p.prefix==prefix
        assert reopened.p.candidate=='2'
    finally:
        reopened.close()
        temp.cleanup()
    return 'ok'
