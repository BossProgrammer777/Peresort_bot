"""Поиск шин на площадках (без telegram).

Основа — website_demo/tire_logic.py из bossprogrammer777/raznoshirokiy_podbor
(parse_size, size_to_str, search_tires, _parse_next_catalog, make_catalog_url,
model_key_from_title, is_run_flat, speed_index_from_name, size_title_regex,
make_session, fetch_page). Доработки для пересортов:
  * у каждого товара теперь есть наличие (quantity / status / in_stock), старая цена и sku;
  * _parse_next_catalog берёт stock.quantity / stock.status / stock.priceOld и "sku" из JSON;
  * старый движок (data-ga): наличие читается из карточки каталога, а если его там нет —
    со страницы товара (check_product_page), только для нескольких кандидатов;
  * diagnose() — диагностика площадки для запуска на Railway (/diag в боте).
"""
import json
import logging
import os
import re
import time
from urllib.parse import urlsplit

SITES = {
    "rezina":     {"name": "Rezina.CC",  "base": "https://rezina.cc"},
    "autotema":   {"name": "Autotema",   "base": "https://autotema.ua"},
    "tyresale":   {"name": "Tyresale",   "base": "https://tyresale.com.ua/uk"},
    "faynaguma":  {"name": "Faynaguma",  "base": "https://faynaguma.com.ua/uk"},
    "greenshina": {"name": "Greenshina", "base": "https://greenshina.com.ua"},
}

# сезон (префикс слага товара) -> значение параметра season в каталоге
SEASON_PARAM = {"letnyaya": "letnie", "zimnyaya": "zimnie", "vsesezonnaya": "vsesezonnye"}

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ru-RU,ru;q=0.9,uk;q=0.8",
}

MAX_CATALOG_PAGES = 5


def site_origin(base):
    """Схема + домен без пути (/uk) — для ссылок на товары."""
    u = urlsplit(base)
    return f"{u.scheme}://{u.netloc}"


# ---------------------------------------------------------------------------
# Размер, модель, признаки (из бота подбора)
# ---------------------------------------------------------------------------

def parse_size(text):
    # Принимаем разделители: / \ пробел R  ->  225/45R18, 225 45 18, 225/45/18 и т.п.
    text = text.strip().upper()
    match = re.match(r"^(\d{3})\s*[/\\ ]\s*(\d{2,3})\s*[R/\\ ]?\s*(\d{2})", text)
    if match:
        return match.group(1), match.group(2), match.group(3)
    return None


# Размер в любом месте строки. Сначала строгая форма со слешем (255/55R18, 255/35 ZR19),
# потом свободная (255 55 18) — чтобы цифры из названия модели (W330) не путались с размером.
_SIZE_STRICT_RE = re.compile(r"(?<!\d)(\d{3})\s*/\s*(\d{2,3})\s*(?:Z?R|/)?\s*(\d{2})(?!\d)", re.I)
_SIZE_LOOSE_RE = re.compile(r"(?<!\d)(\d{3})\s*[\\ ]\s*(\d{2,3})\s*(?:Z?R|[/\\ ])?\s*(\d{2})(?!\d)", re.I)


def _plausible_size(w, p, d):
    return 125 <= int(w) <= 395 and 25 <= int(p) <= 95 and 10 <= int(d) <= 26


def find_size(text):
    """Ищет размер в любом месте строки. Возвращает ((W, P, D), start, end) или None."""
    for rx in (_SIZE_STRICT_RE, _SIZE_LOOSE_RE):
        for m in rx.finditer(text or ""):
            w, p, d = m.group(1), m.group(2), m.group(3)
            if _plausible_size(w, p, d):
                return (w, p, d), m.start(), m.end()
    return None


def size_to_str(s):
    return f"{s[0]}/{s[1]}R{s[2]}"


# Run Flat: общее название и обозначения производителей — ZP/ZPS (Michelin, Yokohama), SSR (Continental),
# ROF/EMT (Goodyear), RFT (Bridgestone), DSST (Dunlop), HRS (Hankook), RSC (BMW), MOE (Mercedes), RF.
_RUN_FLAT_RE = re.compile(r"run[\s_-]?(?:on[\s_-]?)?flat|(?<![a-z0-9])(?:rft|rof|zp|zps|ssr|dsst|emt|hrs|rsc|moe|rf)(?![a-z0-9])",
                          re.I)


def is_run_flat(text):
    """Признак Run Flat в названии/ссылке (Run Flat, RunFlat, run-flat, RFT, ZP, SSR, ROF …)."""
    return bool(_RUN_FLAT_RE.search(text or ""))


# Шип: «(шип)», «шипована/шипованная», «studded», в ссылке «-ship». «Под шип / під шип / pod-ship» —
# шина ПОД ошиповку (без шипов), «без шипів / нешип» — тоже не шип: их вырезаем до поиска.
_NOT_STUD_RE = re.compile(r"(?:під|под)[\s_-]*шип\w*|pod[\s_-]*ship\w*|без[\s_-]*шип\w*|не[\s_-]?шип\w*|"
                          r"studdable|non[\s_-]?studded", re.I)
