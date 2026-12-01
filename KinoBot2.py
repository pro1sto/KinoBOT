import os
import asyncio
import logging
import sqlite3

from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import CommandStart, Command, StateFilter
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramRetryAfter,
    TelegramForbiddenError,
)

# ============================================================
# 1. НАСТРОЙКИ
# ============================================================

TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = 994444870

# Сохраняем существующую проверку подписки
CHANNELS = [
    ("📢 Канал 1", "https://t.me/+vkpdBtTaBiViNDEy", "-1004331132151"),
    ("📢 Канал 2", "https://t.me/+hLg8H8YxhrdlYWFi", "-1002447977734"),
]

# Сохраняем дополнительную ссылку из старой версии
REQUIRED_BOTS = [
    ("🤖 SaveInstTTbot", "https://t.me/SaveInstTTbot"),
]

# Старый архивный канал оставляем как основной архив.
# Для каждой карточки фильма администратор будет указывать
# прямую ссылку на конкретную разрешённую публикацию в архиве.
MOVIE_CHANNEL_LINK = "https://t.me/+0eyPhEyL5XFjNmZi"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "users.db")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)

bot = Bot(token=TOKEN) if TOKEN else None
dp = Dispatcher(storage=MemoryStorage())


# ============================================================
# 2. СОСТОЯНИЯ ДОБАВЛЕНИЯ ФИЛЬМА
# ============================================================

class AddMovie(StatesGroup):
    title = State()
    genre = State()
    year = State()
    description = State()
    link = State()


# ============================================================
# 3. БАЗА ДАННЫХ
# ============================================================

def init_db():
    with sqlite3.connect(DB_PATH) as conn:
        # Не удаляем и не пересоздаём старую таблицу пользователей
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
                year TEXT NOT NULL,
                description TEXT NOT NULL,
                link TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)


def add_user(user_id: int):
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO users (user_id) VALUES (?)",
            (user_id,),
        )


def get_all_users() -> list[int]:
    with sqlite3.connect(DB_PATH) as conn:
        rows = conn.execute("SELECT user_id FROM users").fetchall()
        return [row[0] for row in rows]


def remove_user(user_id: int):
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("DELETE FROM users WHERE user_id = ?", (user_id,))


def add_movie(title: str, genre: str, year: str, description: str, link: str):
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """INSERT INTO movies (title, genre, year, description, link)
               VALUES (?, ?, ?, ?, ?)""",
            (title, genre, year, description, link),
        )


def get_genres() -> list[str]:
    with sqlite3.connect(DB_PATH) as conn:
        rows = conn.execute(
            "SELECT DISTINCT genre FROM movies ORDER BY genre COLLATE NOCASE"
        ).fetchall()
        return [row[0] for row in rows]


def get_movies(genre: str | None = None, limit: int = 30):
    with sqlite3.connect(DB_PATH) as conn:
        if genre:
            return conn.execute(
                """SELECT id, title, genre, year FROM movies
                   WHERE genre = ? ORDER BY id DESC LIMIT ?""",
                (genre, limit),
            ).fetchall()
        return conn.execute(
            """SELECT id, title, genre, year FROM movies
               ORDER BY id DESC LIMIT ?""",
            (limit,),
        ).fetchall()


def get_movie(movie_id: int):
    with sqlite3.connect(DB_PATH) as conn:
        return conn.execute(
            """SELECT id, title, genre, year, description, link
               FROM movies WHERE id = ?""",
            (movie_id,),
        ).fetchone()


def search_movies(query: str, limit: int = 20):
    with sqlite3.connect(DB_PATH) as conn:
        return conn.execute(
            """SELECT id, title, genre, year FROM movies
               WHERE title LIKE ? ORDER BY id DESC LIMIT ?""",
            (f"%{query}%", limit),
        ).fetchall()


def delete_movie(movie_id: int) -> bool:
    with sqlite3.connect(DB_PATH) as conn:
        cur = conn.execute("DELETE FROM movies WHERE id = ?", (movie_id,))
        return cur.rowcount > 0


def get_counts():
    with sqlite3.connect(DB_PATH) as conn:
        users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        movies = conn.execute("SELECT COUNT(*) FROM movies").fetchone()[0]
        return users, movies


# ============================================================
# 4. КЛАВИАТУРЫ И ПРОВЕРКА ПОДПИСКИ
# ============================================================

