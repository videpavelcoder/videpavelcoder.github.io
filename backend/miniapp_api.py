"""Authenticated JSON API used by the Telegram Mini App."""

import hashlib
import hmac
import json
import logging
import os
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl

from aiohttp import web
from aiogram.types import BufferedInputFile

from database import conn, cursor
from scheduling import duration_label, slot_datetime, utc_now_iso


logger = logging.getLogger(__name__)
API_PREFIX = "/api"
MAX_INIT_DATA_AGE_SECONDS = int(os.getenv("MINIAPP_INIT_DATA_MAX_AGE", "86400"))
MAX_PHOTO_BYTES = 10 * 1024 * 1024
MINIAPP_DIR = Path(__file__).resolve().parent / "miniapp"


class ApiError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def _validate_init_data(raw_init_data: str, bot_token: str) -> dict:
    if not raw_init_data or not bot_token:
        raise ApiError("Открой приложение из Telegram", 401)
    try:
        pairs = parse_qsl(raw_init_data, keep_blank_values=True, strict_parsing=True)
    except ValueError as exc:
        raise ApiError("Некорректные данные Telegram", 401) from exc
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ApiError("Некорректные данные Telegram", 401)

    supplied_hash = values.pop("hash", None)
    if not supplied_hash:
        raise ApiError("Подпись Telegram отсутствует", 401)

    check_string = "\n".join(f"{key}={value}" for key, value in sorted(values.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    expected_hash = hmac.new(secret_key, check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected_hash, supplied_hash):
        raise ApiError("Подпись Telegram недействительна", 401)

    try:
        auth_date = int(values["auth_date"])
        user = json.loads(values["user"])
        user_id = int(user["id"])
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ApiError("В данных Telegram нет пользователя", 401) from exc

    now = int(time.time())
    if auth_date > now + 60 or now - auth_date > MAX_INIT_DATA_AGE_SECONDS:
        raise ApiError("Данные Telegram устарели. Закрой и снова открой приложение.", 401)
    if user_id <= 0:
        raise ApiError("Некорректный Telegram ID", 401)
    return user


@web.middleware
async def _api_errors(request: web.Request, handler):
    try:
        return await handler(request)
    except ApiError as exc:
        return web.json_response({"error": exc.message}, status=exc.status)
    except web.HTTPException as exc:
        return web.json_response({"error": exc.reason or "Ошибка запроса"}, status=exc.status)
    except Exception:
        logger.exception("Mini App API request failed: %s %s", request.method, request.path)
        return web.json_response({"error": "Внутренняя ошибка сервера"}, status=500)


@web.middleware
async def _telegram_auth(request: web.Request, handler):
    if request.path == f"{API_PREFIX}/health" or request.path == "/miniapp" or request.path.startswith("/miniapp/"):
        return await handler(request)
    authorization = request.headers.get("Authorization", "")
    scheme, _, init_data = authorization.partition(" ")
    if scheme.lower() != "tma" or not init_data:
        raise ApiError("Требуется открыть Mini App из Telegram", 401)
    user = _validate_init_data(init_data, request.app["miniapp_bot_token"])
    request["telegram_user"] = user
    return await handler(request)


@web.middleware
async def _cors(request: web.Request, handler):
    if not request.path.startswith(f"{API_PREFIX}/"):
        return await handler(request)
    origin = request.headers.get("Origin", "")
    allowed_origins = request.app["miniapp_allowed_origins"]
    if request.method == "OPTIONS":
        if origin not in allowed_origins:
            return web.json_response({"error": "Origin is not allowed"}, status=403)
        return web.Response(status=204, headers={
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Methods": "GET, POST, PATCH, DELETE, OPTIONS",
            "Access-Control-Allow-Headers": "Authorization, Content-Type",
            "Access-Control-Max-Age": "600",
            "Vary": "Origin",
        })
    response = await handler(request)
    if origin and origin in allowed_origins:
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Vary"] = "Origin"
    return response


def _require_admin(request: web.Request) -> None:
    if int(request["telegram_user"]["id"]) not in request.app["miniapp_admin_ids"]:
        raise ApiError("Недостаточно прав", 403)


async def _json_body(request: web.Request) -> dict:
    try:
        body = await request.json()
    except (json.JSONDecodeError, web.HTTPBadRequest) as exc:
        raise ApiError("Ожидается JSON-запрос") from exc
    if not isinstance(body, dict):
        raise ApiError("Тело запроса должно быть JSON-объектом")
    return body


def _available_slots(master_id: int, duration_minutes: int, exclude_booking_id: int | None = None):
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
    bookings = [row for row in cursor.fetchall() if row[0] != exclude_booking_id]

    now = datetime.now(timezone.utc)
    available = []
    for slot_id, day, clock_time, starts_at in slots:
        start = datetime.fromisoformat(starts_at)
        if start <= now:
            continue
        end = start + timedelta(minutes=duration_minutes)
        if any(
            start < datetime.fromisoformat(booked_start) + timedelta(minutes=booked_duration or 60)
            and datetime.fromisoformat(booked_start) < end
            for _, booked_start, booked_duration in bookings
        ):
            continue
        available.append({"id": slot_id, "date": day, "time": clock_time, "starts_at": starts_at})
    return available


def _service_dict(row) -> dict:
    service_id, name, price, duration = row
    return {
        "id": service_id,
        "name": name,
        "price": price,
        "duration_minutes": duration,
        "duration_label": duration_label(duration),
    }


def _booking_dict(row) -> dict:
    (
        booking_id, service, day, clock_time, client_name, phone, status,
        master_id, master_name, duration, confirmed, starts_at, version,
    ) = row
    return {
        "id": booking_id,
        "service": service,
        "date": day,
        "time": clock_time,
        "client_name": client_name,
        "phone": phone,
        "status": status,
        "master_id": master_id,
        "master_name": master_name,
        "duration_minutes": duration,
        "duration_label": duration_label(duration),
        "attendance_confirmed": bool(confirmed),
        "starts_at": starts_at,
        "version": version,
    }


BOOKING_SELECT = (
    "SELECT b.id, b.service, b.day, b.time, b.client_name, b.phone, b.status, b.master_id, "
    "COALESCE(m.name, 'Мастер не указан'), b.duration_minutes, b.attendance_confirmed, "
    "b.starts_at, b.booking_version FROM bookings b "
    "LEFT JOIN masters m ON m.id = b.master_id "
)


async def health(_request: web.Request) -> web.Response:
    return web.json_response({"ok": True, "service": "miniapp-api"})


async def miniapp_index(_request: web.Request) -> web.Response:
    return web.FileResponse(MINIAPP_DIR / "index.html")


async def bootstrap(request: web.Request) -> web.Response:
    user_id = int(request["telegram_user"]["id"])
    cursor.execute("SELECT agreed FROM users WHERE user_id = ?", (user_id,))
    agreed_row = cursor.fetchone()
    cursor.execute("SELECT id, name, price, duration_minutes FROM services ORDER BY id")
    services = [_service_dict(row) for row in cursor.fetchall()]
    cursor.execute("SELECT id, name FROM masters WHERE active = 1 ORDER BY id")
    masters = [{"id": row[0], "name": row[1]} for row in cursor.fetchall()]
    cursor.execute("SELECT id, title, description FROM promos ORDER BY id")
    promos = [{"id": row[0], "title": row[1], "description": row[2]} for row in cursor.fetchall()]
    cursor.execute(BOOKING_SELECT + "WHERE b.user_id = ? AND b.status = 'active' ORDER BY b.id LIMIT 1", (user_id,))
    booking = cursor.fetchone()
    config = request.app["miniapp_public_config"]
    return web.json_response({
        "user": {
            "id": user_id,
            "first_name": request["telegram_user"].get("first_name", ""),
            "agreed": bool(agreed_row and agreed_row[0]),
            "is_admin": user_id in request.app["miniapp_admin_ids"],
        },
        "business": config,
        "services": services,
        "masters": masters,
        "promos": promos,
        "active_booking": _booking_dict(booking) if booking else None,
    })


async def accept_privacy(request: web.Request) -> web.Response:
    user_id = int(request["telegram_user"]["id"])
    cursor.execute("INSERT OR REPLACE INTO users (user_id, agreed) VALUES (?, 1)", (user_id,))
    conn.commit()
    return web.json_response({"ok": True, "agreed": True})


async def available_times(request: web.Request) -> web.Response:
    try:
        service_id = int(request.query["service_id"])
        master_id = int(request.query["master_id"])
    except (KeyError, ValueError) as exc:
        raise ApiError("Нужны service_id и master_id") from exc
    cursor.execute("SELECT duration_minutes FROM services WHERE id = ?", (service_id,))
    service = cursor.fetchone()
    cursor.execute("SELECT 1 FROM masters WHERE id = ? AND active = 1", (master_id,))
    master = cursor.fetchone()
    if not service or not master:
        raise ApiError("Услуга или мастер не найдены", 404)
    return web.json_response({"slots": _available_slots(master_id, service[0])})


async def my_bookings(request: web.Request) -> web.Response:
    user_id = int(request["telegram_user"]["id"])
    cursor.execute(BOOKING_SELECT + "WHERE b.user_id = ? ORDER BY COALESCE(b.starts_at, '' ) DESC, b.id DESC", (user_id,))
    return web.json_response({"bookings": [_booking_dict(row) for row in cursor.fetchall()]})


async def create_booking(request: web.Request) -> web.Response:
    data = await _json_body(request)
    user = request["telegram_user"]
    user_id = int(user["id"])
    if len(str(data.get("client_name", "")).strip()) < 2:
        raise ApiError("Укажи имя")
    phone = str(data.get("phone", "")).strip()
    if not phone or len(phone) > 40:
        raise ApiError("Укажи номер телефона")
    try:
        service_id = int(data["service_id"])
        master_id = int(data["master_id"])
        slot_id = int(data["slot_id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ApiError("Нужны service_id, master_id и slot_id") from exc

    cursor.execute("SELECT agreed FROM users WHERE user_id = ?", (user_id,))
    consent = cursor.fetchone()
    if not consent or not consent[0]:
        raise ApiError("Сначала прими политику конфиденциальности", 403)

    cursor.execute("BEGIN IMMEDIATE")
    try:
        cursor.execute("SELECT name, duration_minutes FROM services WHERE id = ?", (service_id,))
        service = cursor.fetchone()
        cursor.execute("SELECT name FROM masters WHERE id = ? AND active = 1", (master_id,))
        master = cursor.fetchone()
        cursor.execute("SELECT day, time, starts_at FROM slots WHERE id = ? AND master_id = ?", (slot_id, master_id))
        slot = cursor.fetchone()
        if not service or not master or not slot or not slot[2]:
            raise ApiError("Выбранное время уже недоступно", 409)
        cursor.execute("SELECT 1 FROM bookings WHERE user_id = ? AND status = 'active' LIMIT 1", (user_id,))
        if cursor.fetchone():
            raise ApiError("У тебя уже есть активная запись", 409)
        if not any(item["id"] == slot_id for item in _available_slots(master_id, service[1])):
            raise ApiError("Время уже заняли или оно не подходит по длительности", 409)
        cursor.execute("DELETE FROM slots WHERE id = ? AND master_id = ?", (slot_id, master_id))
        if cursor.rowcount != 1:
            raise ApiError("Время уже заняли", 409)
        username = user.get("username")
        tg_username = f"@{username}" if username else "скрыт"
        cursor.execute(
            "INSERT INTO bookings (user_id, service, day, time, client_name, phone, tg_username, status, "
            "master_id, starts_at, duration_minutes, reminder_sent, reminder_attempts, booking_version, attendance_confirmed) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, 0, 0, 0, 0)",
            (user_id, service[0], slot[0], slot[1], str(data["client_name"]).strip(), phone, tg_username,
             master_id, slot[2], service[1]),
        )
        booking_id = cursor.lastrowid
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    bot = request.app["miniapp_bot"]
    for admin_id in request.app["miniapp_admin_ids"]:
        try:
            await bot.send_message(
                admin_id,
                f"🔔 Новая запись через Mini App!\n• {service[0]} ({duration_label(service[1])})\n"
                f"• Мастер: {master[0]}\n• {slot[0]} в {slot[1]}\n"
                f"• {str(data['client_name']).strip()} ({phone}, {tg_username})",
            )
        except Exception:
            logger.exception("Could not notify admin %s about booking %s", admin_id, booking_id)
    return web.json_response({"ok": True, "booking_id": booking_id}, status=201)


async def _booking_for_owner(request: web.Request, booking_id: int):
    user_id = int(request["telegram_user"]["id"])
    cursor.execute(
        "SELECT id, service, day, time, client_name, phone, master_id, starts_at, duration_minutes, booking_version, status "
        "FROM bookings WHERE id = ? AND user_id = ?",
        (booking_id, user_id),
    )
    row = cursor.fetchone()
    if not row:
        raise ApiError("Запись не найдена", 404)
    return row


async def cancel_booking(request: web.Request) -> web.Response:
    booking_id = int(request.match_info["booking_id"])
    data = await _json_body(request)
    booking = await _booking_for_owner(request, booking_id)
    if booking[10] != "active":
        raise ApiError("Запись уже закрыта", 409)
    expected_version = int(data.get("version", -1))
    if expected_version != booking[9]:
        raise ApiError("Запись уже изменилась. Обнови данные.", 409)
    cursor.execute("BEGIN IMMEDIATE")
    cursor.execute(
        "DELETE FROM bookings WHERE id = ? AND user_id = ? AND status = 'active' AND booking_version = ?",
        (booking_id, int(request["telegram_user"]["id"]), expected_version),
    )
    if cursor.rowcount != 1:
        conn.rollback()
        raise ApiError("Запись уже изменилась", 409)
    if booking[7] and booking[7] > utc_now_iso():
        cursor.execute(
            "INSERT OR IGNORE INTO slots (day, time, master_id, starts_at) VALUES (?, ?, ?, ?)",
            (booking[2], booking[3], booking[6], booking[7]),
        )
    conn.commit()
    bot = request.app["miniapp_bot"]
    for admin_id in request.app["miniapp_admin_ids"]:
        try:
            await bot.send_message(admin_id, f"❌ Клиент отказался от услуги через Mini App: {booking[1]} ({booking[2]} в {booking[3]}) — {booking[4]} ({booking[5]})")
        except Exception:
            logger.exception("Could not notify admin %s about canceled booking %s", admin_id, booking_id)
    return web.json_response({"ok": True})


async def confirm_booking(request: web.Request) -> web.Response:
    booking_id = int(request.match_info["booking_id"])
    data = await _json_body(request)
    booking = await _booking_for_owner(request, booking_id)
    if booking[10] != "active":
        raise ApiError("Запись уже закрыта", 409)
    if int(data.get("version", -1)) != booking[9]:
        raise ApiError("Запись уже изменилась. Обнови данные.", 409)
    cursor.execute("UPDATE bookings SET attendance_confirmed = 1 WHERE id = ? AND user_id = ? AND status = 'active'", (booking_id, int(request["telegram_user"]["id"])))
    conn.commit()
    for admin_id in request.app["miniapp_admin_ids"]:
        try:
            await request.app["miniapp_bot"].send_message(admin_id, f"✅ Клиент {booking[4]} подтвердил визит: {booking[1]} ({booking[2]} в {booking[3]})")
        except Exception:
            logger.exception("Could not notify admin %s about confirmation %s", admin_id, booking_id)
    return web.json_response({"ok": True, "attendance_confirmed": True})


async def reschedule_booking(request: web.Request) -> web.Response:
    booking_id = int(request.match_info["booking_id"])
    data = await _json_body(request)
    booking = await _booking_for_owner(request, booking_id)
    if booking[10] != "active":
        raise ApiError("Запись уже закрыта", 409)
    if int(data.get("version", -1)) != booking[9]:
        raise ApiError("Запись уже изменилась. Обнови данные.", 409)
    try:
        slot_id = int(data["slot_id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ApiError("Нужен slot_id") from exc
    cursor.execute("BEGIN IMMEDIATE")
    try:
        cursor.execute("SELECT day, time, starts_at, master_id FROM slots WHERE id = ?", (slot_id,))
        slot = cursor.fetchone()
        if not slot or not slot[2] or not any(item["id"] == slot_id for item in _available_slots(slot[3], booking[8], exclude_booking_id=booking_id)):
            raise ApiError("Выбранное время уже недоступно", 409)
        cursor.execute("DELETE FROM slots WHERE id = ?", (slot_id,))
        cursor.execute(
            "UPDATE bookings SET day = ?, time = ?, master_id = ?, starts_at = ?, reminder_sent = 0, "
            "reminder_attempts = 0, attendance_confirmed = 0, booking_version = booking_version + 1 "
            "WHERE id = ? AND user_id = ? AND status = 'active' AND booking_version = ?",
            (slot[0], slot[1], slot[3], slot[2], booking_id, int(request["telegram_user"]["id"]), booking[9]),
        )
        if cursor.rowcount != 1:
            raise ApiError("Запись уже изменилась", 409)
        if booking[7] and booking[7] > utc_now_iso():
            cursor.execute("INSERT OR IGNORE INTO slots (day, time, master_id, starts_at) VALUES (?, ?, ?, ?)", (booking[2], booking[3], booking[6], booking[7]))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    for admin_id in request.app["miniapp_admin_ids"]:
        try:
            await request.app["miniapp_bot"].send_message(
                admin_id,
                f"🔄 Клиент перенёс запись через Mini App: {booking[1]} — {booking[2]} в {booking[3]} → "
                f"{slot[0]} в {slot[1]}.",
            )
        except Exception:
            logger.exception("Could not notify admin %s about rescheduled booking %s", admin_id, booking_id)
    return web.json_response({"ok": True, "date": slot[0], "time": slot[1], "master_id": slot[3], "version": booking[9] + 1})


async def upload_consultation_photo(request: web.Request) -> web.Response:
    reader = await request.multipart()
    field = await reader.next()
    if field is None or field.name != "photo":
        raise ApiError("Пришли изображение в поле photo")
    content_type = field.headers.get("Content-Type", "")
    if not content_type.startswith("image/"):
        raise ApiError("Поддерживаются только изображения")
    content = await field.read(decode=False)
    if not content or len(content) > MAX_PHOTO_BYTES:
        raise ApiError("Размер изображения должен быть не больше 10 МБ")
    user_id = int(request["telegram_user"]["id"])
    cursor.execute("SELECT client_name, phone FROM bookings WHERE user_id = ? AND status = 'active' ORDER BY id DESC LIMIT 1", (user_id,))
    booking = cursor.fetchone()
    if not booking:
        raise ApiError("Сначала оформи активную запись", 409)
    sent = 0
    for admin_id in request.app["miniapp_admin_ids"]:
        try:
            image = BufferedInputFile(content, filename="consultation.jpg")
            await request.app["miniapp_bot"].send_photo(admin_id, image, caption=f"📸 Фото для консультации от {booking[0]} ({booking[1]})")
            sent += 1
        except Exception:
            logger.exception("Could not forward consultation photo to admin %s", admin_id)
    if not sent:
        raise ApiError("Не удалось отправить фото мастеру", 502)
    return web.json_response({"ok": True})


async def admin_bookings(request: web.Request) -> web.Response:
    _require_admin(request)
    cursor.execute(BOOKING_SELECT + "WHERE b.status = 'active' ORDER BY COALESCE(b.starts_at, ''), b.id")
    return web.json_response({"bookings": [_booking_dict(row) for row in cursor.fetchall()]})


async def admin_slots(request: web.Request) -> web.Response:
    _require_admin(request)
    cursor.execute(
        "SELECT s.id, s.day, s.time, s.starts_at, s.master_id, m.name "
        "FROM slots s LEFT JOIN masters m ON m.id = s.master_id "
        "ORDER BY COALESCE(s.starts_at, ''), s.id"
    )
    slots = [
        {"id": row[0], "date": row[1], "time": row[2], "starts_at": row[3], "master_id": row[4], "master_name": row[5]}
        for row in cursor.fetchall()
    ]
    return web.json_response({"slots": slots})


async def admin_complete_booking(request: web.Request) -> web.Response:
    _require_admin(request)
    booking_id = int(request.match_info["booking_id"])
    cursor.execute("SELECT user_id, service, client_name FROM bookings WHERE id = ? AND status = 'active'", (booking_id,))
    booking = cursor.fetchone()
    if not booking:
        raise ApiError("Активная запись не найдена", 404)
    user_id, service, client_name = booking
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    cursor.execute("UPDATE bookings SET status = 'done', completed_at = ? WHERE id = ?", (now, booking_id))
    if user_id is not None and any(word in service.lower() for word in ("наращивание", "загущение", "коррекция")):
        remind_at = (datetime.now() + timedelta(days=45)).strftime("%Y-%m-%d %H:%M")
        text = f"Привет, {client_name}! 💇‍♀️ Пора записаться на коррекцию после процедуры «{service}». Нажми «Записаться» в боте."
        cursor.execute("INSERT INTO reminders (user_id, text, send_at) VALUES (?, ?, ?)", (user_id, text, remind_at))
    conn.commit()
    return web.json_response({"ok": True})


async def admin_add_master(request: web.Request) -> web.Response:
    _require_admin(request)
    data = await _json_body(request)
    name = str(data.get("name", "")).strip()
    if not name or len(name) > 100:
        raise ApiError("Укажи имя мастера длиной до 100 символов")
    try:
        cursor.execute("INSERT INTO masters (name) VALUES (?)", (name,))
        conn.commit()
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise ApiError("Мастер с таким именем уже добавлен", 409) from exc
    return web.json_response({"ok": True, "id": cursor.lastrowid, "name": name}, status=201)


async def admin_add_slot(request: web.Request) -> web.Response:
    _require_admin(request)
    data = await _json_body(request)
    try:
        master_id = int(data["master_id"])
        day = str(data["date"]).strip()
        clock_time = str(data["time"]).strip()
    except (KeyError, TypeError, ValueError) as exc:
        raise ApiError("Укажи master_id, date и time") from exc
    try:
        day, clock_time, starts_at = slot_datetime(day, clock_time)
    except ValueError as exc:
        raise ApiError(str(exc)) from exc
    cursor.execute("SELECT 1 FROM masters WHERE id = ? AND active = 1", (master_id,))
    if not cursor.fetchone():
        raise ApiError("Мастер не найден", 404)
    try:
        cursor.execute("INSERT INTO slots (day, time, master_id, starts_at) VALUES (?, ?, ?, ?)", (day, clock_time, master_id, starts_at))
        conn.commit()
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise ApiError("Это окошко уже добавлено", 409) from exc
    return web.json_response({"ok": True, "id": cursor.lastrowid}, status=201)


async def admin_delete_slot(request: web.Request) -> web.Response:
    _require_admin(request)
    slot_id = int(request.match_info["slot_id"])
    cursor.execute("DELETE FROM slots WHERE id = ?", (slot_id,))
    conn.commit()
    if not cursor.rowcount:
        raise ApiError("Окошко не найдено", 404)
    return web.json_response({"ok": True})


async def admin_update_service(request: web.Request) -> web.Response:
    _require_admin(request)
    service_id = int(request.match_info["service_id"])
    data = await _json_body(request)
    price = str(data.get("price", "")).strip()
    try:
        duration = int(data["duration_minutes"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ApiError("Нужна длительность в минутах") from exc
    if not price or len(price) > 80 or not 5 <= duration <= 1440:
        raise ApiError("Проверь цену и длительность от 5 до 1440 минут")
    cursor.execute("UPDATE services SET price = ?, duration_minutes = ? WHERE id = ?", (price, duration, service_id))
    conn.commit()
    if not cursor.rowcount:
        raise ApiError("Услуга не найдена", 404)
    return web.json_response({"ok": True})


async def admin_add_promo(request: web.Request) -> web.Response:
    _require_admin(request)
    data = await _json_body(request)
    title = str(data.get("title", "")).strip()
    description = str(data.get("description", "")).strip()
    if not title or not description or len(title) > 150 or len(description) > 2000:
        raise ApiError("Укажи заголовок и описание акции")
    cursor.execute("INSERT INTO promos (title, description) VALUES (?, ?)", (title, description))
    conn.commit()
    return web.json_response({"ok": True, "id": cursor.lastrowid}, status=201)


async def admin_delete_promo(request: web.Request) -> web.Response:
    _require_admin(request)
    promo_id = int(request.match_info["promo_id"])
    cursor.execute("DELETE FROM promos WHERE id = ?", (promo_id,))
    conn.commit()
    if not cursor.rowcount:
        raise ApiError("Акция не найдена", 404)
    return web.json_response({"ok": True})


async def admin_broadcast(request: web.Request) -> web.Response:
    _require_admin(request)
    data = await _json_body(request)
    text = str(data.get("text", "")).strip()
    if not text or len(text) > 4000:
        raise ApiError("Текст рассылки должен быть от 1 до 4000 символов")
    cursor.execute("SELECT user_id FROM users WHERE agreed = 1")
    users = [row[0] for row in cursor.fetchall()]
    sent = 0
    bot = request.app["miniapp_bot"]
    for user_id in users:
        try:
            await bot.send_message(user_id, text)
            sent += 1
        except Exception:
            logger.exception("Broadcast delivery failed for user %s", user_id)
    return web.json_response({"sent": sent, "total": len(users)})


def register_miniapp_api(app: web.Application, *, bot, bot_token: str, admin_ids, public_config=None) -> None:
    """Attach Mini App endpoints before aiohttp's AppRunner.setup()."""
    app["miniapp_bot"] = bot
    app["miniapp_bot_token"] = bot_token
    app["miniapp_admin_ids"] = {int(admin_id) for admin_id in admin_ids}
    app["miniapp_public_config"] = public_config or {}
    app["miniapp_allowed_origins"] = {
        origin.strip().rstrip("/")
        for origin in os.getenv("MINIAPP_ALLOWED_ORIGINS", "").split(",")
        if origin.strip()
    }
    app.middlewares.extend([_cors, _api_errors, _telegram_auth])

    app.router.add_get("/miniapp", lambda _request: web.HTTPFound("/miniapp/"))
    app.router.add_get("/miniapp/", miniapp_index)
    app.router.add_static("/miniapp/assets/", MINIAPP_DIR / "assets", name="miniapp-assets")

    app.router.add_get(f"{API_PREFIX}/health", health)
    app.router.add_get(f"{API_PREFIX}/bootstrap", bootstrap)
    app.router.add_post(f"{API_PREFIX}/consent", accept_privacy)
    app.router.add_get(f"{API_PREFIX}/slots", available_times)
    app.router.add_get(f"{API_PREFIX}/bookings", my_bookings)
    app.router.add_post(f"{API_PREFIX}/bookings", create_booking)
    app.router.add_post(f"{API_PREFIX}/bookings/{{booking_id:\\d+}}/cancel", cancel_booking)
    app.router.add_post(f"{API_PREFIX}/bookings/{{booking_id:\\d+}}/confirm", confirm_booking)
    app.router.add_post(f"{API_PREFIX}/bookings/{{booking_id:\\d+}}/reschedule", reschedule_booking)
    app.router.add_post(f"{API_PREFIX}/consultation/photo", upload_consultation_photo)

    app.router.add_get(f"{API_PREFIX}/admin/bookings", admin_bookings)
    app.router.add_get(f"{API_PREFIX}/admin/slots", admin_slots)
    app.router.add_post(f"{API_PREFIX}/admin/bookings/{{booking_id:\\d+}}/complete", admin_complete_booking)
    app.router.add_post(f"{API_PREFIX}/admin/masters", admin_add_master)
    app.router.add_post(f"{API_PREFIX}/admin/slots", admin_add_slot)
    app.router.add_delete(f"{API_PREFIX}/admin/slots/{{slot_id:\\d+}}", admin_delete_slot)
    app.router.add_patch(f"{API_PREFIX}/admin/services/{{service_id:\\d+}}", admin_update_service)
    app.router.add_post(f"{API_PREFIX}/admin/promos", admin_add_promo)
    app.router.add_delete(f"{API_PREFIX}/admin/promos/{{promo_id:\\d+}}", admin_delete_promo)
    app.router.add_post(f"{API_PREFIX}/admin/broadcast", admin_broadcast)

