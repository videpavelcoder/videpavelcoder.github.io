import os
import asyncio
from pathlib import Path
from urllib.parse import urlsplit
from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"))

from datetime import datetime, timedelta, timezone
import logging
from aiohttp import web
from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import ReplyKeyboardMarkup, KeyboardButton, InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
from database import conn, cursor
from admin import admin_router
from scheduling import duration_label, utc_now_iso
from miniapp_api import register_miniapp_api

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
if not BOT_TOKEN:
    raise RuntimeError("Set BOT_TOKEN in the environment before starting the bot.")
ADMIN_IDS = [int(value) for item in os.getenv("ADMIN_IDS", "").split(",") if (value := item.strip()).isdigit()]

INSTAGRAM_URL = "https://www.instagram.com/slay.hair.np?fqnt=OTRud3R2YzRubGJq"
MASTER_USERNAME = "@slpsnk"
RENDER_EXTERNAL_URL = os.getenv("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
MINIAPP_URL = os.getenv("MINIAPP_URL", "").strip() or (f"{RENDER_EXTERNAL_URL}/miniapp/" if RENDER_EXTERNAL_URL else "")
if MINIAPP_URL:
    miniapp_url_parts = urlsplit(MINIAPP_URL)
    if miniapp_url_parts.scheme.lower() != "https" or not miniapp_url_parts.netloc:
        logging.warning("MINIAPP_URL must be a public HTTPS URL; the Mini App launch button is disabled.")
        MINIAPP_URL = ""

PRIVACY_TEXT = (
    "ПОЛИТИКА КОНФИДЕНЦИАЛЬНОСТИ\n"
    "в отношении обработки персональных данных при использовании Telegram-бота «Наращивание волос Полоцк/Новополоцк»\n\n"
    "1. Общие положения\n"
    "1.1. Настоящая Политика определяет порядок обработки и защиты персональных данных пользователей Telegram-бота @HairPolotsk_bot.\n"
    "1.2. Оператором персональных данных является Петров Павел Викторович (@Bighryk, hairnovopolotsk@gmail.com).\n"
    "1.3. Нажимая кнопку «Согласен» в стартовом меню Бота, Пользователь выражает свое свободное, однозначное и информированное согласие на обработку своих персональных данных.\n\n"
    "2. Какие данные собираются и зачем\n"
    "2.1. Оператор обрабатывает только данные для записи и связи: Telegram ID, username и имя профиля, номер телефона, сведения о выбранных услугах, дате и времени записи.\n"
    "2.2. Цели обработки: оформление/перенос/отмена записи, напоминание о визите, уточнение деталей процедуры.\n"
    "2.3. Данные не используются для рекламных рассылок без отдельного согласия.\n\n"
    "3. Порядок хранения и защита данных\n"
    "3.1. Обработка ведется в защищенной базе данных Бота (пароли и 2FA). Данные не передаются третьим лицам, кроме случаев, предусмотренных законодательством РБ, и хранятся не дольше 1 года.\n\n"
    "4. Права Пользователя\n"
    "4.1. Пользователь вправе запросить информацию, изменить или отозвать согласие на обработку данных, написав в Telegram: @slpsnk или на email: hairnovopolotsk@gmail.com (удаление в течение 15 календарных дней).\n"
    "Дата публикации: 03.12.2026"
)

logging.basicConfig(level=logging.INFO)
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
admin_router.message.filter(F.from_user.id.in_(ADMIN_IDS))
admin_router.callback_query.filter(F.from_user.id.in_(ADMIN_IDS))
dp.include_router(admin_router)


class Booking(StatesGroup):
    choosing_service = State()
    choosing_master = State()
    choosing_slot = State()
    entering_name = State()
    entering_phone = State()


def is_agreed(user_id: int) -> bool:
    if user_id in ADMIN_IDS:
        return True
    cursor.execute("SELECT agreed FROM users WHERE user_id = ?", (user_id,))
    row = cursor.fetchone()
    return bool(row and row[0] == 1)


def main_menu(user_id: int):
    buttons = [
        *([[KeyboardButton(text="📱 Открыть приложение", web_app=WebAppInfo(url=MINIAPP_URL))]] if MINIAPP_URL else []),
        [KeyboardButton(text="✨ Записаться на процедуру")],
        [KeyboardButton(text="💰 Прайс и услуги"), KeyboardButton(text="🎁 Акции и скидки")],
        [KeyboardButton(text="📸 Портфолио"), KeyboardButton(text="📞 Связаться с мастером")]
    ]
    if user_id in ADMIN_IDS:
        buttons.append([KeyboardButton(text="⚙️ Админ-панель")])
    return ReplyKeyboardMarkup(keyboard=buttons, resize_keyboard=True)


def get_available_slots(master_id: int, duration_minutes: int, exclude_booking_id: int | None = None):
    cursor.execute(
        "SELECT id, day, time, starts_at FROM slots "
        "WHERE master_id = ? AND starts_at IS NOT NULL ORDER BY starts_at, id",
        (master_id,),
    )
    slots = cursor.fetchall()
    cursor.execute(
        "SELECT id, starts_at, duration_minutes FROM bookings "
        "WHERE master_id = ? AND status = 'active' AND starts_at IS NOT NULL",
        (master_id,),
    )
    booked = [row for row in cursor.fetchall() if row[0] != exclude_booking_id]

    now = datetime.now(timezone.utc)
    available = []
    for slot_id, day, time, starts_at in slots:
        start = datetime.fromisoformat(starts_at)
        if start <= now:
            continue
        end = start + timedelta(minutes=duration_minutes)
        overlaps = False
        for _, booked_start_raw, booked_duration in booked:
            booked_start = datetime.fromisoformat(booked_start_raw)
            booked_end = booked_start + timedelta(minutes=booked_duration or 60)
            if start < booked_end and booked_start < end:
                overlaps = True
                break
        if not overlaps:
            available.append((slot_id, day, time))
    return available


@dp.message(CommandStart())
async def cmd_start(message: types.Message, state: FSMContext):
    await state.clear()
    uid = message.from_user.id
    if not is_agreed(uid):
        kb = InlineKeyboardMarkup(inline_keyboard=[
            *([[InlineKeyboardButton(text="📱 Открыть приложение", web_app=WebAppInfo(url=MINIAPP_URL))]] if MINIAPP_URL else []),
            [InlineKeyboardButton(text="✅ Согласен(а) с условиями", callback_data="accept_privacy")]
        ])
        return await message.answer(
            "Перед использованием бота ознакомьтесь с Политикой конфиденциальности:\n\n" + PRIVACY_TEXT,
            reply_markup=kb
        )
    await message.answer(f"Привет, {message.from_user.first_name}! 👋\nВыбери нужный раздел ниже 👇", reply_markup=main_menu(uid))


@dp.callback_query(F.data == "accept_privacy")
async def accept_privacy(callback: types.CallbackQuery):
    uid = callback.from_user.id
    cursor.execute("INSERT OR REPLACE INTO users (user_id, agreed) VALUES (?, 1)", (uid,))
    conn.commit()
    await callback.answer("Согласие сохранено")
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.message.answer(
        f"Спасибо, {callback.from_user.first_name}! 👋\nВыбери нужный раздел ниже 👇",
        reply_markup=main_menu(uid),
    )


@dp.callback_query(F.data.startswith("resched_"))
async def reschedule_user_booking(callback: types.CallbackQuery, state: FSMContext):
    callback_parts = callback.data.split("_")
    b_id = int(callback_parts[1])
    expected_version = int(callback_parts[2]) if len(callback_parts) > 2 else None
    cursor.execute(
        "SELECT b.service, b.day, b.time, b.client_name, b.phone, b.master_id, b.starts_at, "
        "b.duration_minutes, COALESCE(m.name, 'Мастер'), b.booking_version "
        "FROM bookings b LEFT JOIN masters m ON m.id = b.master_id "
        "WHERE b.id = ? AND b.user_id = ? AND b.status = 'active'",
        (b_id, callback.from_user.id),
    )
    row = cursor.fetchone()
    if not row:
        return await callback.answer("Запись не найдена", show_alert=True)
    srv, old_day, old_time, name, phone, old_master_id, old_starts_at, duration, old_master_name, booking_version = row
    if expected_version is not None and expected_version != booking_version:
        return await callback.answer("Эта кнопка устарела. Открой актуальную запись через меню.", show_alert=True)
    cursor.execute("SELECT id, name FROM masters WHERE active = 1 ORDER BY id")
    masters = cursor.fetchall()
    slots = []
    for master_id, master_name in masters:
        slots.extend(
            (slot_id, day, time, master_id, master_name)
            for slot_id, day, time in get_available_slots(master_id, duration, exclude_booking_id=b_id)
        )
    if not slots:
        return await callback.answer("Других свободных окошек сейчас нет 😔", show_alert=True)

    await state.update_data(
        resched_b_id=b_id, service=srv,
        old_day=old_day, old_time=old_time,
        old_master_id=old_master_id, old_starts_at=old_starts_at,
        duration_minutes=duration, booking_version=booking_version, name=name, phone=phone,
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"{master} · 📅 {d} — {t}", callback_data=f"slot_{i}")]
        for i, d, t, _, master in slots
    ])
    await state.set_state(Booking.choosing_slot)
    await callback.message.edit_text(
        f"Текущая запись: {old_day} в {old_time}, мастер {old_master_name}.\n"
        f"Выбери новое время и, если нужно, другого мастера для «{srv}» ({duration_label(duration)}):",
        reply_markup=kb,
    )
    await callback.answer()



