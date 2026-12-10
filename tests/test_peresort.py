import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import analogs  # noqa: E402
import texts  # noqa: E402
import tire_logic as tl  # noqa: E402
from mocks import (dg_card, dg_catalog_html, next_catalog_html, next_product,  # noqa: E402
                   product_page_html)

ORDER = "Зимняя шина MICHELIN Pilot Alpin 5 SUV 255/55R18 109V XL"


# ---------------------------------------------------------------- разбор ввода

def test_parse_ordered_example():
    o = analogs.parse_ordered(ORDER)
    assert o.size == ("255", "55", "18")
    assert o.model == "MICHELIN Pilot Alpin 5 SUV"
    assert o.tail == "255/55R18 109V XL"
    assert o.season == "zimnyaya"
    assert o.key == "michelin pilot alpin 5 suv"
    assert o.suv and not o.run_flat


@pytest.mark.parametrize("text,season", [
    ("Летняя шина Michelin Pilot Sport 4 225/45R18 95Y XL", "letnyaya"),
    ("Всесезонная шина Michelin CrossClimate 2 205/55 R16 91H", "vsesezonnaya"),
    ("Michelin Pilot Sport 4 225/45R18", None),
    ("Hankook Winter i*cept evo3 W330 255/55R18 109V", "zimnyaya"),
])
def test_season_detection(text, season):
    assert analogs.parse_ordered(text).season == season


def test_size_not_confused_with_model_digits():
    o = analogs.parse_ordered("Hankook Winter i*cept evo3 W330 255/55R18 109V")
    assert o.size == ("255", "55", "18")
    assert o.model == "Hankook Winter i*cept evo3 W330"


def test_model_after_size_and_runflat():
    o = analogs.parse_ordered("225/45R18 95Y XL RunFlat Bridgestone Potenza S001")
    assert o.size == ("225", "45", "18")
    assert o.run_flat
    assert "Bridgestone Potenza S001" in o.model
    assert o.key.endswith("run flat")


def test_no_size():
    assert analogs.parse_ordered("Michelin Pilot Alpin 5") is None


@pytest.mark.parametrize("text,val", [("4250", 4250), ("4 250", 4250), ("4250 грн", 4250),
                                      ("4250.50", 4250), ("abc", None), ("5", None)])
def test_parse_price(text, val):
    assert analogs.parse_price(text) == val


def test_parse_qty():
    assert analogs.parse_qty("4") == 4
    assert analogs.parse_qty("2 шт") == 2
    assert analogs.parse_qty("0") is None
    assert analogs.parse_qty("много") is None


# ---------------------------------------------------------------- парсер Next.js

def test_next_catalog_stock_and_sku():
    html = next_catalog_html([
        next_product("zimnyaya-shina-michelin-x-ice-snow-suv-255-55r18-109h-xl",
                     "Зимова шина MICHELIN X-Ice Snow SUV", "255/55R18 109H XL", 4100, 12, sku="555777"),
        next_product("zimnyaya-shina-nokian-hakka-r5-suv-255-55r18-109r-xl",
                     "Зимова шина Nokian Hakkapeliitta R5 SUV", "255/55R18 109R XL", 4300, 0),
        next_product("letnyaya-shina-x-255-55r18", "Літня шина X Y", "255/55R18 109V", 3000, 5),
    ])
    results = {}
    added = tl._parse_next_catalog(html, "255", "55", "18", "https://rezina.cc", "zimnyaya", results)
    assert added == 2  # летняя отфильтрована по сезону
    items = {v["model"]: v for v in tl.flatten_results(results)}
    x = items["MICHELIN X-Ice Snow SUV"]
    assert x["price"] == 4100 and x["price_old"] == 4400
    assert x["quantity"] == 12 and x["status"] == "ACTIVE" and x["in_stock"] is True
    assert x["article"] == "555777"
    assert x["full"] == "MICHELIN X-Ice Snow SUV 255/55R18 109H XL"
    assert x["url"] == "https://rezina.cc/zimnyaya-shina-michelin-x-ice-snow-suv-255-55r18-109h-xl"
    assert items["Nokian Hakkapeliitta R5 SUV"]["in_stock"] is False


def test_stock_state():
    assert tl.stock_state("ACTIVE", 4) is True
    assert tl.stock_state("ACTIVE", 0) is False
    assert tl.stock_state("INACTIVE", 10) is False
    assert tl.stock_state("ACTIVE", None) is None


def test_origin_without_uk():
    assert tl.site_origin("https://tyresale.com.ua/uk") == "https://tyresale.com.ua"


# ---------------------------------------------------------------- наличие по тексту

@pytest.mark.parametrize("text,in_stock,qty", [
    ("Остаток: 12 шт.", True, 12),
    ("Залишок: 4 шт", True, 4),
    ("В наличии: >20 шт", True, 20),
    ("8 шт. в наличии", True, 8),
    ("Нет в наличии", False, 0),
    ("Під замовлення", False, 0),
    ("Есть в наличии", True, None),
    ("Цена 4 100 грн", None, None),
])
def test_parse_stock_text(text, in_stock, qty):
    st = tl.parse_stock_text(text)
    assert st["in_stock"] is in_stock and st["quantity"] == qty


