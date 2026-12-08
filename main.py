"""Telegram-бот: помощник менеджера по пересортам.

Поток: площадка -> заказанная шина (модель + размер) -> цена заказа за 1 шт -> кол-во ->
[сезон, если не понятен из названия] -> готовый текст клиенту (украинский) для копирования.

Переменные окружения:
  BOT_TOKEN      — токен бота (обязательно)
  ALLOWED_USERS  — необязательно: дополнительные Telegram ID через запятую (основной список — MANAGER_IDS)
  PROXY_URL      — опционально, прокси для запросов к сайтам
  PORT           — порт health-check сервера (Railway задаёт сам)
"""
import asyncio
import html
import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from telegram import ReplyKeyboardMarkup, ReplyKeyboardRemove, Update
from telegram.constants import ParseMode
from telegram.ext import (ApplicationBuilder, ApplicationHandlerStop, CommandHandler, ContextTypes,
                          ConversationHandler, MessageHandler, TypeHandler, filters)

import analogs
import texts
import tire_logic as tl

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("peresort")

SITE, TIRE, PRICE, QTY, SEASON = range(5)

SITE_OPTIONS = {v["name"]: k for k, v in tl.SITES.items()}
SITE_KEYBOARD = ReplyKeyboardMarkup(
    [["Rezina.CC", "Autotema"], ["Tyresale", "Faynaguma"], ["Greenshina"]],
    resize_keyboard=True, one_time_keyboard=True)

SEASON_OPTIONS = {"☀️ Лето": "letnyaya", "❄️ Зима": "zimnyaya", "🌦 Всесезон": "vsesezonnaya"}
SEASON_KEYBOARD = ReplyKeyboardMarkup([list(SEASON_OPTIONS)], resize_keyboard=True, one_time_keyboard=True)

QTY_KEYBOARD = ReplyKeyboardMarkup([["4", "2", "1"]], resize_keyboard=True, one_time_keyboard=True)

CHANGE_SITE = "🏬 Сменить площадку"
TIRE_KEYBOARD = ReplyKeyboardMarkup([[CHANGE_SITE]], resize_keyboard=True)

EXAMPLE_TIRE = "Зимняя шина MICHELIN Pilot Alpin 5 SUV 255/55R18 109V XL"


# Менеджеры с доступом (Telegram ID). Первый — админ.
# Дополнительные ID можно добавить без правки кода: переменная окружения ALLOWED_USERS.
MANAGER_IDS = {
    6401842735,  # админ
    7492065202, 7120671397, 7859856603, 721843220, 7737627021,
    7662530066, 8029297178, 5043367181, 7273727635, 8180858231,
    8261905684, 7303853985, 8311096812, 993304667, 7783840143,
}


def load_allowed_users():
    ids = set(MANAGER_IDS)
    for part in os.environ.get("ALLOWED_USERS", "").replace(";", ",").replace(" ", ",").split(","):
        part = part.strip()
        if part.isdigit():
            ids.add(int(part))
    return ids


ALLOWED_USERS = load_allowed_users()


