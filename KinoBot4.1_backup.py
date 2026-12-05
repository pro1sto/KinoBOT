import os
import asyncio
import logging
import sqlite3
import html
from typing import Optional
from datetime import datetime

from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import CommandStart, Command
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, ReplyKeyboardRemove, FSInputFile
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter, TelegramForbiddenError

# ============================================================
# SETTINGS
# ============================================================

TOKEN = os.getenv("BOT_TOKEN")
# Можно указать один или несколько ID через запятую в переменной ADMIN_IDS.
# ADMIN_ID оставлен для совместимости со старой настройкой BotHost.
def load_admin_ids() -> set[int]:
    raw = os.getenv("ADMIN_IDS") or os.getenv("ADMIN_ID") or "1045035429"
    result = set()
    for item in raw.split(","):
        item = item.strip()
        if item.isdigit():
            result.add(int(item))
    return result

ADMIN_IDS = load_admin_ids()

# Старые каналы переносятся в БД при первом запуске новой версии.
LEGACY_CHANNELS = [
    ("ПОДПИСАТЬСЯ", "https://t.me/+ErUQoelD-vZlNjEy", "-1004331132151"),
    ("ПОДПИСАТЬСЯ", "https://t.me/+6JICl-c8YcEwNWIy", "-1002447977734"),
]

STORAGE_CHANNEL_ID = os.getenv("STORAGE_CHANNEL_ID")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "users.db")
BACKUP_DIR = os.path.join(BASE_DIR, "backups")
BACKUP_RETENTION = 14

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)

bot: Optional[Bot] = Bot(token=TOKEN) if TOKEN else None
dp = Dispatcher(storage=MemoryStorage())


# ============================================================
# DATABASE
# ============================================================

def db_connect():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.row_factory = sqlite3.Row
    return conn


def create_db_backup() -> str:
    """Создаёт согласованную SQLite-копию, включая данные из WAL."""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    backup_path = os.path.join(BACKUP_DIR, f"users_{stamp}.db")

    source = sqlite3.connect(DB_PATH, timeout=30)
    destination = sqlite3.connect(backup_path)
    try:
        source.backup(destination)
    finally:
        destination.close()
        source.close()

    # Оставляем последние BACKUP_RETENTION резервных копий.
    backups = sorted(
        os.path.join(BACKUP_DIR, name)
        for name in os.listdir(BACKUP_DIR)
        if name.endswith(".db")
    )
    for old_path in backups[:-BACKUP_RETENTION]:
        try:
            os.remove(old_path)
        except OSError:
            logging.exception("Could not remove old backup %s", old_path)

    logging.info("Database backup created: %s", backup_path)
    return backup_path


def create_daily_backup_if_needed() -> str:
    os.makedirs(BACKUP_DIR, exist_ok=True)
    today = datetime.now().strftime("users_%Y-%m-%d_")
    existing = [
        name for name in os.listdir(BACKUP_DIR)
        if name.startswith(today) and name.endswith(".db")
    ]
    if existing:
        return os.path.join(BACKUP_DIR, sorted(existing)[-1])
    return create_db_backup()


async def daily_backup_loop():
    while True:
        await asyncio.sleep(24 * 60 * 60)
        try:
            create_daily_backup_if_needed()
        except Exception:
            logging.exception("Automatic daily database backup failed")


