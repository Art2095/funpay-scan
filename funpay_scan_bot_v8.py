# -*- coding: utf-8 -*-
"""
Автоскан FunPay по расписанию (GitHub Actions). ВЕРСИЯ 8 — дашборд.

Что нового относительно v7:
  - Курс закупки USDT владельца = 85 (среднее).
  - Единый формат по каждой позиции: ЗАКУПКА -> ПОЛЕ -> ПОКУПАТЕЛЬ -> МАРЖА
    (маржа чистыми: после комиссии FunPal 3%).
  - Разбивка по регионам: Россия (RU/CIS) / Европа (EU) / Global.
  - Цвета: >=25% green, 10-25% yellow, <10% white, ниже точки входа red,
    рынок пуст/нет данных gray.
  - Автогенерация веб-дашборда: docs/index.html + docs/data.json.
    Публикуется на GitHub Pages Actions-ом (см. workflow scan.yml).
    Кнопка "Обновить" ведёт на Actions (перезапуск скана).
  - Telegram-сводка сохранена (v7-совместимость).

СЕКРЕТЫ: только из переменных окружения TG_TOKEN, TG_CHAT, FZR_API_TOKEN.
  ЗАКУПКИ: живые цены FZR по API (ключ из секретов), fallback - вшитый WATCHLIST.
"""

import os
import re
import time
import urllib.request
import urllib.parse
import json
import unicodedata
from html.parser import HTMLParser
from statistics import median

# ================================================================
# НАСТРОЙКИ - МЕНЯЙ ЗДЕСЬ
# ================================================================

# Курс пересчёта: FunPay для зарубежного IP отдаёт цены в USD.
# Контрольная калибровка: лот "250+25 RU" = 461,91 RUB = 5,73 USD -> 80,6.
FUNPAY_USD_RATE = 80.6

# Курс, по которому ты закупаешь USDT (Bybit -> FZR). v8: СРЕДНЕЕ 85.
MY_USD_RATE = 85.0

# Наценка FunPal в разделе подарочных карт: покупатель видит поле x1,1711,
# продавцу падает поле x0,97 (комиссия 3% учтена в формуле маржи).
KARTA_RATE = 1.1711
FUNPAL_COMMISSION = 0.03  # 3% комиссии FunPal с продавца

# FZR (FazerCards): живые закупочные цены по API. Ключ хранится в секретах,
# НЕ в коде и НЕ в репо. Цена закупки = price_usd x MY_USD_RATE.
FZR_API_TOKEN = os.environ.get("FZR_API_TOKEN", "")
FZR_BASE = "https://api.fzr.cards/api/v2"

# ================================================================
# WATCHLIST - закупки FZR (цены сняты живым запросом каталога 21.12).
# Ключ: (раздел, ЛЕЙБЛ пакета, регион, способ) -> закупка.
# В USDT - Roblox (FZR считает в USDT), в рублях - остальные.
# ВНИМАНИЕ (FZR note): пакеты 156+16, 625+81, 3099+589 НЕ выдаются
# RU-аккаунтам - только Global-сервер покупателя.
# ================================================================
WATCHLIST = {
    ("MLBB алмазы", "275", "RU/CIS", "*"): 403.52,
    ("MLBB алмазы", "565", "RU/CIS", "*"): 811.27,
    ("MLBB алмазы", "1155", "RU/CIS", "*"): 1627.89,
    ("MLBB алмазы", "250+25", "RU/CIS", "*"): 327.16,
    ("MLBB алмазы", "625+81", "Global", "*"): 821.87,
    ("MLBB алмазы", "3099+589", "Global", "*"): 4107.74,
    ("MLBB алмазы", "Weekly", "RU/CIS", "*"): 160.90,
    ("MLBB алмазы", "Twilight", "Global", "*"): 698.65,
    ("Roblox Робуксы", "50", "Global", "*"): 0.5508,
    ("Roblox Робуксы", "1500", "RU/CIS", "*"): 14.883,
    ("Roblox Робуксы", "3625", "RU/CIS", "*"): 34.410,
    ("Roblox Робуксы", "2000", "RU/CIS", "*"): 18.730,
    ("Roblox Робуксы", "1000", "Global", "*"): 9.290,
    ("Roblox Робуксы", "500", "Global", "*"): 4.770,
    ("Free Fire алмазы", "110", "RU/CIS", "*"): 66.72,
    ("Free Fire алмазы", "6160", "RU/CIS", "*"): 3381.02,
    ("Free Fire алмазы", "25", "EU", "*"): 21.64,
    ("Free Fire алмазы", "2420", "EU", "*"): 1683.48,
    ("Free Fire алмазы", "Weekly", "RU/CIS", "*"): 133.46,
    ("Marvel Rivals", "100", "*", "*"): 67.13,
    ("Marvel Rivals", "1000", "*", "*"): 672.91,
    ("Once Human", "62", "*", "*"): 80.71,
    ("Once Human", "ShiningStar", "*", "*"): 77.45,
    ("Genshin Луна", "Welkin", "OTHER", "ID"): 344.83,
    ("PUBG UC", "60", "OTHER", "ID"): 68.80,
}