@dp.message(F.text == "💰 Прайс и услуги")
async def show_price(message: types.Message):
    if not is_agreed(message.from_user.id):
        return await cmd_start(message, None)
    cursor.execute("SELECT name, price, duration_minutes FROM services ORDER BY id")
    text = "💰 Прайс и примерная длительность:\n\n" + "\n".join(
        [f"• {n} — {p} ({duration_label(duration)})" for n, p, duration in cursor.fetchall()]
    )
    await message.answer(text)



@dp.message(F.text == "🎁 Акции и скидки")
async def show_promos(message: types.Message):
    if not is_agreed(message.from_user.id):
        return await cmd_start(message, None)
    cursor.execute("SELECT title, description FROM promos")
    rows = cursor.fetchall()
    if not rows:
        return await message.answer("На данный момент действующих акций нет 😔\nСледи за обновлениями в нашем Instagram!")
    text = "🎁 Действующие акции и скидки:\n\n" + "\n\n".join([f"🔥 {t}\n{d}" for t, d in rows])
    await message.answer(text)


@dp.message(F.text == "📸 Портфолио")
async def show_portfolio(message: types.Message):
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Смотреть работы в Instagram", url=INSTAGRAM_URL)]])
    await message.answer("Примеры работ и отзывы в Instagram 👇", reply_markup=kb)