def init_db():
    with db_connect() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                joined_at TEXT,
                last_seen TEXT,
                start_payload TEXT DEFAULT ''
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS movies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                genre TEXT NOT NULL DEFAULT 'Фильм',
                description TEXT DEFAULT '',
                video_file_id TEXT NOT NULL DEFAULT '',
                access_link TEXT DEFAULT '',
                poster_file_id TEXT DEFAULT '',
                storage_message_id INTEGER,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                is_published INTEGER DEFAULT 1
            )
        """)

        # Мягкая миграция старой users.db: существующие пользователи сохраняются.
        columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(users)").fetchall()
        }
        migrations = {
            "username": "ALTER TABLE users ADD COLUMN username TEXT",
            "first_name": "ALTER TABLE users ADD COLUMN first_name TEXT",
            "joined_at": "ALTER TABLE users ADD COLUMN joined_at TEXT",
            "last_seen": "ALTER TABLE users ADD COLUMN last_seen TEXT",
            "start_payload": "ALTER TABLE users ADD COLUMN start_payload TEXT DEFAULT ''",
        }
        for column, sql in migrations.items():
            if column not in columns:
                conn.execute(sql)

        # Мягкая миграция movies: добавляем недостающие поля, не удаляя записи.
        movie_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(movies)").fetchall()
        }
        movie_migrations = {
            "genre": "ALTER TABLE movies ADD COLUMN genre TEXT NOT NULL DEFAULT 'Фильм'",
            "description": "ALTER TABLE movies ADD COLUMN description TEXT DEFAULT ''",
            "video_file_id": "ALTER TABLE movies ADD COLUMN video_file_id TEXT NOT NULL DEFAULT ''",
            "access_link": "ALTER TABLE movies ADD COLUMN access_link TEXT DEFAULT ''",
            "poster_file_id": "ALTER TABLE movies ADD COLUMN poster_file_id TEXT DEFAULT ''",
            "storage_message_id": "ALTER TABLE movies ADD COLUMN storage_message_id INTEGER",
            "created_at": "ALTER TABLE movies ADD COLUMN created_at TEXT",
            "is_published": "ALTER TABLE movies ADD COLUMN is_published INTEGER DEFAULT 1",
        }
        for column, sql in movie_migrations.items():
            if column not in movie_columns:
                conn.execute(sql)
        conn.execute("UPDATE movies SET created_at = COALESCE(created_at, CURRENT_TIMESTAMP)")
        conn.execute("UPDATE movies SET description = COALESCE(description, '')")
        conn.execute("UPDATE movies SET access_link = COALESCE(access_link, '')")
        conn.execute("UPDATE movies SET poster_file_id = COALESCE(poster_file_id, '')")
        conn.execute("UPDATE movies SET is_published = COALESCE(is_published, 1)")

        conn.execute("""
            UPDATE users
            SET joined_at = COALESCE(joined_at, CURRENT_TIMESTAMP),
                last_seen = COALESCE(last_seen, CURRENT_TIMESTAMP),
                start_payload = COALESCE(start_payload, '')
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS movie_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                movie_id INTEGER NOT NULL,
                event_type TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS subscription_resources (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                resource_type TEXT NOT NULL CHECK(resource_type IN ('channel', 'bot')),
                title TEXT NOT NULL, url TEXT NOT NULL, chat_id TEXT DEFAULT '',
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        for title, url, chat_id in LEGACY_CHANNELS:
            exists = conn.execute(
                "SELECT 1 FROM subscription_resources WHERE resource_type='channel' AND chat_id=?",
                (str(chat_id),)
            ).fetchone()
            if not exists:
                conn.execute(
                    "INSERT INTO subscription_resources (resource_type,title,url,chat_id) VALUES ('channel',?,?,?)",
                    (title, url, str(chat_id))
                )


def get_subscription_resources(enabled_only: bool = False):
    query = "SELECT * FROM subscription_resources"
    if enabled_only:
        query += " WHERE enabled=1"
    with db_connect() as conn:
        return conn.execute(query + " ORDER BY id").fetchall()


def add_subscription_resource(resource_type, title, url, chat_id=""):
    with db_connect() as conn:
        cur = conn.execute(
            "INSERT INTO subscription_resources (resource_type,title,url,chat_id) VALUES (?,?,?,?)",
            (resource_type, title, url, chat_id)
        )
        return int(cur.lastrowid)


def delete_subscription_resource(resource_id):
    with db_connect() as conn:
        cur = conn.execute("DELETE FROM subscription_resources WHERE id=?", (resource_id,))
        return cur.rowcount > 0


def toggle_subscription_resource(resource_id):
    with db_connect() as conn:
        row = conn.execute("SELECT enabled FROM subscription_resources WHERE id=?", (resource_id,)).fetchone()
        if not row:
            return False
        conn.execute("UPDATE subscription_resources SET enabled=? WHERE id=?",
                     (0 if row["enabled"] else 1, resource_id))
        return True


def add_user(user: types.User, payload: str = ""):
    with db_connect() as conn:
        conn.execute("""
            INSERT INTO users (user_id, username, first_name, joined_at, last_seen, start_payload)
            VALUES (?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username = excluded.username,
                first_name = excluded.first_name,
                last_seen = CURRENT_TIMESTAMP,
                start_payload = CASE
                    WHEN excluded.start_payload != '' THEN excluded.start_payload
                    ELSE users.start_payload
                END
        """, (user.id, user.username, user.first_name, payload))


def get_all_users() -> list[int]:
    with db_connect() as conn:
        rows = conn.execute("SELECT user_id FROM users").fetchall()
        return [int(row["user_id"]) for row in rows]


def remove_user(user_id: int):
    with db_connect() as conn:
        conn.execute("DELETE FROM users WHERE user_id = ?", (user_id,))


def add_movie(title: str, description: str, access_link: str, poster_file_id: str = "") -> int:
    with db_connect() as conn:
        cur = conn.execute("""
            INSERT INTO movies (title, genre, description, video_file_id, access_link, poster_file_id)
            VALUES (?, 'Фильм', ?, '', ?, ?)
        """, (title, description, access_link, poster_file_id))
        return int(cur.lastrowid)


def get_movie(movie_id: int):
    with db_connect() as conn:
        return conn.execute(
            "SELECT * FROM movies WHERE id = ? AND is_published = 1",
            (movie_id,)
        ).fetchone()


def get_movies(limit: int = 50):
    with db_connect() as conn:
        return conn.execute("""
            SELECT * FROM movies
            WHERE is_published = 1
            ORDER BY id DESC LIMIT ?
        """, (limit,)).fetchall()


def delete_movie(movie_id: int) -> bool:
    with db_connect() as conn:
        cur = conn.execute("DELETE FROM movies WHERE id = ?", (movie_id,))
        return cur.rowcount > 0


def count_movies() -> int:
    with db_connect() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM movies WHERE is_published = 1").fetchone()[0])


def log_movie_event(user_id: int, movie_id: int, event_type: str):
    with db_connect() as conn:
        conn.execute(
            "INSERT INTO movie_events (user_id, movie_id, event_type) VALUES (?, ?, ?)",
            (user_id, movie_id, event_type)
        )


def movie_event_stats(limit: int = 10):
    with db_connect() as conn:
        return conn.execute("""
            SELECT m.id, m.title,
                   SUM(CASE WHEN e.event_type = 'code' THEN 1 ELSE 0 END) AS code_count,
                   SUM(CASE WHEN e.event_type = 'issued' THEN 1 ELSE 0 END) AS issued_count
            FROM movies m LEFT JOIN movie_events e ON e.movie_id = m.id
            GROUP BY m.id ORDER BY issued_count DESC, code_count DESC LIMIT ?
        """, (limit,)).fetchall()


def user_stats():
    with db_connect() as conn:
        total = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        today = conn.execute(
            "SELECT COUNT(*) FROM users WHERE date(joined_at) = date('now')"
        ).fetchone()[0]
        active_7 = conn.execute(
            "SELECT COUNT(*) FROM users WHERE datetime(last_seen) >= datetime('now', '-7 days')"
        ).fetchone()[0]
    return int(total), int(today), int(active_7)


# ============================================================
# KEYBOARDS
# ============================================================

def subscription_keyboard(movie_id: Optional[int] = None) -> InlineKeyboardMarkup:
    rows = []
    for resource in get_subscription_resources(enabled_only=True):
        icon = "📢" if resource["resource_type"] == "channel" else "🤖"
        rows.append([InlineKeyboardButton(text=f"{icon} {resource['title']}"[:64], url=resource["url"])])

    callback = f"check_sub:{movie_id}" if movie_id else "check_sub"
    rows.append([InlineKeyboardButton(
        text="✅ Проверить подписку",
        callback_data=callback
    )])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Добавить фильм", callback_data="admin_add")],
        [InlineKeyboardButton(text="📚 Фильмы и ссылки", callback_data="admin_movies")],
        [InlineKeyboardButton(text="📊 Статистика", callback_data="admin_stats")],
        [InlineKeyboardButton(text="📢 Обязательная подписка", callback_data="admin_subs")],
        [InlineKeyboardButton(text="📨 Рассылка", callback_data="admin_broadcast")],
        [InlineKeyboardButton(text="📦 Скачать резервную копию", callback_data="admin_backup")],
    ])