# «Шипы/Шипи» — это заголовок параметра («Шипи: Без шипів»), а не признак шипа, поэтому только «шип»/«шипован…»
_STUD_RE = re.compile(r"(?<![\w])(?:шип|шипован\w*|studded)(?![\w])|(?<![a-z])ship(?![a-z])", re.I)
# Точные значения параметра «Шипи» в JSON товара (Next.js)
_STUD_VALUES = {"шип", "шиповані", "шипована", "шипованная", "шипованные", "шиповая", "studded"}


def is_studded(text):
    """Шипованная шина? 'Nokian Hakkapeliitta 10p 255/55R18 (шип)' -> True; 'під шип' -> False."""
    return bool(_STUD_RE.search(_NOT_STUD_RE.sub(" ", text or "")))


def is_suv(text):
    """Признак внедорожной версии модели (SUV / 4x4)."""
    return bool(re.search(r"\bsuv\b|\b4x4\b", text or "", re.I))


def speed_index_from_name(name):
    """Индекс скорости (буква после индекса нагрузки): '255/50R19 103T' -> 'T'."""
    if not name:
        return None
    m = re.search(r"\d{3}\s*/\s*\d{2,3}\s*[A-Za-z]{0,3}\s*\d{2}\s+\d{2,3}\s*([A-Za-z]{1,2})", name)
    return m.group(1).upper() if m else None


def size_title_regex(w, p, d):
    """Размер в названии: 205/65R16, 205/65 ZR16, а также легкогрузовой 205/65R16C / 205/65R16 C."""
    return re.compile(rf"\b{w}\s*/\s*{p}\s*[A-Za-z]{{0,3}}\s*{d}(?:\s?[CС])?(?![\w])")


# Легкогрузовая (C, commercial): «C»/«С» (лат./кир.) сразу после диаметра — 205/65R16C, 205/65R16 C
_C_AFTER_RE = re.compile(r"\s?[CС](?![\w])")


def commercial_suffix(text, pos):
    """Есть ли «C» сразу после диаметра (позиция pos — конец размера). -> (bool, новый конец)."""
    m = _C_AFTER_RE.match(text or "", pos)
    return (True, m.end()) if m else (False, pos)


def is_commercial_name(name, w, p, d):
    """'205/65R16C 107/105T' -> True; '205/65R16 99T' -> False."""
    return bool(re.search(rf"\b{w}\s*/\s*{p}\s*[A-Za-z]{{0,3}}\s*{d}\s?[CС](?![\w])", name or ""))


def model_key_from_title(title):
    """Ключ модели (бренд+модель) из НАЗВАНИЯ позиции, без размера.
    Run Flat входит в ключ — Run Flat считается отдельной моделью."""
    if not title:
        return None
    rf = is_run_flat(title)  # ищем во ВСЁМ названии (Run Flat стоит после размера)
    m = re.search(r"\d{3}\s*/\s*\d{2,3}\s*[A-Za-z]{0,3}\s*\d{2}", title)
    name = title[:m.start()] if m else title
    # срезаем служебные слова: Купить, Летняя/Зимняя/Всесезонная (рус/укр), шина
    name = re.sub(r"(?iu)\b(купить|купити|куплю|летн\w*|літн\w*|зимн\w*|зимов\w*|всесезон\w*|шин\w*|шипован\w*|shina)\b", " ", name)
    name = re.sub(r"[^0-9A-Za-zА-Яа-яЁёІіЇїЄєҐґ]+", " ", name)   # всё кроме букв/цифр -> пробел
    name = re.sub(r"\s+", " ", name).strip().lower()
    if len(name) <= 2:
        return None
    if rf:
        name += " run flat"
    return name


_SEASON_LEAD_RE = re.compile(
    r"(?iu)^\s*(купить\s+|купити\s+)?(зимов\w*|зимн\w*|літн\w*|летн\w*|всесезон\w*)\s+шин\w*\s+")


def season_of_slug(slug):
    """'zimnyaya-shina-…' -> 'zimnyaya'; слаг без сезона -> None."""
    for sp in SEASON_PARAM:
        if (slug or "").startswith(sp + "-"):
            return sp
    return None


def season_of_name(name):
    """Сезон по началу названия: 'Зимова шина …' / 'Летняя шина …' -> префикс; иначе None."""
    m = re.match(r"(?iu)\s*(?:купить\s+|купити\s+)?(зимов|зимн|літн|летн|всесезон)", name or "")
    if not m:
        return None
    w = m.group(1).lower()
    return {"зимов": "zimnyaya", "зимн": "zimnyaya", "літн": "letnyaya",
            "летн": "letnyaya", "всесезон": "vsesezonnaya"}[w]


