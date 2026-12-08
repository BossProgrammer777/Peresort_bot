"""Сквозной прогон диалога через настоящий Application PTB (маршрутизация ConversationHandler).
Сеть Telegram подменена: get_me / send_message, сайты — моки."""
import asyncio
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from telegram import Update, User  # noqa: E402
from telegram.ext import ExtBot  # noqa: E402

import main  # noqa: E402
import tire_logic as tl  # noqa: E402
from mocks import next_catalog_html, next_product  # noqa: E402

MANAGER = 6401842735
STRANGER = 111


def _catalog():
    return next_catalog_html([
        next_product("zimnyaya-shina-michelin-pilot-alpin-5-suv-255-55r18-109v-xl",
                     "Зимова шина MICHELIN Pilot Alpin 5 SUV", "255/55R18 109V XL", 4250, 0),
        next_product("zimnyaya-shina-a-suv-255-55r18", "Зимова шина Brand A SUV", "255/55R18 109H XL", 3950, 8),
        next_product("zimnyaya-shina-c-suv-255-55r18", "Зимова шина Brand C SUV", "255/55R18 109H XL", 4250, 6),
        next_product("zimnyaya-shina-d-suv-255-55r18", "Зимова шина Brand D SUV", "255/55R18 109H XL", 4600, 20),
    ])


def run_dialog(monkeypatch, messages, user_id=MANAGER):
    sent = []

    async def fake_get_me(self, *a, **k):
        with self._unfrozen():
            self._bot_user = User(id=1, first_name="bot", is_bot=True, username="peresort_bot")
        return self._bot_user

    async def fake_send_message(self, chat_id, text, *a, **k):
        sent.append(text)

    monkeypatch.setattr(ExtBot, "get_me", fake_get_me)
    monkeypatch.setattr(ExtBot, "send_message", fake_send_message)
    html = _catalog()
    monkeypatch.setattr(tl, "fetch_page", lambda s, url, h, retries=4: html if "&page=" not in url else "<html></html>")
    monkeypatch.setattr(tl, "make_session", lambda: object())

    async def go():
        app = main.build_app("123456:TEST")
        await app.initialize()
        replies = []
        for i, text in enumerate(messages, 1):
            msg = {"message_id": i, "date": int(datetime.now(timezone.utc).timestamp()),
                   "chat": {"id": user_id, "type": "private"},
                   "from": {"id": user_id, "is_bot": False, "first_name": "M"}, "text": text}
            if text.startswith("/"):
                msg["entities"] = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]
            before = len(sent)
            await app.process_update(Update.de_json({"update_id": i, "message": msg}, app.bot))
            replies.append(sent[before:])
        await app.shutdown()
        return replies

    return asyncio.run(go())


def test_full_dialog_routes_through_states(monkeypatch):
    replies = run_dialog(monkeypatch, [
        "/start", "Rezina.CC", "Зимняя шина MICHELIN Pilot Alpin 5 SUV 255/55R18 109V XL", "4250", "4",
        # площадка запомнилась — следующая шина сразу
        "Зимняя шина MICHELIN Pilot Alpin 5 SUV 255/55R18 109V XL",
    ])
    assert "Выберите площадку" in replies[0][-1]
    assert "Вставьте шину из заказа" in replies[1][0]                 # не «Выберите площадку» повторно
    assert "Цена заказа" in replies[2][0]
    assert "Сколько штук" in replies[3][0]
    out = "\n".join(replies[4])
    assert "Добрий день! Ви замовляли у нас зимові шини MICHELIN Pilot Alpin 5 SUV 255/55R18 109V XL" in out
    assert "Brand A SUV" in out and "Brand D SUV" in out
    assert "Цена заказа" in replies[5][0]


def test_bad_input_stays_on_step_and_start_restarts(monkeypatch):
    replies = run_dialog(monkeypatch, ["/start", "Rezina.CC", "без размера", "abc", "/start", "Autotema"])
    assert "Не нашёл размер" in replies[2][0]
    assert "Не нашёл размер" in replies[3][0]          # всё ещё шаг «шина»
    assert "Выберите площадку" in replies[4][-1]       # /start сбрасывает на выбор площадки
    assert "Autotema" in replies[5][0]


def test_change_site_button(monkeypatch):
    replies = run_dialog(monkeypatch, ["/start", "Rezina.CC", main.CHANGE_SITE, "Greenshina"])
    assert "Выберите площадку" in replies[2][0]
    assert "Greenshina" in replies[3][0]


def test_stranger_gets_id(monkeypatch):
    replies = run_dialog(monkeypatch, ["/start"], user_id=STRANGER)
    assert "Нет доступа" in replies[0][0] and str(STRANGER) in replies[0][0]