# Разделы для скана
SECTIONS = [
    ("MLBB алмазы", "https://funpay.com/lots/948/"),
    ("PUBG UC", "https://funpay.com/lots/1013/"),
    ("Genshin Луна", "https://funpay.com/lots/3491/"),
    ("Roblox Робуксы", "https://funpay.com/lots/1264/"),
    ("Free Fire алмазы", "https://funpay.com/lots/998/"),
    ("Marvel Rivals", "https://funpay.com/lots/3051/"),
    ("Once Human", "https://funpay.com/lots/3373/"),
]

# Маппинг позиций WATCHLIST на каталог FZR API: (family, category_id, offer_id).
# Проверено живым прогоном 25.12.2026.
FZR_MAP = {
    ("Roblox Робуксы", "50", "Global", "*"): ("giftcards", "roblox_global", "50_robux"),
    ("Roblox Робуксы", "500", "Global", "*"): ("giftcards", "roblox_global", "500_robux"),
    ("Roblox Робуксы", "1000", "Global", "*"): ("giftcards", "roblox_global", "1000_robux"),
    ("Roblox Робуксы", "1500", "RU/CIS", "*"): ("giftcards", "roblox_ru", "1500_robux"),
    ("Roblox Робуксы", "2000", "RU/CIS", "*"): ("giftcards", "roblox_ru", "2000_robux"),
    ("Roblox Робуксы", "3625", "RU/CIS", "*"): ("giftcards", "roblox_ru", "3625_robux"),
    ("MLBB алмазы", "275", "RU/CIS", "*"): ("topups", "mobile_legends_ru", "275_diamonds"),
    ("MLBB алмазы", "565", "RU/CIS", "*"): ("topups", "mobile_legends_ru", "565_diamonds"),
    ("MLBB алмазы", "1155", "RU/CIS", "*"): ("topups", "mobile_legends_ru", "1155_diamonds"),
    ("MLBB алмазы", "Weekly", "RU/CIS", "*"): ("topups", "mobile_legends_ru", "weekly_pass"),
    ("MLBB алмазы", "250+25", "RU/CIS", "*"): ("topups", "mobile_legends_global", "250_25_diamonds_first_top_up_bonus"),
    ("MLBB алмазы", "625+81", "Global", "*"): ("topups", "mobile_legends_global", "625_81_diamonds"),
    ("MLBB алмазы", "3099+589", "Global", "*"): ("topups", "mobile_legends_global", "3099_589_diamonds"),
    ("MLBB алмазы", "Twilight", "Global", "*"): ("topups", "mobile_legends_global", "twilight_pass"),
    ("Free Fire алмазы", "110", "RU/CIS", "*"): ("topups", "free_fire_cis", "110_diamonds"),
    ("Free Fire алмазы", "6160", "RU/CIS", "*"): ("topups", "free_fire_cis", "6160_diamonds"),
    ("Free Fire алмазы", "Weekly", "RU/CIS", "*"): ("topups", "free_fire_cis", "weekly_membership"),
    ("Free Fire алмазы", "25", "EU", "*"): ("topups", "free_fire_eu", "25_diamonds"),
    ("Free Fire алмазы", "2420", "EU", "*"): ("topups", "free_fire_eu", "2420_diamonds"),
    ("Marvel Rivals", "100", "*", "*"): ("topups", "marvel_rivals", "100_lattices"),
    ("Marvel Rivals", "1000", "*", "*"): ("topups", "marvel_rivals", "1000_lattices"),
    ("Once Human", "62", "*", "*"): ("topups", "once_human", "62_crystgin"),
    ("Once Human", "ShiningStar", "*", "*"): ("topups", "once_human", "shining_new_star_selection_gift_pack"),
    ("Genshin Луна", "Welkin", "OTHER", "ID"): ("topups", "genshin_impact_login", "blessing_of_the_welkin_moon"),
    ("PUBG UC", "60", "OTHER", "ID"): ("topups", "pubg_mobile_auto", "60_uc"),
}