def admin_movie_keyboard(rows) -> InlineKeyboardMarkup:
    buttons = []
    for movie in rows:
        buttons.append([
            InlineKeyboardButton(
                text=f"№{movie['id']} · {movie['title'][:22]}",
                callback_data=f"admin_link:{movie['id']}"
            ),
            InlineKeyboardButton(
                text="🗑",
                callback_data=f"delete_movie:{movie['id']}"
            )
        ])
    buttons.append([InlineKeyboardButton(text="⬅️ Админ-панель", callback_data="admin_home")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def movie_keyboard(access_link: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="▶️ Смотреть фильм", url=access_link)
    ]])


# ============================================================
# HELPERS
# ============================================================

def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


async def is_subscribed(user_id: int) -> Optional[bool]:
    # Telegram Bot API не позволяет проверить, нажал ли пользователь Start в другом боте.
    channels = [r for r in get_subscription_resources(True) if r["resource_type"] == "channel"]
    for channel in channels:
        try:
            member = await bot.get_chat_member(channel["chat_id"], user_id)
            if member.status in ("left", "kicked"):
                return False
            if member.status == "restricted" and not getattr(member, "is_member", False):
                return False
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after)
            try:
                member = await bot.get_chat_member(channel["chat_id"], user_id)
                if member.status in ("left", "kicked"):
                    return False
                if member.status == "restricted" and not getattr(member, "is_member", False):
                    return False
            except Exception:
                logging.exception("Subscription retry failed for %s", channel["chat_id"])
                return None
        except Exception:
            logging.exception("Subscription check failed for %s", channel["chat_id"])
            return None
    return True


async def make_movie_link(movie_id: int) -> str:
    me = await bot.get_me()
    return f"https://t.me/{me.username}?start=movie_{movie_id}"


async def send_movie_card(message: types.Message, movie_id: int, remove_keyboard: bool = False):
    if remove_keyboard:
        # Telegram cannot attach ReplyKeyboardRemove and an inline keyboard to
        # the same message, so send a short non-empty removal message first.
        await message.answer("⌨️", reply_markup=ReplyKeyboardRemove())
    movie = get_movie(movie_id)
    if not movie:
        await message.answer(
            "😕 Этот фильм пока недоступен. Возможно, ссылка устарела.",
            reply_markup=ReplyKeyboardRemove() if remove_keyboard else None
        )
        return

    # Считаем показ карточки как подтверждённое получение фильма по коду.
    log_movie_event(message.from_user.id, movie_id, "issued")
    title = html.escape(movie["title"])
    description = html.escape(movie["description"] or "")
    caption = f"🎬 <b>{title}</b>"
    if description:
        caption += f"\n\n{description}"

    access_link = (movie["access_link"] or "").strip()
    if not access_link:
        # Совместимость со старыми фильмами, добавленными до перехода на ссылки.
        if movie["video_file_id"]:
            await message.answer(
                caption + "\n\nЭтот фильм сохранён в старом формате. Нажми кнопку ниже.",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text="▶️ Получить фильм", callback_data=f"watch:{movie_id}")
                ]])
            )
            return
        await message.answer("😕 Для этого фильма ещё не добавлена ссылка на закрытый канал.")
        return

    markup = movie_keyboard(access_link)
    if movie["poster_file_id"]:
        await message.answer_photo(
            photo=movie["poster_file_id"], caption=caption, parse_mode="HTML", reply_markup=markup
        )
    else:
        await message.answer(caption, parse_mode="HTML", reply_markup=markup)