@dp.message(F.text == "📞 Связаться с мастером")
async def contact_master(message: types.Message):
    await message.answer(f"Написать мастеру напрямую: {MASTER_USERNAME}\nInstagram: {INSTAGRAM_URL}")


@dp.message(F.text == "✨ Записаться на процедуру")
async def start_booking(message: types.Message, state: FSMContext):
    uid = message.from_user.id
    if not is_agreed(uid):
        return await cmd_start(message, state)

    await state.clear()
    cursor.execute(
        "SELECT b.id, b.service, b.day, b.time, COALESCE(m.name, 'Мастер не указан'), b.booking_version "
        "FROM bookings b LEFT JOIN masters m ON m.id = b.master_id "
        "WHERE b.user_id = ? AND b.status = 'active' ORDER BY b.id LIMIT 1",
        (uid,),
    )
    existing = cursor.fetchone()
    if existing:
        b_id, srv, day, time, master_name, booking_version = existing
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔄 Перенести запись", callback_data=f"resched_{b_id}_{booking_version}")],
            [InlineKeyboardButton(text="❌ Отказаться от услуги", callback_data=f"cancelbook_{b_id}_{booking_version}")]
        ])
        return await message.answer(
            f"У тебя уже есть активная запись:\n• {srv}, {master_name} ({day} в {time})\n\nМожно оформить только одну запись. Перенести или отменить?",
            reply_markup=kb
        )

    cursor.execute("SELECT id, name, price, duration_minutes FROM services ORDER BY id")
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"{n} ({p}, {duration_label(duration)})", callback_data=f"srv_{i}")]
        for i, n, p, duration in cursor.fetchall()
    ])
    await state.set_state(Booking.choosing_service)
    await message.answer("Выбери интересующую услугу:", reply_markup=kb)