def subscription_keyboard() -> InlineKeyboardMarkup:
    rows = []
    for name, url, _chat_id in CHANNELS:
        rows.append([InlineKeyboardButton(text=name, url=url)])
    for name, url in REQUIRED_BOTS:
        rows.append([InlineKeyboardButton(text=name, url=url)])
    rows.append([
        InlineKeyboardButton(
            text="✅ Проверить подписку",
            callback_data="check_sub",
        )
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def is_subscribed(user_id: int) -> bool:
    for _name, _url, chat_id in CHANNELS:
        try:
            member = await bot.get_chat_member(
                chat_id=chat_id,
                user_id=user_id,
            )
            if member.status in ("left", "kicked"):
                return False
        except TelegramRetryAfter as exc:
            await asyncio.sleep(exc.retry_after)
            return False
        except Exception:
            logging.exception("Не удалось проверить подписку в канале %s", chat_id)
            return False
    return True


def main_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎬 Каталог фильмов", callback_data="catalog")],
        [InlineKeyboardButton(text="🆕 Последние добавления", callback_data="latest")],
        [InlineKeyboardButton(text="🔎 Поиск фильма", callback_data="search")],
        [InlineKeyboardButton(text="📢 Наш архивный канал", url=MOVIE_CHANNEL_LINK)],
    ])


def genres_keyboard() -> InlineKeyboardMarkup:
    rows = []
    for genre in get_genres():
        rows.append([
            InlineKeyboardButton(
                text=f"🎭 {genre}",
                callback_data=f"genre:{genre}",
            )
        ])
    rows.append([InlineKeyboardButton(text="⬅️ В меню", callback_data="home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def movies_keyboard(movies) -> InlineKeyboardMarkup:
    rows = []
    for movie_id, title, genre, year in movies:
        label = f"{title} ({year})"
        if len(label) > 60:
            label = label[:57] + "..."
        rows.append([
            InlineKeyboardButton(
                text=label,
                callback_data=f"movie:{movie_id}",
            )
        ])
    rows.append([InlineKeyboardButton(text="⬅️ В меню", callback_data="home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def movie_keyboard(movie_id: int, link: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="▶️ Смотреть в архиве", url=link)],
        [InlineKeyboardButton(text="⬅️ К списку фильмов", callback_data="catalog")],
        [InlineKeyboardButton(text="🏠 Главное меню", callback_data="home")],
    ])


# ============================================================
# 5. ОБЩИЕ КОМАНДЫ
# ============================================================

@dp.message(CommandStart())
async def start_cmd(message: types.Message, state: FSMContext):
    await state.clear()
    add_user(message.from_user.id)

    if not await is_subscribed(message.from_user.id):
        await message.answer(
            "🎬 Добро пожаловать в KinoBot!\n\n"
            "Чтобы открыть каталог, подпишись на каналы ниже "
            "и нажми «Проверить подписку».",
            reply_markup=subscription_keyboard(),
        )
        return

    await message.answer(
        "🎬 <b>Добро пожаловать в KinoBot!</b>\n\n"
        "Выбирай фильм в каталоге, смотри описание и переходи "
        "к разрешённой публикации в архиве.",
        reply_markup=main_keyboard(),
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "check_sub")
async def check_sub_callback(callback: types.CallbackQuery):
    add_user(callback.from_user.id)
    if await is_subscribed(callback.from_user.id):
        await callback.answer("✅ Подписка подтверждена!")
        try:
            await callback.message.edit_text(
                "🎬 Подписка подтверждена! Открывай каталог:",
                reply_markup=main_keyboard(),
            )
        except TelegramBadRequest:
            await callback.message.answer(
                "🎬 Открывай каталог:",
                reply_markup=main_keyboard(),
            )
    else:
        await callback.answer(
            "❌ Подпишись на все обязательные каналы и проверь ещё раз.",
            show_alert=True,
        )


@dp.callback_query(F.data == "home")
async def home_callback(callback: types.CallbackQuery):
    if not await is_subscribed(callback.from_user.id):
        await callback.answer("Сначала подпишись на обязательные каналы.", show_alert=True)
        return
    await callback.message.edit_text(
        "🎬 <b>KinoBot — главное меню</b>",
        reply_markup=main_keyboard(),
        parse_mode="HTML",
    )
    await callback.answer()


# ============================================================
# 6. КАТАЛОГ
# ============================================================

@dp.callback_query(F.data == "catalog")
async def catalog_callback(callback: types.CallbackQuery):
    if not await is_subscribed(callback.from_user.id):
        await callback.answer("Сначала проверь подписку.", show_alert=True)
        return
    if not get_genres():
        await callback.message.edit_text(
            "Каталог пока пуст. Скоро здесь появятся фильмы.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="⬅️ В меню", callback_data="home")]
            ]),
        )
    else:
        await callback.message.edit_text(
            "🎭 <b>Выбери жанр:</b>",
            reply_markup=genres_keyboard(),
            parse_mode="HTML",
        )
    await callback.answer()


@dp.callback_query(F.data == "latest")
async def latest_callback(callback: types.CallbackQuery):
    movies = get_movies(limit=20)
    if not movies:
        await callback.message.edit_text(
            "Пока фильмов нет.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="⬅️ В меню", callback_data="home")]
            ]),
        )
    else:
        await callback.message.edit_text(
            "🆕 <b>Последние добавления:</b>",
            reply_markup=movies_keyboard(movies),
            parse_mode="HTML",
        )
    await callback.answer()