def test_product_page_buy_button_beats_related_block():
    html = product_page_html("Зимняя шина Foo Bar 255/55R18", "<span>4 200 грн</span><button>Купить</button>")
    st = tl.parse_product_page(html)
    assert st["in_stock"] is True and st["quantity"] is None


def test_product_page_out_of_stock():
    html = product_page_html("Купить шину Foo 255/55R18", "<span>4 200 грн</span><b>Нет в наличии</b>")
    assert tl.parse_product_page(html)["in_stock"] is False


def test_product_page_qty():
    html = product_page_html("Foo 255/55R18", "<span>Остаток: 2 шт.</span><button>Купить</button>")
    st = tl.parse_product_page(html)
    assert st["in_stock"] is True and st["quantity"] == 2


# ---------------------------------------------------------------- выбор аналогов

def _offer(model, price, suv=True, qty=10):
    full = f"{model}{' SUV' if suv else ''} 255/55R18 109H XL"
    return {"full": full, "model": model, "price": price, "url": f"https://x/{model}",
            "key": tl.model_key_from_title(full), "in_stock": True, "quantity": qty,
            "verified": False, "stock_note": f"остаток {qty} шт", "article": None}


def test_pick_three_groups():
    o = analogs.parse_ordered(ORDER)
    offers = [_offer("A", 3500), _offer("B", 3900), _offer("C", 4200), _offer("D", 4300),
              _offer("E", 4600), _offer("F", 5200)]
    picks = analogs.pick_analogs(offers, 4250, o)
    assert [p["price"] for p in picks] == [3900, 4200, 4600]
    assert [analogs.price_group(p["price"], 4250) for p in picks] == ["cheaper", "same", "pricier"]


def test_pick_prefers_same_type():
    o = analogs.parse_ordered(ORDER)  # SUV
    offers = [_offer("Plain", 4250, suv=False), _offer("Suvvy", 4300, suv=True)]
    picks = analogs.pick_analogs(offers, 4250, o)
    assert picks[0]["model"] == "Plain" or picks[1]["model"] == "Plain"
    same = [p for p in picks if analogs.price_group(p["price"], 4250) == "same"]
    # в группе «та же цена» первым взят SUV
    assert analogs.pick_analogs(offers, 4250, o, max_count=1)[0]["model"] == "Suvvy"
    assert same


def test_pick_widens_range():
    o = analogs.parse_ordered(ORDER)
    offers = [_offer("Far cheap", 3000), _offer("Far pricey", 5000)]  # −29%, +17.6%
    picks = analogs.pick_analogs(offers, 4250, o)
    assert [p["price"] for p in picks] == [3000, 5000]


def test_pick_fills_missing_group_and_distinct_models():
    o = analogs.parse_ordered(ORDER)
    offers = [_offer("A", 3800), _offer("A", 3850), _offer("B", 3900), _offer("C", 3700)]
    picks = analogs.pick_analogs(offers, 4250, o)
    assert len(picks) == 3
    assert len({p["key"] for p in picks}) == 3  # одна позиция на модель


# ---------------------------------------------------------------- сквозной поиск на моках

@pytest.fixture
def fake_fetch(monkeypatch):
    pages = {}
    calls = []

    def _fetch(session, url, headers, retries=4):
        calls.append(url)
        for prefix, html in pages.items():
            if url.startswith(prefix) and "&page=" not in url:
                return html
        if "&page=" in url:
            return "<html></html>"
        return None

    monkeypatch.setattr(tl, "fetch_page", _fetch)
    return pages, calls


def test_find_analogs_next(fake_fetch):
    pages, calls = fake_fetch
    pages["https://rezina.cc/shiny?shirina_shina=255&profil=55&diametr_shina=r18&season=zimnie"] = next_catalog_html([
        next_product("zimnyaya-shina-michelin-pilot-alpin-5-suv-255-55r18-109v-xl",
                     "Зимова шина MICHELIN Pilot Alpin 5 SUV", "255/55R18 109V XL", 4250, 0),
        next_product("zimnyaya-shina-a-suv-255-55r18", "Зимова шина Brand A SUV", "255/55R18 109H XL", 3950, 8, sku="100201"),
        next_product("zimnyaya-shina-b-suv-255-55r18", "Зимова шина Brand B SUV", "255/55R18 109H XL", 4200, 2, sku="100202"),
        next_product("zimnyaya-shina-c-suv-255-55r18", "Зимова шина Brand C SUV", "255/55R18 109H XL", 4250, 6, sku="100203"),
        next_product("zimnyaya-shina-d-suv-255-55r18", "Зимова шина Brand D SUV", "255/55R18 109H XL", 4600, 20, sku="100204"),
        next_product("zimnyaya-shina-e-suv-255-55r18", "Зимова шина Brand E SUV", "255/55R18 109H XL", 4400, 9,
                     status="INACTIVE", sku="100205"),
    ])
    o = analogs.parse_ordered(ORDER)
    res = analogs.find_analogs("rezina", o, "zimnyaya", 4250, 4, session=object())
    assert not res.fetch_failed
    assert res.total == 6
    assert res.ordered_in_stock is None
    # B (2 шт < 4) и E (INACTIVE) и заказанная модель — отброшены
    assert [p["model"] for p in res.picks] == ["Brand A SUV", "Brand C SUV", "Brand D SUV"]
    assert res.page_checks == 0
    assert not res.out_of_range
    txt = texts.client_text(o, "zimnyaya", res.picks)
    assert txt.startswith("Добрий день! Ви замовляли у нас зимові шини MICHELIN Pilot Alpin 5 SUV 255/55R18 109V XL, "
                          "але, на жаль, їх зараз немає в наявності 😔")
    assert "1. Brand A SUV 255/55R18 109H XL — 3 950 грн/шт · https://rezina.cc/zimnyaya-shina-a-suv-255-55r18" in txt
    assert txt.endswith("Підкажіть, який варіант вам підходить? 😊")
    summary = texts.manager_summary(o, res)
    assert "арт. 100201" in summary and "остаток 8 шт" in summary


