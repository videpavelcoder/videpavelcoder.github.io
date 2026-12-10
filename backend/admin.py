from datetime import datetime, timedelta
import sqlite3
from aiogram import Router, F, types
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from database import conn, cursor
from scheduling import duration_label, parse_service_date, slot_datetime

admin_router = Router()


class AdminStates(StatesGroup):
    waiting_new_price = State()
    waiting_new_duration = State()
    waiting_master_name = State()
    waiting_slot_day = State()
    waiting_slot_time = State()
    waiting_promo_title = State()
    waiting_promo_desc = State()
    waiting_broadcast = State()


def admin_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📋 Активные записи", callback_data="adm_bookings")],
        [InlineKeyboardButton(text="👩‍🦰 Мастера", callback_data="adm_masters")],
        [InlineKeyboardButton(text="➕ Добавить окошко", callback_data="adm_add_slot"),
         InlineKeyboardButton(text="🗑 Удалить окошко", callback_data="adm_del_slot")],
        [InlineKeyboardButton(text="💵 Цены и длительность", callback_data="adm_prices"),
         InlineKeyboardButton(text="🎁 Управление акциями", callback_data="adm_promos")],
        [InlineKeyboardButton(text="📢 Сделать рассылку", callback_data="adm_broadcast")]
    ])


@admin_router.message(F.text == "⚙️ Админ-панель")
async def open_admin(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer("⚙️ Панель управления:", reply_markup=admin_menu())


@admin_router.callback_query(F.data == "adm_back")
async def back_to_admin(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.edit_text("⚙️ Панель управления:", reply_markup=admin_menu())


@admin_router.callback_query(F.data == "adm_masters")
async def adm_masters_menu(callback: types.CallbackQuery):
    cursor.execute("SELECT id, name FROM masters WHERE active = 1 ORDER BY id")
    rows = cursor.fetchall()
    buttons = [[InlineKeyboardButton(text=f"👩‍🦰 {name}", callback_data=f"master_info_{master_id}")] for master_id, name in rows]
    buttons.append([InlineKeyboardButton(text="➕ Добавить мастера", callback_data="adm_add_master")])
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="adm_back")])
    await callback.message.edit_text("Мастера, которые принимают записи:", reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
    await callback.answer()


@admin_router.callback_query(F.data.startswith("master_info_"))
async def adm_master_info(callback: types.CallbackQuery):
    cursor.execute("SELECT name FROM masters WHERE id = ? AND active = 1", (int(callback.data.split("_")[2]),))
    row = cursor.fetchone()
    await callback.answer(row[0] if row else "Мастер не найден", show_alert=True)


@admin_router.callback_query(F.data == "adm_add_master")
async def adm_add_master_start(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.waiting_master_name)
    await callback.message.edit_text("Введи имя мастера (например: Анна):")
    await callback.answer()


@admin_router.message(AdminStates.waiting_master_name)
async def adm_save_master(message: types.Message, state: FSMContext):
    name = (message.text or "").strip()
    if not name:
        return await message.answer("Введи имя мастера текстом.")
    try:
        cursor.execute("INSERT INTO masters (name) VALUES (?)", (name,))
        conn.commit()
    except sqlite3.IntegrityError:
        conn.rollback()
        return await message.answer("Мастер с таким именем уже есть. Введи другое имя.")
    await state.clear()
    await message.answer(f"✅ Мастер «{name}» добавлен и доступен для записи.", reply_markup=admin_menu())


@admin_router.callback_query(F.data == "adm_bookings")
async def adm_show_bookings(callback: types.CallbackQuery):
    cursor.execute(
        "SELECT b.id, b.service, b.day, b.time, b.client_name, b.phone, "
        "COALESCE(m.name, 'Мастер не указан'), b.attendance_confirmed, b.duration_minutes, "
        "b.starts_at, b.reminder_sent "
        "FROM bookings b LEFT JOIN masters m ON m.id = b.master_id "
        "WHERE b.status = 'active' ORDER BY b.starts_at, b.id"
    )
    rows = cursor.fetchall()
    if not rows:
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ Назад", callback_data="adm_back")]])
        return await callback.message.edit_text("📋 Активных записей пока нет.", reply_markup=kb)
    await callback.message.edit_text(f"📋 Активные записи ({len(rows)}):")
    for b_id, srv, d, t, name, phone, master_name, confirmed, duration, starts_at, reminder_sent in rows:
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Выполнено", callback_data=f"done_{b_id}")]
        ])
        if confirmed:
            confirmation = "✅ клиент подтвердил визит"
        elif starts_at is None:
            confirmation = "⚠️ старая запись без точной даты, автонапоминание недоступно"
        elif reminder_sent == -1:
            confirmation = "⚠️ напоминание не доставлено"
        elif reminder_sent == 1:
            confirmation = "🔔 напоминание отправлено, ждём ответа"
        else:
            confirmation = "⏳ автонапоминание будет за час до записи"
        await callback.message.answer(
            f"📅 {d} в {t} — {srv} ({duration_label(duration)})\n"
            f"👩‍🦰 {master_name}\n👤 {name} ({phone})\n{confirmation}",
            reply_markup=kb,
        )
    await callback.answer()
