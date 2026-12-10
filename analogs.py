"""Подбор аналогов для пересорта: разбор заказанной шины, фильтр наличия, выбор 2-3 вариантов.

Схема по цене (B — цена заказанной шины за штуку):
  1) «примерно та же цена»  — |цена − B| ≤ SAME_PRICE_BAND;
  2) «чуть дешевле»         — ниже, чем B − SAME_PRICE_BAND, но не дешевле B − CHEAPER_STEPS[i];
  3) «чуть дороже»          — выше, чем B + SAME_PRICE_BAND, но не дороже B + PRICIER_STEPS[i].
Если в узком диапазоне пусто — берём следующий шаг (шире). Если какой-то группы нет совсем,
добираем до MAX_ANALOGS ближайшими к B из самого широкого диапазона.
Если в диапазоне вообще ничего нет (FALLBACK_NEAREST) — предлагаем ближайшие по цене шины
в наличии вне бюджета, с пометкой для менеджера. Строгие фильтры (размер, сезон, наличие,
Run Flat, шип, C) при этом не ослабляются.
При прочих равных: сначала тот же тип (Run Flat к Run Flat, SUV к SUV), потом ближе к B.
"""
import logging
import re
from dataclasses import dataclass

import tire_logic as tl

# --- Бюджет: доли от цены заказа B (легко менять) ---
SAME_PRICE_BAND = 0.05                # ±5% — «примерно та же цена»
CHEAPER_STEPS = (0.15, 0.25, 0.35)    # «чуть дешевле»: до −15%, если пусто — до −25%, затем до −35%
PRICIER_STEPS = (0.10, 0.15, 0.20)    # «чуть дороже»:  до +10%, если пусто — до +15%, затем до +20%
MAX_ANALOGS = 3
MAX_PAGE_CHECKS = 6                   # сколько страниц товара можно открыть для проверки наличия
PREFER_LABELED = True                 # товары с лейблом (склад) — в первую очередь, остальные — добор
FALLBACK_NEAREST = True               # в диапазоне пусто — ближайшие по цене вне бюджета (с пометкой)

SEASONS = ("letnyaya", "zimnyaya", "vsesezonnaya")

# Сезон из названия: сначала русские/украинские слова, потом английские
_SEASON_WORDS = (
    ("vsesezonnaya", r"всесезон\w*"),
    ("zimnyaya", r"зимн\w*|зимов\w*|зима"),
    ("letnyaya", r"летн\w*|літн\w*|лето|літо"),
    ("vsesezonnaya", r"all[\s-]?seasons?|4\s?seasons?"),
    ("zimnyaya", r"winter"),
    ("letnyaya", r"summer"),
)

# Служебные слова, которые не входят в модель
_NOISE_RE = re.compile(r"(?iu)(?<![\w])(купить|купити|летн\w*|літн\w*|зимн\w*|зимов\w*|всесезон\w*|шин\w*|шипован\w*)(?![\w])")
# Индексы после размера, если менеджер написал модель ПОСЛЕ размера: 109V, 107/105R, XL, RF, C
_INDEX_TOKEN_RE = re.compile(r"^\s*(\d{2,3}(?:/\d{2,3})?[A-Za-z]{1,2}|XL|RF|C|ZR|TL|M\+S|M/S)(?![\w+/])", re.I)


def detect_season(text):
    for season, rx in _SEASON_WORDS:
        if re.search(rf"(?iu)(?<![\w]){rx}(?![\w])", text or ""):
            return season
    return None


@dataclass
class OrderedTire:
    raw: str
    size: tuple          # ('255', '55', '18')
    model: str           # 'MICHELIN Pilot Alpin 5 SUV'
    tail: str            # '255/55R18 109V XL'
    season: str | None   # letnyaya / zimnyaya / vsesezonnaya / None
    key: str | None      # ключ модели (как у товаров каталога)
    suv: bool
    run_flat: bool
    studded: bool = False
    commercial: bool = False   # легкогрузовая «C» (205/65R16C)

    @property
    def display(self):
        d = f"{self.model} {self.tail}".strip()
        if self.studded and not tl.is_studded(d):
            d += " (шип)"  # «шипованная» было в начале строки и ушло из модели
        return d


def parse_ordered(text):
    """'Зимняя шина MICHELIN Pilot Alpin 5 SUV 255/55R18 109V XL' -> OrderedTire. None — нет размера."""
    raw = re.sub(r"\s+", " ", (text or "").strip())
    found = tl.find_size(raw)
    if not found:
        return None
    size, start, end = found
    commercial, end = tl.commercial_suffix(raw, end)
    before, after = raw[:start], raw[end:]
    model = re.sub(r"\s+", " ", _NOISE_RE.sub(" ", before)).strip(" ,.-–—:")
    after = after.strip()
    if not model and after:
        # модель написана после размера: '255/55R18 109V XL Michelin Pilot Alpin 5'
        idx = []
        rest = after
        while True:
            m = _INDEX_TOKEN_RE.match(rest)
            if not m:
                break
            idx.append(m.group(1))
            rest = rest[m.end():]
        model = re.sub(r"\s+", " ", _NOISE_RE.sub(" ", rest)).strip(" ,.-–—:")
        after = " ".join(idx)
    tail = (tl.size_to_str(size) + ("C" if commercial else "") + " " + after).strip()
    title = f"{model} {tail}".strip()
    return OrderedTire(
        raw=raw, size=size, model=model, tail=tail,
        season=detect_season(raw),
        key=tl.model_key_from_title(title) if model else None,
        suv=tl.is_suv(raw), run_flat=tl.is_run_flat(raw), studded=tl.is_studded(raw), commercial=commercial,
    )