def test_find_analogs_warns_if_ordered_in_stock(fake_fetch):
    pages, _ = fake_fetch
    pages["https://autotema.ua/shiny?"] = next_catalog_html([
        next_product("zimnyaya-shina-michelin-pilot-alpin-5-suv-255-55r18-109v-xl",
                     "Зимова шина MICHELIN Pilot Alpin 5 SUV", "255/55R18 109V XL", 4250, 10),
        next_product("zimnyaya-shina-a-suv-255-55r18", "Зимова шина Brand A SUV", "255/55R18 109H XL", 4100, 8),
    ])
    o = analogs.parse_ordered(ORDER)
    res = analogs.find_analogs("autotema", o, "zimnyaya", 4250, 4, session=object())
    assert res.ordered_in_stock is not None
    assert [p["model"] for p in res.picks] == ["Brand A SUV"]
    assert "ЕСТЬ в наличии" in texts.manager_summary(o, res)
    assert "відмінний аналог" in texts.client_text(o, "zimnyaya", res.picks)


def test_find_analogs_data_ga_with_product_pages(fake_fetch):
    pages, calls = fake_fetch
    cat = "https://greenshina.com.ua/shiny?shirina_shina=255&profil=55&diametr_shina=r18&season=zimnie"
    pages[cat] = dg_catalog_html([
        # остаток прямо в карточке
        dg_card("/zimnyaya-shina-nokian-r5-suv-255-55-r18", "Зимняя шина Nokian Hakkapeliitta R5 SUV 255/55R18 109R XL",
                4300, "<div class='stock'>Остаток: 8 шт.</div>"),
        # нет данных в карточке -> страница товара: остаток 2 (< 4) -> отброс
        dg_card("/zimnyaya-shina-pirelli-ice-zero-suv-255-55-r18", "Зимняя шина Pirelli Ice Zero SUV 255/55R18 109H XL", 3950),
        # нет данных в карточке -> страница товара: кнопка «Купить» -> в наличии
        dg_card("/zimnyaya-shina-conti-wc-suv-255-55-r18", "Зимняя шина Continental WinterContact SUV 255/55R18 109V XL", 3900),
        # «Нет в наличии» прямо в карточке
        dg_card("/zimnyaya-shina-goodyear-ug-suv-255-55-r18", "Зимняя шина Goodyear UltraGrip SUV 255/55R18 109H XL",
                4600, "<span>Нет в наличии</span>"),
        # дороже: страница товара -> «Під замовлення»
        dg_card("/zimnyaya-shina-hankook-suv-255-55-r18", "Зимняя шина Hankook Winter SUV 255/55R18 109H XL", 4550),
    ])
    pages["https://greenshina.com.ua/zimnyaya-shina-pirelli"] = product_page_html(
        "Pirelli Ice Zero SUV", "<p>3 950 грн</p><p>Остаток: 2 шт.</p><button>Купить</button>")
    pages["https://greenshina.com.ua/zimnyaya-shina-conti"] = product_page_html(
        "Continental WinterContact SUV", "<p>3 900 грн</p><button>Купить</button>")
    pages["https://greenshina.com.ua/zimnyaya-shina-hankook"] = product_page_html(
        "Hankook Winter SUV", "<p>4 550 грн</p><p>Під замовлення</p>")
    o = analogs.parse_ordered(ORDER)
    res = analogs.find_analogs("greenshina", o, "zimnyaya", 4250, 4, session=object())
    models = [p["model"] for p in res.picks]
    assert models == ["Continental WinterContact SUV", "Nokian Hakkapeliitta R5 SUV"]
    assert res.page_checks == 3
    product_calls = [c for c in calls if "/shiny?" not in c]
    assert len(product_calls) == 3  # только кандидаты, не весь каталог
    conti = res.picks[0]
    assert conti["url"] == "https://greenshina.com.ua/zimnyaya-shina-conti-wc-suv-255-55-r18"
    assert "Купить" in conti["stock_note"]


def test_fetch_failed(fake_fetch):
    o = analogs.parse_ordered(ORDER)
    res = analogs.find_analogs("tyresale", o, "zimnyaya", 4250, 4, session=object())
    assert res.fetch_failed


# ---------------------------------------------------------------- тексты

def test_ru_to_uk():
    assert texts.ru_to_uk("Зимняя шина X") == "Зимова шина X"
    assert texts.ru_to_uk("летняя шина") == "літня шина"
    assert texts.ru_to_uk("Всесезонная шина") == "Всесезонна шина"


def test_client_text_season_from_button():
    o = analogs.parse_ordered("Michelin Pilot Sport 4 225/45R18 95Y XL")
    picks = [_offer("Brand X", 4000), _offer("Brand Y", 4100)]
    txt = texts.client_text(o, "letnyaya", picks)
    assert "Ви замовляли у нас літні шини Michelin Pilot Sport 4 225/45R18 95Y XL," in txt
    assert "4 000 грн/шт" in txt