def strip_season_lead(name):
    """'Зимова шина MICHELIN Pilot Alpin 5' -> 'MICHELIN Pilot Alpin 5'."""
    return _SEASON_LEAD_RE.sub("", name or "").strip()


def split_model_size(full, w, p, d):
    """'MICHELIN X-Ice 255/55R18 109H XL' -> ('MICHELIN X-Ice', '255/55R18 109H XL')."""
    m = size_title_regex(w, p, d).search(full or "")
    if not m:
        return (full or "").strip(), ""
    return full[:m.start()].strip(), full[m.start():].strip()


def make_catalog_url(s, sp, base="https://rezina.cc", commercial=False):
    url = f"{base}/shiny?shirina_shina={s[0]}&profil={s[1]}&diametr_shina=r{s[2]}{'c' if commercial else ''}"
    if sp in SEASON_PARAM:
        url += f"&season={SEASON_PARAM[sp]}"
    return url


# ---------------------------------------------------------------------------
# Цена / артикул из карточки старого движка (data-ga)
# ---------------------------------------------------------------------------

def extract_price(card, dg=None):
    """Цена товара: сначала из data-ga (поле price), затем из элемента цены, затем по тексту карточки."""
    if dg:
        try:
            p = json.loads(dg).get("price")
            if p:
                v = int(float(str(p).replace(",", ".")))
                if v > 0:
                    return v
        except Exception:
            pass
    el = card.find(class_=re.compile(r"price|cost", re.I))
    for scope in (el, card):
        if scope is None:
            continue
        m = re.search(r"(\d[\d\s ]{2,})\s*(?:грн|₴)", scope.get_text(" ", strip=True))
        if m:
            return int(re.sub(r"\D", "", m.group(1)))
    return None


_ARTICLE_ATTRS = ("data-sku", "data-article", "data-code", "data-product-id",
                  "data-productid", "data-id", "data-product")


def extract_article(node):
    """Достаёт артикул из карточки товара. Только надёжные источники (атрибут sku / метка
    «Артикул/Код»), иначе None — лучше пусто, чем неверный артикул."""
    if node is None:
        return None
    for attr in _ARTICLE_ATTRS:
        if node.has_attr(attr) and re.fullmatch(r"\d{4,}", str(node.get(attr)).strip()):
            return str(node.get(attr)).strip()
        el = node.find(attrs={attr: re.compile(r"^\d{4,}$")})
        if el is not None:
            return str(el.get(attr)).strip()
    el = node.find(attrs={"itemprop": "sku"})
    if el is not None:
        t = el.get("content") or el.get_text(" ", strip=True) or ""
        m = re.search(r"\d{4,}", t)
        if m:
            return m.group(0)
    text = node.get_text(" ", strip=True)
    if len(text) <= 400:
        m = re.search(r"(?:артикул|код\s*товар[ау]|код)\s*[:№#]?\s*(\d{4,})", text, re.I)
        if m:
            return m.group(1)
    return None


# ---------------------------------------------------------------------------
# Наличие по тексту (карточка каталога / страница товара старого движка)
# ---------------------------------------------------------------------------

# «Остаток: 12 шт.», «Залишок: 4 шт», «В наличии: >20 шт», «12 шт. в наличии»
_QTY_RES = (
    re.compile(r"(?:остаток|остатки|залишок|залишки|в\s+наличии|в\s+наявності|наличие|наявність|"
               r"на\s+складе|на\s+складі)\s*[:\-–]?\s*(?:более\s+|больше\s+|понад\s+|більше\s+|>\s*)?"
               r"(\d{1,4})\s*\+?\s*шт", re.I),
    re.compile(r"(\d{1,4})\s*\+?\s*шт\.?\s*(?:в\s+наличии|в\s+наявності|на\s+складе|на\s+складі)", re.I),
)
_OUT_RE = re.compile(r"нет\s+в\s+наличии|немає\s+в\s+наявності|відсутн\w*\s+в\s+наявності|"
                     r"под\s+заказ|під\s+замовлення|нет\s+на\s+складе|немає\s+на\s+складі|"
                     r"ожидается|очікується|закончил(?:ся|ась|ись)|закінчил(?:ся|ась|ись)", re.I)
_IN_RE = re.compile(r"в\s+наличии|в\s+наявності|є\s+на\s+складі|есть\s+на\s+складе", re.I)
_BUY_RE = re.compile(r"(?<![\w-])(купить|купити|в\s+корзину|до\s+кошика|у\s+кошик|в\s+кошик)(?![\w-])", re.I)


