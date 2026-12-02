import os
import asyncio
import logging
import sqlite3
from pathlib import Path
from urllib.parse import urlparse

from aiogram import Bot, Dispatcher, F, BaseMiddleware
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import CommandStart, Command
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
    ReplyKeyboardMarkup, KeyboardButton
)
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage

# =========================
# НАСТРОЙКИ ЧЕРЕЗ ПЕРЕМЕННЫЕ ОКРУЖЕНИЯ
# =========================
TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "994444870"))
CHANNEL_ID = os.getenv("CHANNEL_ID", "").strip()  # канал для публикации постов
SUBSCRIPTION_CHANNEL_ID = os.getenv("SUBSCRIPTION_CHANNEL_ID", "-1004331132151").strip() # Сюда ID
SUBSCRIPTION_CHANNEL_URL = os.getenv("SUBSCRIPTION_CHANNEL_URL", "https://t.me/+cV2zMxrkPIxiOTZj").strip() #Сюда URL
# Дополнительные боты для продвижения: "Название|https://t.me/bot1;Название 2|https://t.me/bot2"
PROMO_BOTS_RAW = os.getenv("PROMO_BOTS", "Бот загрузчик|https://t.me/SaveInstTTbot").strip()
DB_PATH = os.getenv("DB_PATH", "kinobot.db")
LEGACY_IDS_FILE = os.getenv("LEGACY_IDS_FILE", "legacy_user_ids.txt")

if not TOKEN:
    raise RuntimeError("Не задан BOT_TOKEN в переменных окружения.")
if not ADMIN_ID:
    raise RuntimeError("Не задан ADMIN_ID в переменных окружения.")