# ---------------------------------------------------------------- по результатам /diag на реальных сайтах

def test_product_page_ignores_title_in_head():
    """Название товара повторяется в <title> («…, купити зимові шини») — читать надо после <h1>."""
    html = ("<html><head><title>Зимова шина Foo Bar 255/55R18, купити зимові шини з доставкою</title></head>"
            "<body><header>В кошику 0 товарів</header><main><h1>Зимова шина Foo Bar 255/55R18</h1>"
            "<p>4 200 грн</p><p>Немає в наявності</p></main>"
            "<section>Схожі: <button>Купити</button></section></body></html>")
    assert tl.parse_product_page(html)["in_stock"] is False


def test_article_ukrainian_label():
    from bs4 import BeautifulSoup
    card = BeautifulSoup("<div>NOKIAN Snowproof 3P 255/55R18 109V XL Код товару: 34630106 7 351 грн Купити "
                         "В наявності</div>", "html.parser").div
    assert tl.extract_article(card) == "34630106"
    assert tl.parse_stock_text(card.get_text(" "))["in_stock"] is True


def test_data_ga_in_stock_without_qty_skips_product_page(fake_fetch):
    """«В наличии» без числа в карточке — достаточно, страницу товара не открываем."""
    pages, calls = fake_fetch
    cat = "https://faynaguma.com.ua/uk/shiny?shirina_shina=255&profil=55&diametr_shina=r18&season=zimnie"
    pages[cat] = dg_catalog_html([
        dg_card("/uk/zimnyaya-shina-goform-w766-255-55r18-109t", "GOFORM W766 SUV 255/55R18 109T", 4100,
                "<span>Код товару: 64313054</span><span>В наявності</span>"),
        dg_card("/uk/zimnyaya-shina-sunwide-sunwin-255-55r18-109t", "SUNWIDE Sunwin SUV 255/55R18 109T", 4200,
                "<span>Залишок: 2 шт.</span>"),
    ])
    o = analogs.parse_ordered(ORDER)
    res = analogs.find_analogs("faynaguma", o, "zimnyaya", 4250, 4, session=object())
    assert [p["model"] for p in res.picks] == ["GOFORM W766 SUV"]
    assert res.picks[0]["url"] == "https://faynaguma.com.ua/uk/zimnyaya-shina-goform-w766-255-55r18-109t"
    assert res.page_checks == 0
    assert all("/shiny?" in c for c in calls)


def test_product_page_article():
    html = product_page_html("Foo 255/55R18", "<p>Артикул: 62732150</p><p>Залишок: 2 шт.</p><button>Купити</button>")
    st = tl.parse_product_page(html)
    assert st["article"] == "62732150" and st["quantity"] == 2


# ---------------------------------------------------------------- лейблы (склад) — в приоритете

def test_labels_preferred_like_rezina_screenshot(fake_fetch):
    pages, _ = fake_fetch
    pages["https://rezina.cc/shiny?"] = next_catalog_html([
        next_product("zimnyaya-shina-michelin-pilot-alpin-5-suv-255-55r18-109v-xl",
                     "Зимова шина MICHELIN Pilot Alpin 5 SUV", "255/55R18 109V XL", 8800, 0),
        next_product("zimnyaya-shina-goodyear-ug-255-55r18", "Зимова шина GOODYEAR UltraGrip Performance Plus",
                     "255/55R18 109H", 8664, 10),
        next_product("zimnyaya-shina-continental-ts870p-255-55r18", "Зимова шина CONTINENTAL WinterContact TS870P",
                     "255/55R18 109V", 9421, 10),
        next_product("zimnyaya-shina-barum-pn6-255-55r18", "Зимова шина BARUM Polaris North 6",
                     "255/55R18 109T XL", 10356, 10),
        next_product("zimnyaya-shina-nokian-snowproof-3p-255-55r18", "Зимова шина Nokian Tyres Snowproof 3P",
                     "255/55R18 109V XL", 7189, 20, label="Безкоштовна доставка"),
        next_product("zimnyaya-shina-michelin-la2-255-55r18", "Зимова шина MICHELIN Latitude Alpin 2 (LA2)",
                     "255/55R18 109V XL N0", 8616, 4, label="Хіт продажу"),
        # другой размер (на сайте ошибочно в фильтре 255/55R18) — не предлагаем
        next_product("zimnyaya-shina-bridgestone-dm-v3-225-55r18", "Зимова шина BRIDGESTONE Blizzak DM-V3",
                     "225/55R18 98T", 8459, 10, label="Спецціна"),
    ])
    o = analogs.parse_ordered(ORDER)
    res = analogs.find_analogs("rezina", o, "zimnyaya", 8800, 4, session=object())
    models = [p["model"] for p in res.picks]
    assert models == ["Nokian Tyres Snowproof 3P", "MICHELIN Latitude Alpin 2 (LA2)", "CONTINENTAL WinterContact TS870P"]
    assert res.picks[0]["labels"] == ["Безкоштовна доставка"]
    summary = texts.manager_summary(o, res)
    assert "🏷 Безкоштовна доставка" in summary and "🏷 Хіт продажу" in summary
    assert "🏷" not in texts.client_text(o, "zimnyaya", res.picks)  # клиенту лейблы не пишем