async def access_guard(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Пускает только менеджеров из ALLOWED_USERS. Остальным — их ID, чтобы добавить в список."""
    user = update.effective_user
    if user is None or user.id in ALLOWED_USERS:
        return
    log.info(f"[access] отказ: {user.id} @{user.username}")
    if update.effective_message:
        await update.effective_message.reply_text(
            f"⛔ Нет доступа.\nВаш Telegram ID: <code>{user.id}</code>\n"
            "Передайте его администратору, чтобы вас добавили.", parse_mode=ParseMode.HTML)
    raise ApplicationHandlerStop


def site_name(context):
    key = context.user_data.get("site")
    return tl.SITES[key]["name"] if key in tl.SITES else "?"


async def ask_site(update, context):
    await update.message.reply_text("Выберите площадку 👇", reply_markup=SITE_KEYBOARD)
    return SITE


async def ask_tire(update, context, prefix=""):
    await update.message.reply_text(
        f"{prefix}Площадка: <b>{html.escape(site_name(context))}</b>\n\n"
        "Вставьте шину из заказа (модель + размер), например:\n"
        f"<code>{html.escape(EXAMPLE_TIRE)}</code>",
        parse_mode=ParseMode.HTML, reply_markup=TIRE_KEYBOARD)
    return TIRE


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text(
        "👋 Помощник по пересортам.\n"
        "Подберу 2–3 аналога в наличии того же размера и сезона и соберу готовый текст для клиента.",
        reply_markup=ReplyKeyboardRemove())
    return await ask_site(update, context)


async def entry_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Сообщение вне диалога: если площадка уже выбрана — это новая шина, иначе спросим площадку."""
    if context.user_data.get("site") in tl.SITES:
        return await get_tire(update, context)
    return await ask_site(update, context)


async def get_site(update: Update, context: ContextTypes.DEFAULT_TYPE):
    choice = update.message.text.strip()
    if choice not in SITE_OPTIONS:
        await update.message.reply_text("Выберите площадку кнопкой 👇", reply_markup=SITE_KEYBOARD)
        return SITE
    context.user_data["site"] = SITE_OPTIONS[choice]
    return await ask_tire(update, context, prefix="✅ ")


async def get_tire(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    if text == CHANGE_SITE:
        return await ask_site(update, context)
    ordered = analogs.parse_ordered(text)
    if not ordered:
        await update.message.reply_text(
            "❌ Не нашёл размер в строке. Нужен размер вида 255/55R18, например:\n"
            f"<code>{html.escape(EXAMPLE_TIRE)}</code>",
            parse_mode=ParseMode.HTML, reply_markup=TIRE_KEYBOARD)
        return TIRE
    context.user_data["ordered"] = ordered
    context.user_data.pop("season", None)
    season_line = (f"Сезон: {texts.SEASON_RU[ordered.season]}" if ordered.season
                   else "Сезон: не понятен из названия — спрошу после цены")
    await update.message.reply_text(
        f"✅ Заказ: <b>{html.escape(ordered.display)}</b>\n{season_line}\n\n"
        "💵 Цена заказа за <b>1 шт</b>, грн:",
        parse_mode=ParseMode.HTML, reply_markup=ReplyKeyboardRemove())
    return PRICE


async def get_price(update: Update, context: ContextTypes.DEFAULT_TYPE):
    price = analogs.parse_price(update.message.text)
    if price is None:
        await update.message.reply_text("❌ Введите цену за 1 шт числом, например: <code>4250</code>",
                                        parse_mode=ParseMode.HTML)
        return PRICE
    context.user_data["budget"] = price
    await update.message.reply_text("📦 Сколько штук нужно клиенту?", reply_markup=QTY_KEYBOARD)
    return QTY


async def get_qty(update: Update, context: ContextTypes.DEFAULT_TYPE):
    qty = analogs.parse_qty(update.message.text)
    if qty is None:
        await update.message.reply_text("❌ Введите количество числом, например: 4", reply_markup=QTY_KEYBOARD)
        return QTY
    context.user_data["qty"] = qty
    if context.user_data["ordered"].season:
        context.user_data["season"] = context.user_data["ordered"].season
        return await run_search(update, context)
    await update.message.reply_text("Какой сезон? 👇", reply_markup=SEASON_KEYBOARD)
    return SEASON


async def get_season(update: Update, context: ContextTypes.DEFAULT_TYPE):
    choice = update.message.text.strip()
    if choice not in SEASON_OPTIONS:
        await update.message.reply_text("Выберите сезон кнопкой 👇", reply_markup=SEASON_KEYBOARD)
        return SEASON
    context.user_data["season"] = SEASON_OPTIONS[choice]
    return await run_search(update, context)


async def run_search(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ud = context.user_data
    ordered, season, budget, qty, site_key = ud["ordered"], ud["season"], ud["budget"], ud["qty"], ud["site"]
    user = update.effective_user
    log.info(f"[search] user={user.id if user else '?'} site={site_key} '{ordered.raw}' B={budget} qty={qty} season={season}")
    await update.message.reply_text(
        f"🔍 Ищу аналоги на {tl.SITES[site_key]['name']}… ⏳ 10–40 секунд",
        reply_markup=ReplyKeyboardRemove())
    try:
        res = await asyncio.to_thread(analogs.find_analogs, site_key, ordered, season, budget, qty)
    except Exception:
        log.exception("[search] ошибка")
        await update.message.reply_text("⚠️ Ошибка при поиске. Попробуйте ещё раз.", reply_markup=TIRE_KEYBOARD)
        return TIRE

    if res.fetch_failed:
        await update.message.reply_text(
            f"⚠️ {res.site_name} сейчас не отвечает (возможно, временная блокировка).\n"
            "Это не «нет аналогов» — сайт просто не отдал данные. Попробуйте через минуту.",
            reply_markup=TIRE_KEYBOARD)
        return TIRE

    if not res.picks:
        await update.message.reply_text(texts.no_results_text(ordered, res), parse_mode=ParseMode.HTML,
                                        disable_web_page_preview=True)
        if res.ordered_in_stock:
            await update.message.reply_text(texts.manager_summary(ordered, res), parse_mode=ParseMode.HTML,
                                            disable_web_page_preview=True)
    else:
        await update.message.reply_text(texts.manager_summary(ordered, res), parse_mode=ParseMode.HTML,
                                        disable_web_page_preview=True)
        # Текст клиенту — отдельным сообщением в блоке кода: копируется целиком одним тапом
        await update.message.reply_text(
            f"<pre>{html.escape(texts.client_text(ordered, season, res.picks))}</pre>",
            parse_mode=ParseMode.HTML, disable_web_page_preview=True)

    await update.message.reply_text(
        f"Вставьте следующую шину (площадка: {res.site_name}) или смените площадку 👇",
        reply_markup=TIRE_KEYBOARD)
    return TIRE


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text("Отменено. /start — начать заново.", reply_markup=ReplyKeyboardRemove())
    return ConversationHandler.END


async def cmd_id(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(f"Ваш Telegram ID: <code>{update.effective_user.id}</code>",
                                    parse_mode=ParseMode.HTML)


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Как пользоваться:\n"
        "1. /start → выберите площадку\n"
        f"2. Вставьте шину из заказа: <code>{html.escape(EXAMPLE_TIRE)}</code>\n"
        "3. Цена заказа за 1 шт\n"
        "4. Сколько штук нужно\n"
        "Бот пришлёт сводку и готовый текст клиенту (нажмите на блок — скопируется).\n\n"
        "Дальше можно сразу вставлять следующую шину — площадка запоминается.\n\n"
        "/diag rezina 255/55R18 зима — диагностика площадки (что видит парсер)\n"
        "/id — ваш Telegram ID\n/cancel — отмена",
        parse_mode=ParseMode.HTML)


async def cmd_diag(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/diag <площадка> <размер> [сезон] — что парсер видит на сайте (движок, наличие, sku)."""
    args = context.args or []
    usage = ("Формат: <code>/diag rezina 255/55R18 зима</code>\nПлощадки: " +
             ", ".join(tl.SITES) + "\nСезон: лето / зима / всесезон (необязательно)")
    if len(args) < 2 or args[0].lower() not in tl.SITES:
        await update.message.reply_text(usage, parse_mode=ParseMode.HTML)
        return
    rest = " ".join(args[1:])
    found = tl.find_size(rest)
    if not found:
        await update.message.reply_text(usage, parse_mode=ParseMode.HTML)
        return
    size = found[0]
    commercial = tl.commercial_suffix(rest, found[2])[0]
    season = analogs.detect_season(rest) or {"лето": "letnyaya", "зима": "zimnyaya"}.get(args[-1].lower())
    await update.message.reply_text(
        f"🔧 Диагностика {args[0]} {tl.size_to_str(size)}{'C' if commercial else ''} {season or ''}… ⏳")
    try:
        report = await asyncio.to_thread(tl.diagnose, args[0].lower(), size, season, None, commercial)
    except Exception as ex:
        log.exception("[diag] ошибка")
        report = f"Ошибка диагностики: {type(ex).__name__}: {ex}"
    for i in range(0, len(report), 3900):
        await update.message.reply_text(report[i:i + 3900], disable_web_page_preview=True)


class PingHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Bot is running!")

    def log_message(self, *args):
        pass


def run_web():
    port = int(os.environ.get("PORT", 8080))
    HTTPServer(("0.0.0.0", port), PingHandler).serve_forever()


def build_app(token):
    # concurrent_updates: поиск у одного менеджера не блокирует остальных
    app = ApplicationBuilder().token(token).concurrent_updates(True).build()
    text = filters.TEXT & ~filters.COMMAND
    conv = ConversationHandler(
        entry_points=[CommandHandler("start", start), MessageHandler(text, entry_text)],
        states={
            SITE: [MessageHandler(text, get_site)],
            TIRE: [MessageHandler(text, get_tire)],
            PRICE: [MessageHandler(text, get_price)],
            QTY: [MessageHandler(text, get_qty)],
            SEASON: [MessageHandler(text, get_season)],
        },
        # /start и /cancel работают на любом шаге. allow_reentry НЕ включать: тогда любой текст
        # попадает в entry_text (точка входа на любой текст) вместо обработчика текущего шага.
        fallbacks=[CommandHandler("cancel", cancel), CommandHandler("start", start)],
    )
    app.add_handler(TypeHandler(Update, access_guard), group=-1)
    app.add_handler(CommandHandler("id", cmd_id))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("diag", cmd_diag))
    app.add_handler(conv)
    return app


def main():
    token = os.environ.get("BOT_TOKEN")
    if not token:
        raise SystemExit("Не задан BOT_TOKEN (переменная окружения).")
    log.info(f"Доступ: {len(ALLOWED_USERS)} пользователей")
    threading.Thread(target=run_web, daemon=True).start()
    app = build_app(token)
    log.info("✅ Бот запущен")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
