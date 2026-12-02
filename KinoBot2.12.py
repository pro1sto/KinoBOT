import os
import asyncio
import logging
import sqlite3
from typing import Optional

from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import CommandStart, Command
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    InlineKeyboardMarkup, InlineKeyboardButton,
    ReplyKeyboardMarkup, KeyboardButton, ReplyKeyboardRemove
)
from aiogram.exceptions import (
    TelegramBadRequest, TelegramRetryAfter, TelegramForbiddenError
)

# ============================================================
# SETTINGS
# ============================================================

TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = 994444870

# Channels where users must be subscribed.
CHANNELS = [
    ("📢 Канал 1", "https://t.me/+vkpdBtTaBiViNDEy", "-1004331132151"),
    ("📢 Канал 2", "https://t.me/+hLg8H8YxhrdlYWFi", "-1002447977734"),
]

# These are promotional links, not subscription checks.
EXTRA_BOTS = [
    ("🤖 Другой бот", "https://t.me/SaveInstTTbot"),
]

MOVIE_CHANNEL_LINK = "https://t.me/+0eyPhEyL5XFjNmZi"

# Optional private channel for storing uploaded movies.
# Set STORAGE_CHANNEL_ID in hosting environment, e.g. -1001234567890.
# The bot must be an administrator there with permission to post messages.
STORAGE_CHANNEL_ID = os.getenv("STORAGE_CHANNEL_ID")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "users.db")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)

bot = Bot(token=TOKEN) if TOKEN else None
dp = Dispatcher(storage=MemoryStorage())


# ============================================================
# DATABASE
# ============================================================

def db_connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with db_connect() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS movies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                genre TEXT NOT NULL,
                description TEXT DEFAULT '',
                video_file_id TEXT NOT NULL,
                poster_file_id TEXT DEFAULT '',
                storage_message_id INTEGER,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                is_published INTEGER DEFAULT 1
            )
        """)


def add_user(user_id: int):
    with db_connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO users (user_id) VALUES (?)",
            (user_id,)
        )


def get_all_users() -> list[int]:
    with db_connect() as conn:
        rows = conn.execute("SELECT user_id FROM users").fetchall()
        return [row["user_id"] for row in rows]


def remove_user(user_id: int):
    with db_connect() as conn:
        conn.execute("DELETE FROM users WHERE user_id = ?", (user_id,))


def add_movie(title: str, genre: str, description: str,
              video_file_id: str, poster_file_id: str = "",
              storage_message_id: Optional[int] = None) -> int:
    with db_connect() as conn:
        cur = conn.execute("""
            INSERT INTO movies
            (title, genre, description, video_file_id, poster_file_id, storage_message_id)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (title, genre, description, video_file_id, poster_file_id, storage_message_id))
        return int(cur.lastrowid)


def get_movies(limit: int = 30):
    with db_connect() as conn:
        return conn.execute("""
            SELECT * FROM movies
            WHERE is_published = 1
            ORDER BY id DESC LIMIT ?
        """, (limit,)).fetchall()


def get_movie(movie_id: int):
    with db_connect() as conn:
        return conn.execute(
            "SELECT * FROM movies WHERE id = ? AND is_published = 1",
            (movie_id,)
        ).fetchone()


def get_genres():
    with db_connect() as conn:
        rows = conn.execute("""
            SELECT DISTINCT genre FROM movies
            WHERE is_published = 1 ORDER BY genre
        """).fetchall()
        return [row["genre"] for row in rows]


def get_movies_by_genre(genre: str):
    with db_connect() as conn:
        return conn.execute("""
            SELECT * FROM movies
            WHERE genre = ? AND is_published = 1
            ORDER BY id DESC LIMIT 30
        """, (genre,)).fetchall()


def delete_movie(movie_id: int) -> bool:
    with db_connect() as conn:
        cur = conn.execute("DELETE FROM movies WHERE id = ?", (movie_id,))
        return cur.rowcount > 0


def count_movies() -> int:
    with db_connect() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM movies").fetchone()[0])


# ============================================================
# KEYBOARDS
# ============================================================

def subscription_keyboard() -> InlineKeyboardMarkup:
    rows = []
    for name, url, _chat_id in CHANNELS:
        rows.append([InlineKeyboardButton(text=name, url=url)])
    for name, url in EXTRA_BOTS:
        rows.append([InlineKeyboardButton(text=name, url=url)])
    rows.append([InlineKeyboardButton(
        text="✅ Проверить подписку", callback_data="check_sub"
    )])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def main_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎬 Каталог фильмов", callback_data="catalog")],
        [InlineKeyboardButton(text="🎭 Жанры", callback_data="genres")],
        [InlineKeyboardButton(text="ℹ️ Помощь", callback_data="help")],
    ])