def test_label_without_preference_falls_back_to_price(fake_fetch, monkeypatch):
    monkeypatch.setattr(analogs, "PREFER_LABELED", False)
    o = analogs.parse_ordered(ORDER)
    offers = [_offer("A", 7189), _offer("B", 8664), _offer("C", 9421)]
    offers[0]["labels"] = ["Хіт продажу"]
    assert [p["price"] for p in analogs.pick_analogs(offers, 8800, o)] == [7189, 8664, 9421]


def test_labels_from_data_ga_card():
    assert tl.labels_from_text("Спецціна NOKIAN 255/55R18 Код товару: 1 В наявності") == ["Спецціна"]
    assert tl.labels_from_text("Хіт продажу ... Самовивіз у Києві сьогодні") == ["Хіт продажу", "Самовивіз у Києві сьогодні"]
    assert tl.labels_from_text("GOFORM W766 В наличии") == []


def test_next_stock_label_parsed():
    html = next_catalog_html([next_product("zimnyaya-shina-x-255-55r18", "Зимова шина X Y", "255/55R18 109V", 5000, 5,
                                           label="Спецціна")])
    results = {}
    tl._parse_next_catalog(html, "255", "55", "18", "https://rezina.cc", "zimnyaya", results)
    assert tl.flatten_results(results)[0]["labels"] == ["Спецціна"]


def test_next_slug_without_season_prefix():
    """Слаг без сезона (michelin-latitude-alpin-2-…): сезон по названию модели."""
    html = next_catalog_html([
        next_product("michelin-latitude-alpin-2-la2-255-55r19-109v", "Зимова шина MICHELIN Latitude Alpin 2 (LA2)",
                     "255/55R18 109V XL N0", 8616, 4, label="Хіт продажу"),
        next_product("x-summer-255-55r18", "Літня шина Foo Summer", "255/55R18 109V", 5000, 10),
        next_product("y-unknown-255-55r18", "Bar Baz", "255/55R18 109V", 5100, 10),
        next_product("letnyaya-shina-z-255-55r18", "Зимова шина Z", "255/55R18 109V", 5200, 10),  # слаг важнее
    ])
    results = {}
    tl._parse_next_catalog(html, "255", "55", "18", "https://rezina.cc", "zimnyaya", results)
    models = sorted(v["model"] for v in tl.flatten_results(results))
    assert models == ["Bar Baz", "MICHELIN Latitude Alpin 2 (LA2)"]
    la2 = next(v for v in tl.flatten_results(results) if "Latitude" in v["model"])
    assert la2["labels"] == ["Хіт продажу"]
    assert la2["url"] == "https://rezina.cc/michelin-latitude-alpin-2-la2-255-55r19-109v"


def test_label_hit_variants():
    assert tl.labels_from_text("Хіт продажів NOKIAN") == ["Хіт продажів"]
    assert tl.labels_from_text("Хит продаж GOFORM") == ["Хит продаж"]


# ---------------------------------------------------------------- Run Flat — строго

@pytest.mark.parametrize("text,rf", [
    ("MICHELIN Latitude Alpin 2 (LA2) 255/55R18 109H Run Flat", True),
    ("https://rezina.cc/michelin-latitude-alpin-2-la2-run-flat-255-55r18-109h", True),
    ("Michelin Pilot Sport 4 ZP 225/45R18", True),
    ("Continental ContiWinterContact TS830P SSR 225/45R18", True),
    ("Goodyear Eagle F1 Asymmetric 3 ROF", True),
    ("Bridgestone Blizzak LM001 RFT", True),
    ("https://x/zimnyaya-shina-bridgestone-blizzak-lm001-rft-225-45r18", True),
    ("Dunlop SP Winter Sport 4D DSST", True),
    ("Hankook Winter i*cept evo3 HRS", True),
    ("Goodyear UltraGrip Performance RunOnFlat", True),
    ("MICHELIN Pilot Alpin 5 SUV 255/55R18 109V XL", False),
    ("Nokian Tyres Snowproof 3P 255/55R18 109V XL", False),
    ("https://rezina.cc/zimnyaya-shina-nokian-tyres-snowproof-3p-255-55r18-109v-xl", False),
    ("Pirelli Scorpion Winter 2 255/55R18 109V XL", False),
    ("ZPLUS Grip 255/55R18", False),
])
def test_run_flat_detection(text, rf):
    assert tl.is_run_flat(text) is rf


