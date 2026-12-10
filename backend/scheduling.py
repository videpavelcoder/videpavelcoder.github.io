import os
from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo


TIMEZONE_NAME = os.getenv("BOT_TIMEZONE", "Europe/Minsk")
BOT_TIMEZONE = ZoneInfo(TIMEZONE_NAME)


def parse_service_date(value: str) -> date:
    value = value.strip()
    for date_format in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(value, date_format).date()
        except ValueError:
            continue
    raise ValueError("Введи дату в формате ГГГГ-ММ-ДД или ДД.ММ.ГГГГ.")


def parse_service_time(value: str) -> time:
    try:
        return datetime.strptime(value.strip(), "%H:%M").time()
    except ValueError as exc:
        raise ValueError("Введи время в формате ЧЧ:ММ, например 14:30.") from exc


def slot_datetime(date_value: str, time_value: str) -> tuple[str, str, str]:
    service_date = parse_service_date(date_value)
    service_time = parse_service_time(time_value)
    local_start = datetime.combine(service_date, service_time, tzinfo=BOT_TIMEZONE)
    if local_start <= datetime.now(BOT_TIMEZONE):
        raise ValueError("Нельзя добавить время, которое уже прошло.")
    starts_at_utc = local_start.astimezone(timezone.utc).isoformat(timespec="seconds")
    return service_date.strftime("%d.%m.%Y"), service_time.strftime("%H:%M"), starts_at_utc


def duration_label(minutes: int) -> str:
    hours, remainder = divmod(int(minutes), 60)
    if hours and remainder:
        return f"~ {hours} ч {remainder} мин"
    if hours:
        return f"~ {hours} ч"
    return f"~ {remainder} минут"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