def parse_stock_text(text, allow_buy_button=False):
    """Наличие по видимому тексту. Возвращает dict(in_stock, quantity, note):
    in_stock: True / False / None (не понятно); quantity: число штук или None.
    Побеждает признак, который стоит РАНЬШЕ в тексте: на странице товара первым идёт сам товар,
    а ниже — блоки «Похожие» со своими «Нет в наличии». При равной позиции: остаток > нет > есть > кнопка."""
    text = re.sub(r"\s+", " ", text or "")
    hits = []  # (позиция, приоритет, результат)
    for rx in _QTY_RES:
        m = rx.search(text)
        if m:
            q = int(m.group(1))
            hits.append((m.start(), 0, {"in_stock": q > 0, "quantity": q, "note": f"остаток {q} шт"}))
    m = _OUT_RE.search(text)
    if m:
        hits.append((m.start(), 1, {"in_stock": False, "quantity": 0, "note": m.group(0).lower()}))
    m = _IN_RE.search(text)
    if m:
        hits.append((m.start(), 2, {"in_stock": True, "quantity": None, "note": "в наличии (точное кол-во сайт не пишет)"}))
    if allow_buy_button:
        m = _BUY_RE.search(text)
        if m:
            hits.append((m.start(), 3, {"in_stock": True, "quantity": None,
                                        "note": "есть кнопка «Купить» (кол-во не указано)"}))
    if not hits:
        return {"in_stock": None, "quantity": None, "note": ""}
    return min(hits, key=lambda h: (h[0], h[1]))[2]


# Лейблы товара («Безкоштовна доставка», «Спецціна», «Хіт продажу», «Самовивіз … сьогодні») —
# как правило, товар со склада, его предлагаем в первую очередь.
_LABEL_TEXT_RE = re.compile(r"безкоштовна\s+доставка|бесплатная\s+доставка|спецціна|спеццена|"
                            r"хіт\s+продаж\w*|хит\s+продаж\w*|самовивіз[^.]{0,40}?сьогодні|"
                            r"самовывоз[^.]{0,40}?сегодня", re.I)


def labels_from_text(text):
    out = []
    for m in _LABEL_TEXT_RE.finditer(re.sub(r"\s+", " ", text or "")):
        t = m.group(0).strip()
        t = t[0].upper() + t[1:]
        if t.lower() not in (x.lower() for x in out):
            out.append(t)
    return out


# ---------------------------------------------------------------------------
# Next.js (RSC) — разбор JSON
# ---------------------------------------------------------------------------

def _unescape_rsc(html):
    return html.replace('\\"', '"').replace('\\/', '/')  # снимаем экранирование RSC


def _balanced_object(text, start, limit=20000):
    """Возвращает подстроку JSON-объекта, начинающегося с text[start] == '{'."""
    if start >= len(text) or text[start] != "{":
        return None
    depth, in_str, esc = 0, False, False
    for j in range(start, min(len(text), start + limit)):
        c = text[j]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return text[start:j + 1]
    return None


def _to_int(v):
    if v is None or isinstance(v, bool):
        return None
    try:
        return int(round(float(str(v).replace(",", ".").replace(" ", ""))))
    except (TypeError, ValueError):
        return None


def _parse_stock_obj(block):
    """stock{price, priceOld, quantity, status} из блока товара Next.js."""
    i = block.find('"stock":{')
    if i < 0:
        return {}
    obj_txt = _balanced_object(block, i + len('"stock":'))
    data = None
    if obj_txt:
        try:
            data = json.loads(obj_txt)
        except Exception:
            data = None
    if not isinstance(data, dict):
        src = obj_txt or block[i:i + 800]
        data = {}
        for k in ("price", "priceOld", "quantity"):
            m = re.search(rf'"{k}":\s*"?(-?\d+(?:\.\d+)?)"?', src)
            if m:
                data[k] = m.group(1)
        m = re.search(r'"status":\s*"([^"]+)"', src)
        if m:
            data["status"] = m.group(1)
        m = re.search(r'"label":\{[^{}]*?"name":"([^"]+)"', src)
        if m:
            data["label"] = {"name": m.group(1)}
    status = data.get("status")
    label = data.get("label")
    label = label.get("name") if isinstance(label, dict) else None
    return {
        "price": _to_int(data.get("price")),
        "price_old": _to_int(data.get("priceOld")),
        "quantity": _to_int(data.get("quantity")),
        "status": status if isinstance(status, str) else None,
        "label": label if isinstance(label, str) and label.strip() else None,
    }


def stock_state(status, quantity):
    """Наличие по полям stock: ACTIVE и quantity > 0 = в наличии. None — не понятно."""
    st = (status or "").strip().upper()
    if st and st != "ACTIVE":
        return False
    if quantity is None:
        return None
    return quantity > 0


def _stock_note(status, quantity):
    if quantity is not None:
        return f"остаток {quantity} шт" + (f" ({status})" if status and status.upper() != "ACTIVE" else "")
    return f"статус {status}" if status else ""


def _param_values(obj):
    """Значения параметров САМОГО товара (его JSON-объект, без фильтров страницы), в нижнем регистре."""
    return {v.strip().lower() for v in re.findall(r'"name":"([^"]{1,40})"', obj or "")}