# Пороги цветовых меток (процент маржи от закупки)
GREEN = 25.0    # >=25% - жирная жила
YELLOW = 10.0   # 10-25% - рабочая
# ниже 10% - белая, ниже точки входа - красная

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
PAUSE_SECONDS = 6
RETRIES = 3
REQUEST_TIMEOUT = 30

TG_TOKEN = os.environ.get("TG_TOKEN", "")
TG_CHAT = os.environ.get("TG_CHAT", "")
GITHUB_REPOSITORY = os.environ.get("GITHUB_REPOSITORY", "Art2095/funpay-scan")

# ================================================================


def http_get(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
        "Connection": "close",
    })
    last_err = None
    for attempt in range(1, RETRIES + 1):
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                return resp.read().decode("utf-8", errors="replace")
        except Exception as e:
            last_err = e
            print(f"  ! Попытка {attempt}/{RETRIES}: {e}")
            if attempt < RETRIES:
                time.sleep(4)
    raise RuntimeError(f"Не удалось загрузить {url}: {last_err}")


def fzr_api(path):
    req = urllib.request.Request(
        FZR_BASE + path,
        headers={"X-API-Key": FZR_API_TOKEN, "User-Agent": USER_AGENT})
    last_err = None
    for attempt in range(1, RETRIES + 1):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as e:
            last_err = e
            print(f"  [FZR] попытка {attempt}/{RETRIES}: {path} -> {e}")
            if attempt < RETRIES:
                time.sleep(4)
    print(f"  [FZR] запрос не прошёл: {path}: {last_err}")
    return None


def fzr_lookup_prices():
    """Живые закупочные цены FZR. Возвращает {key: buy_руб}
    (buy уже пересчитан в рубли по MY_USD_RATE)."""
    if not FZR_API_TOKEN:
        print("[FZR] FZR_API_TOKEN не задан - закупки из вшитого WATCHLIST.")
        return {}
    cats = sorted(set(cat for fam, cat, off in FZR_MAP.values()))
    offers_by_cat = {}
    for cat_id in cats:
        fam, sub = next((f, ("cards" if f == "giftcards" else "offers"))
                        for f, c, o in FZR_MAP.values() if c == cat_id)
        # giftcards: /giftcards/cards (поле card_id); topups: /topups/offers (offer_id)
        raw = fzr_api(f"/{fam}/{sub}?category_id={cat_id}")
        key_field = "card_id" if fam == "giftcards" else "offer_id"
        if raw and raw.get("ok"):
            offers_by_cat[cat_id] = {o.get(key_field): o
                                     for o in (raw.get("offers") or [])}
        else:
            offers_by_cat[cat_id] = {}
        time.sleep(1.5)
    prices = {}
    for key, (fam, cat_id, offer_id) in FZR_MAP.items():
        off = offers_by_cat.get(cat_id, {}).get(offer_id)
        if off and off.get("price_usd"):
            prices[key] = round(float(off["price_usd"]) * MY_USD_RATE, 2)
    print(f"[FZR] живых закупочных цен: {len(prices)}/{len(FZR_MAP)}")
    return prices


VOID_TAGS = {"br", "img", "hr", "meta", "link", "input", "source"}


class LotParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lots = []
        self.current = None
        self.stack = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = set((a.get("class") or "").split())
        if tag == "a" and "tc-item" in cls:
            if self.current is not None:
                self.lots.append(self.current)
            self.current = {"auto": a.get("data-auto") == "1", "desc": "", "price": ""}
            self.stack = [(tag, cls)]
            return
        if self.current is not None and tag not in VOID_TAGS:
            self.stack.append((tag, cls))

    def handle_endtag(self, tag):
        if self.current is None:
            return
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break
        if not self.stack:
            self.lots.append(self.current)
            self.current = None

    def handle_data(self, data):
        if self.current is None:
            return
        for _, cls in self.stack:
            if "tc-desc-text" in cls:
                self.current["desc"] += data
                return
            if "tc-price" in cls:
                self.current["price"] += data
                return


def parse_price(raw):
    if not raw:
        return None, "UNKNOWN"
    raw = raw.replace("\u00a0", "").replace("\u202f", "")
    if "₽" in raw:
        currency = "RUB"
    elif "$" in raw:
        currency = "USD"
    elif "€" in raw:
        currency = "EUR"
    else:
        currency = "UNKNOWN"
    s = raw.replace(",", ".").replace(" ", "")
    s = re.sub(r"[^\d.]", "", s)
    if not s or s == ".":
        return None, currency
    try:
        return float(s), currency
    except ValueError:
        return None, currency


