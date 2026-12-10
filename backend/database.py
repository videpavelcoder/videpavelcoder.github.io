import os
import sqlite3
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
configured_db_path = os.getenv("DATABASE_PATH")
DB_PATH = Path(configured_db_path).expanduser() if configured_db_path else BASE_DIR / "salon.db"
if not DB_PATH.is_absolute():
    DB_PATH = (BASE_DIR / DB_PATH).resolve()
DB_PATH.parent.mkdir(parents=True, exist_ok=True)

conn = sqlite3.connect(str(DB_PATH), timeout=30)
cursor = conn.cursor()
cursor.execute("PRAGMA busy_timeout = 30000")


def _ensure_column(table: str, column: str, declaration: str) -> bool:
    columns = {row[1] for row in cursor.execute(f"PRAGMA table_info({table})")}
    if column in columns:
        return False
    cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")
    return True


cursor.execute("CREATE TABLE IF NOT EXISTS users (user_id INTEGER PRIMARY KEY, agreed INTEGER NOT NULL DEFAULT 0)")
cursor.execute(
    "CREATE TABLE IF NOT EXISTS services ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, price TEXT NOT NULL, "
    "duration_minutes INTEGER NOT NULL DEFAULT 60)"
)
cursor.execute(
    "CREATE TABLE IF NOT EXISTS masters ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, active INTEGER NOT NULL DEFAULT 1)"
)
cursor.execute(
    "CREATE TABLE IF NOT EXISTS slots ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL, time TEXT NOT NULL, "
    "master_id INTEGER, starts_at TEXT)"
)
cursor.execute("CREATE TABLE IF NOT EXISTS promos (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, description TEXT NOT NULL)")
cursor.execute(
    "CREATE TABLE IF NOT EXISTS bookings ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, service TEXT, day TEXT, time TEXT, "
    "client_name TEXT, phone TEXT, tg_username TEXT, status TEXT NOT NULL DEFAULT 'active', "
    "completed_at TEXT, master_id INTEGER, starts_at TEXT, duration_minutes INTEGER NOT NULL DEFAULT 60, "
    "reminder_sent INTEGER NOT NULL DEFAULT 0, reminder_attempts INTEGER NOT NULL DEFAULT 0, booking_version INTEGER NOT NULL DEFAULT 0, "
    "attendance_confirmed INTEGER NOT NULL DEFAULT 0)"
)
cursor.execute(
    "CREATE TABLE IF NOT EXISTS reminders ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, text TEXT NOT NULL, send_at TEXT NOT NULL)"
)

service_duration_added = _ensure_column("services", "duration_minutes", "INTEGER NOT NULL DEFAULT 60")
_ensure_column("slots", "master_id", "INTEGER")
_ensure_column("slots", "starts_at", "TEXT")
_ensure_column("bookings", "user_id", "INTEGER")
_ensure_column("bookings", "tg_username", "TEXT")
_ensure_column("bookings", "status", "TEXT NOT NULL DEFAULT 'active'")
_ensure_column("bookings", "completed_at", "TEXT")
_ensure_column("bookings", "master_id", "INTEGER")
_ensure_column("bookings", "starts_at", "TEXT")
booking_duration_added = _ensure_column("bookings", "duration_minutes", "INTEGER NOT NULL DEFAULT 60")
_ensure_column("bookings", "reminder_sent", "INTEGER NOT NULL DEFAULT 0")
_ensure_column("bookings", "reminder_attempts", "INTEGER NOT NULL DEFAULT 0")
_ensure_column("bookings", "booking_version", "INTEGER NOT NULL DEFAULT 0")
_ensure_column("bookings", "attendance_confirmed", "INTEGER NOT NULL DEFAULT 0")
cursor.execute("UPDATE bookings SET status = 'active' WHERE status IS NULL OR status = ''")

cursor.execute("SELECT id FROM masters ORDER BY id LIMIT 1")
default_master = cursor.fetchone()
if default_master:
    default_master_id = default_master[0]
else:
    cursor.execute("INSERT INTO masters (name) VALUES (?)", ("Основной мастер",))
    default_master_id = cursor.lastrowid

# Existing records used one shared calendar, so attach them to the initial master.
cursor.execute("UPDATE slots SET master_id = ? WHERE master_id IS NULL", (default_master_id,))
cursor.execute("UPDATE bookings SET master_id = ? WHERE master_id IS NULL", (default_master_id,))

cursor.execute("SELECT COUNT(*) FROM services")
if cursor.fetchone()[0] == 0:
    cursor.executemany(
        "INSERT INTO services (name, price, duration_minutes) VALUES (?, ?, ?)",
        [
            ("Полное наращивание", "200 BYN", 240),
            ("Полное загущение", "150 BYN", 120),
            ("Загущение висков", "120 BYN", 60),
            ("Цветной ряд", "100 BYN", 30),
            ("Снятие работы другого мастера", "50 BYN", 60),
            ("Распутывание колтунов", "40 BYN", 60),
            ("Консультация", "Бесплатно", 30),
        ],
    )
elif service_duration_added:
    # Apply public estimates once when upgrading the old schema; later admin edits persist.
    for name, duration in [
        ("Полное наращивание", 240),
        ("Полное загущение", 120),
        ("Загущение висков", 60),
        ("Цветной ряд", 30),
        ("Снятие работы другого мастера", 60),
        ("Распутывание колтунов", 60),
        ("Консультация", 30),
    ]:
        cursor.execute("UPDATE services SET duration_minutes = ? WHERE name = ?", (duration, name))

if booking_duration_added:
    cursor.execute(
        "UPDATE bookings SET duration_minutes = ("
        "SELECT services.duration_minutes FROM services WHERE services.name = bookings.service LIMIT 1) "
        "WHERE EXISTS (SELECT 1 FROM services WHERE services.name = bookings.service)"
    )

cursor.execute("SELECT COUNT(*) FROM promos")
if cursor.fetchone()[0] == 0:
    cursor.executemany(
        "INSERT INTO promos (title, description) VALUES (?, ?)",
        [
            ("-10% Приведи подругу", "Вы обе получаете скидку 10% на любую процедуру."),
            ("-10% За отметку в сторис", "Отметь профиль в Instagram после процедуры и получи скидку 10%."),
            ("-15% За видео-отзыв", "Оставь видео-отзыв о работе и получи скидку 15%.")
        ],
    )

# Remove openings that overlap an active booking or duplicate another opening.
cursor.execute(
    "DELETE FROM slots WHERE EXISTS ("
    "SELECT 1 FROM bookings WHERE bookings.master_id = slots.master_id "
    "AND bookings.day = slots.day AND bookings.time = slots.time AND bookings.status = 'active')"
)
cursor.execute(
    "DELETE FROM slots WHERE id NOT IN "
    "(SELECT MIN(id) FROM slots GROUP BY master_id, day, time)"
)
cursor.execute("DROP INDEX IF EXISTS idx_slots_day_time")
cursor.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_slots_master_day_time ON slots (master_id, day, time)")

conn.commit()