@dp.callback_query(F.data.startswith("cancelbook_"))
async def cancel_user_booking(callback: types.CallbackQuery):
    callback_parts = callback.data.split("_")
    b_id = int(callback_parts[1])
    expected_version = int(callback_parts[2]) if len(callback_parts) > 2 else None
    cursor.execute(
        "SELECT service, day, time, client_name, phone, master_id, starts_at, booking_version "
        "FROM bookings WHERE id = ? AND user_id = ? AND status = 'active'",
        (b_id, callback.from_user.id),
    )
    row = cursor.fetchone()
    if not row:
        return await callback.answer("Запись не найдена", show_alert=True)
    srv, day, time, name, phone, master_id, starts_at, booking_version = row
    if expected_version is not None and expected_version != booking_version:
        return await callback.answer("Эта кнопка устарела. Открой актуальную запись через меню.", show_alert=True)
    cursor.execute("BEGIN IMMEDIATE")
    cursor.execute(
        "DELETE FROM bookings WHERE id = ? AND user_id = ? AND status = 'active' AND booking_version = ?",
        (b_id, callback.from_user.id, booking_version),
    )
    if cursor.rowcount != 1:
        conn.rollback()
        return await callback.answer("Запись уже изменена", show_alert=True)
    if starts_at and starts_at > utc_now_iso():
        cursor.execute(
            "INSERT OR IGNORE INTO slots (day, time, master_id, starts_at) VALUES (?, ?, ?, ?)",
            (day, time, master_id, starts_at),
        )
    conn.commit()
    await callback.answer("Запись отменена")
    await callback.message.edit_text("❌ Отказ принят. Запись отменена, время снова доступно.")
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(admin_id, f"❌ Клиент отказался от услуги: {srv} ({day} в {time}) — {name} ({phone})")
        except Exception:
            pass


@dp.callback_query(Booking.choosing_service, F.data.startswith("srv_"))
async def service_chosen(callback: types.CallbackQuery, state: FSMContext):
    service_id = int(callback.data.split("_")[1])
    cursor.execute("SELECT name, duration_minutes FROM services WHERE id = ?", (service_id,))
    row = cursor.fetchone()
    if not row:
        await callback.answer("Услуга больше недоступна", show_alert=True)
        return await state.clear()
    service_name, duration = row
    await state.update_data(service_id=service_id, service=service_name, duration_minutes=duration)
    cursor.execute("SELECT id, name FROM masters WHERE active = 1 ORDER BY id")
    masters = cursor.fetchall()
    buttons = []
    for master_id, master_name in masters:
        if get_available_slots(master_id, duration):
            buttons.append([InlineKeyboardButton(text=f"👩‍🦰 {master_name}", callback_data=f"bk_master_{master_id}")])
    if not buttons:
        await callback.message.edit_text(f"Свободных окошек пока нет 😔\nНапиши мастеру: {MASTER_USERNAME}")
        await callback.answer()
        return await state.clear()
    await state.set_state(Booking.choosing_master)
    await callback.message.edit_text(
        f"Услуга: {service_name} ({duration_label(duration)}).\nВыбери мастера:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )
    await callback.answer()


@dp.callback_query(Booking.choosing_master, F.data.startswith("bk_master_"))
async def master_chosen(callback: types.CallbackQuery, state: FSMContext):
    master_id = int(callback.data.rsplit("_", 1)[1])
    data = await state.get_data()
    cursor.execute("SELECT name FROM masters WHERE id = ? AND active = 1", (master_id,))
    master = cursor.fetchone()
    if not master:
        return await callback.answer("Мастер больше недоступен", show_alert=True)
    slots = get_available_slots(master_id, data["duration_minutes"])
    if not slots:
        return await callback.answer("У мастера больше нет подходящих окошек", show_alert=True)
    await state.update_data(master_id=master_id, master_name=master[0])
    await state.set_state(Booking.choosing_slot)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"📅 {day} — {time}", callback_data=f"slot_{slot_id}")]
        for slot_id, day, time in slots
    ])
    await callback.message.edit_text(
        f"Мастер: {master[0]}\nУслуга: {data['service']} ({duration_label(data['duration_minutes'])}).\n"
        "Выбери дату и время:",
        reply_markup=kb,
    )
    await callback.answer()