def to_rub(value, currency):
    if value is None:
        return None
    if currency == "RUB":
        return value
    if currency == "USD":
        return value * FUNPAY_USD_RATE
    if currency == "EUR":
        return value * FUNPAY_USD_RATE * 1.07
    return None


def extract_package(desc):
    if not desc:
        return None
    head = desc.split(",")[0]
    low = desc.lower()
    if "welkin" in low or "луна" in low:
        return "Welkin"
    if "shining" in low and ("star" in low or "звез" in low):
        return "ShiningStar"
    if "twilight" in low:
        return "Twilight"
    if re.search(r"weekly|недельн", low):
        if "lite" in low:
            return "WeeklyLite"
        return "Weekly"
    head = re.sub(r"\d+\s*/\s*\d+", " ", head)
    m = re.search(r"(\d+)\s*\+\s*(\d+)", head)
    if m:
        return f"{int(m.group(1))}+{int(m.group(2))}"
    m = re.search(r"(\d+)\s*(?:💎|алмаз|diamond|камен|украс)", head, re.IGNORECASE)
    if m:
        return m.group(1)
    m = re.search(r"(\d[\d\u00a0\u202f ]{0,7})\s*[\u0430-\u044fA-Za-z]", head)
    if m:
        num = m.group(1).replace("\u00a0", "").replace("\u202f", "").replace(" ", "")
        if num.isdigit():
            return num
    m = re.search(r"(\d+)\s*(?:робукс|robux|алмаз|diamond|💎|латти|lattice|кристал)", low,
                  re.IGNORECASE)
    if m:
        return m.group(1)
    return None


EXOTIC_WORDS = [
    "индонез", "indonesia", "бразил", "brazil", "вьетнам", "vietnam",
    "малайз", "malaysia", "сингапур", "singapore", "египет", "egypt",
    "пакистан", "pakistan", "таиланд", "thailand", "филипп", "philipp",
]

# Короткие метки регионов для дашборда
REGION_LABEL = {"RU/CIS": "Россия", "EU": "Европа", "Global": "Global",
                "OTHER": "—", "Turkey": "Турция", "KZ": "Казахстан"}


def extract_region(desc):
    low = desc.lower()
    if any(w in low for w in EXOTIC_WORDS):
        return "EXOTIC"
    if re.search(r"\b(EU|европ)", low, re.IGNORECASE):
        return "EU"
    if re.search(r"\b(CIS|СНГ|RU|РФ|Россия|российск)", low, re.IGNORECASE):
        return "RU/CIS"
    if re.search(r"\b(Global|Глобал|весь мир|америк|США|Другие страны)", low, re.IGNORECASE):
        return "Global"
    if re.search(r"\b(Turkey|Турция)", low, re.IGNORECASE):
        return "Turkey"
    if re.search(r"\b(KZ|Казахстан)", low, re.IGNORECASE):
        return "KZ"
    return "OTHER"


def extract_method(desc):
    return "ID" if re.search(r"по\s*id", desc, re.IGNORECASE) else "CODE"


def scan_section(name, url):
    print(f"\n=== {name} ({url}) ===")
    html_text = http_get(url)
    p = LotParser()
    p.feed(html_text)
    groups = {}
    for lot in p.lots:
        desc = unicodedata.normalize("NFKC", lot["desc"])
        price, currency = parse_price(lot["price"])
        rub = to_rub(price, currency)
        pkg = extract_package(desc)
        region = extract_region(desc)
        method = extract_method(desc)
        if rub is None or pkg is None or region == "EXOTIC":
            continue
        key = (pkg, region, method)
        g = groups.setdefault(key, {"prices": [], "auto": 0})
        g["prices"].append(rub)
        if lot["auto"]:
            g["auto"] += 1
    rows = []
    for (pkg, region, method), g in groups.items():
        if len(g["prices"]) < 2:
            continue
        rows.append({
            "section": name, "package": pkg, "region": region, "method": method,
            "lots": len(g["prices"]), "auto": g["auto"],
            "min_rub": round(min(g["prices"]), 2),
            "median_rub": round(median(g["prices"]), 2),
        })
    print(f"  лотов: {len(p.lots)}, групп: {len(rows)}")
    return rows


def fmt_num(x):
    return f"{x:,.2f}".replace(",", " ").replace(".", ",")


def status_of(margin, buy, market_found):
    """Цвет позиции: green/yellow/white/red/gray."""
    if not market_found:
        return "gray"
    if margin < 0:
        return "red"
    pct = margin / buy * 100 if buy else 0
    if pct >= GREEN:
        return "green"
    if pct >= YELLOW:
        return "yellow"
    return "white"