def parse_price(text):
    """'4250', '4 250', '4250 грн', '4250.50' -> 4250. None — не число."""
    t = (text or "").lower().replace("грн", "").replace("₴", "").replace("uah", "")
    t = re.sub(r"[\s  ]", "", t).replace(",", ".")
    m = re.fullmatch(r"(\d+)(?:\.\d{1,2})?", t)
    if not m:
        return None
    v = int(m.group(1))
    return v if 100 <= v <= 500000 else None


def parse_qty(text):
    t = re.sub(r"(?i)\s*(шт\.?|штук[и]?)\s*$", "", (text or "").strip())
    if not re.fullmatch(r"\d{1,3}", t):
        return None
    v = int(t)
    return v if 1 <= v <= 100 else None


# ---------------------------------------------------------------------------
# Выбор аналогов
# ---------------------------------------------------------------------------

def is_run_flat_offer(o):
    return tl.is_run_flat(f"{o.get('full', '')} {o.get('url', '')}")


def _type_penalty(o, ordered):
    """SUV к SUV — при прочих равных (Run Flat отсекается жёстко в find_analogs)."""
    return int(tl.is_suv(o.get("full", "")) != ordered.suv)


def price_group(price, budget):
    """'cheaper' / 'same' / 'pricier' относительно B."""
    if price < budget * (1 - SAME_PRICE_BAND):
        return "cheaper"
    if price > budget * (1 + SAME_PRICE_BAND):
        return "pricier"
    return "same"


def _fill(picks, used, offers, budget, ordered, max_count):
    """Добавляет в picks варианты из offers: сначала недостающие ценовые группы
    (≈ та же цена, чуть дешевле, чуть дороже — с расширением диапазона), потом ближайшие к B."""
    B = budget
    same_lo, same_hi = B * (1 - SAME_PRICE_BAND), B * (1 + SAME_PRICE_BAND)

    def rank(o):
        return (_type_penalty(o, ordered), abs(o["price"] - B), o["price"])

    def take(cands):
        if len(picks) >= max_count:
            return False
        for o in sorted(cands, key=rank):
            if o["key"] in used:
                continue
            used.add(o["key"])
            picks.append(o)
            return True
        return False

    covered = {price_group(p["price"], B) for p in picks}
    if "same" not in covered:
        take([o for o in offers if same_lo <= o["price"] <= same_hi])
    if "cheaper" not in covered:
        for lim in CHEAPER_STEPS:
            if take([o for o in offers if B * (1 - lim) <= o["price"] < same_lo]):
                break
    if "pricier" not in covered:
        for lim in PRICIER_STEPS:
            if take([o for o in offers if same_hi < o["price"] <= B * (1 + lim)]):
                break
    # Добор, если какой-то группы нет: ближайшие к B из самого широкого диапазона
    lo, hi = B * (1 - CHEAPER_STEPS[-1]), B * (1 + PRICIER_STEPS[-1])
    rest = [o for o in offers if lo <= o["price"] <= hi]
    while take(rest):
        pass


def pick_analogs(offers, budget, ordered, max_count=MAX_ANALOGS):
    """Выбирает до max_count аналогов (разные модели) в диапазоне цен вокруг B.
    Сначала — только товары с лейблом (склад), по ценовой схеме; если их не хватает —
    добор обычными товарами по той же схеме.
    offers — уже отфильтрованные (в наличии, нужный размер/сезон, без заказанной модели)."""
    used, picks = set(), []
    if PREFER_LABELED:
        _fill(picks, used, [o for o in offers if o.get("labels")], budget, ordered, max_count)
    _fill(picks, used, offers, budget, ordered, max_count)
    picks.sort(key=lambda o: o["price"])
    return picks


def pick_nearest(offers, budget, ordered, max_count=MAX_ANALOGS):
    """Запасной вариант, когда в диапазоне цен ничего нет: ближайшие к B по цене
    (по одной на модель), склад с лейблом — при равной близости раньше."""
    used, picks = set(), []
    for o in sorted(offers, key=lambda o: (abs(o["price"] - budget), _type_penalty(o, ordered),
                                           not o.get("labels"), o["price"])):
        if len(picks) >= max_count:
            break
        if o["key"] in used:
            continue
        used.add(o["key"])
        picks.append(o)
    picks.sort(key=lambda o: o["price"])
    return picks