@dp.callback_query(Booking.choosing_slot, F.data.startswith("slot_"))
async def slot_chosen(callback: types.CallbackQuery, state: FSMContext):
    slot_id = int(callback.data.split("_")[1])
    data = await state.get_data()

    if "resched_b_id" in data:
        cursor.execute("BEGIN IMMEDIATE")
        cursor.execute("SELECT day, time, starts_at, master_id FROM slots WHERE id = ?", (slot_id,))
        slot = cursor.fetchone()
        cursor.execute(
            "SELECT service, day, time, client_name, phone, master_id, starts_at, duration_minutes, booking_version FROM bookings "
            "WHERE id = ? AND user_id = ? AND status = 'active'",
            (data["resched_b_id"], callback.from_user.id),
        )
        booking = cursor.fetchone()
        if not slot or not booking or not slot[2]:
            conn.rollback()
            return await callback.answer("Запись или окошко уже изменены. Начни заново.", show_alert=True)
        new_day, new_time, new_starts_at, new_master_id = slot
        service, old_day, old_time, name, phone, old_master_id, old_starts_at, duration, current_version = booking
        if current_version != data.get("booking_version"):
            conn.rollback()
            return await callback.answer("Запись уже была изменена. Начни перенос заново.", show_alert=True)
        valid_slots = get_available_slots(new_master_id, duration, exclude_booking_id=data["resched_b_id"])
        if not any(item[0] == slot_id for item in valid_slots):
            conn.rollback()
            return await callback.answer("Это время уже заняли или оно не подходит по длительности.", show_alert=True)
        cursor.execute("DELETE FROM slots WHERE id = ?", (slot_id,))
        if cursor.rowcount != 1:
            conn.rollback()
            return await callback.answer("Окошко уже заняли!", show_alert=True)
        cursor.execute(
            "UPDATE bookings SET day = ?, time = ?, master_id = ?, starts_at = ?, "
            "reminder_sent = 0, reminder_attempts = 0, attendance_confirmed = 0, "
            "booking_version = booking_version + 1 "
            "WHERE id = ? AND user_id = ? AND status = 'active' AND booking_version = ?",
            (new_day, new_time, new_master_id, new_starts_at, data["resched_b_id"], callback.from_user.id, current_version),
        )
        if cursor.rowcount != 1:
            conn.rollback()
            return await callback.answer("Не удалось перенести запись. Попробуй ещё раз.", show_alert=True)
        if old_starts_at and old_starts_at > utc_now_iso():
            cursor.execute(
                "INSERT OR IGNORE INTO slots (day, time, master_id, starts_at) VALUES (?, ?, ?, ?)",
                (old_day, old_time, old_master_id, old_starts_at),
            )
        conn.commit()
        await callback.answer()
        cursor.execute("SELECT name FROM masters WHERE id = ?", (new_master_id,))
        new_master = cursor.fetchone()
        new_master_name = new_master[0] if new_master else "Мастер"

        await callback.message.edit_text(
            f"✅ Запись успешно перенесена!\n\n"
            f"• Услуга: {service}\n"
            f"• Было: {old_day} в {old_time}\n"
            f"• Стало: {new_day} в {new_time}, мастер {new_master_name}"
        )
        tg_user = f"@{callback.from_user.username}" if callback.from_user.username else "скрыт"
        for admin_id in ADMIN_IDS:
            try:
                await bot.send_message(
                    admin_id,
                    f"🔄 Перенос записи!\n• Услуга: {service}\n• Клиент: {name} ({phone}, {tg_user})\n"
                    f"• Было: {old_day} в {old_time}\n• Стало: {new_day} в {new_time}, мастер {new_master_name}"
                )
            except Exception:
                pass
        return await state.clear()

    cursor.execute("SELECT day, time, starts_at, master_id FROM slots WHERE id = ?", (slot_id,))
    slot = cursor.fetchone()
    if not slot or not slot[2] or slot[3] != data.get("master_id"):
        return await callback.answer("Окошко уже заняли!", show_alert=True)
    new_day, new_time, starts_at, _ = slot
    valid_slots = get_available_slots(data["master_id"], data["duration_minutes"])
    if not any(item[0] == slot_id for item in valid_slots):
        return await callback.answer("Это время уже заняли или оно не подходит по длительности.", show_alert=True)
    await state.update_data(slot_id=slot_id, day=new_day, time=new_time, starts_at=starts_at)
    await state.set_state(Booking.entering_name)
    await callback.answer()
    await callback.message.edit_text(
        f"Мастер: {data.get('master_name', 'выбран')}\nВремя: {new_day} в {new_time}\nКак тебя зовут?"
    )