def _parse_next_catalog(html, w, p, d, origin, season_prefix, results):
    """Каталог Next.js: товары в JSON внутри RSC-потока (self.__next_f.push).
    Кроме цены и ссылки достаёт наличие (stock.quantity / stock.status), старую цену и sku.
    Возвращает число ДОБАВЛЕННЫХ товаров (с учётом дедупа между страницами)."""
    text = _unescape_rsc(html)
    size_re = size_title_regex(w, p, d)
    # Каждый товар начинается с {"urlRelative":"...","parameterValues":[
    starts = [m.start() for m in re.finditer(r'\{"urlRelative":"[^"]+","parameterValues":\[', text)]
    if not starts:
        return 0
    starts.append(len(text))
    added = 0
    for i in range(len(starts) - 1):
        block = text[starts[i]:starts[i + 1]]
        slug_m = re.match(r'\{"urlRelative":"([^"]+)"', block)
        if not slug_m:
            continue
        slug = slug_m.group(1).lstrip("/")
        # Бренд + модель из productModel.name (там же сезонное слово в начале — срежем)
        mm = re.search(r'"productModel":\{[^{}]*?"name":"([^"]+)"', block)
        model_name = mm.group(1) if mm else ""
        # Фильтр по сезону: по префиксу слага (zimnyaya-…), а если его нет (бывают слаги вида
        # michelin-latitude-alpin-2-…) — по названию модели «Зимова шина …». Нет ни того,
        # ни другого — оставляем: каталог и так отфильтрован по сезону параметром season.
        item_season = season_of_slug(slug) or season_of_name(model_name)
        if season_prefix and item_season and item_season != season_prefix:
            continue
        # Размер + индексы: самое длинное значение "name", совпадающее с искомым размером
        size_names = [m.group(1) for m in re.finditer(r'"name":"([^"]+)"', block) if size_re.search(m.group(1))]
        if not size_names:
            continue
        size_name = max(size_names, key=len)  # "255/45R20 105V XL" длиннее, чем просто "255/45R20"
        model_clean = strip_season_lead(model_name)
        full_name = (model_clean + " " + size_name).strip()
        stock = _parse_stock_obj(block)
        params = _param_values(_balanced_object(text, starts[i], limit=60000))
        # Артикул = поле "sku" товара (на сайте — «Артикул»)
        am = re.search(r'"sku":\s*"?([\w\-./]{3,40})"?', block)
        article = am.group(1) if am and am.group(1) != "null" else None
        key = model_key_from_title(full_name)
        if not key:
            continue
        url = f"{origin}/{slug}"
        if any(v.get("url") == url for v in results.get(key, [])):  # дедуп между страницами
            continue
        quantity, status = stock.get("quantity"), stock.get("status")
        results.setdefault(key, []).append({
            "url": url, "price": stock.get("price"), "price_old": stock.get("price_old"),
            "article": article, "full": full_name, "model": model_clean, "size_name": size_name,
            "speed": speed_index_from_name(full_name),
            "quantity": quantity, "status": status,
            "in_stock": stock_state(status, quantity), "stock_note": _stock_note(status, quantity),
            "labels": [stock["label"]] if stock.get("label") else [],
            "studded": is_studded(f"{full_name} {url}") or bool(params & _STUD_VALUES),
            "commercial": is_commercial_name(size_name, w, p, d) or any("легковантаж" in v for v in params),
            "source": "next", "key": key, "verified": False,
        })
        added += 1
    return added


# ---------------------------------------------------------------------------
# Загрузка
# ---------------------------------------------------------------------------

def make_session():
    """Сессия с обходом Cloudflare (cloudscraper) и опциональным прокси через PROXY_URL."""
    try:
        import cloudscraper
        sess = cloudscraper.create_scraper(browser={"browser": "chrome", "platform": "windows", "mobile": False})
    except Exception as e:
        import requests
        logging.warning(f"[session] cloudscraper недоступен ({e}), обычный requests")
        sess = requests.Session()
    proxy = os.environ.get("PROXY_URL")
    if proxy:
        sess.proxies.update({"http": proxy, "https": proxy})
    return sess


def looks_like_challenge(html):
    """Признаки страницы-заглушки Cloudflare вместо реального контента.
    Маячок /cdn-cgi/challenge-platform/ есть и на обычных страницах — это НЕ капча.
    Настоящая заглушка маленькая (~10-20 КБ), поэтому страницы > 60 КБ считаем нормальными."""
    if len(html) > 60000:
        return False
    markers = ("Just a moment", "cf-browser-verification", "Checking your browser",
               "challenge-platform", "Attention Required! | Cloudflare")
    return any(m in html for m in markers)


