"""
StudyFlow AI — Telegram study tutor
Python 3.11+
Install: pip install -U aiogram aiosqlite aiohttp apscheduler python-dotenv
Run: python bot.py

Required .env:
BOT_TOKEN=your_telegram_bot_token

Optional AI configuration (OpenAI-compatible chat completions API):
AI_API_URL=https://api.openai.com/v1/chat/completions
AI_API_KEY=your_api_key
AI_MODEL=your-model-name

Without AI settings, the bot still runs, saves progress, and offers a small demo lesson.
Keep your bot token and AI key private. Never send them to anyone.
"""

import asyncio
import base64
import json
import os
import random
from datetime import datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

import aiohttp
import aiosqlite
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
AI_API_URL = os.getenv("AI_API_URL", "").strip()
AI_API_KEY = os.getenv("AI_API_KEY", "").strip()
AI_MODEL = os.getenv("AI_MODEL", "").strip()
AI_TRANSCRIBE_URL = os.getenv("AI_TRANSCRIBE_URL", "").strip()
AI_AUDIO_MODEL = os.getenv("AI_AUDIO_MODEL", "whisper-1").strip()
DB_PATH = os.getenv("DB_PATH", "studyflow.db")

if not BOT_TOKEN:
    raise RuntimeError("Add BOT_TOKEN to your .env file.")

bot = Bot(BOT_TOKEN)
dp = Dispatcher()
scheduler = AsyncIOScheduler(timezone="Europe/Moscow")

SUBJECTS = [
    "Математика", "Русский язык", "Литература", "Английский язык",
    "История", "Обществознание", "Биология", "География",
    "Физика", "Химия", "Информатика", "Китайский язык",
]
LEVELS = ["Новичок", "Средний", "Уверенный", "Продвинутый"]
CLASSES = [str(x) for x in range(1, 12)]


class Setup(StatesGroup):
    choosing_class = State()
    choosing_subject = State()
    choosing_level = State()
    entering_topic = State()
    asking_question = State()
    entering_answer = State()
    setting_time = State()
    entering_material = State()
    uploading_material = State()
    speaking_answer = State()


class Demo:
    @staticmethod
    def lesson(topic, subject, grade, level):
        return (
            f"📘 **Разберём тему: {topic}**\n\n"
            f"Предмет: {subject} · Класс: {grade} · Уровень: {level}\n\n"
            "Пока AI-подключение не настроено, это демонстрационный режим. "
            "Добавь AI_API_URL, AI_API_KEY и AI_MODEL в файл .env, чтобы получать "
            "персональные объяснения по любым темам.\n\n"
            "Как будет выглядеть урок:\n"
            "1. Простое объяснение без сложных терминов.\n"
            "2. Разбор одного-двух примеров.\n"
            "3. Короткое резюме.\n"
            "4. Проверочное задание."
        )

    @staticmethod
    def quiz(topic, subject, grade, level):
        return {
            "question": f"Что ты уже знаешь о теме «{topic}»?",
            "options": ["Пока ничего", "Знаю основы", "Могу объяснить", "Хорошо разбираюсь"],
            "correct": 1,
            "explanation": "Это демонстрационный вопрос. Подключи AI, чтобы получать полноценные задания по теме."
        }