@dp.message(Booking.entering_name)
async def name_entered(message: types.Message, state: FSMContext):
    name = (message.text or "").strip()
    if not name:
        return await message.answer("Напиши, пожалуйста, имя текстом.")
    await state.update_data(name=name)
    await state.set_state(Booking.entering_phone)
    kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="📱 Отправить мой номер телефона", request_contact=True)]],
        resize_keyboard=True, one_time_keyboard=True
    )
    await message.answer("Нажми кнопку ниже, чтобы отправить номер, или введи вручную:", reply_markup=kb)


@dp.message(Booking.entering_phone)
async def phone_entered(message: types.Message, state: FSMContext):
    phone = message.contact.phone_number if message.contact else message.text
    if not phone or not phone.strip():
        return await message.answer("Отправь номер кнопкой или введи его текстом.")
    data = await state.get_data()
    uid = message.from_user.id
    tg_user = f"@{message.from_user.username}" if message.from_user.username else "скрыт"
    cursor.execute("BEGIN IMMEDIATE")
    cursor.execute(
        "SELECT b.id, b.service, b.day, b.time, COALESCE(m.name, 'Мастер не указан'), b.booking_version "
        "FROM bookings b LEFT JOIN masters m ON m.id = b.master_id "
        "WHERE b.user_id = ? AND b.status = 'active' ORDER BY b.id LIMIT 1",
        (uid,),
    )
    existing = cursor.fetchone()
    if existing:
        conn.rollback()
        await state.clear()
        b_id, srv, day, time, master_name, booking_version = existing
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔄 Перенести запись", callback_data=f"resched_{b_id}_{booking_version}")],
            [InlineKeyboardButton(text="❌ Отказаться от услуги", callback_data=f"cancelbook_{b_id}_{booking_version}")],
        ])
        return await message.answer(
            f"У тебя уже есть активная запись: {srv}, {master_name} ({day} в {time}).",
            reply_markup=kb,
        )
    cursor.execute(
        "SELECT s.day, s.time, s.starts_at, s.master_id, m.name "
        "FROM slots s JOIN masters m ON m.id = s.master_id "
        "WHERE s.id = ? AND m.active = 1",
        (data["slot_id"],),
    )
    slot = cursor.fetchone()
    if not slot or not slot[2] or slot[3] != data.get("master_id"):
        conn.rollback()
        await state.clear()
        return await message.answer("Это время уже недоступно. Нажми «✨ Записаться на процедуру», чтобы выбрать другое.", reply_markup=main_menu(uid))
    day, time, starts_at, master_id, master_name = slot
    valid_slots = get_available_slots(master_id, data["duration_minutes"])
    if not any(item[0] == data["slot_id"] for item in valid_slots):
        conn.rollback()
        await state.clear()
        return await message.answer("Это время уже заняли. Нажми «✨ Записаться на процедуру», чтобы выбрать другое.", reply_markup=main_menu(uid))
    cursor.execute("DELETE FROM slots WHERE id = ?", (data["slot_id"],))
    if cursor.rowcount != 1:
        conn.rollback()
        await state.clear()
        return await message.answer("Это время уже заняли. Нажми «✨ Записаться на процедуру», чтобы выбрать другое.", reply_markup=main_menu(uid))
    cursor.execute(
        "INSERT INTO bookings (user_id, service, day, time, client_name, phone, tg_username, status, "
        "master_id, starts_at, duration_minutes, reminder_sent, attendance_confirmed) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, 0, 0)",
        (uid, data["service"], day, time, data["name"], phone, tg_user, master_id, starts_at, data["duration_minutes"]),
    )
    conn.commit()
    extra = "\n\n📸 Можешь сразу отправить сюда фото своих волос при дневном свете — перешлю мастеру!" if "консультация" in data["service"].lower() else ""
    await message.answer(
        f"✅ Запись подтверждена!\n• Услуга: {data['service']} ({duration_label(data['duration_minutes'])})\n"
        f"• Мастер: {master_name}\n• {day} в {time}\n• {data['name']} ({phone}){extra}",
        reply_markup=main_menu(uid)
    )
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(
                admin_id,
                f"🔔 Новая запись!\n• {data['service']} ({duration_label(data['duration_minutes'])})\n"
                f"• Мастер: {master_name}\n• {day} в {time}\n• {data['name']} ({phone}, {tg_user})",
            )
        except Exception:
            pass
    await state.clear()