def _eligible(o, need_qty):
    if not o.get("price"):
        return False
    if o.get("in_stock") is False:
        return False
    if o.get("quantity") is not None and o["quantity"] < need_qty:
        return False
    if o.get("verified") and o.get("in_stock") is None:
        return False  # проверяли страницу, но наличие так и не понятно — не предлагаем
    return True


def _needs_check(o):
    """В карточке нет данных о наличии — откроем страницу товара.
    «В наличии» без числа страницу не открывает: по /diag на реальных сайтах страница товара
    показывает то же, что карточка (точный остаток сайты пишут, только когда его мало: «Остаток: 2 шт»)."""
    return not o.get("verified") and o.get("in_stock") is None


@dataclass
class PickResult:
    site_key: str
    site_name: str
    catalog_url: str
    season: str | None
    budget: int
    need_qty: int
    fetch_failed: bool = False
    total: int = 0                 # товаров этого размера/сезона в каталоге
    available: int = 0             # из них в наличии (≥ need_qty), с ценой, без заказанной модели
    picks: list = None
    ordered_in_stock: dict = None  # заказанная модель есть в наличии (если нашлась в каталоге)
    page_checks: int = 0
    out_of_range: bool = False     # в диапазоне цен пусто — picks это ближайшие вне бюджета


def find_analogs(site_key, ordered, season, budget, need_qty, session=None):
    """Полный цикл: каталог -> фильтр наличия -> выбор -> проверка наличия на страницах (старый движок)."""
    site = tl.SITES[site_key]
    session = session or tl.make_session()
    res = PickResult(site_key=site_key, site_name=site["name"],
                     catalog_url=tl.make_catalog_url(ordered.size, season, site["base"], ordered.commercial),
                     season=season, budget=budget, need_qty=need_qty, picks=[])
    results, failed = tl.search_tires(ordered.size, season, site["base"], session=session,
                                      commercial=ordered.commercial)
    if ordered.commercial and (failed or not any(v.get("commercial") for v in tl.flatten_results(results))):
        # Каталога r16c на сайте может не быть — ищем в обычном r16 и берём только «C»
        results2, failed2 = tl.search_tires(ordered.size, season, site["base"], session=session)
        if not failed2:
            for key, vs in results2.items():
                have = {v["url"] for v in results.get(key, [])}
                results.setdefault(key, []).extend(v for v in vs if v["url"] not in have)
            res.catalog_url = tl.make_catalog_url(ordered.size, season, site["base"])
        failed = failed and failed2
    if failed:
        res.fetch_failed = True
        return res
    offers = tl.flatten_results(results)
    res.total = len(offers)

    same_model = [o for o in offers if ordered.key and o["key"] == ordered.key
                  and bool(o.get("commercial")) == ordered.commercial]
    in_stock_same = [o for o in same_model if o.get("in_stock")
                     and (o.get("quantity") is None or o["quantity"] >= need_qty)]
    if in_stock_same:
        res.ordered_in_stock = max(in_stock_same, key=lambda o: o.get("quantity") or 0)

    same_ids = {id(o) for o in same_model}
    # СТРОГО: Run Flat только к Run Flat; шип только к шипу (и наоборот — без шипа к нешипованной)
    candidates = [o for o in offers if id(o) not in same_ids
                  and is_run_flat_offer(o) == ordered.run_flat
                  and bool(o.get("studded")) == ordered.studded
                  and bool(o.get("commercial")) == ordered.commercial]  # C только к C, легковой — никогда C
    checks = 0
    while True:
        pool = [o for o in candidates if _eligible(o, need_qty)]
        picks = pick_analogs(pool, budget, ordered)
        out_of_range = not picks and FALLBACK_NEAREST
        if out_of_range:
            picks = pick_nearest(pool, budget, ordered)
        todo = [o for o in picks if _needs_check(o)]
        if not todo:
            break
        for o in todo:
            if checks >= MAX_PAGE_CHECKS:
                o["verified"] = True  # лимит проверок: неподтверждённое наличие не предлагаем
                continue
            st = tl.check_product_page(o["url"], session=session)
            checks += 1
            o["verified"] = True
            if st:
                if st["in_stock"] is not None:
                    o["in_stock"] = st["in_stock"]
                if st["quantity"] is not None:
                    o["quantity"] = st["quantity"]
                if st["note"]:
                    o["stock_note"] = st["note"]
                if st.get("article") and not o.get("article"):
                    o["article"] = st["article"]
    res.page_checks = checks
    res.picks = picks
    res.out_of_range = bool(out_of_range and picks)
    res.available = sum(1 for o in candidates if _eligible(o, need_qty) and o.get("in_stock"))
    logging.info(f"[analogs] {site_key} {ordered.display} B={budget} qty={need_qty}: "
                 f"всего {res.total}, подходит {res.available}, выбрано {len(picks)}, проверок {checks}"
                 f"{', вне бюджета' if res.out_of_range else ''}")
    return res
