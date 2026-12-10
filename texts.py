"""Тексты: готовое сообщение клиенту (украинский) и сводка для менеджера (русский)."""
import html
import re

import analogs
from analogs import CHEAPER_STEPS, PRICIER_STEPS, price_group

SEASON_UK_PLURAL = {"zimnyaya": "зимові", "letnyaya": "літні", "vsesezonnaya": "всесезонні"}
SEASON_RU = {"zimnyaya": "❄️ зима", "letnyaya": "☀️ лето", "vsesezonnaya": "🌦 всесезон"}

# Русские слова, которые менеджер может оставить в названии -> украинские
_RU_UK = (
    ("зимняя", "зимова"), ("зимние", "зимові"), ("зимних", "зимових"), ("зимнюю", "зимову"),
    ("летняя", "літня"), ("летние", "літні"), ("летних", "літніх"), ("летнюю", "літню"),
    ("всесезонная", "всесезонна"), ("всесезонные", "всесезонні"), ("всесезонных", "всесезонних"),
    ("всесезонную", "всесезонну"),
    ("шипованная", "шипована"), ("шипованные", "шиповані"), ("под шип", "під шип"),
    ("шины", "шини"),
)


def ru_to_uk(text):
    """Зимняя -> Зимова, летняя -> літня, всесезонная -> всесезонна и т.п. (регистр первой буквы сохраняется)."""
    def repl_for(uk):
        def _r(m):
            w = m.group(0)
            if w.isupper() and len(w) > 1:
                return uk.upper()
            return uk[0].upper() + uk[1:] if w[0].isupper() else uk
        return _r
    for ru, uk in _RU_UK:
        text = re.sub(rf"(?iu)(?<![\w]){re.escape(ru)}(?![\w])", repl_for(uk), text)
    return text


def fmt_price(v):
    return f"{int(v):,}".replace(",", " ")


def ordered_phrase(ordered, season):
    """'зимові шини MICHELIN Pilot Alpin 5 SUV 255/55R18 109V XL'."""
    adj = SEASON_UK_PLURAL.get(season or ordered.season, "")
    return ru_to_uk(" ".join(x for x in (adj, "шини", ordered.display) if x))


def client_text(ordered, season, picks):
    """Готовый текст клиенту (украинский)."""
    lines = [f"{i}. {ru_to_uk(o['full'])} — {fmt_price(o['price'])} грн/шт · {o['url']}"
             for i, o in enumerate(picks, 1)]
    if len(picks) == 1:
        intro = "Можемо запропонувати відмінний аналог в тому ж розмірі, який є в наявності:"
        outro = "Підкажіть, чи підходить вам цей варіант? 😊"
    else:
        intro = "Можемо запропонувати відмінні аналоги в тому ж розмірі, які є в наявності:"
        outro = "Підкажіть, який варіант вам підходить? 😊"
    return "\n".join([
        f"Добрий день! Ви замовляли у нас {ordered_phrase(ordered, season)}, "
        f"але, на жаль, їх зараз немає в наявності 😔",
        intro,
        *lines,
        outro,
    ])


_GROUP_LABEL = {"cheaper": "⬇️ дешевле", "same": "↔️ ≈ та же цена", "pricier": "⬆️ дороже"}


def _pct(price, budget):
    d = round((price - budget) / budget * 100)
    return f"{d:+d}%".replace("-", "−") if d else "0%"


def manager_summary(ordered, res):
    """Сводка для менеджера (HTML): что найдено, остатки, артикулы, предупреждения."""
    e = html.escape
    head = (f"<b>{e(res.site_name)}</b> · {e(ordered.tail)} · {SEASON_RU.get(res.season, 'сезон ?')} · "
            + ("🔩 шип · " if ordered.studded else "")
            + f"бюджет {fmt_price(res.budget)} грн/шт · нужно {res.need_qty} шт")
    lines = [head, f"Заказ: {e(ordered.display)}"]
    lines.append(f"В каталоге этого размера: {res.total}, в наличии от {res.need_qty} шт: {res.available}")
    if res.ordered_in_stock:
        o = res.ordered_in_stock
        q = f"{o['quantity']} шт" if o.get("quantity") is not None else "кол-во не указано"
        lines.append(f"⚠️ <b>Заказанная модель сейчас ЕСТЬ в наличии</b> ({q}, {fmt_price(o['price'] or 0)} грн): "
                     f"{e(o['url'])} — проверьте, может пересорт не нужен.")
    if res.picks and res.out_of_range:
        lines.append("")
        lines.append(f"⚠️ <b>В диапазоне цен (−{round(CHEAPER_STEPS[-1] * 100)}%…+{round(PRICIER_STEPS[-1] * 100)}%) "
                     f"аналогов нет.</b> Ниже — ближайшие по цене в наличии, ВНЕ бюджета: "
                     f"проверьте цену перед отправкой клиенту.")
    if res.picks:
        lines.append("")
        for i, o in enumerate(res.picks, 1):
            stock = o.get("stock_note") or ("в наличии" if o.get("in_stock") else "")
            art = f" · арт. {e(str(o['article']))}" if o.get("article") else ""
            art += f" · 🏷 {e(', '.join(o['labels']))}" if o.get("labels") else ""
            group = ("⚠️ вне бюджета" if res.out_of_range
                     else _GROUP_LABEL[price_group(o['price'], res.budget)])
            lines.append(f"{i}. {group} ({_pct(o['price'], res.budget)}) — "
                         f"{e(o['full'])} — <b>{fmt_price(o['price'])} грн</b> · {e(stock)}{art}")
    if len(res.picks) < 2:
        lines.append("")
        lines.append(f"⚠️ Нашлось мало вариантов ({len(res.picks)}). Каталог: {e(res.catalog_url)}")
    return "\n".join(lines)


def no_results_text(ordered, res):
    e = html.escape
    where = "" if analogs.FALLBACK_NEAREST else f" в диапазоне цен вокруг {fmt_price(res.budget)} грн"
    return (f"😔 <b>{e(res.site_name)}</b>: нет аналогов {e(ordered.tail)} в наличии (от {res.need_qty} шт)"
            f"{where}.\n"
            f"В каталоге этого размера: {res.total}, в наличии: {res.available}.\n"
            f"Каталог: {e(res.catalog_url)}")