@dp.callback_query(F.data.startswith("confirmvisit_"))
async def client_confirm_visit(callback: types.CallbackQuery):
    callback_parts = callback.data.split("_")
    b_id = int(callback_parts[1])
    expected_version = int(callback_parts[2]) if len(callback_parts) > 2 else None
    cursor.execute(
        "SELECT service, day, time, client_name, user_id, booking_version, attendance_confirmed "
        "FROM bookings WHERE id = ? AND status = 'active'",
        (b_id,),
    )
    row = cursor.fetchone()
    if not row or row[4] != callback.from_user.id:
        return await callback.answer("Эта запись не найдена", show_alert=True)
    if expected_version is not None and expected_version != row[5]:
        return await callback.answer("Это напоминание устарело. Проверь актуальную запись в меню.", show_alert=True)
    if row[6]:
        return await callback.answer("Ты уже подтвердил(а) визит")
    cursor.execute(
        "UPDATE bookings SET attendance_confirmed = 1 "
        "WHERE id = ? AND user_id = ? AND status = 'active'",
        (b_id, callback.from_user.id),
    )
    conn.commit()
    await callback.answer("Спасибо за подтверждение!")
    await callback.message.edit_text("✅ Супер, ждём тебя вовремя! До встречи 💇‍♀️")
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(admin_id, f"✅ Клиент {row[3]} подтвердил(а) визит: {row[0]} ({row[1]} в {row[2]})")
        except Exception:
            pass