async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            grade TEXT, subject TEXT, level TEXT,
            daily_cards INTEGER DEFAULT 0,
            cards_time TEXT DEFAULT '18:00'
        )""")
        await db.execute("""
        CREATE TABLE IF NOT EXISTS attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER, subject TEXT, topic TEXT,
            question TEXT, user_answer TEXT, correct_answer TEXT,
            is_correct INTEGER, explanation TEXT,
            created_at TEXT
        )""")
        await db.execute("""
        CREATE TABLE IF NOT EXISTS cards (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER, subject TEXT, front TEXT, back TEXT,
            created_at TEXT
        )""")
        await db.commit()


async def get_user(user_id):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM users WHERE user_id=?", (user_id,))
        return await cur.fetchone()


async def update_user(user_id, **kwargs):
    if not kwargs:
        return
    fields = ", ".join(f"{key}=?" for key in kwargs)
    values = list(kwargs.values()) + [user_id]
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(f"UPDATE users SET {fields} WHERE user_id=?", values)
        await db.commit()


async def ensure_user(user_id):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("INSERT OR IGNORE INTO users(user_id) VALUES(?)", (user_id,))
        await db.commit()


def kb(rows, back=True):
    builder = InlineKeyboardBuilder()
    for label, data in rows:
        builder.button(text=label, callback_data=data)
    if back:
        builder.button(text="⬅️ Главное меню", callback_data="home")
    builder.adjust(2)
    return builder.as_markup()


def main_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📚 Учиться", callback_data="learn"),
         InlineKeyboardButton(text="📊 Успеваемость", callback_data="progress")],
        [InlineKeyboardButton(text="🧠 Карточки", callback_data="cards"),
         InlineKeyboardButton(text="⚙️ Настройки", callback_data="settings")],
        [InlineKeyboardButton(text="❓ Помощь", callback_data="help")]
    ])


async def ai_chat(system_prompt, user_prompt):
    if not (AI_API_URL and AI_API_KEY and AI_MODEL):
        return None
    headers = {"Authorization": f"Bearer {AI_API_KEY}", "Content-Type": "application/json"}
    payload = {
        "model": AI_MODEL,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.6,
    }
    timeout = aiohttp.ClientTimeout(total=50)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(AI_API_URL, headers=headers, json=payload) as resp:
                data = await resp.json()
                if resp.status >= 400:
                    return f"Не удалось получить ответ от AI (ошибка {resp.status}). Проверь настройки API."
                return data["choices"][0]["message"]["content"].strip()
    except Exception:
        return "Не получилось связаться с AI. Проверь подключение и настройки API."


async def ai_vision_chat(system_prompt, user_prompt, image_bytes, mime_type="image/jpeg"):
    """Read a notebook photo through an OpenAI-compatible vision endpoint."""
    if not (AI_API_URL and AI_API_KEY and AI_MODEL):
        return None
    headers = {"Authorization": f"Bearer {AI_API_KEY}", "Content-Type": "application/json"}
    encoded = base64.b64encode(image_bytes).decode("ascii")
    payload = {
        "model": AI_MODEL,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": [
                {"type": "text", "text": user_prompt},
                {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{encoded}"}},
            ]},
        ],
        "temperature": 0.2,
    }
    try:
        timeout = aiohttp.ClientTimeout(total=70)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(AI_API_URL, headers=headers, json=payload) as resp:
                data = await resp.json()
                if resp.status >= 400:
                    return None
                content = data["choices"][0]["message"]["content"]
                if isinstance(content, list):
                    return "\\n".join(x.get("text", "") for x in content if isinstance(x, dict)).strip()
                return str(content).strip()
    except Exception:
        return None


async def transcribe_voice(audio_bytes, filename="voice.ogg", language=""):
    """Transcribe a Telegram voice note using an OpenAI-compatible audio endpoint."""
    if not (AI_API_KEY and (AI_TRANSCRIBE_URL or AI_API_URL)):
        return None
    endpoint = AI_TRANSCRIBE_URL
    if not endpoint:
        endpoint = AI_API_URL.rsplit("/chat/completions", 1)[0].rstrip("/") + "/audio/transcriptions"
    form = aiohttp.FormData()
    form.add_field("file", audio_bytes, filename=filename, content_type="audio/ogg")
    form.add_field("model", AI_AUDIO_MODEL or "whisper-1")
    form.add_field("response_format", "json")
    if language:
        form.add_field("language", language)
    headers = {"Authorization": f"Bearer {AI_API_KEY}"}
    try:
        timeout = aiohttp.ClientTimeout(total=90)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(endpoint, headers=headers, data=form) as resp:
                if resp.status >= 400:
                    return None
                data = await resp.json()
                return str(data.get("text", "")).strip() or None
    except Exception:
        return None


async def create_speaking_task(user_id):
    u = await get_user(user_id)
    if u["subject"] == "Английский язык":
        lang = "английский"
        instructions = "Дай короткую английскую фразу уровня ученика, с простой подсказкой по произношению и переводом."
    else:
        lang = "китайский (путунхуа, упрощённые иероглифы)"
        instructions = "Дай короткую фразу на китайском, обязательно укажи иероглифы, pinyin с тонами и перевод."
    raw = await ai_chat(
        "Ты преподаватель иностранных языков. Подбирай безопасные короткие фразы для школьника. Верни строго JSON.",
        f"Ученик: {u['grade']} класс, уровень {u['level']}. Язык: {lang}. {instructions} "
        'Верни JSON: {"target":"фраза на изучаемом языке","reading":"подсказка по чтению (для китайского — pinyin)","translation":"перевод"}.',
    )
    if not raw:
        return None
    try:
        obj = json.loads(raw.strip().removeprefix("```json").removesuffix("```").strip())
        if obj.get("target") and obj.get("translation"):
            return obj
    except Exception:
        pass
    return None


async def make_material_assignment(user_id, material_text):
    u = await get_user(user_id)
    if u["subject"] == "Английский язык":
        language_rules = (
            "Проверь английские слова и их spelling, перевод, грамматику, пропущенные "
            "буквы и составление предложений."
        )
    else:
        language_rules = (
            "Проверь китайские иероглифы, значение, pinyin с тонами, перевод и порядок слов. "
            "Не заменяй pinyin русской транскрипцией."
        )
    raw = await ai_chat(
        "Ты внимательный преподаватель иностранного языка. Создавай задания только "
        "по записям ученика, не добавляй посторонний материал. Верни строго JSON.",
        f"Ученик {u['grade']} класса, уровень {u['level']}, предмет {u['subject']}. "
        f"Материал с урока:\\n{material_text}\\n{language_rules} "
        'Составь одно короткое проверочное задание. JSON: '
        '{"topic":"название темы","question":"задание","answer":"эталонный ответ",'
        '"explanation":"объяснение правильного ответа"}.',
    )
    if raw:
        try:
            obj = json.loads(raw.strip().removeprefix("```json").removesuffix("```").strip())
            if all(k in obj for k in ("question", "answer", "explanation")):
                return obj
        except Exception:
            pass
    return None


async def profile_prompt(user_id):
    u = await get_user(user_id)
    if not u or not u["grade"] or not u["subject"] or not u["level"]:
        return None
    return u


@dp.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()
    await ensure_user(message.from_user.id)
    u = await get_user(message.from_user.id)
    if not u["grade"] or not u["subject"] or not u["level"]:
        await message.answer(
            "Привет! 👋 Я **StudyFlow AI** — твой помощник в учёбе.\n\n"
            "Сначала настроим профиль. Это поможет подбирать объяснения и задания под тебя.",
            parse_mode="Markdown",
        )
        await ask_class(message, state)
    else:
        await message.answer(
            f"С возвращением! 👋\n\nТвой профиль: {u['grade']} класс · {u['subject']} · {u['level']} уровень.\nЧто будем делать?",
            reply_markup=main_menu(),
        )


async def ask_class(message, state):
    await state.set_state(Setup.choosing_class)
    await message.answer("🎓 В каком ты классе?", reply_markup=kb([(f"{x} класс", f"class:{x}") for x in CLASSES], False))


@dp.callback_query(F.data.startswith("class:"))
async def choose_class(call: CallbackQuery, state: FSMContext):
    await ensure_user(call.from_user.id)
    grade = call.data.split(":", 1)[1]
    await update_user(call.from_user.id, grade=grade)
    await state.set_state(Setup.choosing_subject)
    await call.message.edit_text("📚 Какой предмет будем изучать?", reply_markup=kb([(s, f"subject:{s}") for s in SUBJECTS]))
    await call.answer()


@dp.callback_query(F.data.startswith("subject:"))
async def choose_subject(call: CallbackQuery, state: FSMContext):
    subject = call.data.split(":", 1)[1]
    await update_user(call.from_user.id, subject=subject)
    await state.set_state(Setup.choosing_level)
    await call.message.edit_text(
        "✨ Как ты оцениваешь своё понимание предмета?",
        reply_markup=kb([(x, f"level:{x}") for x in LEVELS]),
    )
    await call.answer()


@dp.callback_query(F.data.startswith("level:"))
async def choose_level(call: CallbackQuery, state: FSMContext):
    level = call.data.split(":", 1)[1]
    await update_user(call.from_user.id, level=level)
    await state.clear()
    u = await get_user(call.from_user.id)
    await call.message.edit_text(
        f"Готово! 🎉\n\nПрофиль создан:\n• Класс: {u['grade']}\n• Предмет: {u['subject']}\n• Уровень: {u['level']}\n\nТеперь можно начать занятие.",
        reply_markup=main_menu(),
    )
    await call.answer()


@dp.callback_query(F.data == "home")
async def home(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await call.message.edit_text("🏠 Главное меню. Что выбираешь?", reply_markup=main_menu())
    await call.answer()


@dp.callback_query(F.data == "learn")
async def learn(call: CallbackQuery, state: FSMContext):
    u = await profile_prompt(call.from_user.id)
    if not u:
        await call.message.edit_text("Сначала настрой профиль командой /start.")
        await call.answer()
        return
    if u["subject"] in ("Английский язык", "Китайский язык"):
        await call.message.edit_text(
            f"📚 Предмет: {u['subject']} · {u['grade']} класс\\n\\nВыбери режим:",
            reply_markup=kb([
                ("📖 Изучить новую тему", "learn_new_topic"),
                ("📝 Проверить школьный материал", "material_check"),
                ("🎙 Проверить произношение", "pronunciation_start"),
                ("⬅️ Главное меню", "home"),
            ], False),
        )
    else:
        await state.set_state(Setup.entering_topic)
        await call.message.edit_text(
            f"📚 Предмет: {u['subject']} · {u['grade']} класс\\n\\n"
            "Напиши тему, которую хочешь изучить.\\nНапример: «Дроби», «Причастие», «Клетка».",
            reply_markup=kb([("⬅️ Главное меню", "home")], False),
        )
    await call.answer()


@dp.callback_query(F.data == "learn_new_topic")
async def learn_new_topic(call: CallbackQuery, state: FSMContext):
    await state.set_state(Setup.entering_topic)
    await call.message.answer("Напиши тему для изучения, например Present Simple или семья по-китайски.")
    await call.answer()


@dp.callback_query(F.data == "pronunciation_start")
async def pronunciation_start(call: CallbackQuery, state: FSMContext):
    u = await get_user(call.from_user.id)
    if not u or u["subject"] not in ("Английский язык", "Китайский язык"):
        await call.answer("Режим доступен для английского и китайского языка.", show_alert=True)
        return
    await call.message.answer("Подбираю фразу для произношения…")
    task = await create_speaking_task(call.from_user.id)
    if not task:
        await call.message.answer("Не удалось создать задание. Проверь подключение AI API и попробуй ещё раз.")
        await call.answer()
        return
    await state.update_data(speaking_task=task)
    await state.set_state(Setup.speaking_answer)
    reading = task.get("reading")
    hint = f"\nПодсказка: {reading}" if reading else ""
    await call.message.answer(
        f"🎙 **Произнеси вслух:**\n\n{task['target']}{hint}\nПеревод: {task['translation']}\n\n"
        "Запиши голосовое сообщение в Telegram и отправь его сюда.",
        parse_mode="Markdown",
        reply_markup=kb([("🏠 Главное меню", "home")], False),
    )
    await call.answer()


@dp.message(Setup.speaking_answer, F.voice)
async def pronunciation_voice_received(message: Message, state: FSMContext):
    data = await state.get_data()
    task = data.get("speaking_task")
    if not task:
        await state.clear()
        await message.answer("Начни проверку произношения заново через меню.", reply_markup=main_menu())
        return
    u = await get_user(message.from_user.id)
    await message.answer("🎧 Слушаю запись и распознаю речь…")
    try:
        voice = message.voice
        file_info = await bot.get_file(voice.file_id)
        buffer = await bot.download_file(file_info.file_path)
        lang_code = "en" if u["subject"] == "Английский язык" else "zh"
        recognized = await transcribe_voice(buffer.read(), "voice.ogg", lang_code)
    except Exception:
        recognized = None
    if not recognized:
        await message.answer(
            "Не получилось распознать голосовое сообщение. Нужен AI-сервис с поддержкой транскрибации аудио. "
            "Проверь AI_TRANSCRIBE_URL и AI_AUDIO_MODEL в .env или отправь запись ещё раз."
        )
        return
    evaluation = await ai_chat(
        "Ты доброжелательный преподаватель иностранного языка. Сравни распознанный текст с целевой фразой. "
        "Учитывай, что распознавание речи может ошибаться. Не утверждай, что можешь точно оценить акцент, "
        "фонетику или китайские тоны по одной текстовой расшифровке. Верни JSON: "
        '{"match":true или false,"feedback":"короткий комментарий на русском"}.',
        f"Язык: {u['subject']}\nЦелевая фраза: {task['target']}\n"
        f"Распознанная речь: {recognized}\nПеревод: {task['translation']}\n"
        "Оцени, насколько распознанный текст совпадает с целевой фразой. Если распознавание явно неточное, скажи об этом.",
    )
    matched, feedback = False, "Сравни распознанный текст с образцом. Если фраза отличается, попробуй произнести её ещё раз медленно и чётко."
    if evaluation:
        try:
            obj = json.loads(evaluation.strip().removeprefix("```json").removesuffix("```").strip())
            matched = bool(obj.get("match"))
            feedback = obj.get("feedback", feedback)
        except Exception:
            pass
    verdict = "Похоже, фраза распознана правильно!" if matched else "Есть отличие от образца или распознавание получилось неточным."
    caveat = "Это проверка по распознанному тексту: она не измеряет точно акцент и отдельные звуки. Для китайского тоны нужно дополнительно тренировать по аудиообразцу."
    await message.answer(
        f"{('✅' if matched else '📝')} {verdict}\n\n"
        f"Образец: {task['target']}\nРаспознано: {recognized}\n\n"
        f"Комментарий: {feedback}\n\nℹ️ {caveat}",
        reply_markup=kb([("🔁 Новая фраза", "pronunciation_start"), ("🏠 Главное меню", "home")]),
    )
    await state.clear()


@dp.message(Setup.speaking_answer)
async def pronunciation_not_voice(message: Message):
    await message.answer("Отправь именно голосовое сообщение — зажми значок микрофона в Telegram и произнеси фразу.")


@dp.callback_query(F.data == "material_check")
async def material_check(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await call.message.answer(
        "📝 **Проверка школьного материала**\\n\\n"
        "Отправь фото тетради или напиши, что вы проходили. Я подготовлю задания "
        "по словам, написанию, переводу и грамматике (английский) либо по иероглифам, "
        "pinyin, тонам и предложениям (китайский).",
        reply_markup=kb([
            ("✍️ Написать материал", "material_text"),
            ("📷 Отправить фото", "material_photo"),
            ("🏠 Главное меню", "home"),
        ], False),
        parse_mode="Markdown",
    )
    await call.answer()


@dp.callback_query(F.data == "material_text")
async def material_text_start(call: CallbackQuery, state: FSMContext):
    await state.set_state(Setup.entering_material)
    await call.message.answer("Напиши слова, правила или темы, которые вы изучали на уроке.")
    await call.answer()


@dp.callback_query(F.data == "material_photo")
async def material_photo_start(call: CallbackQuery, state: FSMContext):
    await state.set_state(Setup.uploading_material)
    await call.message.answer("Отправь чёткую фотографию страницы тетради. Текст должен быть хорошо виден.")
    await call.answer()


async def begin_material_test(message: Message, state: FSMContext, material: str):
    q = await make_material_assignment(message.from_user.id, material)
    if not q:
        await state.clear()
        await message.answer(
            "Не удалось создать проверку. Убедись, что AI API подключён, "
            "и попробуй отправить более чёткое фото или написать материал текстом.",
            reply_markup=main_menu(),
        )
        return
    topic = q.get("topic") or "Материал из тетради"
    await state.update_data(topic=topic, current_quiz=q, material_check=True)
    await state.set_state(Setup.entering_answer)
    await message.answer(
        f"🔎 **Материал разобран!**\\n\\n📝 **Задание:**\\n{q['question']}\\n\\n"
        "Напиши ответ — я проверю его и сохраню результат в успеваемости.",
        parse_mode="Markdown",
    )


@dp.message(Setup.entering_material)
async def material_text_received(message: Message, state: FSMContext):
    if not message.text:
        await message.answer("Напиши материал текстом.")
        return
    await message.answer("Разбираю материал и составляю задание…")
    await begin_material_test(message, state, message.text[:6000])


@dp.message(Setup.uploading_material, F.photo)
async def material_photo_received(message: Message, state: FSMContext):
    if not (AI_API_URL and AI_API_KEY and AI_MODEL):
        await message.answer(
            "Для распознавания фото нужен AI API с поддержкой изображений. "
            "Пока можешь переписать записи сюда текстом."
        )
        return
    await message.answer("📷 Читаю записи в тетради…")
    try:
        photo = message.photo[-1]
        file_info = await bot.get_file(photo.file_id)
        buffer = await bot.download_file(file_info.file_path)
        extracted = await ai_vision_chat(
            "Распознавай учебные записи точно. Не додумывай неразборчивые слова; "
            "сохраняй написание, иероглифы и pinyin.",
            "Распознай и структурируй весь читаемый текст на странице тетради. "
            "Отметь места, которые не удалось разобрать.",
            buffer.read(),
            "image/jpeg",
        )
        if not extracted:
            await message.answer("Не удалось прочитать фото. Попробуй сделать снимок чётче или напиши материал текстом.")
            return
        await message.answer("Вот что удалось распознать:\\n\\n" + extracted[:2500])
        await begin_material_test(message, state, extracted[:6000])
    except Exception:
        await message.answer("Не получилось обработать фотографию. Попробуй отправить её ещё раз.")


@dp.message(Setup.uploading_material)
async def material_photo_wrong_type(message: Message):
    await message.answer("Отправь фотографию тетради или вернись и выбери ввод материала текстом.")


@dp.message(Setup.entering_topic)
async def topic_received(message: Message, state: FSMContext):
    u = await profile_prompt(message.from_user.id)
    topic = message.text.strip()[:160]
    state_data = await state.get_data()

    if state_data.get("card_mode"):
        result = await ai_chat(
            "Ты создаёшь учебные карточки. Верни строго JSON-массив из трёх объектов "
            'формата [{"front":"вопрос","back":"ответ"}]. Без markdown.',
            f"Создай 3 полезные карточки по теме «{topic}», предмет {u['subject']}, "
            f"класс {u['grade']}. Ответы должны быть точными и короткими."
        )
        cards = []
        if result:
            try:
                cleaned = result.strip().removeprefix("```json").removesuffix("```").strip()
                cards = json.loads(cleaned)
            except Exception:
                cards = []
        if not isinstance(cards, list) or not cards:
            cards = [
                {"front": f"Что важно знать по теме «{topic}»?", "back": "Подключи AI API, чтобы создавать карточки автоматически."},
                {"front": f"Какой предмет связан с темой «{topic}»?", "back": u["subject"]},
                {"front": f"В каком классе ты изучаешь эту тему?", "back": f"{u['grade']} класс"},
            ]
        async with aiosqlite.connect(DB_PATH) as db:
            for card in cards[:3]:
                if isinstance(card, dict) and card.get("front") and card.get("back"):
                    await db.execute(
                        "INSERT INTO cards(user_id,subject,front,back,created_at) VALUES(?,?,?,?,?)",
                        (message.from_user.id, u["subject"], str(card["front"])[:500],
                         str(card["back"])[:1000], datetime.now(ZoneInfo("Europe/Moscow")).isoformat(timespec="seconds"))
                    )
            await db.commit()
        await state.clear()
        text = "🧠 **Готово! Твои карточки:**\n\n"
        for i, card in enumerate(cards[:3], 1):
            if isinstance(card, dict) and card.get("front") and card.get("back"):
                text += f"{i}. {card['front']}\nОтвет: {card['back']}\n\n"
        await message.answer(text[:3900], reply_markup=kb([
            ("🧠 Мои карточки", "cards"), ("🏠 Главное меню", "home")
        ]), parse_mode="Markdown")
        return

    await state.update_data(topic=topic)
    prompt = (
        f"Объясни тему «{topic}» по предмету {u['subject']} ученику {u['grade']} класса "
        f"с уровнем знаний «{u['level']}». Пиши по-русски, доброжелательно и понятно. "
        "Структура: простое объяснение, важные правила, 2 разобранных примера, краткий итог. "
        "Не выдумывай факты. Если тема неоднозначна, уточни."
    )
    tutor_role = (
        "Ты внимательный школьный репетитор. Учитывай возраст и класс ученика. "
        "Не делай домашнюю работу вместо ученика: объясняй ход решения."
    )
    if u["subject"] == "Английский язык":
        tutor_role += (
            " Ты также преподаватель английского. Для новых слов указывай перевод и пример "
            "употребления; для грамматики давай понятную схему и примеры на английском "
            "с переводом на русский. Учитывай школьный уровень ученика."
        )
    elif u["subject"] == "Китайский язык":
        tutor_role += (
            " Ты также преподаватель китайского языка (путунхуа, упрощённые иероглифы). "
            "Для каждого нового иероглифа или слова показывай 汉字, pinyin с тонами, "
            "перевод и короткий пример с переводом. Объясняй четыре основных тона, "
            "не заменяй пиньинь русской транскрипцией. При подготовке к HSK уточняй уровень."
        )
    answer = await ai_chat(tutor_role, prompt)
    if answer is None:
        answer = Demo.lesson(topic, u["subject"], u["grade"], u["level"])
    await message.answer(answer, reply_markup=kb([
        ("📝 Дать задание", "make_quiz"),
        ("💬 Задать вопрос", "ask_topic_question"),
        ("🏠 Главное меню", "home"),
    ]), parse_mode="Markdown")
    await state.set_state(Setup.asking_question)


@dp.callback_query(F.data == "ask_topic_question")
async def ask_topic_question(call: CallbackQuery, state: FSMContext):
    await state.set_state(Setup.asking_question)
    await call.message.answer("Напиши, что осталось непонятным. Я постараюсь объяснить иначе.")
    await call.answer()


@dp.message(Setup.asking_question)
async def topic_question(message: Message, state: FSMContext):
    u = await profile_prompt(message.from_user.id)
    data = await state.get_data()
    topic = data.get("topic", "текущая тема")
    answer = await ai_chat(
        "Ты школьный репетитор. Объясняй коротко, понятно и с примерами. "
        "Не стыди ученика за ошибки.",
        f"Ученик {u['grade']} класса, предмет {u['subject']}, уровень {u['level']}. "
        f"Тема: {topic}. Вопрос ученика: {message.text}",
    )
    if answer is None:
        answer = "Чтобы отвечать на вопросы по любым темам, подключи AI API в настройках проекта."
    await message.answer(answer, reply_markup=kb([
        ("📝 Дать задание", "make_quiz"), ("🏠 Главное меню", "home")
    ]))


async def generate_quiz(user_id, topic):
    u = await get_user(user_id)
    language_rules = ""
    if u["subject"] == "Английский язык":
        language_rules = (
            " Для английского используй задания на лексику, грамматику, перевод или чтение. "
            "Если задание на английском, добавь понятную инструкцию по-русски. "
            "В объяснении разбери правило и приведи перевод."
        )
    elif u["subject"] == "Китайский язык":
        language_rules = (
            " Для китайского используй упрощённые иероглифы и обязательно добавляй pinyin "
            "с правильными тонами и перевод. Можно проверять значение иероглифов, порядок "
            "слов, лексику и простые предложения. Не используй одну русскую транскрипцию "
            "вместо pinyin."
        )
    raw = await ai_chat(
        "Ты создаёшь школьные проверочные задания. Возвращай строго JSON без markdown.",
        f"Создай ОДНО задание по теме {topic}, предмет {u['subject']}, класс {u['grade']}, "
        f"уровень {u['level']}. Верни JSON: "
        '{"question":"...","answer":"...","explanation":"...","type":"short"}. '
        "Ответ должен быть проверяемым и однозначным. Не добавляй опасный или взрослый контент."
        + language_rules,
    )
    if raw:
        try:
            raw = raw.strip().removeprefix("```json").removesuffix("```").strip()
            obj = json.loads(raw)
            if all(k in obj for k in ("question", "answer", "explanation")):
                return obj
        except Exception:
            pass
    d = Demo.quiz(topic, u["subject"], u["grade"], u["level"])
    return {"question": d["question"], "answer": d["options"][1],
            "explanation": d["explanation"], "type": "short"}


@dp.callback_query(F.data == "make_quiz")
async def make_quiz(call: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    topic = data.get("topic", "повторение")
    q = await generate_quiz(call.from_user.id, topic)
    await state.update_data(current_quiz=q, topic=topic)
    await state.set_state(Setup.entering_answer)
    await call.message.answer(f"📝 **Задание**\n\n{q['question']}\n\nНапиши свой ответ сообщением.", parse_mode="Markdown")
    await call.answer()


@dp.message(Setup.entering_answer)
async def check_answer(message: Message, state: FSMContext):
    data = await state.get_data()
    q = data.get("current_quiz")
    if not q:
        await state.clear()
        await message.answer("Начни занятие заново через меню.", reply_markup=main_menu())
        return
    u = await get_user(message.from_user.id)
    check = await ai_chat(
        "Ты объективно и доброжелательно проверяешь школьные ответы. "
        "Сравни смысл, а не только точное совпадение формулировок. Верни строго JSON "
        '{"correct":true или false,"feedback":"короткий комментарий","correct_answer":"..."}',
        f"Вопрос: {q['question']}\nЭталонный ответ: {q['answer']}\nОтвет ученика: {message.text}\n"
        "Определи, верен ли ответ по смыслу.",
    )
    correct, feedback, correct_answer = False, q["explanation"], q["answer"]
    if check:
        try:
            obj = json.loads(check.strip().removeprefix("```json").removesuffix("```").strip())
            correct = bool(obj.get("correct"))
            feedback = obj.get("feedback", feedback)
            correct_answer = obj.get("correct_answer", correct_answer)
        except Exception:
            feedback = check
    else:
        correct = message.text.strip().casefold() == str(q["answer"]).strip().casefold()
        feedback = q["explanation"]
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """INSERT INTO attempts(user_id,subject,topic,question,user_answer,correct_answer,is_correct,explanation,created_at)
            VALUES(?,?,?,?,?,?,?,?,?)""",
            (message.from_user.id, u["subject"], data.get("topic", ""), q["question"],
             message.text, str(correct_answer), int(correct), str(feedback), datetime.now(ZoneInfo("Europe/Moscow")).isoformat(timespec="seconds")),
        )
        await db.commit()
    status = "✅ Верно!" if correct else "❌ Пока неверно"
    await message.answer(
        f"{status}\n\nТвой ответ: {message.text}\nПравильный ответ: {correct_answer}\n\nРазбор: {feedback}",
        reply_markup=kb([("🔁 Ещё задание", "make_quiz"), ("📝 Проверить ещё материал", "material_check"), ("📊 Успеваемость", "progress"), ("🏠 Главное меню", "home")]),
    )
    await state.set_state(Setup.asking_question)


@dp.callback_query(F.data == "progress")
async def progress(call: CallbackQuery):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT COUNT(*) n, SUM(is_correct) c FROM attempts WHERE user_id=?", (call.from_user.id,))
        row = await cur.fetchone()
        cur = await db.execute(
            "SELECT subject,topic,question,user_answer,correct_answer,is_correct,created_at FROM attempts WHERE user_id=? ORDER BY id DESC LIMIT 8",
            (call.from_user.id,),
        )
        rows = await cur.fetchall()
    total, correct = row["n"] or 0, row["c"] or 0
    percent = round(correct / total * 100) if total else 0
    text = f"📊 **Твоя успеваемость**\n\nВсего заданий: {total}\nВерных ответов: {correct}\nПроцент правильных: {percent}%\n\n"
    if rows:
        text += "🗂 **Последние задания:**\n"
        for r in rows:
            mark = "✅" if r["is_correct"] else "❌"
            text += f"\n{mark} {r['subject']} — {r['topic']}\nТвой ответ: {r['user_answer']}\nПравильный: {r['correct_answer']}\n"
    else:
        text += "Пока нет решённых заданий. Начни первое занятие!"
    await call.message.edit_text(text[:3900], reply_markup=kb([("📚 Учиться", "learn"), ("🏠 Главное меню", "home")]), parse_mode="Markdown")
    await call.answer()


@dp.callback_query(F.data == "cards")
async def cards_menu(call: CallbackQuery):
    u = await get_user(call.from_user.id)
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM cards WHERE user_id=? ORDER BY id DESC LIMIT 5", (call.from_user.id,))
        rows = await cur.fetchall()
    text = "🧠 **Карточки для запоминания**\n\n"
    if rows:
        for i, r in enumerate(rows, 1):
            text += f"{i}. {r['front']}\nОтвет: {r['back']}\n\n"
    else:
        text += "Пока карточек нет. Можно создать набор по теме или включить ежедневные карточки в настройках."
    await call.message.edit_text(text[:3900], reply_markup=kb([
        ("➕ Создать карточки", "create_cards"),
        ("⏰ Настроить ежедневные", "card_settings"),
        ("🏠 Главное меню", "home"),
    ]), parse_mode="Markdown")
    await call.answer()


@dp.callback_query(F.data == "create_cards")
async def create_cards(call: CallbackQuery, state: FSMContext):
    await state.set_state(Setup.entering_topic)
    await state.update_data(card_mode=True)
    await call.message.answer("По какой теме создать 3 карточки? Напиши тему.")
    await call.answer()


@dp.callback_query(F.data == "card_settings")
async def card_settings(call: CallbackQuery):
    u = await get_user(call.from_user.id)
    enabled = bool(u["daily_cards"])
    await call.message.edit_text(
        f"⏰ Ежедневные карточки: {'включены' if enabled else 'выключены'}\n"
        f"Время отправки: {u['cards_time']} (по Москве).\n\n"
        "Выбери действие:",
        reply_markup=kb([("Включить", "cards_on"), ("Выключить", "cards_off"), ("Изменить время", "cards_time")]),
    )
    await call.answer()


@dp.callback_query(F.data.in_({"cards_on", "cards_off"}))
async def toggle_cards(call: CallbackQuery):
    await update_user(call.from_user.id, daily_cards=1 if call.data == "cards_on" else 0)
    await call.message.edit_text("Настройка сохранена.", reply_markup=main_menu())
    await call.answer()


@dp.callback_query(F.data == "cards_time")
async def set_cards_time(call: CallbackQuery, state: FSMContext):
    await state.set_state(Setup.setting_time)
    await call.message.answer("Напиши время отправки по Москве в формате ЧЧ:ММ, например 08:30.")
    await call.answer()


@dp.message(Setup.setting_time)
async def save_cards_time(message: Message, state: FSMContext):
    try:
        time.fromisoformat(message.text.strip())
        await update_user(message.from_user.id, cards_time=message.text.strip())
        await state.clear()
        await message.answer("Время сохранено! Не забудь включить ежедневные карточки.", reply_markup=main_menu())
    except Exception:
        await message.answer("Формат не распознан. Напиши, например, 08:30.")


async def daily_cards_job():
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM users WHERE daily_cards=1")
        users = await cur.fetchall()
    for u in users:
        try:
            # One daily reminder; content can be customized through AI when configured.
            subject = u["subject"] or "Общие знания"
            prompt = (
                f"Создай одну короткую карточку для школьника {u['grade'] or 'школьного'} класса "
                f"по предмету {subject}. Верни строго JSON "
                '{"front":"вопрос или термин","back":"короткий точный ответ"}.'
            )
            result = await ai_chat("Ты создаёшь точные учебные карточки.", prompt)
            if result:
                obj = json.loads(result.strip().removeprefix("```json").removesuffix("```").strip())
                front, back = obj["front"], obj["back"]
            else:
                front, back = f"Повтори сегодня тему по предмету: {subject}", "Выбери тему в разделе «Учиться» и разбери её."
            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute(
                    "INSERT INTO cards(user_id,subject,front,back,created_at) VALUES(?,?,?,?,?)",
                    (u["user_id"], subject, front, back, datetime.now(ZoneInfo("Europe/Moscow")).isoformat(timespec="seconds")),
                )
                await db.commit()
            await bot.send_message(u["user_id"], f"🧠 **Карточка дня**\n\n{front}\n\nОтвет: ||{back}||", parse_mode="MarkdownV2")
        except Exception:
            try:
                await bot.send_message(u["user_id"], "🧠 Пора повторить материал! Загляни в раздел «Карточки».")
            except Exception:
                pass


@dp.callback_query(F.data == "settings")
async def settings(call: CallbackQuery):
    u = await get_user(call.from_user.id)
    await call.message.edit_text(
        f"⚙️ **Настройки профиля**\n\nКласс: {u['grade'] or 'не выбран'}\n"
        f"Предмет: {u['subject'] or 'не выбран'}\nУровень: {u['level'] or 'не выбран'}",
        reply_markup=kb([("🎓 Изменить класс", "edit_class"), ("📚 Изменить предмет", "edit_subject"),
                         ("✨ Изменить уровень", "edit_level"), ("🏠 Главное меню", "home")]),
        parse_mode="Markdown",
    )
    await call.answer()


@dp.callback_query(F.data == "edit_class")
async def edit_class(call: CallbackQuery, state: FSMContext):
    await state.set_state(Setup.choosing_class)
    await call.message.edit_text("Выбери класс:", reply_markup=kb([(f"{x} класс", f"class:{x}") for x in CLASSES]))
    await call.answer()


@dp.callback_query(F.data == "edit_subject")
async def edit_subject(call: CallbackQuery, state: FSMContext):
    await state.set_state(Setup.choosing_subject)
    await call.message.edit_text("Выбери предмет:", reply_markup=kb([(s, f"subject:{s}") for s in SUBJECTS]))
    await call.answer()


@dp.callback_query(F.data == "edit_level")
async def edit_level(call: CallbackQuery, state: FSMContext):
    await state.set_state(Setup.choosing_level)
    await call.message.edit_text("Выбери уровень:", reply_markup=kb([(x, f"level:{x}") for x in LEVELS]))
    await call.answer()


@dp.callback_query(F.data == "help")
async def help_menu(call: CallbackQuery):
    await call.message.edit_text(
        "❓ **Как пользоваться StudyFlow AI**\n\n"
        "1. Заполни профиль: класс, предмет и уровень.\n"
        "2. Нажми «Учиться» и напиши тему.\n"
        "3. Изучи объяснение и попроси задание.\n"
        "4. Отправь ответ — бот сохранит результат.\n"
        "5. Следи за прогрессом и повторяй карточки.\n\n"
        "Команды: /start — открыть бота, /menu — главное меню.",
        reply_markup=kb([("🏠 Главное меню", "home")]), parse_mode="Markdown",
    )
    await call.answer()


@dp.message(Command("menu"))
async def menu_command(message: Message):
    await message.answer("🏠 Главное меню:", reply_markup=main_menu())


async def main():
    await init_db()
    # Check every minute; each user receives a card at their selected time.
    async def scheduled_sender():
        now = datetime.now(ZoneInfo("Europe/Moscow")).strftime("%H:%M")
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute("SELECT user_id FROM users WHERE daily_cards=1 AND cards_time=?", (now,))
            rows = await cur.fetchall()
        for row in rows:
            # Run the daily job only for users whose selected time matches.
            user = await get_user(row["user_id"])
            try:
                subject = user["subject"] or "Общие знания"
                result = await ai_chat(
                    "Ты создаёшь точные учебные карточки. Верни только JSON.",
                    f"Создай одну карточку по предмету {subject} для {user['grade']} класса. "
                    '{"front":"вопрос","back":"короткий ответ"}',
                )
                if result:
                    obj = json.loads(result.strip().removeprefix("```json").removesuffix("```").strip())
                    front, back = obj["front"], obj["back"]
                else:
                    front, back = f"Что ты сегодня повторишь по предмету {subject}?", "Выбери тему и повтори её."
                async with aiosqlite.connect(DB_PATH) as db:
                    await db.execute("INSERT INTO cards(user_id,subject,front,back,created_at) VALUES(?,?,?,?,?)",
                                     (row["user_id"], subject, front, back, datetime.now(ZoneInfo("Europe/Moscow")).isoformat(timespec="seconds")))
                    await db.commit()
                await bot.send_message(row["user_id"], f"🧠 Карточка дня\n\n{front}\n\nОтвет: {back}")
            except Exception:
                pass

    scheduler.add_job(scheduled_sender, "interval", minutes=1)
    scheduler.start()
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
