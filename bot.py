import json
import logging
import uuid
from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup,
    ReplyKeyboardMarkup, BotCommand
)
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler,
    MessageHandler, filters, ContextTypes, ConversationHandler
)

# === НАСТРОЙКИ ===
BOT_TOKEN = "9071473369:AAGlLqnGJ0nbKo2MkFcHHS5d6w3kzBJ5jSE"
TIMEZONE = "Europe/Moscow"
SEND_HOUR, SEND_MINUTE = 6, 40
REMIND_HOUR, REMIND_MINUTE = 18, 0
LATITUDE, LONGITUDE = 57.6261, 39.8845

USERS_FILE = Path("users.json")
EVENTS_FILE = Path("events.json")
HW_FILE = Path("homework.json")

MENU_BUTTONS = ("Расписание сегодня", "Расписание завтра", "ДЗ", "События", "Помощь")

SCHEDULE = {
    0: ["Разг. о важн", "Химия", "География", "Литература", "Немецк. яз", "Труд", "Англ. язык", "Нем. яз"],
    1: ["Алгебра", "Англ. яз", "Физика", "Русский яз", "Русский яз", "Немецк. яз", "ОБЗР"],
    2: ["Химия", "Геометр", "Литература", "Литература", "Физ-ра", "Физ-ра", "Русский"],
    3: ["Клас. час", "Физика", "Немецк. яз", "Геометр", "Информ", "Немецк. яз"],
    4: ["Алгебра", "Алгебра", "История", "Биология", "Нем. язык", "Вероятн", "Профмин", "Основ пр"],
    5: ["История", "Биология", "География", "Обществоз"],
    6: [],
}
DAYS = ["Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье"]

WEATHER_CODES = {
    0: "Ясно", 1: "Преимущественно ясно", 2: "Переменная облачность", 3: "Пасмурно",
    45: "Туман", 48: "Туман с изморозью",
    51: "Слабая морось", 53: "Умеренная морось", 55: "Сильная морось",
    56: "Ледяная морось", 57: "Сильная ледяная морось",
    61: "Слабый дождь", 63: "Умеренный дождь", 65: "Сильный дождь",
    66: "Ледяной дождь", 67: "Сильный ледяной дождь",
    71: "Слабый снег", 73: "Умеренный снег", 75: "Сильный снег", 77: "Снежная крупа",
    80: "Слабый ливень", 81: "Умеренный ливень", 82: "Сильный ливень",
    85: "Слабый снегопад", 86: "Сильный снегопад",
    95: "Гроза", 96: "Гроза с градом", 99: "Сильная гроза с градом",
}

WAIT_EVENT_TITLE, WAIT_EVENT_DATE, WAIT_HW_SUBJECT, WAIT_HW_TEXT = range(4)

# Базовые команды — с фиксированными именами (общепринятые)
BOT_BASE_COMMANDS = [
    ("start", "Расписание на сегодня + меню"),
    ("today", "Расписание на сегодня"),
    ("menu", "Показать меню (кнопки внизу)"),
    ("hw", "Добавить ДЗ — покажет список предметов"),
    ("show", "Показать ДЗ по предметам"),
    ("commands", "Список всех команд"),
    ("help", "Справка"),
    ("cancel", "Отменить добавление"),
]

logging.basicConfig(format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO)


def now_local() -> datetime:
    return datetime.now(ZoneInfo(TIMEZONE))


def load_data(path: Path, default):
    if path.exists():
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return default
    return default