def admin_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Добавить фильм", callback_data="admin_add")],
        [InlineKeyboardButton(text="📚 Список фильмов", callback_data="admin_movies")],
        [InlineKeyboardButton(text="📊 Статистика", callback_data="admin_stats")],
    ])


def movie_list_keyboard(rows) -> InlineKeyboardMarkup:
    buttons = []
    for movie in rows:
        buttons.append([InlineKeyboardButton(
            text=f"🎬 {movie['title'][:48]}",
            callback_data=f"movie:{movie['id']}"
        )])
    buttons.append([InlineKeyboardButton(text="⬅️ Главное меню", callback_data="main_menu")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def genre_keyboard(genres: list[str]) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text=f"🎭 {g[:45]}", callback_data=f"genre:{g}")]
            for g in genres]
    rows.append([InlineKeyboardButton(text="⬅️ Главное меню", callback_data="main_menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_movie_keyboard(rows) -> InlineKeyboardMarkup:
    buttons = []
    for movie in rows:
        buttons.append([InlineKeyboardButton(
            text=f"🗑 Удалить: {movie['title'][:35]}",
            callback_data=f"delete_movie:{movie['id']}"
        )])
    buttons.append([InlineKeyboardButton(text="⬅️ Админ-панель", callback_data="admin_home")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


# ============================================================
# ADMIN ADD-MOVIE FORM
# ============================================================

class AddMovie(StatesGroup):
    title = State()
    genre = State()
    description = State()
    video = State()
    poster = State()


def is_admin(user_id: int) -> bool:
    return user_id == ADMIN_ID


async def is_subscribed(user_id: int) -> bool:
    for _name, _url, chat_id in CHANNELS:
        try:
            member = await bot.get_chat_member(chat_id=chat_id, user_id=user_id)
            if member.status in ("left", "kicked"):
                return False
            if member.status == "restricted" and not getattr(member, "is_member", False):
                return False
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after)
            return False
        except Exception as e:
            logging.exception("Subscription check failed for channel %s: %s", chat_id, e)
            return False
    return True


async def show_main_menu(message: types.Message):
    await message.answer(
        "🎬 Добро пожаловать в KinoBot!\n\nВыбери, что хочешь посмотреть:",
        reply_markup=main_menu_keyboard()
    )


# ============================================================
# USER COMMANDS
# ============================================================

@dp.message(CommandStart())
async def start_cmd(message: types.Message, state: FSMContext):
    await state.clear()
    add_user(message.from_user.id)

    if await is_subscribed(message.from_user.id):
        await show_main_menu(message)
    else:
        await message.answer(
            "🎬 Чтобы открыть каталог, подпишись на каналы ниже и нажми проверку:",
            reply_markup=subscription_keyboard()
        )


@dp.message(Command("admin"))
async def admin_cmd(message: types.Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await state.clear()
    await message.answer("🔐 Панель администратора KinoBot", reply_markup=admin_keyboard())


@dp.callback_query(F.data == "check_sub")
async def check_subscription_callback(callback: types.CallbackQuery):
    if await is_subscribed(callback.from_user.id):
        await callback.answer("✅ Подписка подтверждена!")
        try:
            await callback.message.edit_text(
                "🎬 Подписка подтверждена! Добро пожаловать в KinoBot.",
                reply_markup=main_menu_keyboard()
            )
        except TelegramBadRequest:
            await callback.message.answer(
                "🎬 Добро пожаловать в KinoBot!",
                reply_markup=main_menu_keyboard()
            )
    else:
        await callback.answer(
            "❌ Не все подписки найдены. Подпишись на оба канала и проверь ещё раз.",
            show_alert=True
        )


@dp.callback_query(F.data == "main_menu")
async def main_menu_callback(callback: types.CallbackQuery):
    await callback.answer()
    await callback.message.edit_text(
        "🎬 Главное меню KinoBot",
        reply_markup=main_menu_keyboard()
    )


@dp.callback_query(F.data == "catalog")
async def catalog_callback(callback: types.CallbackQuery):
    await callback.answer()
    rows = get_movies()
    if not rows:
        await callback.message.edit_text(
            "Пока каталог пуст. Загляни позже — скоро добавим фильмы.",
            reply_markup=main_menu_keyboard()
        )
        return
    await callback.message.edit_text(
        "🎬 Последние добавленные фильмы:",
        reply_markup=movie_list_keyboard(rows)
    )


@dp.callback_query(F.data == "genres")
async def genres_callback(callback: types.CallbackQuery):
    await callback.answer()
    genres = get_genres()
    if not genres:
        await callback.message.edit_text(
            "Жанры появятся после добавления первых фильмов.",
            reply_markup=main_menu_keyboard()
        )
        return
    await callback.message.edit_text(
        "🎭 Выбери жанр:",
        reply_markup=genre_keyboard(genres)
    )


@dp.callback_query(F.data.startswith("genre:"))
async def genre_movies_callback(callback: types.CallbackQuery):
    await callback.answer()
    genre = callback.data.split(":", 1)[1]
    rows = get_movies_by_genre(genre)
    if not rows:
        await callback.message.edit_text(
            "В этом жанре пока нет фильмов.",
            reply_markup=genre_keyboard(get_genres())
        )
        return
    await callback.message.edit_text(
        f"🎭 Жанр: {genre}",
        reply_markup=movie_list_keyboard(rows)
    )


@dp.callback_query(F.data.startswith("movie:"))
async def movie_detail_callback(callback: types.CallbackQuery):
    await callback.answer()
    movie_id = int(callback.data.split(":", 1)[1])
    movie = get_movie(movie_id)
    if not movie:
        await callback.message.answer("Фильм не найден или уже удалён.")
        return

    caption = f"🎬 <b>{movie['title']}</b>\n🎭 Жанр: {movie['genre']}"
    if movie["description"]:
        caption += f"\n\n{movie['description']}"
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="▶️ Смотреть фильм", callback_data=f"watch:{movie_id}")],
        [InlineKeyboardButton(text="⬅️ К списку", callback_data="catalog")]
    ])

    if movie["poster_file_id"]:
        await callback.message.answer_photo(
            photo=movie["poster_file_id"],
            caption=caption,
            parse_mode="HTML",
            reply_markup=keyboard
        )
    else:
        await callback.message.answer(
            caption,
            parse_mode="HTML",
            reply_markup=keyboard
        )


@dp.callback_query(F.data.startswith("watch:"))
async def watch_movie_callback(callback: types.CallbackQuery):
    await callback.answer("Готовим фильм…")
    movie_id = int(callback.data.split(":", 1)[1])
    movie = get_movie(movie_id)
    if not movie:
        await callback.message.answer("Фильм не найден.")
        return
    try:
        await bot.send_video(
            chat_id=callback.from_user.id,
            video=movie["video_file_id"],
            caption=f"🎬 {movie['title']}"
        )
    except TelegramBadRequest:
        # Some uploads arrive as documents rather than videos.
        await bot.send_document(
            chat_id=callback.from_user.id,
            document=movie["video_file_id"],
            caption=f"🎬 {movie['title']}"
        )


@dp.callback_query(F.data == "help")
async def help_callback(callback: types.CallbackQuery):
    await callback.answer()
    await callback.message.edit_text(
        "ℹ️ Как пользоваться KinoBot:\n"
        "1. Открой каталог или выбери жанр.\n"
        "2. Выбери фильм.\n"
        "3. Нажми «Смотреть фильм».\n\n"
        "Если фильм не открывается, сообщи администратору.",
        reply_markup=main_menu_keyboard()
    )


# ============================================================
# ADMIN CALLBACKS
# ============================================================

@dp.callback_query(F.data == "admin_home")
async def admin_home_callback(callback: types.CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await callback.answer()
    await callback.message.edit_text("🔐 Панель администратора KinoBot", reply_markup=admin_keyboard())


@dp.callback_query(F.data == "admin_stats")
async def admin_stats_callback(callback: types.CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await callback.answer()
    await callback.message.edit_text(
        f"📊 Статистика KinoBot\n\n"
        f"👥 Пользователей в базе: {len(get_all_users())}\n"
        f"🎬 Фильмов в каталоге: {count_movies()}",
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
        await callback.message.edit_text("Каталог пока пуст.", reply_markup=admin_keyboard())
        return
    await callback.message.edit_text(
        "📚 Фильмы в каталоге. Нажми, чтобы удалить:",
        reply_markup=admin_movie_keyboard(rows)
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
            "📚 Фильмы в каталоге. Нажми, чтобы удалить:",
            reply_markup=admin_movie_keyboard(rows)
        )
    else:
        await callback.message.edit_text("Каталог пуст.", reply_markup=admin_keyboard())


@dp.callback_query(F.data == "admin_add")
async def admin_add_callback(callback: types.CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await callback.answer()
    await state.clear()
    await state.set_state(AddMovie.title)
    await callback.message.answer(
        "➕ Добавление фильма\n\nШаг 1/5. Отправь название фильма.\n\nДля отмены введи /cancel."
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
    await state.set_state(AddMovie.genre)
    await message.answer("Шаг 2/5. Укажи жанр (например: Комедия, Боевик, Драма).")


@dp.message(AddMovie.genre)
async def add_movie_genre(message: types.Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    genre = (message.text or "").strip()
    if not genre:
        await message.answer("Укажи жанр текстом.")
        return
    await state.update_data(genre=genre[:60])
    await state.set_state(AddMovie.description)
    await message.answer(
        "Шаг 3/5. Отправь описание фильма.\n"
        "Если описание не нужно, отправь /skip."
    )


@dp.message(AddMovie.description, Command("skip"))
async def skip_description(message: types.Message, state: FSMContext):
    await state.update_data(description="")
    await state.set_state(AddMovie.video)
    await message.answer("Шаг 4/5. Теперь отправь видеофайл фильма (как видео или файлом).")


@dp.message(AddMovie.description)
async def add_movie_description(message: types.Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    description = (message.text or "").strip()
    if not description:
        await message.answer("Отправь описание текстом или /skip.")
        return
    await state.update_data(description=description[:900])
    await state.set_state(AddMovie.video)
    await message.answer("Шаг 4/5. Теперь отправь видеофайл фильма (как видео или файлом).")


@dp.message(AddMovie.video)
async def add_movie_video(message: types.Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    media_file_id = None
    media_kind = None
    if message.video:
        media_file_id = message.video.file_id
        media_kind = "video"
    elif message.document and (
        (message.document.mime_type or "").startswith("video/")
    ):
        media_file_id = message.document.file_id
        media_kind = "document"

    if not media_file_id:
        await message.answer("Нужно отправить видео: обычным видео или файлом MP4.")
        return

    storage_message_id = None
    final_file_id = media_file_id

    # Optional: copy the upload into a private Telegram storage channel.
    if STORAGE_CHANNEL_ID:
        try:
            stored = await bot.forward_message(
                chat_id=int(STORAGE_CHANNEL_ID),
                from_chat_id=message.chat.id,
                message_id=message.message_id
            )
            storage_message_id = stored.message_id
            if stored.video:
                final_file_id = stored.video.file_id
            elif stored.document:
                final_file_id = stored.document.file_id
        except Exception as e:
            logging.exception("Could not forward movie to storage channel: %s", e)
            await message.answer(
                "Не удалось сохранить копию в канале-хранилище. "
                "Проверь STORAGE_CHANNEL_ID и права бота. Можно продолжить без хранилища "
                "или отменить добавление командой /cancel."
            )
            # Keep original file_id so the admin can still complete the flow.

    await state.update_data(
        video_file_id=final_file_id,
        storage_message_id=storage_message_id,
        media_kind=media_kind
    )
    await state.set_state(AddMovie.poster)
    await message.answer(
        "Шаг 5/5. Отправь постер фильма фотографией или /skip, если постер не нужен."
    )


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
        genre=data["genre"],
        description=data.get("description", ""),
        video_file_id=data["video_file_id"],
        poster_file_id=data.get("poster_file_id", ""),
        storage_message_id=data.get("storage_message_id")
    )
    await state.clear()
    await message.answer(
        f"✅ Фильм добавлен в каталог!\n\n"
        f"🎬 {data['title']}\n"
        f"🎭 {data['genre']}\n"
        f"🆔 Номер: {movie_id}\n\n"
        f"Пользователи уже могут найти его в каталоге.",
        reply_markup=admin_keyboard()
    )


# ============================================================
# ADMIN BROADCAST (existing basic command retained)
# ============================================================

@dp.message(Command("stats"))
async def stats_cmd(message: types.Message):
    if not is_admin(message.from_user.id):
        return
    await message.answer(
        f"📊 Пользователей: {len(get_all_users())}\n"
        f"🎬 Фильмов: {count_movies()}"
    )


@dp.message(Command("send"))
async def send_cmd(message: types.Message):
    if not is_admin(message.from_user.id):
        return
    text_to_send = message.text.replace("/send", "", 1).strip()
    if not text_to_send:
        await message.answer(
            "Напиши текст после команды.\nПример: /send Вышла новая подборка фильмов!"
        )
        return

    users = get_all_users()
    status_msg = await message.answer(f"🚀 Начинаю рассылку по {len(users)} пользователям...")
    success = 0
    removed = 0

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
            except Exception as e2:
                logging.warning("Broadcast retry failed for %s: %s", uid, e2)
        except TelegramForbiddenError:
            remove_user(uid)
            removed += 1
        except Exception as e:
            logging.warning("Broadcast failed for %s: %s", uid, e)

    await status_msg.edit_text(
        f"✅ Рассылка завершена!\n"
        f"📨 Доставлено: {success}\n"
        f"🗑 Удалено заблокировавших: {removed}"
    )


# ============================================================
# START
# ============================================================

async def main():
    if not TOKEN:
        raise RuntimeError("Не задан BOT_TOKEN в переменных окружения!")

    init_db()
    await bot.delete_webhook(drop_pending_updates=True)
    logging.info("KinoBot started.")
    await dp.start_polling(bot)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logging.info("KinoBot stopped.")