def test_runflat_never_offered_for_regular_and_vice_versa(fake_fetch):
    """Скриншот: к Pilot Alpin 5 SUV (не RF) бот предложил LA2 Run Flat — так быть не должно."""
    pages, _ = fake_fetch
    catalog = next_catalog_html([
        next_product("zimnyaya-shina-nokian-snowproof-3p-255-55r18", "Зимова шина Nokian Tyres Snowproof 3P",
                     "255/55R18 109V XL", 7189, 20, label="Безкоштовна доставка"),
        next_product("michelin-latitude-alpin-2-la2-255-55r19-109v", "Зимова шина MICHELIN Latitude Alpin 2 (LA2)",
                     "255/55R18 109V XL N0", 8616, 4, label="Хіт продажу"),
        next_product("michelin-latitude-alpin-2-la2-run-flat-255-55r18-109h",
                     "Зимова шина MICHELIN Latitude Alpin 2 (LA2)", "255/55R18 109H Run Flat", 9250, 8,
                     label="Хіт продажу"),
        next_product("zimnyaya-shina-continental-ts870p-255-55r18", "Зимова шина CONTINENTAL WinterContact TS870P",
                     "255/55R18 109V", 9421, 10),
        next_product("zimnyaya-shina-bridgestone-lm001-rft-255-55r18", "Зимова шина BRIDGESTONE Blizzak LM001",
                     "255/55R18 109H RFT", 9300, 10),
    ])
    pages["https://rezina.cc/shiny?"] = catalog
    o = analogs.parse_ordered(ORDER)
    assert not o.run_flat
    res = analogs.find_analogs("rezina", o, "zimnyaya", 9200, 4, session=object())
    assert res.picks and not any(analogs.is_run_flat_offer(p) for p in res.picks)
    assert [p["model"] for p in res.picks] == ["Nokian Tyres Snowproof 3P", "MICHELIN Latitude Alpin 2 (LA2)",
                                               "CONTINENTAL WinterContact TS870P"]

    o_rf = analogs.parse_ordered("Зимняя шина MICHELIN Pilot Alpin 5 SUV 255/55R18 109H ZP")
    assert o_rf.run_flat
    res_rf = analogs.find_analogs("rezina", o_rf, "zimnyaya", 9200, 4, session=object())
    assert res_rf.picks and all(analogs.is_run_flat_offer(p) for p in res_rf.picks)


# ---------------------------------------------------------------- шип — строго

@pytest.mark.parametrize("text,studded", [
    ("Зимняя шина Nokian Hakkapeliitta 10p SUV 255/55R18 109T XL (шип)", True),
    ("Зимняя шина Nokian Hakkapeliitta 10p SUV 255/55R18 109T XL (ШИП)", True),
    ("Зимняя шипованная шина Nokian Hakkapeliitta 10p 255/55R18", True),
    ("Зимова шина Nokian Hakkapeliitta 10p 255/55R18 шипована", True),
    ("https://rezina.cc/zimnyaya-shina-nokian-hakkapeliitta-10p-255-55r18-109t-ship", True),
    ("Gislaved Nord Frost 200 255/55R18 (під шип)", False),
    ("Gislaved Nord Frost 200 255/55R18 под шип", False),
    ("https://x/zimnyaya-shina-gislaved-nord-frost-200-255-55r18-pod-ship", False),
    ("Шипи: Без шипів", False),
    ("Можливість шипування: так", False),
    ("Зимняя шина MICHELIN Pilot Alpin 5 SUV 255/55R18 109V XL", False),
])
def test_studded_detection(text, studded):
    assert tl.is_studded(text) is studded


def test_ordered_studded_parsing():
    o = analogs.parse_ordered("Зимняя шипованная шина Nokian Hakkapeliitta 10p SUV 255/55R18 109T XL")
    assert o.studded and o.model == "Nokian Hakkapeliitta 10p SUV"
    assert o.display.endswith("(шип)")
    o2 = analogs.parse_ordered("Зимняя шина Nokian Hakkapeliitta 10p SUV 255/55R18 109T XL (шип)")
    assert o2.studded and o2.display == "Nokian Hakkapeliitta 10p SUV 255/55R18 109T XL (шип)"
    assert "зимові шини Nokian Hakkapeliitta 10p SUV 255/55R18 109T XL (шип)" in texts.ordered_phrase(o2, "zimnyaya")


def _stud_catalog():
    return next_catalog_html([
        next_product("zimnyaya-shina-nokian-hakka-10p-255-55r18-ship", "Зимова шина Nokian Hakkapeliitta 10p",
                     "255/55R18 109T XL (шип)", 9000, 10),
        next_product("zimnyaya-shina-ice-zero-255-55r18", "Зимова шина Pirelli Ice Zero 2",
                     "255/55R18 109T XL", 8800, 10, spikes="Шип"),          # шип только в параметрах
        next_product("zimnyaya-shina-nord-frost-255-55r18", "Зимова шина Gislaved Nord Frost 200",
                     "255/55R18 109T XL", 8700, 10, spikes="Під шип"),      # под шип = не шип
        next_product("zimnyaya-shina-x-ice-snow-255-55r18", "Зимова шина MICHELIN X-Ice Snow",
                     "255/55R18 109H XL", 9100, 10, spikes="Без шипів"),
    ])


def test_studded_only_for_studded_and_never_for_regular(fake_fetch):
    pages, _ = fake_fetch
    pages["https://rezina.cc/shiny?"] = _stud_catalog()
    stud = analogs.parse_ordered("Зимняя шина Hankook Winter i*Pike RS2 255/55R18 109T XL (шип)")
    res = analogs.find_analogs("rezina", stud, "zimnyaya", 9000, 4, session=object())
    assert sorted(p["model"] for p in res.picks) == ["Nokian Hakkapeliitta 10p", "Pirelli Ice Zero 2"]

    regular = analogs.parse_ordered("Зимняя шина Hankook Winter i*cept RS3 255/55R18 109T XL")
    res2 = analogs.find_analogs("rezina", regular, "zimnyaya", 9000, 4, session=object())
    assert sorted(p["model"] for p in res2.picks) == ["Gislaved Nord Frost 200", "MICHELIN X-Ice Snow"]