@dp.callback_query(F.data.startswith("genre:"))
async def genre_callback(callback: types.CallbackQuery):
    genre = callback.data.split(":", 1)[1]
    movies = get_movies(genre=genre)
    if not movies:
        await callback.answer("В этом жанре пока нет фильмов.", show_alert=True)
        return
    await callback.message.edit_text(
        f"🎭 <b>{genre}</b>\n\nВыбери фильм:",
        reply_markup=movies_keyboard(movies),
        parse_mode="HTML",
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("movie:"))
async def movie_callback(callback: types.CallbackQuery):
    try:
        movie_id = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Некорректный номер фильма.", show_alert=True)
        return

    movie = get_movie(movie_id)
    if not movie:
        await callback.answer("Фильм не найден.", show_alert=True)
        return

    _movie_id, title, genre, year, description, link = movie
    text = (
        f"🎬 <b>{title}</b>\n"
        f"📅 Год: {year}\n"
        f"🎭 Жанр: {genre}\n\n"
        f"{description}"
    )
    await callback.message.edit_text(
        text,
        reply_markup=movie_keyboard(movie_id, link),
        parse_mode="HTML",
    )
    await callback.answer()


# ============================================================
# 7. ПОИСК
# ============================================================

@dp.callback_query(F.data == "search")
async def search_callback(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state("waiting_for_movie_search")
    await callback.message.answer("🔎 Напиши название фильма для поиска:")
    await callback.answer()


@dp.message(StateFilter("waiting_for_movie_search"), F.text, F.chat.type == "private")
async def text_search_handler(message: types.Message, state: FSMContext):
    query = message.text.strip()
    await state.clear()

    if len(query) < 2:
        await message.answer("Введи хотя бы 2 символа для поиска.")
        return

    results = search_movies(query)
    if not results:
        await message.answer(
            "Ничего не нашёл. Попробуй другое название.",
            reply_markup=main_keyboard(),
        )
        return

    await message.answer(
        f"🔎 Результаты поиска по запросу «{query}»:",
        reply_markup=movies_keyboard(results),
    )


# ============================================================
# 8. АДМИН-ПАНЕЛЬ И ДОБАВЛЕНИЕ ФИЛЬМОВ
# ============================================================

def is_admin(user_id: int) -> bool:
    return user_id == ADMIN_ID


@dp.message(Command("admin"))
async def admin_cmd(message: types.Message):
    if not is_admin(message.from_user.id):
        return
    users, movies = get_counts()
    await message.answer(
        "🛠 <b>Панель администратора</b>\n\n"
        f"👥 Пользователей: {users}\n"
        f"🎬 Фильмов в каталоге: {movies}\n\n"
        "Команды:\n"
        "/addmovie — добавить фильм\n"
        "/delmovie ID — удалить фильм\n"
        "/stats — статистика\n"
        "/send текст — рассылка пользователям",
        parse_mode="HTML",
    )


@dp.message(Command("addmovie"))
async def addmovie_start(message: types.Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await state.clear()
    await state.set_state(AddMovie.title)
    await message.answer("🎬 Введи название фильма:")


@dp.message(AddMovie.title)
async def addmovie_title(message: types.Message, state: FSMContext):
    await state.update_data(title=message.text.strip())
    await state.set_state(AddMovie.genre)
    await message.answer("🎭 Введи жанр (например: Комедия, Драма, Фантастика):")


@dp.message(AddMovie.genre)
async def addmovie_genre(message: types.Message, state: FSMContext):
    await state.update_data(genre=message.text.strip())
    await state.set_state(AddMovie.year)
    await message.answer("📅 Введи год выпуска (например: 2024):")


@dp.message(AddMovie.year)
async def addmovie_year(message: types.Message, state: FSMContext):
    await state.update_data(year=message.text.strip())
    await state.set_state(AddMovie.description)
    await message.answer("📝 Введи короткое описание фильма:")


@dp.message(AddMovie.description)
async def addmovie_description(message: types.Message, state: FSMContext):
    await state.update_data(description=message.text.strip())
    await state.set_state(AddMovie.link)
    await message.answer(
        "🔗 Пришли прямую ссылку на конкретную публикацию в архивном канале.\n\n"
        "Важно: нужна ссылка на пост с фильмом, а не только пригласительная ссылка на канал."
    )


@dp.message(AddMovie.link)
async def addmovie_link(message: types.Message, state: FSMContext):
    link = message.text.strip()
    if not (link.startswith("https://t.me/") or link.startswith("http://t.me/")):
        await message.answer("Пришли корректную ссылку Telegram, начинающуюся с https://t.me/")
        return

    data = await state.get_data()
    add_movie(
        title=data["title"],
        genre=data["genre"],
        year=data["year"],
        description=data["description"],
        link=link,
    )
    await state.clear()
    await message.answer(
        f"✅ Фильм «{data['title']}» добавлен в каталог!",
        reply_markup=main_keyboard(),
    )


@dp.message(Command("delmovie"))
async def delmovie_cmd(message: types.Message):
    if not is_admin(message.from_user.id):
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Формат: /delmovie ID\nID можно посмотреть в списке /movies")
        return
    if delete_movie(int(parts[1])):
        await message.answer("🗑 Фильм удалён из каталога.")
    else:
        await message.answer("Фильм с таким ID не найден.")


@dp.message(Command("movies"))
async def movies_admin_cmd(message: types.Message):
    if not is_admin(message.from_user.id):
        return
    movies = get_movies(limit=100)
    if not movies:
        await message.answer("Каталог пока пуст.")
        return
    lines = ["🎬 <b>Фильмы в каталоге:</b>"]
    for movie_id, title, genre, year in movies:
        lines.append(f"<code>{movie_id}</code> — {title} ({year}), {genre}")
    await message.answer("\n".join(lines), parse_mode="HTML")


@dp.message(Command("stats"))
async def stats_cmd(message: types.Message):
    if not is_admin(message.from_user.id):
        return
    users, movies = get_counts()
    await message.answer(
        f"📊 <b>Статистика KinoBot</b>\n"
        f"👥 Пользователей: {users}\n"
        f"🎬 Фильмов в каталоге: {movies}",
        parse_mode="HTML",
    )


@dp.message(Command("send"))
async def send_cmd(message: types.Message):
    if not is_admin(message.from_user.id):
        return
    text_to_send = (message.text or "").partition(" ")[2].strip()
    if not text_to_send:
        await message.answer("Формат: /send Текст рассылки")
        return

    users = get_all_users()
    status_msg = await message.answer(f"🚀 Начинаю рассылку по {len(users)} пользователям...")
    success = 0
    removed = 0

    for user_id in users:
        try:
            await bot.send_message(user_id, text_to_send)
            success += 1
            await asyncio.sleep(0.05)
        except TelegramRetryAfter as exc:
            await asyncio.sleep(exc.retry_after)
            try:
                await bot.send_message(user_id, text_to_send)
                success += 1
            except TelegramForbiddenError:
                remove_user(user_id)
                removed += 1
            except Exception:
                logging.exception("Ошибка повторной отправки пользователю %s", user_id)
        except TelegramForbiddenError:
            remove_user(user_id)
            removed += 1
        except Exception:
            logging.exception("Ошибка рассылки пользователю %s", user_id)

    await status_msg.edit_text(
        f"✅ Рассылка завершена!\n"
        f"📨 Доставлено: {success}\n"
        f"🗑 Удалено недоступных пользователей: {removed}"
    )


# ============================================================
# 9. ЗАПУСК
# ============================================================

async def main():
    if not TOKEN:
        raise RuntimeError("Не задан BOT_TOKEN в переменных окружения.")

    init_db()
    await bot.delete_webhook(drop_pending_updates=True)
    logging.info("KinoBot запущен.")
    await dp.start_polling(bot)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logging.info("Бот остановлен.")