def fetch_page(session, url, headers, retries=4):
    """Загружает страницу с повторами и бэкоффом. Возвращает HTML или None при неудаче."""
    for attempt in range(1, retries + 1):
        try:
            r = session.get(url, headers=headers, timeout=25)
            if r.status_code == 200 and r.text and not looks_like_challenge(r.text):
                return r.text
            reason = "Cloudflare-challenge" if (r.status_code == 200 and looks_like_challenge(r.text)) else f"HTTP {r.status_code}"
            snippet = (r.text or "")[:300].replace("\n", " ").replace("\r", " ")
            logging.warning(
                f"[fetch] {url} -> {reason} (попытка {attempt}/{retries}) | final={r.url} | "
                f"ctype={r.headers.get('Content-Type','?')} | len={len(r.text or '')} | body='{snippet}'")
        except Exception as e:
            logging.warning(f"[fetch] {url} -> {type(e).__name__}: {e} (попытка {attempt}/{retries})")
        if attempt < retries:
            time.sleep(2 ** attempt)  # 2, 4, 8 сек
    return None


# ---------------------------------------------------------------------------
# Поиск по каталогу
# ---------------------------------------------------------------------------

def _card_of(node):
    """Карточка = ближайший предок, где есть цена (ограничивает нас одним товаром)."""
    card = node
    for _ in range(6):
        if card.parent is None:
            break
        card = card.parent
        if card.find(class_=re.compile(r"price|cost", re.I)):
            break
    return card


def _parse_data_ga(soup, w, p, d, origin, results):
    """Старый движок: товары с атрибутом data-ga (JSON name/price). Наличие — из текста карточки."""
    size_title_re = size_title_regex(w, p, d)
    url_size_re = re.compile(rf"{w}-{p}-?[rR]?{d}(?!\d)", re.I)
    found = 0
    seen = set()
    for pnt in soup.find_all(attrs={"data-ga": True}):
        dg = pnt.get("data-ga")
        try:
            full_name = json.loads(dg).get("name")
        except Exception:
            m = re.search(r'"name"\s*:\s*"([^"]+)"', dg or "")
            full_name = m.group(1) if m else None
        if not full_name or not size_title_re.search(full_name):
            continue
        key = model_key_from_title(full_name)
        if not key:
            continue
        card = _card_of(pnt)
        price_val = extract_price(card, dg)
        article = extract_article(card)
        # ссылка: приоритет размерной формы /zimnyaya-shina-...-размер, затем любая размерная, затем shina
        link_size_shina = link_size_any = link_shina = None
        for x in card.find_all("a", href=True):
            h = x["href"]
            if "shiny?" in h or h.startswith("#"):
                continue
            is_size = bool(url_size_re.search(h))
            is_shina = bool(re.search(r"/(letnyaya|zimnyaya|vsesezonnaya)-shina-", h))
            if is_size and is_shina and not link_size_shina:
                link_size_shina = h
            elif is_size and not link_size_any:
                link_size_any = h
            elif is_shina and not link_shina:
                link_shina = h
        link = link_size_shina or link_size_any or link_shina
        if not link and pnt.get("href"):
            link = pnt["href"]
        if not link:
            continue
        if not link.startswith("http"):
            link = origin + (link if link.startswith("/") else "/" + link)
        dedup = (key, article or link)
        if dedup in seen or any(v.get("url") == link for v in results.get(key, [])):
            continue
        seen.add(dedup)
        full = strip_season_lead(full_name)
        model, size_name = split_model_size(full, w, p, d)
        # Наличие прямо из карточки каталога (если сайт его там показывает)
        card_text = card.get_text(" ", strip=True)
        stock = parse_stock_text(card_text) if len(card_text) <= 1500 else parse_stock_text("")
        results.setdefault(key, []).append({
            "url": link, "price": price_val, "price_old": None, "article": article,
            "full": full, "model": model, "size_name": size_name,
            "speed": speed_index_from_name(full_name),
            "quantity": stock["quantity"], "status": None,
            "in_stock": stock["in_stock"], "stock_note": stock["note"],
            "labels": labels_from_text(card_text) if len(card_text) <= 1500 else [],
            "studded": is_studded(f"{full_name} {link} {card_text if len(card_text) <= 1500 else ''}"),
            "commercial": is_commercial_name(full_name, w, p, d),
            "source": "data-ga", "key": key, "verified": False,
        })
        found += 1
    return found