@dp.message(F.photo)
async def forward_hair_photo(message: types.Message):
    cursor.execute("SELECT client_name, phone FROM bookings WHERE user_id = ? AND status = 'active'", (message.from_user.id,))
    row = cursor.fetchone()
    if row:
        for admin_id in ADMIN_IDS:
            try:
                await bot.send_photo(admin_id, message.photo[-1].file_id, caption=f"📸 Фото волос от {row[0]} ({row[1]})")
            except Exception:
                pass
        await message.answer("Фото отправлено мастеру! 💇‍♀️")


async def reminder_worker():
    while True:
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
        # Keep the existing delayed follow-up reminders, too.
        cursor.execute("SELECT id, user_id, text FROM reminders WHERE send_at <= ?", (now_str,))
        for r_id, uid, text in cursor.fetchall():
            try:
                await bot.send_message(uid, text)
            except Exception:
                logging.exception("Failed to send scheduled follow-up reminder to %s", uid)
            cursor.execute("DELETE FROM reminders WHERE id = ?", (r_id,))
        conn.commit()

        now_utc = datetime.now(timezone.utc)
        now_iso = now_utc.isoformat(timespec="seconds")
        due_before = (now_utc + timedelta(hours=1)).isoformat(timespec="seconds")
        cursor.execute(
            "SELECT b.id, b.user_id, b.service, b.day, b.time, COALESCE(m.name, 'Мастер'), b.booking_version "
            "FROM bookings b LEFT JOIN masters m ON m.id = b.master_id "
            "WHERE b.status = 'active' AND b.user_id IS NOT NULL AND b.reminder_sent = 0 "
            "AND b.starts_at IS NOT NULL AND b.starts_at > ? AND b.starts_at <= ? "
            "ORDER BY b.starts_at",
            (now_iso, due_before),
        )
        due_bookings = cursor.fetchall()
        for booking_id, uid, service, day, time, master_name, booking_version in due_bookings:
            keyboard = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="✅ Подтверждаю, приду", callback_data=f"confirmvisit_{booking_id}_{booking_version}")],
                [InlineKeyboardButton(text="🔄 Перенести", callback_data=f"resched_{booking_id}_{booking_version}")],
                [InlineKeyboardButton(text="❌ Отказаться от услуги", callback_data=f"cancelbook_{booking_id}_{booking_version}")],
            ])
            try:
                await bot.send_message(
                    uid,
                    f"⏰ Напоминаем: примерно через час запись на «{service}» к мастеру {master_name} "
                    f"({day} в {time}). Подтверди, что придёшь, или перенеси/отмени запись.",
                    reply_markup=keyboard,
                )
                cursor.execute(
                    "UPDATE bookings SET reminder_sent = 1, reminder_attempts = reminder_attempts + 1 "
                    "WHERE id = ? AND reminder_sent = 0",
                    (booking_id,),
                )
            except Exception:
                logging.exception("Failed to send one-hour appointment reminder for booking %s", booking_id)
                cursor.execute(
                    "UPDATE bookings SET reminder_attempts = reminder_attempts + 1, "
                    "reminder_sent = CASE WHEN reminder_attempts + 1 >= 3 THEN -1 ELSE 0 END "
                    "WHERE id = ? AND reminder_sent = 0",
                    (booking_id,),
                )
            conn.commit()
        await asyncio.sleep(30)


async def health(request):
    return web.Response(text="Bot is running!")


async def main():
    asyncio.create_task(reminder_worker())
    app = web.Application(client_max_size=12 * 1024 * 1024)
    app.router.add_get("/", health)
    register_miniapp_api(
        app,
        bot=bot,
        bot_token=BOT_TOKEN,
        admin_ids=ADMIN_IDS,
        public_config={
            "name": "Наращивание волос Полоцк/Новополоцк",
            "instagram_url": INSTAGRAM_URL,
            "master_username": MASTER_USERNAME,
            "privacy_text": PRIVACY_TEXT,
            "timezone": os.getenv("BOT_TIMEZONE", "Europe/Minsk"),
        },
    )
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", int(os.getenv("PORT", "7860")))
    await site.start()
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())