@admin_router.callback_query(F.data.startswith("done_"))
async def adm_mark_done(callback: types.CallbackQuery):
    b_id = int(callback.data.split("_")[1])
    cursor.execute("SELECT user_id, service, client_name FROM bookings WHERE id = ?", (b_id,))
    row = cursor.fetchone()
    if not row:
        return await callback.answer("Уже закрыто", show_alert=True)
    uid, srv, name = row
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    cursor.execute("UPDATE bookings SET status = 'done', completed_at = ? WHERE id = ?", (now_str, b_id))
    if uid is not None and any(w in srv.lower() for w in ["наращивание", "загущение", "коррекция"]):
        remind_date = (datetime.now() + timedelta(days=45)).strftime("%Y-%m-%d %H:%M")
        msg = f"Привет, {name}! 💇‍♀️ Прошло 1.5 месяца с процедуры «{srv}». Пора записаться на коррекцию — жми «✨ Записаться на процедуру» 👇"
        cursor.execute("INSERT INTO reminders (user_id, text, send_at) VALUES (?, ?, ?)", (uid, msg, remind_date))
    conn.commit()
    await callback.message.edit_text(f"✅ Процедура для {name} ({srv}) выполнена!")


@admin_router.callback_query(F.data == "adm_broadcast")
async def adm_broadcast_start(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.waiting_broadcast)
    await callback.message.edit_text("📢 Введи текст рассылки (или напиши «отмена»):")


@admin_router.message(AdminStates.waiting_broadcast)
async def adm_broadcast_send(message: types.Message, state: FSMContext):
    if message.text.lower() == "отмена":
        await state.clear()
        return await message.answer("Отменено.", reply_markup=admin_menu())
    cursor.execute("SELECT user_id FROM users WHERE agreed = 1")
    users = cursor.fetchall()
    sent = 0
    for (uid,) in users:
        try:
            await message.bot.send_message(uid, message.text)
            sent += 1
        except Exception:
            pass
    await state.clear()
    await message.answer(f"✅ Доставлено: {sent} из {len(users)} чел.", reply_markup=admin_menu())

@admin_router.callback_query(F.data == "adm_prices")
async def adm_prices_list(callback: types.CallbackQuery):
    cursor.execute("SELECT id, name, price, duration_minutes FROM services ORDER BY id")
    buttons = [
        [InlineKeyboardButton(text=f"{n}: {p}, {duration_label(duration)}", callback_data=f"editprice_{i}")]
        for i, n, p, duration in cursor.fetchall()
    ]
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="adm_back")])
    await callback.message.edit_text("Выбери услугу для изменения цены и длительности:", reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))