async def show_subscription_request(message: types.Message, movie_id: Optional[int], remove_keyboard: bool = False):
    text = (
        "🎬 Чтобы получить фильм, подпишись на канал и нажми "
        "«Проверить подписку»."
    )
    await message.answer(
        text,
        reply_markup=subscription_keyboard(movie_id)
    )


# ============================================================
# ADMIN ADD-MOVIE FORM
# ============================================================

class AddMovie(StatesGroup):
    title = State()
    description = State()
    access_link = State()
    poster = State()


class Broadcast(StatesGroup):
    content = State()


class AddSubscription(StatesGroup):
    title = State()
    url = State()
    chat_id = State()


# ============================================================
# USER COMMANDS
# ============================================================

@dp.message(CommandStart())
async def start_cmd(message: types.Message, state: FSMContext):
    await state.clear()
    parts = (message.text or "").split(maxsplit=1)
    payload = parts[1].strip() if len(parts) > 1 else ""
    add_user(message.from_user, payload)
    logging.info("/start from user_id=%s payload=%r", message.from_user.id, payload)

    movie_id = None
    if payload.startswith("movie_"):
        try:
            movie_id = int(payload.split("_", 1)[1])
        except (ValueError, IndexError):
            await message.answer("😕 Некорректная ссылка на фильм.", reply_markup=ReplyKeyboardRemove())
            return

    if movie_id is not None and not get_movie(movie_id):
        await message.answer("😕 Фильм по этой ссылке не найден или уже удалён.", reply_markup=ReplyKeyboardRemove())
        return

    subscribed = await is_subscribed(message.from_user.id)
    if subscribed is None:
        await message.answer(
            "⚠️ Сейчас не получается проверить подписку. Попробуй чуть позже. "
            "Если ошибка повторяется, администратору нужно проверить, что бот добавлен администратором в обязательный канал и что CHANNELS содержит правильный chat_id.",
            reply_markup=ReplyKeyboardRemove()
        )
        return

    if subscribed:
        if movie_id is not None:
            await send_movie_card(message, movie_id, remove_keyboard=True)
        else:
            await message.answer(
                "🎬 Добро пожаловать!\n\nВведи цифровой код фильма, например 1 или 2.",
                reply_markup=ReplyKeyboardRemove()
            )
    else:
        await show_subscription_request(message, movie_id, remove_keyboard=True)

@dp.message(F.text.regexp(r"^\s*\d+\s*$"))
async def numeric_movie_code(message: types.Message):
    add_user(message.from_user)
    code = (message.text or "").strip()
    movie_id = int(code)
    movie = get_movie(movie_id)
    if not movie:
        await message.answer("😕 Фильм с таким кодом не найден. Проверь номер и попробуй ещё раз.")
        return
    log_movie_event(message.from_user.id, movie_id, "code")
    subscribed = await is_subscribed(message.from_user.id)
    if subscribed is None:
        await message.answer("⚠️ Не удалось проверить обязательную подписку. Попробуй чуть позже.")
        return
    if not subscribed:
        await show_subscription_request(message, movie_id)
        return
    await send_movie_card(message, movie_id)