def test_studded_data_ga_card():
    from bs4 import BeautifulSoup
    html = dg_catalog_html([
        dg_card("/zimnyaya-shina-nokian-hakka-10p-255-55-r18", "Зимняя шина Nokian Hakkapeliitta 10p 255/55R18 109T XL (шип)",
                9000, "<span>В наличии</span>"),
        dg_card("/zimnyaya-shina-nord-frost-255-55-r18", "Зимняя шина Gislaved Nord Frost 200 255/55R18 109T XL",
                8700, "<span>Шипы: под шип</span><span>В наличии</span>"),
    ])
    results = {}
    tl._parse_data_ga(BeautifulSoup(html, "html.parser"), "255", "55", "18", "https://greenshina.com.ua", results)
    by_model = {v["model"]: v["studded"] for v in tl.flatten_results(results)}
    assert by_model == {"Nokian Hakkapeliitta 10p": True, "Gislaved Nord Frost 200": False}


@pytest.mark.parametrize("text,studded", [
    ("Шипы: под шип", False), ("Шипи: Під шип", False), ("Шипи: Без шипів", False), ("Шипи: Шип", True),
])
def test_studded_param_title_not_a_stud(text, studded):
    assert tl.is_studded(text) is studded


# ---------------------------------------------------------------- легкогрузовые «C» — строго

@pytest.mark.parametrize("text,commercial,tail", [
    ("Зимняя шина CONTINENTAL VanContact Winter 205/65R16C 107/105T", True, "205/65R16C 107/105T"),
    ("Зимняя шина CONTINENTAL VanContact Winter 205/65R16С 107/105T", True, "205/65R16C 107/105T"),  # кир. С
    ("Зимняя шина CONTINENTAL VanContact Winter 205/65 R16 C 107/105T", True, "205/65R16C 107/105T"),
    ("Зимняя шина Nokian Hakkapeliitta R5 205/65R16 99R", False, "205/65R16 99R"),
    ("Continental 205/65R16 Continental", False, "205/65R16 Continental"),
])
def test_commercial_parsing(text, commercial, tail):
    o = analogs.parse_ordered(text)
    assert o.commercial is commercial and o.tail == tail


def test_commercial_name_and_size_regex():
    assert tl.is_commercial_name("CONTINENTAL VanContact Winter 205/65R16C 107/105T", "205", "65", "16")
    assert tl.is_commercial_name("X 205/65 R16 C 107/105T", "205", "65", "16")
    assert not tl.is_commercial_name("Nokian Hakkapeliitta R5 205/65R16 99R", "205", "65", "16")
    rx = tl.size_title_regex("205", "65", "16")
    assert rx.search("205/65R16C 107/105T") and rx.search("205/65R16 99T")
    assert not rx.search("205/65R165")


def _c_catalog():
    return next_catalog_html([
        next_product("zimnyaya-shina-continental-vancontact-winter-205-65r16c-107-105t",
                     "Зимова шина CONTINENTAL VanContact Winter", "205/65R16C 107/105T", 8950, 0),
        next_product("zimnyaya-shina-michelin-agilis-alpin-205-65r16c-107-105t",
                     "Зимова шина MICHELIN Agilis Alpin", "205/65R16C 107/105T", 9200, 8),
        next_product("zimnyaya-shina-nokian-wr-c3-205-65r16c", "Зимова шина Nokian Tyres WR C3",
                     "205/65R16C 107/105T", 8400, 12, label="Хіт продажу"),
        next_product("zimnyaya-shina-bridgestone-blizzak-icepeak-205-65r16-99t", "Зимова шина BRIDGESTONE Blizzak IcePeak",
                     "205/65R16 99T", 5899, 4, label="Безкоштовна доставка"),
        next_product("zimnyaya-shina-nokian-hakkapeliitta-r5-205-65r16-99r", "Зимова шина Nokian Tyres Hakkapeliitta R5",
                     "205/65R16 99R", 6691, 10),
        next_product("zimnyaya-shina-continental-ts860s-205-65r16-95h", "Зимова шина CONTINENTAL WinterContact TS 860 S",
                     "205/65R16 95H", 7421, 10),
    ])


def test_commercial_only_c_for_c_and_never_for_passenger(fake_fetch):
    """Скриншот: к VanContact Winter 205/65R16C бот предложил легковые 205/65R16 — так быть не должно."""
    pages, calls = fake_fetch
    pages["https://rezina.cc/shiny?shirina_shina=205&profil=65&diametr_shina=r16"] = _c_catalog()  # и r16, и r16c
    o = analogs.parse_ordered("Зимняя шина CONTINENTAL VanContact Winter 205/65R16C 107/105T")
    res = analogs.find_analogs("rezina", o, "zimnyaya", 8950, 4, session=object())
    assert calls[0].startswith("https://rezina.cc/shiny?shirina_shina=205&profil=65&diametr_shina=r16c&")
    assert sorted(p["model"] for p in res.picks) == ["MICHELIN Agilis Alpin", "Nokian Tyres WR C3"]
    txt = texts.client_text(o, "zimnyaya", res.picks)
    assert "зимові шини CONTINENTAL VanContact Winter 205/65R16C 107/105T" in txt
    assert "205/65R16 99" not in txt

    p = analogs.parse_ordered("Зимняя шина GOODYEAR UltraGrip 9+ 205/65R16 95T")
    res2 = analogs.find_analogs("rezina", p, "zimnyaya", 7000, 4, session=object())
    assert res2.picks and not any(x["commercial"] for x in res2.picks)