def search_tires(size, season_prefix, base="https://rezina.cc", session=None, commercial=False):
    """Все товары нужного размера (и сезона) из каталога площадки.
    Возвращает (results, fetch_failed): results = {ключ модели: [варианты]}."""
    from bs4 import BeautifulSoup
    origin = site_origin(base)
    w, p, d = size
    base_url = make_catalog_url(size, season_prefix, base, commercial)
    session = session or make_session()
    results = {}
    fetch_failed = False
    for page in range(1, MAX_CATALOG_PAGES + 1):
        url = base_url + (f"&page={page}" if page > 1 else "")
        html = fetch_page(session, url, HEADERS)
        if html is None:
            if page == 1:
                # Сайт не отдал первую страницу — это сбой, а не «нет совпадений»
                fetch_failed = True
                logging.error(f"[search] {size} {season_prefix} {base}: сайт недоступен (страница 1)")
            break
        found = _parse_data_ga(BeautifulSoup(html, "html.parser"), w, p, d, origin, results)
        # Next.js: товары в JSON внутри RSC-потока. Срабатывает, если data-ga пуст.
        if found == 0 and "__next_f" in html:
            found += _parse_next_catalog(html, w, p, d, origin, season_prefix, results)
        n_var = sum(len(vs) for vs in results.values())
        logging.info(f"[search] {base} {size} {season_prefix} стр.{page}: +{found}, моделей {len(results)}, вариантов {n_var}")
        if found == 0:
            break
    return results, fetch_failed


def flatten_results(results):
    return [v for vs in results.values() for v in vs]


# ---------------------------------------------------------------------------
# Страница товара — проверка наличия (для старого движка)
# ---------------------------------------------------------------------------

PRODUCT_WINDOW = 3000  # сколько символов текста после заголовка товара смотреть


_H1_MARK = "⁣H1END⁣"


def _product_page_scope_text(soup):
    """Текст основной части страницы товара: сразу ПОСЛЕ элемента h1 (без <head>, шапки и меню).
    Ищем позицию самого элемента h1, а не его текста: название товара повторяется в <title>
    («…, купити зимові шини з доставкою»), и поиск по тексту попадал в шапку."""
    for t in soup(["head", "script", "style", "noscript", "template"]):
        t.decompose()
    h1 = soup.find("h1")
    if h1 is not None:
        h1.insert_after(_H1_MARK)
    text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    pos = text.find(_H1_MARK)
    if pos >= 0:
        start = pos + len(_H1_MARK)  # сам заголовок пропускаем (бывает «Купить шину …»)
        return text[start:start + PRODUCT_WINDOW].strip()
    return text[:PRODUCT_WINDOW * 2]


def parse_product_page(html):
    """Наличие на странице товара: «Остаток: N шт.» -> N; «Нет в наличии»/«Під замовлення» -> нет;
    кнопка «Купить» -> в наличии. Next.js-страница — по полям stock."""
    if "__next_f" in html:
        text = _unescape_rsc(html)
        for m in re.finditer(r'"stock":\{', text):
            st = _parse_stock_obj(text[m.start():m.start() + 2000])
            if st.get("quantity") is not None or st.get("status"):
                q, s = st.get("quantity"), st.get("status")
                return {"in_stock": stock_state(s, q), "quantity": q, "note": _stock_note(s, q)}
    from bs4 import BeautifulSoup
    scope = _product_page_scope_text(BeautifulSoup(html, "html.parser"))
    res = parse_stock_text(scope, allow_buy_button=True)
    m = re.search(r"(?:артикул|код\s*товар[ау])\s*[:№#]?\s*(\d{4,})", scope, re.I)
    res["article"] = m.group(1) if m else None
    return res


def check_product_page(url, session=None):
    """Открывает страницу товара и читает наличие. None — страница не загрузилась."""
    session = session or make_session()
    html = fetch_page(session, url, HEADERS, retries=2)
    if html is None:
        return None
    res = parse_product_page(html)
    logging.info(f"[product] {url} -> {res}")
    return res


# ---------------------------------------------------------------------------
# Диагностика площадки (команда /diag) — для проверки на Railway
# ---------------------------------------------------------------------------

def _labels_stats(items):
    from collections import Counter
    c = Counter(lbl for v in items for lbl in v.get("labels", []))
    with_label = sum(1 for v in items if v.get("labels"))
    stats = ", ".join(f"{k} ×{n}" for k, n in c.most_common()) or "нет"
    com = sum(1 for v in items if v.get("commercial"))
    studded = [v["full"] for v in items if v.get("studded")]
    st = f"\nШип: {len(studded)} из {len(items)}" + (f" (напр. {studded[0]})" if studded else "")
    return f"С лейблом: {with_label} из {len(items)} ({stats})" + st + f"\nЛегкогрузовые (C): {com} из {len(items)}"