STATUS_MARK = {"green": "🟢", "yellow": "🟡", "white": "⚪", "red": "🔴", "gray": "⚫"}


def make_result(section, package, region, method, buy, buy_src, min_rub, lots, auto,
                kartarate=False):
    """Считает точку входа/поле/покупателя/маржу и складывает карточку позиции."""
    entry = round(buy / (1 - FUNPAL_COMMISSION), 2)  # минимальное поле: закупка/0,97
    if min_rub is None:
        return {"section": section, "package": package, "region": region,
                "method": method, "buy": round(buy, 2), "buy_src": buy_src,
                "entry": entry, "pole": None, "buyer": None, "margin": None,
                "pct": None, "status": "gray", "min_rub": None,
                "lots": lots, "auto": auto}
    if kartarate:
        pole = round(max(entry, min_rub / KARTA_RATE - 0.05), 2)
        buyer = round(pole * KARTA_RATE, 2)
    else:
        pole = round(max(entry, min_rub - 0.5), 2)
        buyer = pole
    margin = round(pole * (1 - FUNPAL_COMMISSION) - buy, 2)
    pct = round(margin / buy * 100, 1) if buy else None
    st = status_of(margin, buy, True)
    return {"section": section, "package": package, "region": region,
            "method": method, "buy": round(buy, 2), "buy_src": buy_src,
            "entry": entry, "pole": pole, "buyer": buyer, "margin": margin,
            "pct": pct, "status": st, "min_rub": min_rub, "lots": lots, "auto": auto}


def build_results(all_rows, fzr_prices):
    """Единый список карточек по всем позициям WATCHLIST (включая Roblox 50R
    по регионам). Закупка - живая из FZR API, fallback - вшитая. Результат
    идёт и в Telegram, и в дашборд."""
    results = []
    # --- Roblox 50R: главный товар, разбивка по регионам ---
    key50 = ("Roblox Робуксы", "50", "Global", "*")
    buy_usdt = WATCHLIST[key50]
    live50 = fzr_prices.get(key50)
    buy50 = live50 if live50 else round(buy_usdt * MY_USD_RATE, 2)
    src50 = "FZR API" if live50 else "FZR ручн."
    for reg in ["RU/CIS", "EU", "Global"]:
        rows = [r for r in all_rows if r["section"] == "Roblox Робуксы"
                and r["package"] == "50" and r["region"] == reg]
        mn = min(r["min_rub"] for r in rows) if rows else None
        lots = sum(r["lots"] for r in rows) if rows else 0
        buy, src = buy50, src50
        results.append(make_result("Roblox Робуксы", "50", reg, "*", buy, src,
                                   mn, lots, 0, kartarate=True))
    # --- Остальные позиции WATCHLIST ---
    for section, url in SECTIONS:
        rows = [r for r in all_rows if r["section"] == section]
        for (sec, pkg, region, method), buy_fzr in WATCHLIST.items():
            if sec != section or (sec == "Roblox Робуксы" and pkg == "50"):
                continue
            if sec == "Roblox Робуксы":
                buy_fzr = round(buy_fzr * MY_USD_RATE, 2)
            match = next((r for r in rows
                          if r["package"] == pkg and (r["region"] == region or region == "*")
                          and (r["method"] == method or method == "*")), None)
            live = fzr_prices.get((sec, pkg, region, method))
            buy = live if live else buy_fzr
            src = "FZR API" if live else "FZR ручн."
            mn = match["min_rub"] if match else None
            lots = match["lots"] if match else 0
            auto = match["auto"] if match else 0
            # в разделе карт цена рынка - покупательская: переводим в поле
            if sec == "Roblox Робуксы" and mn is not None:
                mn = round(mn / KARTA_RATE, 2)
            results.append(make_result(sec, pkg, region, method, buy, src,
                                       mn, lots, auto))
    return results


def build_tg_report(results):
    lines = [f"<b>FunPay сводка</b> · закупка USDT {MY_USD_RATE} ₽ · цены FZR — живые (API)",
             "🟢 жила ≥25% · 🟡 10–25% · ⚪ тонко · 🔴 не входить · ⚫ рынок пуст",
             ""]
    cur = None
    for r in results:
        if r["section"] != cur:
            cur = r["section"]
            lines.append(f"<b>{cur}</b>")
        mark = STATUS_MARK[r["status"]]
        pkg = r["package"]
        reg = REGION_LABEL.get(r["region"], r["region"])
        buy_info = f"закуп {fmt_num(r['buy'])} ₽ ({r['buy_src']})"
        if r["status"] == "gray":
            lines.append(f"{mark} {pkg} {reg}: рынок пуст - поле свободно, "
                         f"точка входа {fmt_num(r['entry'])} ₽ · {buy_info}")
            continue
        lines.append(
            f"{mark} {pkg} {reg}: закуп {fmt_num(r['buy'])} → поле "
            f"{fmt_num(r['pole'])} → покупатель {fmt_num(r['buyer'])} → "
            f"<b>+{fmt_num(r['margin'])} ₽ ({r['pct']:+.0f}%)</b>"
            f" · лотов {r['lots']}")
    return "\n".join(lines)