def test_commercial_falls_back_to_plain_catalog(fake_fetch):
    """Если каталога r16c нет (страница не открылась) — ищем в r16 и берём только C."""
    pages, calls = fake_fetch
    pages["https://rezina.cc/shiny?shirina_shina=205&profil=65&diametr_shina=r16&"] = _c_catalog()  # только r16
    o = analogs.parse_ordered("Зимняя шина CONTINENTAL VanContact Winter 205/65R16C 107/105T")
    res = analogs.find_analogs("rezina", o, "zimnyaya", 8950, 4, session=object())
    assert not res.fetch_failed
    assert any("diametr_shina=r16c&" in c for c in calls) and any("diametr_shina=r16&" in c for c in calls)
    assert sorted(p["model"] for p in res.picks) == ["MICHELIN Agilis Alpin", "Nokian Tyres WR C3"]


# ---------------------------------------------------------------- в диапазоне цен пусто — ближайшие вне бюджета

def _westlake_catalog():
    return next_catalog_html([
        next_product("vsesezonnaya-shina-westlake-sl369-235-70r15-103s", "Всесезонна шина WESTLAKE SL369",
                     "235/70R15 103S", 4195, 0),
        next_product("vsesezonnaya-shina-triangle-tr292-235-70r15-103t", "Всесезонна шина TRIANGLE TR292",
                     "235/70R15 103T", 5194, 4, sku="300101"),
        next_product("vsesezonnaya-shina-kumho-solus-ha31-235-70r15", "Всесезонна шина KUMHO Solus HA31",
                     "235/70R15 103T", 6500, 8, sku="300102"),
        next_product("vsesezonnaya-shina-kumho-solus-ha31-235-70r15-xl", "Всесезонна шина KUMHO Solus HA31",
                     "235/70R15 107T XL", 6700, 8, sku="300103"),  # та же модель — второй раз не берём
        next_product("vsesezonnaya-shina-sailun-atrezzo-235-70r15", "Всесезонна шина SAILUN Atrezzo 4Seasons",
                     "235/70R15 103T", 2500, 10, sku="300104"),
        next_product("vsesezonnaya-shina-cheap-235-70r15", "Всесезонна шина Cheap Brand",
                     "235/70R15 103T", 2000, 2, sku="300105"),  # мало штук
        next_product("vsesezonnaya-shina-bridgestone-rft-235-70r15", "Всесезонна шина BRIDGESTONE Turanza RFT",
                     "235/70R15 103T", 4200, 10, sku="300106"),  # Run Flat — строго нельзя
    ])


def test_pick_nearest_distinct_models_sorted():
    o = analogs.parse_ordered(ORDER)
    offers = [_offer("A", 6000), _offer("A", 6100), _offer("B", 2000), _offer("C", 7000), _offer("D", 9000)]
    picks = analogs.pick_nearest(offers, 4250, o)
    assert [p["price"] for p in picks] == [2000, 6000, 7000]
    assert analogs.pick_analogs(offers, 4250, o) == []


def test_nothing_in_budget_offers_nearest_out_of_range(fake_fetch):
    """Скриншот: WESTLAKE SL369 235/70R15, бюджет 4195 — бот не предложил ничего,
    хотя TRIANGLE TR292 за 5194 (+24%) есть в наличии. Теперь — ближайшие с пометкой «вне бюджета»."""
    pages, _ = fake_fetch
    pages["https://rezina.cc/shiny?shirina_shina=235&profil=70&diametr_shina=r15"] = _westlake_catalog()
    o = analogs.parse_ordered("Всесезонная шина WESTLAKE SL369 235/70R15 103S")
    assert o.season == "vsesezonnaya"
    res = analogs.find_analogs("rezina", o, "vsesezonnaya", 4195, 4, session=object())
    assert res.out_of_range
    assert [p["model"] for p in res.picks] == ["SAILUN Atrezzo 4Seasons", "TRIANGLE TR292", "KUMHO Solus HA31"]
    assert not any(analogs.is_run_flat_offer(p) for p in res.picks)
    summary = texts.manager_summary(o, res)
    assert "аналогов нет" in summary and "ВНЕ бюджета" in summary
    assert "⚠️ вне бюджета (+24%)" in summary and "⚠️ вне бюджета (−40%)" in summary
    txt = texts.client_text(o, "vsesezonnaya", res.picks)
    assert "всесезонні шини WESTLAKE SL369 235/70R15 103S" in txt
    assert "TRIANGLE TR292 235/70R15 103T — 5 194 грн/шт" in txt


def test_nothing_in_budget_fallback_can_be_disabled(fake_fetch, monkeypatch):
    pages, _ = fake_fetch
    pages["https://rezina.cc/shiny?shirina_shina=235&profil=70&diametr_shina=r15"] = _westlake_catalog()
    monkeypatch.setattr(analogs, "FALLBACK_NEAREST", False)
    o = analogs.parse_ordered("Всесезонная шина WESTLAKE SL369 235/70R15 103S")
    res = analogs.find_analogs("rezina", o, "vsesezonnaya", 4195, 4, session=object())
    assert res.picks == [] and not res.out_of_range