@admin_router.callback_query(F.data.startswith("editprice_"))
async def adm_edit_price_start(callback: types.CallbackQuery, state: FSMContext):
    service_id = int(callback.data.split("_")[1])
    cursor.execute("SELECT duration_minutes FROM services WHERE id = ?", (service_id,))
    row = cursor.fetchone()
    if not row:
        return await callback.answer("Услуга не найдена", show_alert=True)
    await state.update_data(edit_srv_id=service_id, old_duration=row[0])
    await state.set_state(AdminStates.waiting_new_price)
    await callback.message.edit_text("Введи новую цену (например: 180 BYN) или «-», чтобы оставить текущую:")


@admin_router.message(AdminStates.waiting_new_price)
async def adm_save_new_price(message: types.Message, state: FSMContext):
    price = (message.text or "").strip()
    if not price:
        return await message.answer("Введи цену текстом или «-», чтобы оставить текущую.")
    data = await state.get_data()
    if price != "-":
        cursor.execute("UPDATE services SET price = ? WHERE id = ?", (price, data["edit_srv_id"]))
        conn.commit()
    await state.set_state(AdminStates.waiting_new_duration)
    await message.answer(
        f"Введи новую длительность в минутах (например: 90), или 0, чтобы оставить {data['old_duration']} мин. "
        "Длительность показывается как примерная."
    )


@admin_router.message(AdminStates.waiting_new_duration)
async def adm_save_new_duration(message: types.Message, state: FSMContext):
    try:
        duration = int((message.text or "").strip())
        if duration != 0 and not 5 <= duration <= 1440:
            raise ValueError
    except ValueError:
        return await message.answer("Введи 0 для сохранения текущего значения или число минут от 5 до 1440.")
    data = await state.get_data()
    if duration:
        cursor.execute("UPDATE services SET duration_minutes = ? WHERE id = ?", (duration, data["edit_srv_id"]))
        conn.commit()
    await state.clear()
    result_duration = duration or data["old_duration"]
    await message.answer(f"✅ Настройки услуги обновлены: {duration_label(result_duration)}.", reply_markup=admin_menu())


@admin_router.callback_query(F.data == "adm_promos")
async def adm_promos_menu(callback: types.CallbackQuery):
    cursor.execute("SELECT id, title FROM promos")
    buttons = [[InlineKeyboardButton(text=f"🗑 Удалить: {t}", callback_data=f"delpromo_{i}")] for i, t in cursor.fetchall()]
    buttons.append([InlineKeyboardButton(text="➕ Добавить акцию", callback_data="add_promo")])
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="adm_back")])
    await callback.message.edit_text("🎁 Управление акциями:", reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))


@admin_router.callback_query(F.data.startswith("delpromo_"))
async def adm_del_promo(callback: types.CallbackQuery):
    cursor.execute("DELETE FROM promos WHERE id = ?", (int(callback.data.split("_")[1]),))
    conn.commit()
    await callback.answer("Акция удалена!")
    await adm_promos_menu(callback)


@admin_router.callback_query(F.data == "add_promo")
async def adm_add_promo_start(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.waiting_promo_title)
    await callback.message.edit_text("Введи заголовок акции (например: -20% На первое посещение):")


@admin_router.message(AdminStates.waiting_promo_title)
async def adm_promo_title_entered(message: types.Message, state: FSMContext):
    await state.update_data(promo_title=message.text)
    await state.set_state(AdminStates.waiting_promo_desc)
    await message.answer("Теперь введи описание условий акции:")


@admin_router.message(AdminStates.waiting_promo_desc)
async def adm_promo_desc_entered(message: types.Message, state: FSMContext):
    data = await state.get_data()
    cursor.execute("INSERT INTO promos (title, description) VALUES (?, ?)", (data["promo_title"], message.text))
    conn.commit()
    await state.clear()
    await message.answer("✅ Новая акция добавлена!", reply_markup=admin_menu())


