import os
import asyncio
import logging
import sqlite3
from html import escape
from urllib.parse import urlparse

from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter, TelegramForbiddenError

TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = 994444870

# Оставлены две обязательные подписки из прежнего KinoBot.
# Если обязательная подписка больше не нужна, список CHANNELS можно оставить пустым.
CHANNELS = [
    ("📢 Канал 1", "https://t.me/+vkpdBtTaBiViNDEy", "-1004331132151"),
    ("📢 Канал 2", "https://t.me/+hLg8H8YxhrdlYWFi", "-1002447977734"),
]

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "users.db")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
dp = Dispatcher(storage=MemoryStorage())
bot = None


class AddMovie(StatesGroup):
    title = State()
    year = State()
    genre = State()
    description = State()
    poster = State()
    link = State()


def db():
    return sqlite3.connect(DB_PATH)


def init_db():
    with db() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS movies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            year TEXT NOT NULL,
            genre TEXT NOT NULL,
            description TEXT NOT NULL,
            poster TEXT NOT NULL,
            link TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )""")


def add_user(user_id: int):
    with db() as conn:
        conn.execute("INSERT OR IGNORE INTO users(user_id) VALUES (?)", (user_id,))


def get_counts():
    with db() as conn:
        users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        movies = conn.execute("SELECT COUNT(*) FROM movies").fetchone()[0]
    return users, movies


def get_genres():
    with db() as conn:
        return [r[0] for r in conn.execute(
            "SELECT DISTINCT genre FROM movies ORDER BY genre COLLATE NOCASE"
        ).fetchall()]


def get_movies(genre=None, query=None, limit=30):
    sql = "SELECT id, title, year, genre FROM movies"
    args = []
    clauses = []
    if genre:
        clauses.append("genre = ?")
        args.append(genre)
    if query:
        clauses.append("title LIKE ?")
        args.append(f"%{query}%")
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    with db() as conn:
        return conn.execute(sql, args).fetchall()


def get_movie(movie_id):
    with db() as conn:
        return conn.execute(
            "SELECT id, title, year, genre, description, poster, link FROM movies WHERE id=?",
            (movie_id,)
        ).fetchone()


def add_movie(data):
    with db() as conn:
        conn.execute(
            "INSERT INTO movies(title,year,genre,description,poster,link) VALUES(?,?,?,?,?,?)",
            (data["title"], data["year"], data["genre"], data["description"], data["poster"], data["link"])
        )


def valid_http_url(value):
    try:
        p = urlparse(value)
        return p.scheme in ("http", "https") and bool(p.netloc)
    except Exception:
        return False


async def is_subscribed(user_id):
    if not CHANNELS:
        return True
    if bot is None:
        return False
    for _name, _url, chat_id in CHANNELS:
        try:
            member = await bot.get_chat_member(chat_id, user_id)
            if member.status in ("left", "kicked"):
                return False
        except Exception:
            logging.exception("Subscription check failed for %s", chat_id)
            return False
    return True


def sub_keyboard(movie_id=None):
    rows = [[InlineKeyboardButton(text=name, url=url)] for name, url, _ in CHANNELS]
    check_data = f"check_sub:{movie_id}" if movie_id else "check_sub"
    rows.append([InlineKeyboardButton(text="✅ Проверить подписку", callback_data=check_data)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def home_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎬 Каталог", callback_data="genres")],
        [InlineKeyboardButton(text="🆕 Новинки", callback_data="latest")],
        [InlineKeyboardButton(text="🔎 Поиск", callback_data="search")],
    ])


def genres_keyboard():
    rows = [[InlineKeyboardButton(text=f"🎭 {g}", callback_data=f"genre:{g}")]
            for g in get_genres()]
    rows.append([InlineKeyboardButton(text="⬅️ Главное меню", callback_data="home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def movies_keyboard(rows):
    buttons = []
    for movie_id, title, year, genre in rows:
        label = f"{title} ({year})"
        buttons.append([InlineKeyboardButton(text=label[:60], callback_data=f"movie:{movie_id}")])
    buttons.append([InlineKeyboardButton(text="⬅️ К жанрам", callback_data="genres")])
    buttons.append([InlineKeyboardButton(text="🏠 Главное меню", callback_data="home")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def movie_keyboard(movie_id, link):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="▶️ Смотреть фильм", url=link)],
        [InlineKeyboardButton(text="⬅️ Назад к каталогу", callback_data="genres")],
        [InlineKeyboardButton(text="🏠 Главное меню", callback_data="home")],
    ])


async def show_movie(target, movie):
    _id, title, year, genre, description, poster, link = movie
    caption = (
        f"<b>{escape(title)}</b> ({escape(year)})\n"
        f"🎭 {escape(genre)}\n\n{escape(description)}"
    )
    markup = movie_keyboard(_id, link)
    try:
        if poster:
            await target.answer_photo(photo=poster, caption=caption, reply_markup=markup, parse_mode="HTML")
        else:
            await target.answer(caption, reply_markup=markup, parse_mode="HTML")
    except TelegramBadRequest:
        await target.answer(caption + "\n\n(Постер не удалось загрузить.)",
                            reply_markup=markup, parse_mode="HTML")


@dp.message(CommandStart())
async def start(message: types.Message, state: FSMContext):
    await state.clear()
    add_user(message.from_user.id)

    # Ссылка из поста канала: https://t.me/ИмяБота?start=movie_123
    parts = (message.text or "").split(maxsplit=1)
    payload = parts[1].strip() if len(parts) > 1 else ""
    movie_id = None
    if payload.startswith("movie_") and payload[6:].isdigit():
        movie_id = int(payload[6:])

    if not await is_subscribed(message.from_user.id):
        await message.answer(
            "🎬 Добро пожаловать! Подпишись на каналы и нажми проверку.",
            reply_markup=sub_keyboard(movie_id),
        )
        return

    if movie_id is not None:
        item = get_movie(movie_id)
        if item:
            await show_movie(message, item)
        else:
            await message.answer("Фильм не найден или ссылка устарела.", reply_markup=home_keyboard())
        return

    await message.answer(
        "<b>KinoBot</b>\n\nВыбирай фильм, смотри постер и описание, затем переходи по ссылке на просмотр.",
        reply_markup=home_keyboard(), parse_mode="HTML"
    )


@dp.callback_query(F.data.startswith("check_sub"))
async def check_sub(callback: types.CallbackQuery):
    movie_id = None
    if ":" in callback.data:
        raw_id = callback.data.split(":", 1)[1]
        if raw_id.isdigit():
            movie_id = int(raw_id)

    if await is_subscribed(callback.from_user.id):
        await callback.answer("Подписка подтверждена")
        if movie_id is not None:
            item = get_movie(movie_id)
            if item:
                await show_movie(callback.message, item)
            else:
                await callback.message.answer("Фильм не найден или ссылка устарела.", reply_markup=home_keyboard())
        else:
            await callback.message.answer("Добро пожаловать в KinoBot!", reply_markup=home_keyboard())
    else:
        await callback.answer("Подпишись на все обязательные каналы.", show_alert=True)


@dp.callback_query(F.data == "home")
async def home(callback: types.CallbackQuery):
    if not await is_subscribed(callback.from_user.id):
        await callback.answer("Сначала подпишись на каналы.", show_alert=True)
        return
    await callback.message.answer("🎬 <b>Главное меню</b>", reply_markup=home_keyboard(), parse_mode="HTML")
    await callback.answer()


@dp.callback_query(F.data == "genres")
async def genres(callback: types.CallbackQuery):
    genres_list = get_genres()
    if not genres_list:
        await callback.message.answer("Каталог пока пуст. Новые фильмы скоро появятся.")
    else:
        await callback.message.answer("Выбери жанр:", reply_markup=genres_keyboard())
    await callback.answer()


@dp.callback_query(F.data == "latest")
async def latest(callback: types.CallbackQuery):
    rows = get_movies(limit=20)
    if not rows:
        await callback.message.answer("Пока фильмов нет.")
    else:
        await callback.message.answer("🆕 Последние добавления:", reply_markup=movies_keyboard(rows))
    await callback.answer()


@dp.callback_query(F.data.startswith("genre:"))
async def genre(callback: types.CallbackQuery):
    selected = callback.data.split(":", 1)[1]
    rows = get_movies(genre=selected)
    if rows:
        await callback.message.answer(f"🎭 {escape(selected)} — выбери фильм:",
                                      reply_markup=movies_keyboard(rows), parse_mode="HTML")
    else:
        await callback.message.answer("В этом жанре пока нет фильмов.")
    await callback.answer()


@dp.callback_query(F.data.startswith("movie:"))
async def movie(callback: types.CallbackQuery):
    try:
        movie_id = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Неверный номер фильма.", show_alert=True)
        return
    item = get_movie(movie_id)
    if not item:
        await callback.answer("Фильм не найден.", show_alert=True)
        return
    await show_movie(callback.message, item)
    await callback.answer()


@dp.callback_query(F.data == "search")
async def search_start(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state("movie_search")
    await callback.message.answer("Напиши название фильма:")
    await callback.answer()


@dp.message(StateFilter("movie_search"), F.text, F.chat.type == "private")
async def search_result(message: types.Message, state: FSMContext):
    query = message.text.strip()
    await state.clear()
    if len(query) < 2:
        await message.answer("Введи минимум 2 символа.")
        return
    rows = get_movies(query=query)
    if not rows:
        await message.answer("Ничего не найдено.")
    else:
        await message.answer(f"Результаты поиска: {escape(query)}",
                             reply_markup=movies_keyboard(rows), parse_mode="HTML")


def admin(user_id):
    return user_id == ADMIN_ID


@dp.message(Command("admin"))
async def admin_panel(message: types.Message):
    if not admin(message.from_user.id):
        return
    users, movies = get_counts()
    await message.answer(
        f"🛠 <b>Админ-панель</b>\nПользователей: {users}\nФильмов: {movies}\n\n"
        "/addmovie — добавить фильм\n/movies — список фильмов\n/link ID — получить ссылку для поста в канале\n/delmovie ID — удалить фильм",
        parse_mode="HTML"
    )


@dp.message(Command("addmovie"))
async def add_start(message: types.Message, state: FSMContext):
    if not admin(message.from_user.id):
        return
    await state.clear()
    await state.set_state(AddMovie.title)
    await message.answer("Название фильма:")


@dp.message(AddMovie.title)
async def add_title(message: types.Message, state: FSMContext):
    await state.update_data(title=(message.text or "").strip())
    await state.set_state(AddMovie.year)
    await message.answer("Год выпуска:")


@dp.message(AddMovie.year)
async def add_year(message: types.Message, state: FSMContext):
    await state.update_data(year=(message.text or "").strip())
    await state.set_state(AddMovie.genre)
    await message.answer("Жанр:")


@dp.message(AddMovie.genre)
async def add_genre(message: types.Message, state: FSMContext):
    await state.update_data(genre=(message.text or "").strip())
    await state.set_state(AddMovie.description)
    await message.answer("Короткое описание:")


@dp.message(AddMovie.description)
async def add_description(message: types.Message, state: FSMContext):
    await state.update_data(description=(message.text or "").strip())
    await state.set_state(AddMovie.poster)
    await message.answer("Ссылка на постер (прямая ссылка на изображение, https://...):")


@dp.message(AddMovie.poster)
async def add_poster(message: types.Message, state: FSMContext):
    value = (message.text or "").strip()
    if not valid_http_url(value):
        await message.answer("Нужна корректная ссылка https:// на постер.")
        return
    await state.update_data(poster=value)
    await state.set_state(AddMovie.link)
    await message.answer("Ссылка на страницу фильма, где его можно посмотреть:")


@dp.message(AddMovie.link)
async def add_link(message: types.Message, state: FSMContext):
    link = (message.text or "").strip()
    if not valid_http_url(link):
        await message.answer("Нужна корректная ссылка http:// или https://.")
        return
    data = await state.get_data()
    add_movie({**data, "link": link})
    await state.clear()
    await message.answer(f"✅ «{escape(data['title'])}» добавлен в каталог.", parse_mode="HTML")


@dp.message(Command("movies"))
async def admin_movies(message: types.Message):
    if not admin(message.from_user.id):
        return
    rows = get_movies(limit=100)
    if not rows:
        await message.answer("Каталог пуст.")
        return
    await message.answer("\n".join(f"{r[0]} — {r[1]} ({r[2]})" for r in rows))


@dp.message(Command("link"))
async def make_movie_link(message: types.Message):
    if not admin(message.from_user.id):
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Формат: /link ID\nID фильма можно посмотреть командой /movies")
        return
    movie_id = int(parts[1])
    item = get_movie(movie_id)
    if not item:
        await message.answer("Фильм с таким ID не найден.")
        return
    me = await bot.get_me()
    deep_link = f"https://t.me/{me.username}?start=movie_{movie_id}"
    await message.answer(
        f"🔗 Ссылка на карточку «{escape(item[1])}»:\n\n<code>{deep_link}</code>\n\n"
        "Скопируй её и вставь в URL кнопки «Смотреть» в посте своего канала.",
        parse_mode="HTML"
    )


@dp.message(Command("delmovie"))
async def delete_movie(message: types.Message):
    if not admin(message.from_user.id):
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Формат: /delmovie ID")
        return
    with db() as conn:
        cur = conn.execute("DELETE FROM movies WHERE id=?", (int(parts[1]),))
    await message.answer("Фильм удалён." if cur.rowcount else "Фильм с таким ID не найден.")


@dp.message(Command("stats"))
async def stats(message: types.Message):
    if not admin(message.from_user.id):
        return
    users, movies = get_counts()
    await message.answer(f"Пользователей: {users}\nФильмов: {movies}")


async def main():
    global bot
    if not TOKEN:
        raise RuntimeError("Не задан BOT_TOKEN в переменных окружения.")
    init_db()
    bot = Bot(token=TOKEN)
    await bot.delete_webhook(drop_pending_updates=True)
    logging.info("KinoBot started")
    await dp.start_polling(bot)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logging.info("KinoBot stopped")