def diagnose(site_key, size, season_prefix=None, session=None, commercial=False):
    """Отчёт о том, что парсер видит на площадке: движок, товары, наличие, sku, карточки data-ga."""
    from bs4 import BeautifulSoup
    site = SITES[site_key]
    base = site["base"]
    origin = site_origin(base)
    w, p, d = size
    url = make_catalog_url(size, season_prefix, base, commercial)
    session = session or make_session()
    out = [f"Площадка: {site['name']}", f"URL: {url}"]
    html = fetch_page(session, url, HEADERS, retries=2)
    if html is None:
        out.append("❌ Страница каталога не загрузилась (см. логи [fetch]).")
        return "\n".join(out)
    soup = BeautifulSoup(html, "html.parser")
    n_dg = len(soup.find_all(attrs={"data-ga": True}))
    out.append(f"Размер страницы: {len(html)} симв. | __next_f: {'да' if '__next_f' in html else 'нет'} | data-ga: {n_dg}")

    res_dg = {}
    found_dg = _parse_data_ga(soup, w, p, d, origin, res_dg)
    res_next = {}
    found_next = _parse_next_catalog(html, w, p, d, origin, season_prefix, res_next) if "__next_f" in html else 0
    out.append(f"Товаров по data-ga: {found_dg} | по Next.js JSON: {found_next}")

    if found_next:
        out.append("\n— Next.js, первые товары —")
        for v in flatten_results(res_next)[:5]:
            out.append(f"• {v['full']} | цена {v['price']} (стар. {v['price_old']}) | qty={v['quantity']} "
                       f"status={v['status']} -> в наличии: {v['in_stock']} | sku={v['article']} | "
                       f"лейбл: {', '.join(v['labels']) or '—'}\n  {v['url']}")
        out.append(_labels_stats(flatten_results(res_next)))
        text_un = _unescape_rsc(html)
        m0 = re.search(r'\{"urlRelative":"[^"]+","parameterValues":\[', text_un)
        if m0:
            names = re.findall(r'"name":"([^"]{1,40})"', _balanced_object(text_un, m0.start(), limit=60000) or "")
            out.append("Параметры первого товара: " + " | ".join(dict.fromkeys(names))[:700])
        text = _unescape_rsc(html)
        m = re.search(r'"stock":\{', text)
        if m:
            out.append("Сырой stock первого товара: " + (_balanced_object(text, m.end() - 1) or "?")[:300])

    if found_dg:
        out.append("\n— data-ga, первые карточки —")
        dg_items = flatten_results(res_dg)
        for v in dg_items[:5]:
            out.append(f"• {v['full']} | цена {v['price']} | арт. {v['article']} | "
                       f"наличие в карточке: {v['in_stock']} ({v['stock_note'] or 'нет данных'}) | "
                       f"лейбл: {', '.join(v['labels']) or '—'}\n  {v['url']}")
        out.append(_labels_stats(dg_items))
        # Фрагмент текста первой карточки — видно, есть ли там «Остаток»
        first = soup.find(attrs={"data-ga": True})
        if first is not None:
            card_text = re.sub(r"\s+", " ", _card_of(first).get_text(" ", strip=True))
            out.append("Текст первой карточки: " + card_text[:400])
        in_card = sum(1 for v in dg_items if v["in_stock"] is not None)
        out.append(f"Наличие найдено в карточке у {in_card} из {len(dg_items)} товаров.")
        # Страницы товаров: одна, где в карточке нет количества, и одна, где оно есть
        to_check = []
        for cond in (lambda v: v["quantity"] is None, lambda v: v["quantity"] is not None):
            v = next((x for x in dg_items if cond(x)), None)
            if v is not None:
                to_check.append(v)
        for v in to_check:
            phtml = fetch_page(session, v["url"], HEADERS, retries=2)
            if phtml is None:
                out.append(f"\nСтраница товара не загрузилась: {v['url']}")
                continue
            st = parse_product_page(phtml)
            scope = _product_page_scope_text(BeautifulSoup(phtml, "html.parser"))
            out.append(f"\nСтраница товара: {v['url']}\n(в карточке: {v['stock_note'] or 'нет данных'})\n"
                       f"-> в наличии: {st['in_stock']}, кол-во: {st['quantity']} ({st['note'] or 'нет данных'})")
            out.append("Текст после заголовка: " + scope[:700])
    # Шип: как сайт пишет всё, что связано с шипами, и сколько шипованных по ВСЕМ страницам каталога
    if "__next_f" in html:
        words = re.findall(r'"name":"([^"]{0,30}[Шш]ип[^"]{0,30})"', _unescape_rsc(html))
    else:
        words = [m.group(0).strip() for m in re.finditer(r"[^\s:;,.]{0,20}\s?[Шш]ип\w*(?:\s\w+)?",
                                                          soup.get_text(" ", strip=True))]
    words = list(dict.fromkeys(words))
    out.append("\nСлова со «шип» на странице: " + ("; ".join(words[:15]) or "нет"))
    all_items = flatten_results(search_tires(size, season_prefix, base, session=session, commercial=commercial)[0])
    out.append(f"Легкогрузовые (C) по всем страницам: {sum(1 for v in all_items if v.get('commercial'))} из {len(all_items)}")
    studded = [v for v in all_items if v.get("studded")]
    out.append(f"Шип по всем страницам каталога: {len(studded)} из {len(all_items)}"
               + (" — " + "; ".join(v["full"] for v in studded[:3]) if studded else ""))
    if not found_dg and not found_next:
        out.append("⚠️ Товары не распознаны. Начало HTML: " + html[:300].replace("\n", " "))
    return "\n".join(out)