def save_data(path: Path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def get_users() -> list:
    return load_data(USERS_FILE, [])


def register_user(chat_id: int):
    users = get_users()
    if chat_id not in users:
        users.append(chat_id)
        save_data(USERS_FILE, users)


def all_subjects() -> list:
    s = set()
    for lessons in SCHEDULE.values():
        s.update(lessons)
    return sorted(s)


def subject_index_map() -> dict:
    """idx → subject. Единая нумерация для всех предметных команд (/hwN, /showN)."""
    return {idx: subj for idx, subj in enumerate(all_subjects(), start=1)}


def next_lesson_after(subject: str, from_date):
    for i in range(1, 8):
        d = from_date + timedelta(days=i)
        if subject in SCHEDULE.get(d.weekday(), []):
            return d
    return None


def migrate_hw():
    hw = load_data(HW_FILE, [])
    changed = False
    for h in hw:
        if "added_date" not in h:
            h["added_date"] = h.get("for_date") or now_local().date().isoformat()
            changed = True
        if "for_date" in h:
            h.pop("for_date")
            changed = True
    if changed:
        save_data(HW_FILE, hw)


def cleanup():
    today = now_local().date()

    events = load_data(EVENTS_FILE, [])
    events = [e for e in events
              if datetime.strptime(e["date"], "%Y-%m-%d").date() >= today]
    save_data(EVENTS_FILE, events)

    hw = load_data(HW_FILE, [])
    new_hw = []
    for h in hw:
        added_str = h.get("added_date")
        if not added_str:
            continue
        added = datetime.strptime(added_str, "%Y-%m-%d").date()
        next_l = next_lesson_after(h["subject"], added)
        if next_l is None or today < next_l:
            new_hw.append(h)
    save_data(HW_FILE, new_hw)


def get_weather() -> str:
    url = (
        "https://api.open-meteo.com/v1/forecast"
        f"?latitude={LATITUDE}&longitude={LONGITUDE}"
        "&daily=temperature_2m_max,temperature_2m_min,weather_code"
        "&timezone=Europe/Moscow&forecast_days=1"
    )
    try:
        resp = requests.get(url, timeout=10)
        resp.raise_for_status()
        data = resp.json()["daily"]
        t_max = data["temperature_2m_max"][0]
        t_min = data["temperature_2m_min"][0]
        code = data["weather_code"][0]
        desc = WEATHER_CODES.get(code, f"Код {code}")
        return f"Погода в Ярославле: {desc}, от {t_min}°C до {t_max}°C"
    except Exception as e:
        logging.warning("Погода: %s", e)
        return "Погода в Ярославле: данные временно недоступны"


def build_schedule_text(now: datetime) -> str:
    weekday = now.weekday()
    lines = [
        f"Дата: {now.strftime('%d.%m.%Y')}",
        f"День недели: {DAYS[weekday]}",
        "Расписание:",
    ]
    lessons = SCHEDULE.get(weekday, [])
    if not lessons:
        lines.append("Выходной")
    else:
        for i, subject in enumerate(lessons, start=1):
            lines.append(f"{i}. {subject}")
    return "\n".join(lines)


def hw_for_schedule_day(chat_id: int, day):
    subjects_day = SCHEDULE.get(day.weekday(), [])
    hw = load_data(HW_FILE, [])
    return [h for h in hw
            if h.get("chat_id") == chat_id and h.get("subject") in subjects_day]


def hw_for_subject(chat_id: int, subject: str):
    hw = load_data(HW_FILE, [])
    return [h for h in hw
            if h.get("chat_id") == chat_id and h.get("subject") == subject]


def events_for_user(chat_id: int):
    return [e for e in load_data(EVENTS_FILE, []) if e.get("chat_id") == chat_id]


def format_hw_list(hw_list, header: str):
    if not hw_list:
        return None
    lines = [header]
    for h in hw_list:
        lines.append(f"- {h['subject']}: {h['text']}")
    return "\n".join(lines)


def build_morning_message(chat_id: int, now: datetime, weather_text: str = None) -> str:
    if weather_text is None:
        weather_text = get_weather()
    parts = [build_schedule_text(now)]
    hw_today = format_hw_list(hw_for_schedule_day(chat_id, now.date()), "ДЗ на сегодня:")
    if hw_today:
        parts.append(hw_today)
    parts.append(weather_text)
    return "\n\n".join(parts)


# === КЛАВИАТУРЫ ===

def main_reply_keyboard() -> ReplyKeyboardMarkup:
    kb = [
        ["Расписание сегодня", "Расписание завтра"],
        ["ДЗ", "События"],
        ["Помощь"],
    ]
    return ReplyKeyboardMarkup(kb, resize_keyboard=True)


def hw_menu_keyboard() -> InlineKeyboardMarkup:
    kb = [
        [InlineKeyboardButton("ДЗ на сегодня", callback_data="hw_today"),
         InlineKeyboardButton("ДЗ на завтра", callback_data="hw_tomorrow")],
        [InlineKeyboardButton("Все ДЗ", callback_data="hw_all"),
         InlineKeyboardButton("Добавить ДЗ", callback_data="hw_add")],
        [InlineKeyboardButton("Отметить выполненным", callback_data="hw_done_menu")],
    ]
    return InlineKeyboardMarkup(kb)


def events_menu_keyboard() -> InlineKeyboardMarkup:
    kb = [
        [InlineKeyboardButton("Добавить событие", callback_data="event_add"),
         InlineKeyboardButton("Мои события", callback_data="event_list")],
    ]
    return InlineKeyboardMarkup(kb)


def subjects_keyboard(action: str = "hw_subj") -> InlineKeyboardMarkup:
    """action: hw_subj — добавление, show_subj — показ."""
    subjects = all_subjects()
    kb = [[InlineKeyboardButton(s, callback_data=f"{action}:{s}")] for s in subjects]
    kb.append([InlineKeyboardButton("Отмена", callback_data="cancel_conv")])
    return InlineKeyboardMarkup(kb)


# === ПЛАНОВЫЕ ЗАДАЧИ ===

async def send_morning(context: ContextTypes.DEFAULT_TYPE):
    now = now_local()
    weather_text = get_weather()
    users = get_users()
    logging.info("Утренняя отправка для %d пользователей", len(users))
    for chat_id in users:
        try:
            text = build_morning_message(chat_id, now, weather_text)
            await context.bot.send_message(chat_id=chat_id, text=text)
        except Exception as e:
            logging.warning("Не отправилось %s: %s", chat_id, e)


async def remind_events(context: ContextTypes.DEFAULT_TYPE):
    tomorrow = now_local().date() + timedelta(days=1)
    events = load_data(EVENTS_FILE, [])
    for chat_id in get_users():
        upcoming = [e for e in events
                    if e.get("chat_id") == chat_id and e.get("date") == tomorrow.isoformat()]
        if not upcoming:
            continue
        lines = [f"Напоминание: завтра ({tomorrow.strftime('%d.%m')}) событие"]
        for e in upcoming:
            lines.append(f"- {e['title']}")
        try:
            await context.bot.send_message(chat_id=chat_id, text="\n".join(lines))
        except Exception as e:
            logging.warning("Не отправилось %s: %s", chat_id, e)


async def cleanup_job(context: ContextTypes.DEFAULT_TYPE):
    cleanup()


async def refresh_commands_job(context: ContextTypes.DEFAULT_TYPE):
    """Периодически обновляем список команд в Telegram на случай, если что-то поменялось."""
    try:
        await context.bot.set_my_commands(build_bot_commands())
    except Exception as e:
        logging.warning("set_my_commands: %s", e)


# === MIDDLEWARE РЕГИСТРАЦИИ ===

async def register_only(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat:
        register_user(update.effective_chat.id)


# === REPLY-КНОПКИ И КОМАНДЫ ===

async def msg_sched_today(update: Update, context: ContextTypes.DEFAULT_TYPE):
    register_user(update.effective_chat.id)
    await update.message.reply_text(build_schedule_text(now_local()))


async def msg_sched_tomorrow(update: Update, context: ContextTypes.DEFAULT_TYPE):
    register_user(update.effective_chat.id)
    await update.message.reply_text(build_schedule_text(now_local() + timedelta(days=1)))


async def msg_hw_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    register_user(update.effective_chat.id)
    await update.message.reply_text("Меню ДЗ:", reply_markup=hw_menu_keyboard())


async def msg_events_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    register_user(update.effective_chat.id)
    await update.message.reply_text("Меню событий:", reply_markup=events_menu_keyboard())


async def msg_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    register_user(update.effective_chat.id)
    text = (
        "Кнопки внизу:\n"
        "- Расписание сегодня / завтра — школьное расписание (общее)\n"
        "- ДЗ — меню домашних заданий (у каждого свои)\n"
        "- События — меню событий (у каждого свои, напоминание накануне в 18:00)\n"
        "- Помощь — эта справка\n\n"
        "Команды (набери / в строке ввода — увидишь все с описаниями):\n"
        "Базовые: /start, /today, /menu, /hw, /show, /commands, /help, /cancel\n"
        "Предметные (генерируются автоматически, единая нумерация):\n"
        "  /hwN — добавить ДЗ по предмету N\n"
        "  /showN — показать ДЗ по предмету N\n"
        "Например, /hw2 — добавить ДЗ по Химии, /show2 — показать ДЗ по Химии.\n\n"
        "Если предметы в SCHEDULE изменятся — нумерация пересчитается, "
        "и подсказки в строке ввода обновятся автоматически.\n\n"
        "Утром в 06:40 приходит расписание, ДЗ на день и погода."
    )
    await update.message.reply_text(text)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    register_user(chat_id)
    await update.message.reply_text(build_morning_message(chat_id, now_local()))
    await update.message.reply_text("Меню:", reply_markup=main_reply_keyboard())


async def cmd_today(update: Update, context: ContextTypes.DEFAULT_TYPE):
    register_user(update.effective_chat.id)
    await update.message.reply_text(build_schedule_text(now_local()))


async def cmd_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    register_user(update.effective_chat.id)
    await update.message.reply_text("Меню:", reply_markup=main_reply_keyboard())


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await msg_help(update, context)


async def cmd_commands(update: Update, context: ContextTypes.DEFAULT_TYPE):
    register_user(update.effective_chat.id)
    lines = ["Все команды:"]
    for name, desc in BOT_BASE_COMMANDS:
        lines.append(f"/{name} — {desc}")
    lines.append("")
    lines.append("Команды по предметам (одна нумерация для /hwN и /showN):")
    for idx, subj in subject_index_map().items():
        lines.append(f"/hw{idx} — добавить ДЗ: {subj}")
        lines.append(f"/show{idx} — показать ДЗ: {subj}")
    lines.append("")
    lines.append("Все эти команды видны в подсказке при наборе / в строке ввода.")
    await update.message.reply_text("\n".join(lines))


# === INLINE CALLBACKS ===

async def cb_hw_today(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    chat_id = update.effective_chat.id
    register_user(chat_id)
    today = now_local().date()
    hw_list = hw_for_schedule_day(chat_id, today)
    text = format_hw_list(hw_list, f"ДЗ на сегодня ({today.strftime('%d.%m')}):")
    await q.message.reply_text(text or f"ДЗ на сегодня ({today.strftime('%d.%m')}) нет")


async def cb_hw_tomorrow(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    chat_id = update.effective_chat.id
    register_user(chat_id)
    tomorrow = now_local().date() + timedelta(days=1)
    hw_list = hw_for_schedule_day(chat_id, tomorrow)
    text = format_hw_list(hw_list, f"ДЗ на завтра ({tomorrow.strftime('%d.%m')}):")
    await q.message.reply_text(text or f"ДЗ на завтра ({tomorrow.strftime('%d.%m')}) нет")


async def cb_hw_all(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    chat_id = update.effective_chat.id
    register_user(chat_id)
    hw = [h for h in load_data(HW_FILE, []) if h.get("chat_id") == chat_id]
    if not hw:
        await q.message.reply_text("ДЗ нет")
        return
    by_subject = {}
    for h in hw:
        by_subject.setdefault(h["subject"], []).append(h["text"])
    lines = ["Все ДЗ:"]
    for subj in sorted(by_subject):
        lines.append(f"{subj}:")
        for t in by_subject[subj]:
            lines.append(f"  - {t}")
    await q.message.reply_text("\n".join(lines))


async def cb_hw_done_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    chat_id = update.effective_chat.id
    register_user(chat_id)
    hw = [h for h in load_data(HW_FILE, []) if h.get("chat_id") == chat_id]
    if not hw:
        await q.message.reply_text("ДЗ нет — отмечать нечего")
        return
    kb = []
    for h in hw:
        label = f"{h['subject']}: {h['text'][:30]}"
        kb.append([InlineKeyboardButton(label, callback_data=f"hw_done:{h['id']}")])
    await q.message.reply_text("Выбери выполненное ДЗ:", reply_markup=InlineKeyboardMarkup(kb))


async def cb_hw_done(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    chat_id = update.effective_chat.id
    hw_id = q.data.replace("hw_done:", "")
    hw = load_data(HW_FILE, [])
    found = None
    new_hw = []
    for h in hw:
        if h["id"] == hw_id and h.get("chat_id") == chat_id:
            found = h
        else:
            new_hw.append(h)
    if found:
        save_data(HW_FILE, new_hw)
        await q.message.reply_text(f"Отмечено выполненным: {found['subject']} — {found['text']}")
    else:
        await q.message.reply_text("Не найдено (уже удалено)")


async def cb_event_list(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    chat_id = update.effective_chat.id
    register_user(chat_id)
    events = events_for_user(chat_id)
    if not events:
        await q.message.reply_text("Событий нет")
        return
    events.sort(key=lambda e: e["date"])
    today = now_local().date()
    lines = ["Мои события:"]
    for e in events:
        d = datetime.strptime(e["date"], "%Y-%m-%d").date()
        days = (d - today).days
        when = "сегодня" if days == 0 else ("завтра" if days == 1 else f"через {days} дн.")
        lines.append(f"- {d.strftime('%d.%m.%Y')} ({when}): {e['title']}")
    await q.message.reply_text("\n".join(lines))


# === ПОКАЗ ДЗ ПО ПРЕДМЕТУ (через /showN и /show) ===

def format_subject_hw(chat_id: int, subject: str) -> str:
    hw_list = hw_for_subject(chat_id, subject)
    if not hw_list:
        return f"ДЗ по предмету «{subject}»: нет"
    lines = [f"ДЗ по предмету «{subject}»:"]
    for h in hw_list:
        lines.append(f"- {h['text']}")
    return "\n".join(lines)


async def cb_show_subject(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    register_user(update.effective_chat.id)
    subject = q.data.replace("show_subj:", "")
    await q.message.reply_text(format_subject_hw(update.effective_chat.id, subject))


async def cmd_show(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """ /show — покажет список предметов кнопками, /show <предмет> — сразу покажет ДЗ."""
    register_user(update.effective_chat.id)
    args = context.args or []
    chat_id = update.effective_chat.id
    if args:
        subject = " ".join(args).strip()
        if subject in all_subjects():
            await update.message.reply_text(format_subject_hw(chat_id, subject))
            return
        await update.message.reply_text(
            f"Предмет «{subject}» не найден.\n"
            f"Доступные: {', '.join(all_subjects())}"
        )
    await update.message.reply_text(
        "Показать ДЗ по предмету. Кликни кнопку или набери / в строке ввода "
        "(там будут /show1, /show2, ... напротив каждого предмета):",
        reply_markup=subjects_keyboard(action="show_subj")
    )


def make_show_shortcut(subject: str):
    """Фабрика обработчика /showN — показать ДЗ по предмету N."""
    async def handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
        register_user(update.effective_chat.id)
        await update.message.reply_text(format_subject_hw(update.effective_chat.id, subject))
    return handler


# === ДОБАВЛЕНИЕ СОБЫТИЯ ===

async def event_add_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    register_user(update.effective_chat.id)
    await q.message.reply_text("Введи название события (или /cancel для отмены):")
    return WAIT_EVENT_TITLE


async def event_add_title(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["event_title"] = update.message.text.strip()
    await update.message.reply_text("Теперь дату в формате ГГГГ-ММ-ДД (например 2026-03-15):")
    return WAIT_EVENT_DATE


async def event_add_date(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    try:
        d = datetime.strptime(text, "%Y-%m-%d").date()
        if d < now_local().date():
            await update.message.reply_text("Эта дата уже прошла. Введи будущую:")
            return WAIT_EVENT_DATE
    except ValueError:
        await update.message.reply_text("Неверный формат. Введи ГГГГ-ММ-ДД:")
        return WAIT_EVENT_DATE

    chat_id = update.effective_chat.id
    events = load_data(EVENTS_FILE, [])
    events.append({"chat_id": chat_id, "title": context.user_data["event_title"], "date": d.isoformat()})
    save_data(EVENTS_FILE, events)
    await update.message.reply_text(
        f"Событие добавлено: {d.strftime('%d.%m.%Y')} — {context.user_data['event_title']}"
    )
    context.user_data.pop("event_title", None)
    return ConversationHandler.END


# === ДОБАВЛЕНИЕ ДЗ ===

async def hw_add_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    register_user(update.effective_chat.id)
    await q.message.reply_text(
        "Выбери предмет из списка:",
        reply_markup=subjects_keyboard(action="hw_subj")
    )
    return WAIT_HW_SUBJECT


async def cmd_hw(update: Update, context: ContextTypes.DEFAULT_TYPE):
    register_user(update.effective_chat.id)
    args = context.args or []
    if args:
        subject = " ".join(args).strip()
        subjects = all_subjects()
        if subject in subjects:
            context.user_data["hw_subject"] = subject
            await update.message.reply_text(f"Предмет: {subject}\nНапиши задание:")
            return WAIT_HW_TEXT
        await update.message.reply_text(
            f"Предмет «{subject}» не найден.\n"
            f"Доступные предметы: {', '.join(subjects)}"
        )
        await update.message.reply_text(
            "Или выбери кнопкой:", reply_markup=subjects_keyboard(action="hw_subj")
        )
        return WAIT_HW_SUBJECT
    await update.message.reply_text(
        "Добавление ДЗ. Выбери предмет кнопкой или набери в строке ввода / — "
        "там будут команды /hw1, /hw2, ... напротив каждого предмета.",
        reply_markup=subjects_keyboard(action="hw_subj")
    )
    return WAIT_HW_SUBJECT


def make_hw_shortcut(subject: str):
    """Фабрика обработчика /hwN → сразу к вводу задания."""
    async def handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
        register_user(update.effective_chat.id)
        context.user_data["hw_subject"] = subject
        await update.message.reply_text(f"Предмет: {subject}\nНапиши задание:")
        return WAIT_HW_TEXT
    return handler


async def hw_subject_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    register_user(update.effective_chat.id)
    subject = q.data.replace("hw_subj:", "")
    context.user_data["hw_subject"] = subject
    await q.message.reply_text(f"Предмет: {subject}\nНапиши задание:")
    return WAIT_HW_TEXT


async def hw_text_received(update: Update, context: ContextTypes.DEFAULT_TYPE):
    subject = context.user_data.get("hw_subject")
    if not subject:
        await update.message.reply_text("Что-то пошло не так. Начни заново: /hw")
        return ConversationHandler.END
    text = update.message.text.strip()
    chat_id = update.effective_chat.id
    hw = load_data(HW_FILE, [])
    hw.append({
        "id": str(uuid.uuid4()),
        "chat_id": chat_id,
        "subject": subject,
        "text": text,
        "added_date": now_local().date().isoformat(),
    })
    save_data(HW_FILE, hw)
    next_l = next_lesson_after(subject, now_local().date())
    extra = f"\nБудет автоматически удалено: {next_l.strftime('%d.%m.%Y')} (день следующего урока)" if next_l else ""
    await update.message.reply_text(f"ДЗ добавлено:\n{subject}: {text}{extra}")
    context.user_data.pop("hw_subject", None)
    return ConversationHandler.END


# === ОТМЕНА И FALLBACK ===

async def cancel_conv(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Отменено.")
    context.user_data.clear()
    return ConversationHandler.END


async def cancel_conv_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    await q.message.delete()
    context.user_data.clear()
    return ConversationHandler.END


async def menu_button_fallback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    text = update.message.text
    if text == "Расписание сегодня":
        await msg_sched_today(update, context)
    elif text == "Расписание завтра":
        await msg_sched_tomorrow(update, context)
    elif text == "ДЗ":
        await msg_hw_menu(update, context)
    elif text == "События":
        await msg_events_menu(update, context)
    elif text == "Помощь":
        await msg_help(update, context)
    return ConversationHandler.END


# === КОМАНДЫ ДЛЯ РЕГИСТРАЦИИ В TELEGRAM ===

def build_bot_commands() -> list:
    cmds = [BotCommand(c, d) for c, d in BOT_BASE_COMMANDS]
    for idx, subj in subject_index_map().items():
        cmds.append(BotCommand(f"hw{idx}", f"Добавить ДЗ: {subj}"))
        cmds.append(BotCommand(f"show{idx}", f"Показать ДЗ: {subj}"))
    return cmds


async def post_init(app: Application):
    cmds = build_bot_commands()
    await app.bot.set_my_commands(cmds)
    logging.info("Зарегистрировано команд в Telegram: %d", len(cmds))


# === MAIN ===

def main():
    migrate_hw()
    cleanup()

    app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()

    # Middleware регистрации
    app.add_handler(MessageHandler(filters.ALL, register_only), group=-1)
    app.add_handler(CallbackQueryHandler(register_only), group=-1)

    menu_filter = filters.Text(MENU_BUTTONS)
    not_menu_text = filters.TEXT & ~filters.COMMAND & ~menu_filter

    subject_map = subject_index_map()

    hw_shortcuts = [CommandHandler(f"hw{idx}", make_hw_shortcut(subj))
                    for idx, subj in subject_map.items()]
    show_shortcuts = [CommandHandler(f"show{idx}", make_show_shortcut(subj))
                      for idx, subj in subject_map.items()]

    event_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(event_add_start, pattern="^event_add$")],
        states={
            WAIT_EVENT_TITLE: [MessageHandler(not_menu_text, event_add_title)],
            WAIT_EVENT_DATE: [MessageHandler(not_menu_text, event_add_date)],
        },
        fallbacks=[
            CommandHandler("cancel", cancel_conv),
            CommandHandler("start", cmd_start),
            MessageHandler(menu_filter, menu_button_fallback),
        ],
    )

    hw_conv = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(hw_add_start, pattern="^hw_add$"),
            CommandHandler("hw", cmd_hw),
            *hw_shortcuts,
        ],
        states={
            WAIT_HW_SUBJECT: [
                CallbackQueryHandler(hw_subject_chosen, pattern="^hw_subj:"),
                CallbackQueryHandler(cancel_conv_cb, pattern="^cancel_conv$"),
                *hw_shortcuts,
            ],
            WAIT_HW_TEXT: [
                MessageHandler(not_menu_text, hw_text_received),
                *hw_shortcuts,
            ],
        },
        fallbacks=[
            CommandHandler("cancel", cancel_conv),
            CommandHandler("start", cmd_start),
            MessageHandler(menu_filter, menu_button_fallback),
        ],
    )

    app.add_handler(event_conv)
    app.add_handler(hw_conv)

    # Базовые команды
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("today", cmd_today))
    app.add_handler(CommandHandler("menu", cmd_menu))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("commands", cmd_commands))
    app.add_handler(CommandHandler("show", cmd_show))

    # Предметные команды /showN (вне диалога)
    for h in show_shortcuts:
        app.add_handler(h)

    # Reply-кнопки
    app.add_handler(MessageHandler(filters.Text("Расписание сегодня"), msg_sched_today))
    app.add_handler(MessageHandler(filters.Text("Расписание завтра"), msg_sched_tomorrow))
    app.add_handler(MessageHandler(filters.Text("ДЗ"), msg_hw_menu))
    app.add_handler(MessageHandler(filters.Text("События"), msg_events_menu))
    app.add_handler(MessageHandler(filters.Text("Помощь"), msg_help))

    # Inline-кнопки
    app.add_handler(CallbackQueryHandler(cb_hw_today, pattern="^hw_today$"))
    app.add_handler(CallbackQueryHandler(cb_hw_tomorrow, pattern="^hw_tomorrow$"))
    app.add_handler(CallbackQueryHandler(cb_hw_all, pattern="^hw_all$"))
    app.add_handler(CallbackQueryHandler(cb_hw_done_menu, pattern="^hw_done_menu$"))
    app.add_handler(CallbackQueryHandler(cb_hw_done, pattern="^hw_done:"))
    app.add_handler(CallbackQueryHandler(cb_event_list, pattern="^event_list$"))
    app.add_handler(CallbackQueryHandler(cb_show_subject, pattern="^show_subj:"))

    tz = ZoneInfo(TIMEZONE)
    app.job_queue.run_daily(send_morning, time=time(SEND_HOUR, SEND_MINUTE, tzinfo=tz))
    app.job_queue.run_daily(remind_events, time=time(REMIND_HOUR, REMIND_MINUTE, tzinfo=tz))
    app.job_queue.run_daily(cleanup_job, time=time(0, 1, tzinfo=tz))
    # Периодическое обновление команд (раз в 6 часов)
    app.job_queue.run_repeating(refresh_commands_job, interval=6 * 3600, first=60)

    app.run_polling()


if __name__ == "__main__":
    main()