"""Моки страниц площадок: каталог Next.js (RSC), каталог старого движка (data-ga), страницы товаров."""
import json


def next_product(slug, model, size_name, price, quantity, status="ACTIVE", sku="100001", price_old=None, label=None,
                 spikes=None):
    params = [{"id": 1, "name": size_name.split()[0]}, {"id": 2, "name": size_name}]
    if spikes:  # значение параметра «Шипи»: "Шип" / "Під шип" / "Без шипів"
        params.append({"id": 3, "name": spikes})
    return {
        "urlRelative": slug,
        "parameterValues": params,
        "productModel": {"id": 7, "name": model},
        "sku": sku,
        "stock": {"price": price, "priceOld": price_old or price + 300, "quantity": quantity,
                  "status": status, "label": {"id": 9, "name": label} if label else None,
                  "warehouse": {"id": 3, "city": "Київ"}},
    }


def next_catalog_html(products):
    """Страница Next.js: товары в self.__next_f.push([1,"..."]) с экранированными кавычками."""
    payload = json.dumps({"products": products}, ensure_ascii=False, separators=(",", ":"))
    js_str = json.dumps(payload, ensure_ascii=False)  # экранирует " -> \"
    return ("<html><head><title>Шини</title></head><body><div id='root'></div>"
            "<script>/cdn-cgi/challenge-platform/scripts/jsd/main.js</script>"
            f"<script>self.__next_f.push([1,{js_str}])</script>"
            "</body></html>") + " " * 70000


def dg_card(href, name, price, stock_html=""):
    ga = json.dumps({"name": name, "price": str(price)}, ensure_ascii=False).replace("'", "&#39;")
    return (f"<div class='product-card'><a href='{href}' data-ga='{ga}'>{name}</a>"
            f"<div class='product-price'>{price:,} грн</div>{stock_html}"
            f"<button>Купить</button></div>").replace(",", " ")


def dg_catalog_html(cards):
    return ("<html><body><header><a href='/cart'>Корзина</a></header><div class='catalog'>"
            + "".join(cards) + "</div></body></html>")


def product_page_html(title, body):
    return (f"<html><body><header>Каталог <a>Купить шины</a> Нет в наличии? Звоните</header>"
            f"<main><h1>{title}</h1><div class='info'>{body}</div></main>"
            f"<section class='related'>Похожие: Нет в наличии</section></body></html>")