# ================================================================
# ДАШБОРД (docs/index.html + docs/data.json)
# ================================================================

def esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def build_dashboard(results):
    import datetime
    now = datetime.datetime.utcnow().strftime("%d.%m.%Y %H:%M UTC")
    actions_url = f"https://github.com/{GITHUB_REPOSITORY}/actions"
    roblox = [r for r in results if r["section"] == "Roblox Робуксы"
              and r["package"] == "50"]
    rest = [r for r in results if not (r["section"] == "Roblox Робуксы"
                                       and r["package"] == "50")]

    def roblox_card(r):
        st = r["status"]
        if st == "gray":
            body = (f"Рынок пуст - поле свободно.<br>Точка входа: "
                    f"<b>{fmt_num(r['entry'])} ₽</b>")
            badge = "нет данных"
        else:
            body = (f"Мин рынка: <b>{fmt_num(r['min_rub'])} ₽</b> (покупатель)<br>"
                    f"Поле: <b>{fmt_num(r['pole'])} ₽</b><br>"
                    f"Покупатель: <b>{fmt_num(r['buyer'])} ₽</b><br>"
                    f"Маржа: <b>{fmt_num(r['margin'])} ₽ ({r['pct']:+.1f}%)</b>")
            badge = ("+" + fmt_num(r["pct"]) + "%") if r["pct"] is not None else ""
        return (f'<div class="card card-{st}"><div class="card-head">'
                f'{esc(REGION_LABEL.get(r["region"], r["region"]))} '
                f'<span class="badge b-{st}">{STATUS_MARK[st]} {esc(badge)}</span>'
                f'</div><div class="card-body">{body}</div>'
                f'<div class="card-foot">закупка {fmt_num(r["buy"])} ₽ ({r["buy_src"]}) · лотов {r["lots"]}</div></div>')

    def row(r):
        st = r["status"]
        gray = st == "gray"
        cells = [
            f"<td><b>{esc(r['package'])}</b></td>",
            f"<td>{esc(REGION_LABEL.get(r['region'], r['region']))}</td>",
            f"<td class='num'>{fmt_num(r['buy'])} <span class='dim'>{r['buy_src']}</span></td>",
            f"<td class='num'>{fmt_num(r['entry'])}</td>",
            f"<td class='num'>{fmt_num(r['pole']) if r['pole'] is not None else '—'}</td>",
            f"<td class='num'>{fmt_num(r['buyer']) if r['buyer'] is not None else '—'}</td>",
            f"<td class='num'><b>{fmt_num(r['margin']) if r['margin'] is not None else '—'}</b></td>",
            f"<td class='num'>{(str(r['pct']).replace('.', ',') + '%') if r['pct'] is not None else '—'}</td>",
            f"<td><span class='badge b-{st}'>{STATUS_MARK[st]} "
            f"{esc('рынок пуст') if gray else esc(('+ ' + fmt_num(r['pct']) + '%') if r['pct'] is not None else '')}</span></td>",
            f"<td class='num dim'>{r['lots']}</td>",
        ]
        return "<tr class='r-" + st + "'>" + "".join(cells) + "</tr>"

    data = {"updated": now, "usdt_rate": MY_USD_RATE,
            "funpay_usd_rate": FUNPAY_USD_RATE, "results": results}
    data_json = json.dumps(data, ensure_ascii=False)

    html = """<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ZapShop - сканер FunPay</title>
<style>
:root {
  --bg:#0f1420; --card:#171e2e; --line:#243050; --text:#e6ebf5; --dim:#8b96b3;
  --green:#22c55e; --yellow:#eab308; --white:#9aa6c0; --red:#ef4444; --gray:#4b5568;
}
* { box-sizing:border-box; }
body { margin:0; background:var(--bg); color:var(--text);
  font-family:-apple-system,'Segoe UI',Roboto,Arial,sans-serif; }
.wrap { max-width:1180px; margin:0 auto; padding:24px 16px 60px; }
header { display:flex; align-items:center; gap:14px; flex-wrap:wrap; margin-bottom:8px; }
h1 { font-size:22px; margin:0; }
.sub { color:var(--dim); font-size:13px; margin-bottom:14px; }
.btn { background:#2f6fed; color:#fff; border:0; border-radius:10px;
  padding:9px 16px; font-size:14px; text-decoration:none; display:inline-block; }
.btn:hover { background:#3f7ef8; }
.legend { color:var(--dim); font-size:12.5px; margin:10px 0 22px; line-height:1.7; }
.legend b { color:var(--text); }
h2 { font-size:17px; margin:26px 0 10px; }
.cards { display:grid; grid-template-columns:repeat(auto-fit,minmax(230px,1fr)); gap:12px; }
.card { background:var(--card); border:1px solid var(--line); border-radius:14px; padding:14px 16px; }
.card-head { font-weight:700; margin-bottom:8px; display:flex; justify-content:space-between; align-items:center; gap:8px; }
.card-body { font-size:14px; line-height:1.55; }
.card-foot { color:var(--dim); font-size:12px; margin-top:10px; border-top:1px solid var(--line); padding-top:8px; }
.badge { border-radius:999px; padding:3px 10px; font-size:12px; font-weight:600; white-space:nowrap; }
.b-green { background:rgba(34,197,94,.16); color:var(--green); }
.b-yellow { background:rgba(234,179,8,.16); color:var(--yellow); }
.b-white { background:rgba(154,166,192,.14); color:var(--white); }
.b-red { background:rgba(239,68,68,.16); color:var(--red); }
.b-gray { background:rgba(75,85,104,.25); color:var(--gray); }
.card-green { border-color:rgba(34,197,94,.45); }
.card-yellow { border-color:rgba(234,179,8,.45); }
.card-red { border-color:rgba(239,68,68,.5); }
.filters { display:flex; gap:8px; flex-wrap:wrap; margin-bottom:12px; }
.filters button { background:var(--card); color:var(--dim); border:1px solid var(--line);
  border-radius:999px; padding:6px 14px; font-size:13px; cursor:pointer; }
.filters button.on { background:#2f6fed; color:#fff; border-color:#2f6fed; }
.tbl-wrap { background:var(--card); border:1px solid var(--line); border-radius:14px; overflow:auto; }
table { border-collapse:collapse; width:100%; min-width:900px; font-size:13.5px; }
th { text-align:left; color:var(--dim); font-weight:600; padding:10px 12px;
  border-bottom:1px solid var(--line); white-space:nowrap; cursor:pointer; user-select:none; }
th.num, td.num { text-align:right; white-space:nowrap; }
td { padding:9px 12px; border-bottom:1px solid rgba(36,48,80,.55); }
tr.r-green td:nth-child(8) { color:var(--green); }
tr.r-yellow td:nth-child(8) { color:var(--yellow); }
tr.r-red td:nth-child(8) { color:var(--red); }
.dim { color:var(--dim); font-size:12px; }
footer { color:var(--dim); font-size:12.5px; margin-top:26px; line-height:1.6; }
</style></head><body><div class="wrap">
<header>
  <h1>⚡ ZapShop - сканер FunPay</h1>
  <a class="btn" href="__ACTIONS_URL__" target="_blank">🔄 Обновить</a>
</header>
<div class="sub">Обновлено: <b>__NOW__</b> · закупка USDT <b>__RATE__ ₽</b> (среднее) ·
FunPay USD-курс <b>__FPRATE__</b> · закупка: FZR (живые цены API)</div>
<div class="legend"><b>🟢</b> жила ≥25% · <b>🟡</b> рабочая 10–25% · <b>⚪</b> тонко &lt;10% ·
<b>🔴</b> мин рынка ниже точки входа - не входить · <b>⚫</b> рынок пуст/нет данных.
Маржа чистыми - после комиссии FunPal 3%.</div>
<h2>🎮 Roblox 50R - главный товар</h2>
<div class="cards">__CARDS__</div>
<h2>📋 Все ниши</h2>
<div class="filters">
  <button class="on" data-f="all">Все</button>
  <button data-f="Россия">Россия</button>
  <button data-f="Европа">Европа</button>
  <button data-f="Global">Global</button>
  <button data-f="green">Только 🟢</button>
</div>
<div class="tbl-wrap"><table id="tbl">
<thead><tr>
  <th>Товар</th><th>Регион</th><th class="num">Закупка ₽</th>
  <th class="num">Точка входа</th><th class="num">Поле ₽ (ввод)</th>
  <th class="num">Покупатель ₽</th><th class="num">Маржа ₽</th>
  <th class="num">Маржа %</th><th>Статус</th><th class="num">Лотов</th>
</tr></thead>
<tbody>
__ROWS__
</tbody></table></div>
<footer>Мин - сигнал, а не гарантия. Перед закупкой смотри лот глазами.<br>
Обновление: GitHub Actions запускает скан каждые 2 часа и публикует эту страницу ·
кнопка «Обновить» запускает внеплановый скан (Run workflow).</footer>
<script>
const buttons=document.querySelectorAll('.filters button');
buttons.forEach(b=>b.addEventListener('click',()=>{
  buttons.forEach(x=>x.classList.remove('on')); b.classList.add('on');
  const f=b.dataset.f;
  document.querySelectorAll('#tbl tbody tr').forEach(tr=>{
    const ok=f==='all'?true:(f==='green'?tr.classList.contains('r-green')
      :tr.children[1].textContent===f);
    tr.style.display=ok?'':'none';
  });
}));
document.querySelectorAll('#tbl th').forEach((th,i)=>{
  th.addEventListener('click',()=>{
    const tb=document.querySelector('#tbl tbody');
    const rows=[...tb.querySelectorAll('tr')];
    const dir=th.dataset.d==='1'?-1:1; th.dataset.d=th.dataset.d==='1'?'':'1';
    const num=i>=2&&i<=9;
    rows.sort((a,b)=>{
      const x=a.children[i].textContent.trim().replace(/\\s/g,'').replace(',','.').replace('+','');
      const y=b.children[i].textContent.trim().replace(/\\s/g,'').replace(',','.').replace('+','');
      const nx=parseFloat(x),ny=parseFloat(y);
      if(num&&!isNaN(nx)&&!isNaN(ny))return(nx-ny)*dir;
      return x.localeCompare(y,'ru')*dir;
    });
    rows.forEach(r=>tb.appendChild(r));
  });
});
</script>
</div></body></html>"""
    html = (html.replace("__ACTIONS_URL__", esc(actions_url))
                .replace("__NOW__", now)
                .replace("__RATE__", str(MY_USD_RATE))
                .replace("__FPRATE__", str(FUNPAY_USD_RATE))
                .replace("__CARDS__", "".join(roblox_card(r) for r in roblox))
                .replace("__ROWS__", "".join(row(r) for r in rest)))
    return html, data_json