@dp.message(Command("admin"))
async def admin_cmd(message: types.Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Нет доступа к админ-панели. Проверь ADMIN_ID в настройках BotHost.")
        return
    await state.clear()
    await message.answer(
        "🔐 Панель администратора KinoBot",
        reply_markup=admin_keyboard()
    )


@dp.message(Command("check"))
async def check_cmd(message: types.Message):
    if not is_admin(message.from_user.id):
        return
    lines = ["🔎 Проверка KinoBot"]
    try:
        me = await bot.get_me()
        lines.append(f"Бот: @{me.username} (ID {me.id})")
    except Exception as e:
        logging.exception("get_me check failed")
        lines.append(f"Ошибка get_me: {type(e).__name__}: {e}")
    for resource in get_subscription_resources(True):
        if resource["resource_type"] != "channel":
            continue
        chat_id = resource["chat_id"]
        try:
            chat = await bot.get_chat(chat_id)
            bot_member = await bot.get_chat_member(chat_id, (await bot.get_me()).id)
            lines.append(f"Канал: {chat.title}; ID: {chat_id}; статус бота: {bot_member.status}")
        except Exception as e:
            logging.exception("Channel diagnostic failed for %s", chat_id)
            lines.append(f"Канал {resource['title']}: ошибка доступа к {chat_id}: {type(e).__name__}: {e}")
    lines.append(f"Фильмов в базе: {count_movies()}")
    await message.answer("\n".join(lines))


@dp.message(Command("myid"))
async def myid_cmd(message: types.Message):
    await message.answer(f"Твой Telegram ID: {message.from_user.id}")


@dp.message(Command("link"))
async def link_cmd(message: types.Message):
    if not is_admin(message.from_user.id):
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip().isdigit():
        await message.answer("Укажи ID фильма. Пример: /link 12")
        return

    movie_id = int(parts[1].strip())
    if not get_movie(movie_id):
        await message.answer("Фильм с таким ID не найден.")
        return

    link = await make_movie_link(movie_id)
    await message.answer(
        f"🔗 Ссылка на фильм «{html.escape(get_movie(movie_id)['title'])}»:\n{link}"
    )


@dp.callback_query(F.data.startswith("check_sub"))
async def check_subscription_callback(callback: types.CallbackQuery):
    movie_id = None
    if ":" in callback.data:
        try:
            movie_id = int(callback.data.split(":", 1)[1])
        except ValueError:
            movie_id = None

    subscribed = await is_subscribed(callback.from_user.id)
    if subscribed is None:
        await callback.answer("Не удалось проверить подписку. Сообщи администратору.", show_alert=True)
        return
    if subscribed:
        await callback.answer("✅ Подписка подтверждена!")
        try:
            await callback.message.delete()
        except TelegramBadRequest:
            pass

        if movie_id:
            await send_movie_card(callback.message, movie_id)
        else:
            await callback.message.answer(
                "🎬 Подписка подтверждена! Введи цифровой код фильма из TikTok или Instagram"
            )
    else:
        await callback.answer(
            "❌ Подписка пока не найдена. Подпишись на канал и попробуй ещё раз.",
            show_alert=True
        )


@dp.callback_query(F.data.startswith("watch:"))
async def watch_movie_callback(callback: types.CallbackQuery):
    await callback.answer("Готовим фильм…")
    try:
        movie_id = int(callback.data.split(":", 1)[1])
    except (ValueError, IndexError):
        await callback.message.answer("Некорректная ссылка на фильм.")
        return

    movie = get_movie(movie_id)
    if not movie:
        await callback.message.answer("Фильм не найден или уже удалён.")
        return
    if not movie["video_file_id"]:
        await callback.message.answer("Для этого фильма используется ссылка на закрытый канал. Нажми кнопку «Смотреть фильм» в карточке.")
        return

    # Старые записи с загруженными видео поддерживаются для совместимости.
    subscribed = await is_subscribed(callback.from_user.id)
    if subscribed is None:
        await callback.message.answer("Не удалось проверить подписку. Попробуй позже или сообщи администратору.")
        return
    if not subscribed:
        await callback.message.answer(
            "🎬 Чтобы получить фильм, подпишись на канал и нажми «Проверить подписку».",
            reply_markup=subscription_keyboard(movie_id)
        )
        return

    try:
        await bot.send_video(
            chat_id=callback.from_user.id,
            video=movie["video_file_id"],
            caption=f"🎬 {movie['title']}"
        )
    except TelegramBadRequest:
        try:
            await bot.send_document(
                chat_id=callback.from_user.id,
                document=movie["video_file_id"],
                caption=f"🎬 {movie['title']}"
            )
        except Exception:
            logging.exception("Could not send movie %s to user %s", movie_id, callback.from_user.id)
            await callback.message.answer("Не удалось отправить фильм. Попробуй позже.")


# ============================================================
# ADMIN CALLBACKS
# ============================================================

@dp.callback_query(F.data == "admin_home")
async def admin_home_callback(callback: types.CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await callback.answer()
    await callback.message.edit_text(
        "🔐 Панель администратора KinoBot",
        reply_markup=admin_keyboard()
    )



def subscriptions_admin_markup():
    rows = []
    for r in get_subscription_resources():
        icon = "📢" if r["resource_type"] == "channel" else "🤖"
        status = "🟢" if r["enabled"] else "⚪"
        rows.append([
            InlineKeyboardButton(text=f"{status} {icon} {r['title'][:22]}", callback_data=f"sub_toggle:{r['id']}"),
            InlineKeyboardButton(text="🗑", callback_data=f"sub_delete:{r['id']}")
        ])
    rows += [
        [InlineKeyboardButton(text="➕ Добавить канал", callback_data="sub_add:channel")],
        [InlineKeyboardButton(text="➕ Добавить бота (ссылка)", callback_data="sub_add:bot")],
        [InlineKeyboardButton(text="⬅️ Админ-панель", callback_data="admin_home")]
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def render_subscriptions_admin(message):
    resources = get_subscription_resources()
    lines = ["📢 <b>Управление обязательной подпиской</b>", ""]
    if resources:
        for r in resources:
            kind = "Канал" if r["resource_type"] == "channel" else "Партнёрский бот"
            status = "включён" if r["enabled"] else "отключён"
            lines.append(f"#{r['id']} {kind}: {html.escape(r['title'])} — {status}")
    else:
        lines.append("Ресурсов пока нет.")
    lines += ["", "Каналы проверяются автоматически (бот должен быть администратором).",
              "Сторонние боты добавляются как ссылки: Telegram не позволяет проверить, нажал ли пользователь Start в другом боте."]
    await message.edit_text("\\n".join(lines), parse_mode="HTML", reply_markup=subscriptions_admin_markup())


@dp.callback_query(F.data == "admin_subs")
async def admin_subs_callback(callback: types.CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await callback.answer()
    await render_subscriptions_admin(callback.message)


@dp.callback_query(F.data.startswith("sub_add:"))
async def sub_add_callback(callback: types.CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    kind = callback.data.split(":", 1)[1]
    if kind not in ("channel", "bot"):
        await callback.answer("Неверный тип", show_alert=True)
        return
    await callback.answer()
    await state.clear()
    await state.update_data(resource_type=kind)
    await state.set_state(AddSubscription.title)
    note = "Канал: бот должен быть администратором." if kind == "channel" else "Бот будет добавлен ссылкой; автоматическая проверка запуска невозможна."
    await callback.message.answer(f"Отправь название.\\n{note}\\nДля отмены: /cancel")


@dp.message(AddSubscription.title)
async def sub_title(message: types.Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    title = (message.text or "").strip()
    if not title:
        await message.answer("Отправь название текстом.")
        return
    await state.update_data(title=title[:60])
    await state.set_state(AddSubscription.url)
    data = await state.get_data()
    await message.answer("Отправь ссылку Telegram https://t.me/... ." if data["resource_type"] == "channel"
                         else "Отправь ссылку на бота https://t.me/... .")


@dp.message(AddSubscription.url)
async def sub_url(message: types.Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    url = (message.text or "").strip()
    if not (url.startswith("https://t.me/") or url.startswith("http://t.me/")) or len(url) > 500:
        await message.answer("Нужна ссылка, начинающаяся с https://t.me/ .")
        return
    data = await state.get_data()
    await state.update_data(url=url)
    if data["resource_type"] == "bot":
        rid = add_subscription_resource("bot", data["title"], url)
        await state.clear()
        await message.answer(f"✅ Партнёрская ссылка добавлена (#{rid}).", reply_markup=admin_keyboard())
    else:
        await state.set_state(AddSubscription.chat_id)
        await message.answer("Отправь chat_id канала (обычно начинается с -100). Бот должен быть администратором.")


@dp.message(AddSubscription.chat_id)
async def sub_chat_id(message: types.Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    chat_id = (message.text or "").strip()
    if not chat_id.startswith("-100") or not chat_id[1:].isdigit():
        await message.answer("Некорректный ID. Пример: -1001234567890")
        return
    data = await state.get_data()
    try:
        chat = await bot.get_chat(chat_id)
        me = await bot.get_me()
        member = await bot.get_chat_member(chat_id, me.id)
        if member.status not in ("administrator", "creator"):
            await message.answer("Сначала назначь бота администратором канала, затем отправь ID ещё раз.")
            return
    except Exception as e:
        logging.exception("Channel validation failed")
        await message.answer(f"Не удалось проверить канал ({type(e).__name__}). Проверь ID и права бота.")
        return
    rid = add_subscription_resource("channel", data["title"], data["url"], chat_id)
    await state.clear()
    await message.answer(f"✅ Канал «{html.escape(chat.title or data['title'])}» добавлен (#{rid}).",
                         reply_markup=admin_keyboard())


@dp.callback_query(F.data.startswith("sub_toggle:"))
async def sub_toggle(callback: types.CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    try:
        rid = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Некорректный ID", show_alert=True)
        return
    if not toggle_subscription_resource(rid):
        await callback.answer("Не найдено", show_alert=True)
        return
    await callback.answer("Статус изменён")
    await render_subscriptions_admin(callback.message)


@dp.callback_query(F.data.startswith("sub_delete:"))
async def sub_delete(callback: types.CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    try:
        rid = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Некорректный ID", show_alert=True)
        return
    deleted = delete_subscription_resource(rid)
    await callback.answer("Удалено" if deleted else "Уже удалено")
    await render_subscriptions_admin(callback.message)


@dp.callback_query(F.data == "admin_backup")
async def admin_backup_callback(callback: types.CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await callback.answer("Создаю копию базы…")
    try:
        backup_path = create_db_backup()
        await callback.message.answer_document(
            FSInputFile(backup_path, filename=os.path.basename(backup_path)),
            caption="📦 Резервная копия базы KinoBot: пользователи, фильмы и статистика."
        )
    except Exception:
        logging.exception("Manual database backup failed")
        await callback.message.answer("⚠️ Не удалось создать резервную копию. Проверь логи BotHost.")


@dp.message(Command("backup"))
async def backup_cmd(message: types.Message):
    if not is_admin(message.from_user.id):
        return
    try:
        backup_path = create_db_backup()
        await message.answer_document(
            FSInputFile(backup_path, filename=os.path.basename(backup_path)),
            caption="📦 Резервная копия базы KinoBot."
        )
    except Exception:
        logging.exception("Manual database backup command failed")
        await message.answer("⚠️ Не удалось создать резервную копию. Проверь логи BotHost.")


@dp.callback_query(F.data == "admin_stats")
async def admin_stats_callback(callback: types.CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await callback.answer()
    total, today, active_7 = user_stats()
    await callback.message.edit_text(
        "📊 Статистика KinoBot\n\n"
        f"👥 Всего в базе: {total}\n"
        f"🆕 Новых сегодня: {today}\n"
        f"🔥 Активных за 7 дней: {active_7}\n"
        f"🎬 Фильмов: {count_movies()}\n\n" + "\n".join(
            f"№{r['id']} {r['title'][:24]} — вводов кода: {r['code_count'] or 0}, карточек выдано: {r['issued_count'] or 0}"
            for r in movie_event_stats(10)
        ),
        reply_markup=admin_keyboard()
    )


@dp.callback_query(F.data == "admin_movies")
async def admin_movies_callback(callback: types.CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await callback.answer()
    rows = get_movies(limit=50)
    if not rows:
        await callback.message.edit_text("Фильмов пока нет.", reply_markup=admin_keyboard())
        return
    await callback.message.edit_text(
        "📚 Фильмы и цифровые коды. Код = номер фильма. "
        "Нажми 🗑, чтобы удалить фильм:",
        reply_markup=admin_movie_keyboard(rows)
    )


@dp.callback_query(F.data.startswith("admin_link:"))
async def admin_link_callback(callback: types.CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await callback.answer()
    movie_id = int(callback.data.split(":", 1)[1])
    movie = get_movie(movie_id)
    if not movie:
        await callback.message.answer("Фильм не найден.")
        return
    link = await make_movie_link(movie_id)
    await callback.message.answer(
        f"🔗 Ссылка на фильм «{html.escape(movie['title'])}»:\n{link}"
    )


@dp.callback_query(F.data.startswith("delete_movie:"))
async def delete_movie_callback(callback: types.CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    movie_id = int(callback.data.split(":", 1)[1])
    deleted = delete_movie(movie_id)
    await callback.answer("Фильм удалён" if deleted else "Фильм уже отсутствует")
    rows = get_movies(limit=50)
    if rows:
        await callback.message.edit_text(
            "📚 Фильмы и цифровые коды. Код = номер фильма. Нажми 🗑, чтобы удалить:",
            reply_markup=admin_movie_keyboard(rows)
        )
    else:
        await callback.message.edit_text("Фильмов пока нет.", reply_markup=admin_keyboard())


@dp.callback_query(F.data == "admin_add")
async def admin_add_callback(callback: types.CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await callback.answer()
    await state.clear()
    await state.set_state(AddMovie.title)
    await callback.message.answer(
        "➕ Добавление фильма\n\n"
        "Шаг 1/4. Отправь название фильма.\n\n"
        "Для отмены введи /cancel."
    )


@dp.message(Command("cancel"))
async def cancel_add_movie(message: types.Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await state.clear()
    await message.answer("Добавление отменено.", reply_markup=ReplyKeyboardRemove())
    await message.answer("🔐 Панель администратора", reply_markup=admin_keyboard())


@dp.message(AddMovie.title)
async def add_movie_title(message: types.Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    title = (message.text or "").strip()
    if not title:
        await message.answer("Отправь название обычным текстом.")
        return
    await state.update_data(title=title[:150])
    await state.set_state(AddMovie.description)
    await message.answer(
        "Шаг 2/4. Отправь короткое описание фильма или /skip."
    )


@dp.message(AddMovie.description, Command("skip"))
async def skip_description(message: types.Message, state: FSMContext):
    await state.update_data(description="")
    await state.set_state(AddMovie.access_link)
    await message.answer("Шаг 3/4. Отправь ссылку-приглашение на закрытый канал, где лежит фильм (например, https://t.me/+XXXXX).")


@dp.message(AddMovie.description)
async def add_movie_description(message: types.Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    description = (message.text or "").strip()
    if not description:
        await message.answer("Отправь описание текстом или /skip.")
        return
    await state.update_data(description=description[:900])
    await state.set_state(AddMovie.access_link)
    await message.answer("Шаг 3/4. Отправь ссылку-приглашение на закрытый канал, где лежит фильм (например, https://t.me/+XXXXX).")


@dp.message(AddMovie.access_link)
async def add_movie_access_link(message: types.Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    link = (message.text or "").strip()
    if not (link.startswith("https://t.me/") or link.startswith("http://t.me/")) or len(link) > 500:
        await message.answer("Пришли корректную ссылку Telegram, начинающуюся с https://t.me/ .")
        return
    await state.update_data(access_link=link)
    await state.set_state(AddMovie.poster)
    await message.answer("Шаг 4/4. Отправь постер фотографией или /skip. Если постер не нужен — нажми /skip.")


@dp.message(AddMovie.poster, Command("skip"))
async def skip_poster(message: types.Message, state: FSMContext):
    await state.update_data(poster_file_id="")
    await finish_movie_add(message, state)


@dp.message(AddMovie.poster)
async def add_movie_poster(message: types.Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    if not message.photo:
        await message.answer("Отправь постер как фотографию или /skip.")
        return
    await state.update_data(poster_file_id=message.photo[-1].file_id)
    await finish_movie_add(message, state)


async def finish_movie_add(message: types.Message, state: FSMContext):
    data = await state.get_data()
    movie_id = add_movie(
        title=data["title"],
        description=data.get("description", ""),
        access_link=data["access_link"],
        poster_file_id=data.get("poster_file_id", "")
    )
    await state.clear()
    link = await make_movie_link(movie_id)
    await message.answer(
        "✅ Фильм добавлен!\n\n"
        f"🎬 {html.escape(data['title'])}\n"
        f"🔢 Код фильма: {movie_id}\n\n"
        "Пользователь вводит этот номер прямо в боте. После проверки обязательной подписки он получит карточку фильма и кнопку «Смотреть фильм».",
        reply_markup=admin_keyboard()
    )


@dp.callback_query(F.data == "admin_broadcast")
async def admin_broadcast_callback(callback: types.CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await callback.answer()
    await state.clear()
    await state.set_state(Broadcast.content)
    await callback.message.answer(
        "📨 Пришли одно сообщение для рассылки: текст, фото с подписью или видео с подписью.\n"
        "Для отмены введи /cancel."
    )


@dp.message(Broadcast.content)
async def broadcast_content(message: types.Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    if message.text and message.text.startswith("/cancel"):
        await state.clear()
        await message.answer("Рассылка отменена.", reply_markup=admin_keyboard())
        return
    users = get_all_users()
    status = await message.answer(f"🚀 Начинаю рассылку по {len(users)} пользователям...")
    sent = blocked = failed = 0
    for uid in users:
        try:
            await bot.copy_message(chat_id=uid, from_chat_id=message.chat.id, message_id=message.message_id)
            sent += 1
            await asyncio.sleep(0.05)
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after)
            try:
                await bot.copy_message(chat_id=uid, from_chat_id=message.chat.id, message_id=message.message_id)
                sent += 1
            except TelegramForbiddenError:
                remove_user(uid); blocked += 1
            except Exception:
                failed += 1
        except TelegramForbiddenError:
            remove_user(uid); blocked += 1
        except Exception:
            logging.exception("Broadcast failed for user %s", uid)
            failed += 1
    await state.clear()
    await status.edit_text(
        f"✅ Рассылка завершена!\n📨 Доставлено: {sent}\n🗑 Заблокировали бота: {blocked}\n⚠️ Ошибок: {failed}"
    )
    await message.answer("🔐 Панель администратора", reply_markup=admin_keyboard())


# ============================================================
# ADMIN BROADCAST
# ============================================================

@dp.message(Command("stats"))
async def stats_cmd(message: types.Message):
    if not is_admin(message.from_user.id):
        return
    total, today, active_7 = user_stats()
    await message.answer(
        f"📊 Пользователей в базе: {total}\n"
        f"🆕 Новых сегодня: {today}\n"
        f"🔥 Активных за 7 дней: {active_7}\n"
        f"🎬 Фильмов: {count_movies()}"
    )


@dp.message(Command("send"))
async def send_cmd(message: types.Message):
    if not is_admin(message.from_user.id):
        return

    text_to_send = (message.text or "").partition(" ")[2].strip()
    if not text_to_send:
        await message.answer(
            "Напиши текст после команды.\n"
            "Пример: /send Вышел новый фильм!"
        )
        return

    users = get_all_users()
    status_msg = await message.answer(
        f"🚀 Начинаю рассылку по {len(users)} пользователям..."
    )
    success = 0
    removed = 0
    failed = 0

    for uid in users:
        try:
            await bot.send_message(chat_id=uid, text=text_to_send)
            success += 1
            await asyncio.sleep(0.05)
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after)
            try:
                await bot.send_message(chat_id=uid, text=text_to_send)
                success += 1
            except TelegramForbiddenError:
                remove_user(uid)
                removed += 1
            except Exception:
                failed += 1
        except TelegramForbiddenError:
            remove_user(uid)
            removed += 1
        except Exception:
            logging.exception("Broadcast failed for user %s", uid)
            failed += 1

    await status_msg.edit_text(
        "✅ Рассылка завершена!\n"
        f"📨 Доставлено: {success}\n"
        f"🗑 Удалено заблокировавших: {removed}\n"
        f"⚠️ Другие ошибки: {failed}"
    )


# ============================================================
# START
# ============================================================

async def main():
    if not TOKEN:
        raise RuntimeError("Не задан BOT_TOKEN в переменных окружения!")
    if not ADMIN_IDS:
        raise RuntimeError("Не задан корректный ADMIN_ID или ADMIN_IDS!")

    init_db()
    create_daily_backup_if_needed()
    asyncio.create_task(daily_backup_loop())
    logging.info("Database initialized at %s", DB_PATH)
    logging.info("Configured admin IDs: %s", sorted(ADMIN_IDS))
    logging.info("Subscription resources: %s", [(r["id"], r["resource_type"], r["title"], r["enabled"]) for r in get_subscription_resources()])

    # Удаляем webhook перед polling. Одновременно должен работать только один процесс.
    await bot.delete_webhook(drop_pending_updates=False)
    logging.info("KinoBot started. Polling begins. Send /check as admin to verify bot/channel access.")
    await dp.start_polling(
        bot,
        allowed_updates=dp.resolve_used_update_types(),
        close_bot_session=True
    )


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logging.info("KinoBot stopped.")
    except Exception:
        logging.exception("Fatal KinoBot error")
        raise