logging.basicConfig(level=logging.INFO)
bot = Bot(TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher(storage=MemoryStorage())

# Временное хранение deep-link назначения, пока пользователь подписывается.
pending_movie: dict[int, int] = {}


def get_promo_bots():
    """Разбирает PROMO_BOTS: Название|https://t.me/bot;Название 2|https://t.me/bot2"""
    result = []
    for item in PROMO_BOTS_RAW.split(";"):
        item = item.strip()
        if not item or "|" not in item:
            continue
        label, url = (part.strip() for part in item.split("|", 1))
        if label and url.startswith(("https://t.me/", "http://t.me/")):
            result.append((label[:60], url))
    return result


def subscription_keyboard():
    rows = []
    if SUBSCRIPTION_CHANNEL_URL:
        rows.append([InlineKeyboardButton(text="📢 Подписаться на канал", url=SUBSCRIPTION_CHANNEL_URL)])
    # Это обычные ссылки на запуск других ботов. Их запуск не проверяется.
    for label, url in get_promo_bots():
        rows.append([InlineKeyboardButton(text=label, url=url)])
    rows.append([InlineKeyboardButton(text="✅ Проверить подписку", callback_data="sub_check")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def is_subscribed(user_id: int) -> bool:
    if not SUBSCRIPTION_CHANNEL_ID:
        return True  # Проверка не включена, пока не заданы настройки канала.
    try:
        member = await bot.get_chat_member(chat_id=SUBSCRIPTION_CHANNEL_ID, user_id=user_id)
        return member.status in {"creator", "administrator", "member"} or (
            member.status == "restricted" and getattr(member, "is_member", False)
        )
    except Exception:
        logging.exception("Subscription check failed. Check channel ID and bot admin rights.")
        return False


class SubscriptionMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        user = getattr(event, "from_user", None)
        if not user or is_admin(user.id) or not SUBSCRIPTION_CHANNEL_ID:
            return await handler(event, data)

        # Кнопка проверки подписки всегда должна проходить в обработчик.
        if isinstance(event, CallbackQuery) and event.data == "sub_check":
            return await handler(event, data)

        if await is_subscribed(user.id):
            return await handler(event, data)

        if isinstance(event, Message):
            if event.text:
                parts = event.text.split(maxsplit=1)
                if len(parts) > 1 and parts[1].startswith("movie_"):
                    try:
                        pending_movie[user.id] = int(parts[1].split("_", 1)[1])
                    except ValueError:
                        pass
            await event.answer(
                "🔒 <b>Для доступа к кинотеатру подпишитесь на наш канал.</b>\n\n"
                "После подписки нажмите «Проверить подписку».",
                reply_markup=subscription_keyboard()
            )
        elif isinstance(event, CallbackQuery):
            await event.answer("Сначала подпишитесь на канал.", show_alert=True)
            await event.message.answer(
                "🔒 <b>Для доступа к кинотеатру подпишитесь на наш канал.</b>",
                reply_markup=subscription_keyboard()
            )
        return


dp.message.middleware(SubscriptionMiddleware())
dp.callback_query.middleware(SubscriptionMiddleware())


class AddMovie(StatesGroup):
    title = State()
    year = State()
    genre = State()
    description = State()
    poster = State()
    archive_url = State()


def db():
    return sqlite3.connect(DB_PATH)


def init_db():
    with db() as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS movies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                year TEXT,
                genre TEXT,
                description TEXT,
                poster_file_id TEXT,
                video_file_id TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                first_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS movie_broadcasts (
                movie_id INTEGER PRIMARY KEY,
                sent_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                sent_count INTEGER DEFAULT 0,
                failed_count INTEGER DEFAULT 0
            )
        """)
        # Старая аудитория хранится отдельно и никогда не участвует в рассылках.
        con.execute("""
            CREATE TABLE IF NOT EXISTS legacy_users (
                user_id INTEGER PRIMARY KEY,
                imported_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                started_bot INTEGER NOT NULL DEFAULT 0,
                first_seen_at TIMESTAMP
            )
        """)
        # Безопасная миграция: добавляем ссылку на архивный пост, не трогая старые записи.
        movie_columns = {row[1] for row in con.execute("PRAGMA table_info(movies)").fetchall()}
        if "watch_url" not in movie_columns:
            con.execute("ALTER TABLE movies ADD COLUMN watch_url TEXT")



def import_legacy_ids(file_path: str):
    """Потоковый, повторно безопасный импорт ID без загрузки всей базы в RAM."""
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"Не найден файл {path.resolve()}")

    invalid = 0
    batch = []
    with db() as con:
        con.execute("CREATE TEMP TABLE IF NOT EXISTS legacy_import_stage (user_id INTEGER PRIMARY KEY)")
        con.execute("DELETE FROM legacy_import_stage")

        def flush_batch():
            if batch:
                con.executemany(
                    "INSERT OR IGNORE INTO legacy_import_stage(user_id) VALUES(?)",
                    ((user_id,) for user_id in batch)
                )
                batch.clear()

        with path.open("r", encoding="utf-8-sig", errors="replace") as file:
            for line in file:
                value = line.strip()
                if not value:
                    continue
                try:
                    user_id = int(value)
                    if user_id <= 0:
                        raise ValueError
                    batch.append(user_id)
                    if len(batch) >= 5000:
                        flush_batch()
                except ValueError:
                    invalid += 1
        flush_batch()

        total_unique = con.execute("SELECT COUNT(*) FROM legacy_import_stage").fetchone()[0]
        before = con.execute("SELECT COUNT(*) FROM legacy_users").fetchone()[0]
        con.execute(
            "INSERT OR IGNORE INTO legacy_users(user_id) SELECT user_id FROM legacy_import_stage"
        )
        after = con.execute("SELECT COUNT(*) FROM legacy_users").fetchone()[0]

    return total_unique, after - before, invalid, after


def mark_legacy_user_started(user_id: int):
    """Отмечает старого пользователя только после его собственного /start."""
    with db() as con:
        con.execute(
            "UPDATE legacy_users SET started_bot=1, "
            "first_seen_at=COALESCE(first_seen_at, CURRENT_TIMESTAMP) WHERE user_id=?",
            (user_id,)
        )


def is_admin(user_id: int) -> bool:
    return user_id == ADMIN_ID


def get_movie(movie_id: int):
    with db() as con:
        con.row_factory = sqlite3.Row
        return con.execute("SELECT * FROM movies WHERE id=?", (movie_id,)).fetchone()


def main_menu():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🔎 Поиск"), KeyboardButton(text="🎬 Каталог")],
            [KeyboardButton(text="⭐ Популярное")]
        ],
        resize_keyboard=True
    )


def admin_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Добавить фильм", callback_data="admin_add")],
        [InlineKeyboardButton(text="📚 Список фильмов", callback_data="admin_list")],
        [InlineKeyboardButton(text="📣 Создать пост для канала", callback_data="admin_post")],
        [InlineKeyboardButton(text="📨 Рассылка о новинке", callback_data="admin_broadcast")],
        [InlineKeyboardButton(text="📊 Статистика", callback_data="admin_stats")]
    ])


def is_valid_archive_post_url(value: str) -> bool:
    """Принимает ссылку именно на публикацию Telegram, а не ссылку-приглашение."""
    try:
        parsed = urlparse(value.strip())
        if parsed.scheme != "https" or parsed.netloc.lower() not in {"t.me", "www.t.me", "telegram.me"}:
            return False
        parts = [part for part in parsed.path.strip("/").split("/") if part]
        if parts and parts[0] == "s":
            parts = parts[1:]
        # Публичный пост: t.me/channel/123; приватный: t.me/c/123456/123
        if len(parts) == 2 and parts[-1].isdigit():
            return parts[-1] != "0"
        if len(parts) == 3 and parts[0] == "c" and parts[1].isdigit() and parts[2].isdigit():
            return parts[1] != "0" and parts[2] != "0"
        return False
    except Exception:
        return False


def movie_keyboard(movie_id: int, watch_url: str | None):
    if watch_url and is_valid_archive_post_url(watch_url):
        button = InlineKeyboardButton(text="▶️ СМОТРЕТЬ", url=watch_url)
    else:
        button = InlineKeyboardButton(text="▶️ СМОТРЕТЬ", callback_data=f"watch_missing:{movie_id}")
    return InlineKeyboardMarkup(inline_keyboard=[[button]])


def post_keyboard(url: str):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="▶️ СМОТРЕТЬ ФИЛЬМ", url=url)]
    ])


async def show_movie(target, movie_id: int):
    movie = get_movie(movie_id)
    if not movie:
        text = "😕 Не удалось найти этот фильм. Возможно, ссылка устарела."
        if isinstance(target, Message):
            await target.answer(text, reply_markup=main_menu())
        else:
            await target.message.answer(text, reply_markup=main_menu())
        return

    caption = (
        f"🎬 <b>{movie['title']}</b>\n"
        f"📅 Год: {movie['year'] or '—'}\n"
        f"🎭 Жанр: {movie['genre'] or '—'}\n\n"
        f"{movie['description'] or ''}"
    )
    if isinstance(target, Message):
        await target.answer_photo(
            photo=movie["poster_file_id"],
            caption=caption,
            reply_markup=movie_keyboard(movie_id, movie["watch_url"])
        )
    else:
        await target.message.answer_photo(
            photo=movie["poster_file_id"],
            caption=caption,
            reply_markup=movie_keyboard(movie_id, movie["watch_url"])
        )


@dp.callback_query(F.data == "sub_check")
async def check_subscription(call: CallbackQuery):
    if not SUBSCRIPTION_CHANNEL_ID:
        await call.answer("Канал подписки ещё не настроен.", show_alert=True)
        return
    if not await is_subscribed(call.from_user.id):
        await call.answer("Подписка пока не найдена. Подпишитесь и попробуйте ещё раз.", show_alert=True)
        return

    await call.answer("Подписка подтверждена!")
    movie_id = pending_movie.pop(call.from_user.id, None)
    if movie_id:
        await show_movie(call, movie_id)
    else:
        await call.message.answer(
            "✅ <b>Подписка подтверждена!</b> Добро пожаловать в кинотеатр.",
            reply_markup=main_menu()
        )


@dp.message(CommandStart())
async def start(message: Message):
    with db() as con:
        con.execute("INSERT OR IGNORE INTO users(user_id) VALUES(?)", (message.from_user.id,))
    mark_legacy_user_started(message.from_user.id)
    args = message.text.split(maxsplit=1)
    if len(args) > 1 and args[1].startswith("movie_"):
        try:
            movie_id = int(args[1].split("_", 1)[1])
            await show_movie(message, movie_id)
            return
        except ValueError:
            pass
    await message.answer(
        "🎬 <b>Добро пожаловать в кинотеатр!</b>\n\n"
        "Ищи фильмы в каталоге или введи название через поиск.",
        reply_markup=main_menu()
    )



@dp.message(Command("import_legacy"))
async def import_legacy_command(message: Message):
    if not is_admin(message.from_user.id):
        return
    try:
        total, added, invalid, stored = import_legacy_ids(LEGACY_IDS_FILE)
    except FileNotFoundError as exc:
        await message.answer(
            f"Не найден файл старой базы: <code>{exc}</code>\n"
            "Загрузите legacy_user_ids.txt рядом со скриптом на BotHost "
            "и повторите команду /import_legacy."
        )
        return
    await message.answer(
        "✅ <b>Импорт старой базы завершён.</b>\n\n"
        f"Уникальных корректных ID в файле: <b>{total:,}</b>\n"
        f"Новых ID добавлено: <b>{added:,}</b>\n"
        f"Некорректных строк пропущено: <b>{invalid:,}</b>\n"
        f"Всего в отдельной старой базе: <b>{stored:,}</b>\n\n"
        "Старая аудитория не добавлена в рассылку. Пользователь будет отмечен "
        "как перешедший в KinoBot только после собственного запуска бота."
    )


@dp.message(Command("admin"))
async def admin_command(message: Message):
    if not is_admin(message.from_user.id):
        return
    await message.answer("⚙️ <b>Панель администратора</b>", reply_markup=admin_menu())


@dp.callback_query(F.data == "admin_add")
async def admin_add(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    await state.clear()
    await state.set_state(AddMovie.title)
    await call.message.answer("Введите название фильма:")
    await call.answer()


@dp.message(AddMovie.title)
async def add_title(message: Message, state: FSMContext):
    await state.update_data(title=message.text.strip())
    await state.set_state(AddMovie.year)
    await message.answer("Введите год выпуска (например, 2024):")


@dp.message(AddMovie.year)
async def add_year(message: Message, state: FSMContext):
    await state.update_data(year=message.text.strip())
    await state.set_state(AddMovie.genre)
    await message.answer("Введите жанр (например, драма, триллер):")


@dp.message(AddMovie.genre)
async def add_genre(message: Message, state: FSMContext):
    await state.update_data(genre=message.text.strip())
    await state.set_state(AddMovie.description)
    await message.answer("Введите короткое описание фильма:")


@dp.message(AddMovie.description)
async def add_description(message: Message, state: FSMContext):
    await state.update_data(description=message.text.strip())
    await state.set_state(AddMovie.poster)
    await message.answer("Теперь отправьте постер фотографией:")


@dp.message(AddMovie.poster, F.photo)
async def add_poster(message: Message, state: FSMContext):
    await state.update_data(poster_file_id=message.photo[-1].file_id)
    await state.set_state(AddMovie.archive_url)
    await message.answer(
        "Теперь отправьте ссылку на конкретную публикацию с фильмом в архивном Telegram-канале.\n\n"
        "Пример публичного канала: https://t.me/channel_name/123\n"
        "Пример приватного канала: https://t.me/c/123456789/123"
    )


@dp.message(AddMovie.poster)
async def poster_wrong(message: Message):
    await message.answer("Пожалуйста, отправьте постер именно фотографией.")


@dp.message(AddMovie.archive_url)
async def add_archive_url(message: Message, state: FSMContext):
    archive_url = (message.text or "").strip()
    if not is_valid_archive_post_url(archive_url):
        await message.answer(
            "❗ Это не похоже на ссылку на публикацию Telegram.\n"
            "Пришлите ссылку вида https://t.me/channel_name/123 или "
            "https://t.me/c/123456789/123. Ссылка-приглашение на канал не подойдёт."
        )
        return

    data = await state.get_data()
    with db() as con:
        cur = con.execute(
            """INSERT INTO movies(title, year, genre, description, poster_file_id, watch_url)
               VALUES(?,?,?,?,?,?)""",
            (data["title"], data["year"], data["genre"], data["description"],
             data["poster_file_id"], archive_url)
        )
        movie_id = cur.lastrowid

    await state.clear()
    await message.answer(
        f"✅ Фильм <b>{data['title']}</b> добавлен в каталог!\n"
        f"ID фильма: <code>{movie_id}</code>\n"
        "Кнопка «СМОТРЕТЬ» уже ведёт прямо на публикацию в архивном канале.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="📨 Разослать новинку", callback_data=f"broadcast_movie:{movie_id}")],
            [InlineKeyboardButton(text="Позже", callback_data="broadcast_later")]
        ])
    )


@dp.callback_query(F.data == "admin_list")
async def admin_list(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    with db() as con:
        rows = con.execute("SELECT id, title, year FROM movies ORDER BY id DESC LIMIT 30").fetchall()
    if not rows:
        await call.message.answer("Каталог пока пуст.")
    else:
        text = "📚 <b>Последние фильмы:</b>\n\n" + "\n".join(
            f"#{r[0]} — {r[1]} ({r[2] or 'год не указан'})" for r in rows
        ) + "\n\nДля добавления/замены ссылки: /setlink ID ССЫЛКА"
        await call.message.answer(text)
    await call.answer()


@dp.callback_query(F.data == "admin_post")
async def admin_post(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    with db() as con:
        rows = con.execute("SELECT id, title FROM movies ORDER BY id DESC LIMIT 30").fetchall()
    if not rows:
        await call.message.answer("Сначала добавьте фильм.")
    else:
        buttons = [
            [InlineKeyboardButton(text=f"#{r[0]} · {r[1][:45]}", callback_data=f"makepost:{r[0]}")]
            for r in rows
        ]
        await call.message.answer(
            "Выберите фильм для создания публикации:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons)
        )
    await call.answer()


@dp.callback_query(F.data.startswith("makepost:"))
async def make_post(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    movie_id = int(call.data.split(":")[1])
    movie = get_movie(movie_id)
    if not movie:
        await call.answer("Фильм не найден", show_alert=True)
        return

    me = await bot.get_me()
    deep_link = f"https://t.me/{me.username}?start=movie_{movie_id}"
    caption = (
        f"🎬 <b>{movie['title']}</b>\n"
        f"📅 {movie['year'] or '—'}\n"
        f"🎭 {movie['genre'] or '—'}\n\n"
        f"{movie['description'] or ''}"
    )

    if CHANNEL_ID:
        try:
            await bot.send_photo(
                chat_id=CHANNEL_ID,
                photo=movie["poster_file_id"],
                caption=caption,
                reply_markup=post_keyboard(deep_link)
            )
            await call.message.answer("✅ Публикация отправлена в канал.")
        except Exception as e:
            logging.exception("Channel publish failed")
            await call.message.answer(
                "Не удалось опубликовать пост. Проверьте CHANNEL_ID и добавьте бота "
                f"администратором канала.\n\nОшибка: {e}"
            )
    else:
        await call.message.answer(
            "📣 <b>Пост готов.</b>\n"
            "Добавьте бота администратором канала и укажите CHANNEL_ID в настройках.\n\n"
            f"Ссылка на фильм:\n<code>{deep_link}</code>\n\n"
            "Скопируйте ссылку и используйте её в кнопке публикации."
        )
    await call.answer()


@dp.callback_query(F.data.startswith("watch_missing:"))
async def watch_movie_missing(call: CallbackQuery):
    await call.answer(
        "Для этого фильма ещё не добавлена ссылка на архивную публикацию.",
        show_alert=True
    )


@dp.message(Command("setlink"))
async def set_movie_link(message: Message):
    """Администратор может добавить/обновить ссылку у уже существующего фильма."""
    if not is_admin(message.from_user.id):
        return
    parts = (message.text or "").split(maxsplit=2)
    if len(parts) != 3 or not parts[1].isdigit() or not is_valid_archive_post_url(parts[2]):
        await message.answer(
            "Использование: <code>/setlink ID https://t.me/channel/123</code>\n"
            "Для приватного канала: <code>/setlink ID https://t.me/c/123456789/123</code>"
        )
        return
    movie_id = int(parts[1])
    with db() as con:
        cur = con.execute("UPDATE movies SET watch_url=? WHERE id=?", (parts[2].strip(), movie_id))
    if cur.rowcount:
        await message.answer(f"✅ Ссылка на архивный пост для фильма #{movie_id} обновлена.")
    else:
        await message.answer("Фильм с таким ID не найден.")


def movie_deep_link(movie_id: int, username: str) -> str:
    return f"https://t.me/{username}?start=movie_{movie_id}"


def broadcast_keyboard(movie_id: int):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Подтвердить рассылку", callback_data=f"broadcast_confirm:{movie_id}")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="broadcast_later")]
    ])


@dp.callback_query(F.data == "broadcast_later")
async def broadcast_later(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    await call.answer("Рассылка не отправлена.")
    await call.message.answer("Хорошо, рассылку можно запустить позже через /admin.")


@dp.callback_query(F.data == "admin_broadcast")
async def admin_broadcast(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return

    with db() as con:
        rows = con.execute(
            "SELECT id, title, year FROM movies ORDER BY id DESC LIMIT 30"
        ).fetchall()

    if not rows:
        await call.message.answer("Сначала добавьте фильм в каталог.")
    else:
        buttons = []
        for row in rows:
            movie_id, title, year = row
            with db() as con:
                sent = con.execute(
                    "SELECT 1 FROM movie_broadcasts WHERE movie_id=?", (movie_id,)
                ).fetchone()
            label = f"#{movie_id} · {title[:38]} ({year or '—'})"
            if sent:
                label = "✓ " + label
            buttons.append([
                InlineKeyboardButton(
                    text=label,
                    callback_data=f"broadcast_movie:{movie_id}"
                )
            ])
        await call.message.answer(
            "Выберите фильм для рассылки. ✓ означает, что рассылка уже была отправлена:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons)
        )
    await call.answer()


@dp.callback_query(F.data.startswith("broadcast_movie:"))
async def broadcast_movie_preview(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return

    movie_id = int(call.data.split(":", 1)[1])
    movie = get_movie(movie_id)
    if not movie:
        await call.answer("Фильм не найден.", show_alert=True)
        return

    with db() as con:
        already_sent = con.execute(
            "SELECT sent_at, sent_count FROM movie_broadcasts WHERE movie_id=?",
            (movie_id,)
        ).fetchone()

    if already_sent:
        await call.answer("Уведомление об этом фильме уже рассылалось.", show_alert=True)
        await call.message.answer(
            f"Эту новинку уже рассылали: {already_sent[0]}. "
            f"Успешно доставлено: {already_sent[1]} пользователям."
        )
        return

    with db() as con:
        users_count = con.execute("""
            SELECT COUNT(*) FROM (
                SELECT user_id FROM users
                UNION
                SELECT user_id FROM legacy_users
            )
        """).fetchone()[0]

    me = await bot.get_me()
    link = movie_deep_link(movie_id, me.username)
    caption = (
        f"🍿 <b>НОВИНКА В KINOBOT!</b>\n\n"
        f"🎬 <b>{movie['title']}</b>\n"
        f"📅 Год: {movie['year'] or '—'}\n"
        f"🎭 Жанр: {movie['genre'] or '—'}\n\n"
        f"{movie['description'] or 'Фильм уже доступен в нашем каталоге!'}"
    )
    preview_markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎬 Смотреть фильм", url=link)]
    ])

    await call.message.answer_photo(
        photo=movie["poster_file_id"],
        caption=caption,
        reply_markup=preview_markup
    )
    await call.message.answer(
        f"📨 <b>Предпросмотр рассылки</b>\n"
        f"Получателей (текущая + старая база, без дублей): <b>{users_count}</b>\n\n"
        f"Отправить это уведомление всей объединённой аудитории?",
        reply_markup=broadcast_keyboard(movie_id)
    )
    await call.answer()


@dp.callback_query(F.data.startswith("broadcast_confirm:"))
async def broadcast_confirm(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return

    movie_id = int(call.data.split(":", 1)[1])
    movie = get_movie(movie_id)
    if not movie:
        await call.answer("Фильм не найден.", show_alert=True)
        return

    # Защита от повторного запуска: резервируем рассылку уникальной записью.
    with db() as con:
        cur = con.execute(
            "INSERT OR IGNORE INTO movie_broadcasts(movie_id, sent_count, failed_count) "
            "VALUES(?, 0, 0)",
            (movie_id,)
        )
        if cur.rowcount == 0:
            await call.answer("Эта рассылка уже запускалась.", show_alert=True)
            return
        # Объединяем текущую и старую аудиторию; UNION убирает дубликаты.
        # Старая база относится к этому же боту/токену по подтверждению владельца.
        user_ids = [
            row[0] for row in con.execute("""
                SELECT user_id FROM users
                UNION
                SELECT user_id FROM legacy_users
                ORDER BY user_id
            """).fetchall()
        ]

    await call.answer("Рассылка запущена.")
    status = await call.message.answer(
        f"⏳ Начинаю рассылку «{movie['title']}» для {len(user_ids)} пользователей..."
    )

    me = await bot.get_me()
    link = movie_deep_link(movie_id, me.username)
    caption = (
        f"🍿 <b>НОВИНКА В KINOBOT!</b>\n\n"
        f"🎬 <b>{movie['title']}</b>\n"
        f"📅 Год: {movie['year'] or '—'}\n"
        f"🎭 Жанр: {movie['genre'] or '—'}\n\n"
        f"{movie['description'] or 'Фильм уже доступен в нашем каталоге!'}"
    )
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎬 Смотреть фильм", url=link)]
    ])

    sent_count = 0
    failed_count = 0
    for user_id in user_ids:
        try:
            await bot.send_photo(
                chat_id=user_id,
                photo=movie["poster_file_id"],
                caption=caption,
                reply_markup=markup
            )
            sent_count += 1
        except Exception:
            failed_count += 1
            logging.exception("Broadcast failed for user_id=%s", user_id)
        await asyncio.sleep(0.1)

    with db() as con:
        con.execute(
            "UPDATE movie_broadcasts SET sent_count=?, failed_count=?, "
            "sent_at=CURRENT_TIMESTAMP WHERE movie_id=?",
            (sent_count, failed_count, movie_id)
        )

    await status.edit_text(
        f"✅ <b>Рассылка завершена!</b>\n\n"
        f"🎬 Фильм: {movie['title']}\n"
        f"📨 Успешно отправлено: {sent_count}\n"
        f"⚠️ Не доставлено: {failed_count}\n"
        f"👥 Всего в базе: {len(user_ids)}"
    )


@dp.callback_query(F.data == "admin_stats")
async def admin_stats(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    with db() as con:
        users = con.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        movies = con.execute("SELECT COUNT(*) FROM movies").fetchone()[0]
        legacy = con.execute("SELECT COUNT(*) FROM legacy_users").fetchone()[0]
        transitioned = con.execute(
            "SELECT COUNT(*) FROM legacy_users WHERE started_bot=1"
        ).fetchone()[0]
    await call.message.answer(
        f"📊 <b>Статистика</b>\n"
        f"Активные пользователи KinoBot: {users:,}\n"
        f"Фильмов: {movies:,}\n\n"
        f"Старая база ID: {legacy:,}\n"
        f"Из старой базы уже запустили KinoBot: {transitioned:,}\n\n"
        "Импорт старой базы: /import_legacy"
    )
    await call.answer()


@dp.message(F.text == "🎬 Каталог")
async def catalog(message: Message):
    with db() as con:
        rows = con.execute("SELECT id, title, year FROM movies ORDER BY id DESC LIMIT 20").fetchall()
    if not rows:
        await message.answer("Каталог пока наполняется.")
        return
    buttons = [
        [InlineKeyboardButton(text=f"{r[1]} ({r[2] or '—'})", callback_data=f"open:{r[0]}")]
        for r in rows
    ]
    await message.answer("🎬 <b>Каталог фильмов</b>", reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))


@dp.callback_query(F.data.startswith("open:"))
async def open_from_catalog(call: CallbackQuery):
    movie_id = int(call.data.split(":")[1])
    await show_movie(call, movie_id)
    await call.answer()


@dp.message(F.text == "🔎 Поиск")
async def search_prompt(message: Message):
    await message.answer("Введите название фильма для поиска:")


@dp.message(F.text == "⭐ Популярное")
async def popular(message: Message):
    await message.answer("⭐ Раздел популярных фильмов скоро появится. Пока можно воспользоваться поиском и каталогом.")


@dp.message(F.text)
async def search_text(message: Message):
    query = message.text.strip()
    if query.startswith("/"):
        return
    with db() as con:
        rows = con.execute(
            "SELECT id, title, year FROM movies WHERE title LIKE ? ORDER BY title LIMIT 15",
            (f"%{query}%",)
        ).fetchall()
    if not rows:
        await message.answer("Ничего не найдено. Попробуйте другое название.")
        return
    buttons = [
        [InlineKeyboardButton(text=f"{r[1]} ({r[2] or '—'})", callback_data=f"open:{r[0]}")]
        for r in rows
    ]
    await message.answer("🔎 <b>Результаты поиска:</b>", reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))


async def main():
    init_db()
    logging.info("KinoBot started")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