def send_telegram(text):
    if not TG_TOKEN or not TG_CHAT:
        print("\n[Telegram] переменные не заданы - печать в лог.")
        return
    chunks = []
    while text:
        chunks.append(text[:3800])
        text = text[3800:]
    for chunk in chunks:
        data = urllib.parse.urlencode({
            "chat_id": TG_CHAT,
            "text": chunk,
            "parse_mode": "HTML",
            "disable_web_page_preview": "true",
        }).encode()
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage", data=data)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                result = json.loads(resp.read())
                if not result.get("ok"):
                    print(f"[Telegram] ошибка: {result}")
        except Exception as e:
            print(f"[Telegram] не отправлено: {e}")


def main():
    all_rows = []
    for i, (name, url) in enumerate(SECTIONS):
        try:
            all_rows.extend(scan_section(name, url))
        except Exception as e:
            print(f"  !! Раздел пропущен: {e}")
        if i < len(SECTIONS) - 1:
            time.sleep(PAUSE_SECONDS)

    if not all_rows:
        print("Ничего не собрано - возможно, FunPay отдал чек-страницу.")
        send_telegram("⚠️ Скан FunPay не сработал: разделы вернули пусто/капчу.")
        return

    fzr_prices = fzr_lookup_prices()
    results = build_results(all_rows, fzr_prices)
    report = build_tg_report(results)

    print("\n" + "=" * 70)
    print(f"СВОДКА ПО WATCHLIST (закупка USDT {MY_USD_RATE} ₽ · "
          f"FZR API: живых цен {len(fzr_prices)}/{len(FZR_MAP)})")
    print("=" * 70)
    print(report if report else "(ни одна позиция не найдена - проверь WATCHLIST)")

    if report:
        report += "\n\n<i>Мин - сигнал. Перед закупкой смотри лот глазами.</i>"
        send_telegram(report)

    try:
        os.makedirs("docs", exist_ok=True)
        html, data_json = build_dashboard(results)
        with open("docs/index.html", "w", encoding="utf-8") as f:
            f.write(html)
        with open("docs/data.json", "w", encoding="utf-8") as f:
            f.write(data_json)
        print(f"\n[Дашборд] docs/index.html записан ({len(html)} байт)")
    except Exception as e:
        print(f"[Дашборд] не собрался: {e}")


if __name__ == "__main__":
    main()