@admin_router.callback_query(F.data == "adm_add_slot")
async def adm_add_slot_start(callback: types.CallbackQuery, state: FSMContext):
    cursor.execute("SELECT id, name FROM masters WHERE active = 1 ORDER BY id")
    masters = cursor.fetchall()
    if not masters:
        return await callback.answer("Сначала добавь мастера", show_alert=True)
    buttons = [[InlineKeyboardButton(text=name, callback_data=f"adm_slot_master_{master_id}")] for master_id, name in masters]
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="adm_back")])
    await callback.message.edit_text("Для какого мастера добавить свободное время?", reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
    await callback.answer()


@admin_router.callback_query(F.data.startswith("adm_slot_master_"))
async def adm_slot_master_chosen(callback: types.CallbackQuery, state: FSMContext):
    master_id = int(callback.data.rsplit("_", 1)[1])
    cursor.execute("SELECT name FROM masters WHERE id = ? AND active = 1", (master_id,))
    row = cursor.fetchone()
    if not row:
        return await callback.answer("Мастер не найден", show_alert=True)
    await state.update_data(slot_master_id=master_id)
    await state.set_state(AdminStates.waiting_slot_day)
    await callback.message.edit_text(f"Мастер: {row[0]}\nВведи дату (ГГГГ-ММ-ДД или ДД.ММ.ГГГГ):")
    await callback.answer()


@admin_router.message(AdminStates.waiting_slot_day)
async def adm_slot_day_entered(message: types.Message, state: FSMContext):
    try:
        selected_date = parse_service_date(message.text or "")
    except ValueError as exc:
        return await message.answer(str(exc))
    await state.update_data(new_slot_day=selected_date.isoformat())
    await state.set_state(AdminStates.waiting_slot_time)
    await message.answer("Введи время по Минску в формате ЧЧ:ММ (например: 14:30):")


@admin_router.message(AdminStates.waiting_slot_time)
async def adm_slot_time_entered(message: types.Message, state: FSMContext):
    data = await state.get_data()
    try:
        day, time, starts_at = slot_datetime(data["new_slot_day"], message.text or "")
    except ValueError as exc:
        return await message.answer(str(exc))
    try:
        cursor.execute("BEGIN IMMEDIATE")
        cursor.execute("SELECT 1 FROM masters WHERE id = ? AND active = 1", (data["slot_master_id"],))
        if not cursor.fetchone():
            conn.rollback()
            await state.clear()
            return await message.answer("Мастер больше не активен.", reply_markup=admin_menu())
        cursor.execute(
            "INSERT INTO slots (day, time, master_id, starts_at) VALUES (?, ?, ?, ?)",
            (day, time, data["slot_master_id"], starts_at),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.rollback()
        return await message.answer("У этого мастера такое окошко уже добавлено. Введи другое время:")
    await state.clear()
    await message.answer(f"✅ Добавлено: {day} в {time}", reply_markup=admin_menu())


@admin_router.callback_query(F.data == "adm_del_slot")
async def adm_del_slot_list(callback: types.CallbackQuery):
    cursor.execute("SELECT s.id, s.day, s.time, COALESCE(m.name, 'Мастер') FROM slots s LEFT JOIN masters m ON m.id = s.master_id ORDER BY s.starts_at, s.id")
    slots = cursor.fetchall()
    if not slots:
        return await callback.answer("Окошек нет", show_alert=True)
    buttons = [[InlineKeyboardButton(text=f"❌ {d} {t} — {master}", callback_data=f"delslot_{i}")] for i, d, t, master in slots]
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="adm_back")])
    await callback.message.edit_text("Нажми на окошко для удаления:", reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))


@admin_router.callback_query(F.data.startswith("delslot_"))
async def adm_del_slot_confirm(callback: types.CallbackQuery):
    cursor.execute("DELETE FROM slots WHERE id = ?", (int(callback.data.split("_")[1]),))
    conn.commit()
    await callback.answer("Удалено!")
    await adm_del_slot_list(callback)



