# -*- coding: utf-8 -*-
"""
Автоскан FunPay по расписанию (для GitHub Actions). ВЕРСИЯ 3 — «честные пакеты».
Скрипт снимает лоты разделов, разделяет пакеты по точному лейблу
(«250+25» и «275» — РАЗНЫЕ товары, не складывать), сверяет только рабочие
позиции из WATCHLIST (закупочные цены FZR вшиты) и шлёт в Telegram вердикт:
мин рынка → рекомендуемое поле → маржа по лучшей закупке (FZR/RSC).

СЕКРЕТЫ: токены берутся из переменных окружения TG_TOKEN, TG_CHAT,
RSC_API_TOKEN — никогда не вписываются в код.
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
# НАСТРОЙКИ — МЕНЯЙ ЗДЕСЬ
# ================================================================

# Курс пересчёта: FunPay для зарубежного IP отдаёт цены в USD.
# Контрольная калибровка: лот "250+25 RU" = 461,91 RUB = 5,73 USD -> 80,6.
FUNPAY_USD_RATE = 80.6

# RSC (ReSellCodes): цены в USD списываются балансом USDT -> рубли по курсу.
RSC_USD_RATE = 86.05
RSC_API_TOKEN = os.environ.get("RSC_API_TOKEN", "")
RSC_BASE = "https://resell.codes/api/v1"

# ================================================================
# WATCHLIST — закупки FZR на 21.12 (цены сняты живым запросом каталога).
# Ключ: (раздел, ЛЕЙБЛ пакета, регион, способ) -> закупка ₽.
# Лейбл — точное написание пакета из FunPay-лота: "250+25" или "275".
# Это разные товары: 250+25 = First Top-Up Bonus (новичковый), 275 = обычное пополнение.
# ВНИМАНИЕ (FZR, note): пакеты 156+16, 625+81, 3099+589 НЕ выдаются
# RU-аккаунтам — их продаём только покупателям с Global-сервером.
# ================================================================
WATCHLIST = {
    # MLBB: «250+25» и «275» на FunPay — один стандартный пакет (250+25 бонус).
    # FZR: RU-категория «275 Diamonds» $4,69; GL-категория «250+25 First Top-Up
    # Bonus» $3,80 (на 19% дешевле, но выдать RU-аккаунту — только после теста).
    # ВНИМАНИЕ (FZR note): 156+16, 625+81, 3099+589 НЕ выдаются RU-аккаунтам.
    ("MLBB алмазы", "275", "RU/CIS", "*"): 403.52,
    ("MLBB алмазы", "565", "RU/CIS", "*"): 811.27,
    ("MLBB алмазы", "1155", "RU/CIS", "*"): 1627.89,
    ("MLBB алмазы", "250+25", "RU/CIS", "*"): 327.16,   # GL-закупка, подтвердить тестом
    ("MLBB алмазы", "625+81", "Global", "*"): 821.87,
    ("MLBB алмазы", "3099+589", "Global", "*"): 4107.74,
    ("MLBB алмазы", "Weekly", "RU/CIS", "*"): 160.90,
    ("MLBB алмазы", "Twilight", "Global", "*"): 698.65,
    # Roblox: FZR Roblox (RU)/(Global), цены сняты 21.12 19:50
    ("Roblox Робуксы", "50", "Global", "*"): 47.40,
    ("Roblox Робуксы", "1500", "RU/CIS", "*"): 1280.55,
    ("Roblox Робуксы", "3625", "RU/CIS", "*"): 2960.99,
    ("Roblox Робуксы", "2000", "RU/CIS", "*"): 1611.66,
    ("Roblox Робуксы", "1000", "Global", "*"): 799.40,
    ("Roblox Робуксы", "500", "Global", "*"): 410.50,
    # Free Fire: FZR CIS/EU, топап по Player ID, цены сняты 21.12 19:50
    ("Free Fire алмазы", "110", "RU/CIS", "*"): 66.72,
    ("Free Fire алмазы", "6160", "RU/CIS", "*"): 3381.02,
    ("Free Fire алмазы", "25", "EU", "*"): 21.64,
    ("Free Fire алмазы", "2420", "EU", "*"): 1683.48,
    ("Free Fire алмазы", "Weekly", "RU/CIS", "*"): 133.46,
    # Marvel Rivals: топап по Player ID
    ("Marvel Rivals", "100", "*", "*"): 67.13,
    ("Marvel Rivals", "1000", "*", "*"): 672.91,
    # Once Human: топап по User ID + Server Region + Server
    ("Once Human", "62", "*", "*"): 80.71,
    ("Once Human", "ShiningStar", "*", "*"): 77.45,
    # Genshin: Welkin (по логину HoYoverse + UID)
    ("Genshin Луна", "Welkin", "OTHER", "ID"): 344.83,
    # PUBG: пополнение по ID
    ("PUBG UC", "60", "OTHER", "ID"): 68.80,
}

# Разделы для скана: (название, url). Roblox — раздел валюты (chips),
# остальные — лотовые разделы.
SECTIONS = [
    ("MLBB алмазы", "https://funpay.com/lots/948/"),
    ("PUBG UC", "https://funpay.com/lots/1013/"),
    ("Genshin Луна", "https://funpay.com/lots/3491/"),
    ("Roblox Робуксы", "https://funpay.com/lots/1264/"),
    ("Free Fire алмазы", "https://funpay.com/lots/998/"),
    ("Marvel Rivals", "https://funpay.com/lots/3051/"),
    ("Once Human", "https://funpay.com/lots/3373/"),
]

# RSC-цены для сравнения (если есть RSC_API_TOKEN): как искать оффер.
RSC_LOOKUPS = [
    {"key": ("PUBG UC", "60", "OTHER", "ID"), "family": "top-ups",
     "query": "pubg", "match": r"^60[_ \+\d]?uc|^60\s*uc", "region_hint": None},
    {"key": ("Genshin Луна", "Welkin", "OTHER", "ID"), "family": "top-ups",
     "query": "genshin", "match": r"welkin|moon", "region_hint": None},
    {"key": ("MLBB алмазы", "275", "RU/CIS", "*"), "family": "top-ups",
     "query": "mobile legends", "match": r"^275[_ ]diamonds|^275\s+\+", "region_hint": "ru"},
    {"key": ("MLBB алмазы", "565", "RU/CIS", "*"), "family": "top-ups",
     "query": "mobile legends", "match": r"^565[_ ]diamonds|^565\s+\+", "region_hint": "ru"},
    {"key": ("MLBB алмазы", "250+25", "RU/CIS", "*"), "family": "top-ups",
     "query": "mobile legends", "match": r"250.{0,4}25.{0,20}bonus|^250[_ ]25[_ ]diamonds", "region_hint": "global"},
    {"key": ("MLBB алмазы", "625+81", "Global", "ID"), "family": "top-ups",
     "query": "mobile legends", "match": r"625.{0,4}81", "region_hint": "global"},
    {"key": ("MLBB алмазы", "3099+589", "Global", "ID"), "family": "top-ups",
     "query": "mobile legends", "match": r"3099", "region_hint": "global"},
    {"key": ("MLBB алмазы", "Weekly", "RU/CIS", "*"), "family": "top-ups",
     "query": "mobile legends", "match": r"weekly_pass|weekly pass", "region_hint": "ru"},
    {"key": ("Roblox Робуксы", "50", "Global", "*"), "family": "gift-cards",
     "query": "roblox", "match": r"^50[_ ]robux|^50 robux", "region_hint": "global"},
    {"key": ("Roblox Робуксы", "1500", "RU/CIS", "*"), "family": "gift-cards",
     "query": "roblox", "match": r"^1500[_ ]robux|^1500 robux", "region_hint": "ru"},
]

# Пороги цветовых меток (процент маржи от закупки)
GREEN = 25.0    # >=25% — жирная жила
YELLOW = 10.0   # 10-25% — рабочая
# ниже 10% — белая, ниже точки входа — красная

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
PAUSE_SECONDS = 6
RETRIES = 3
REQUEST_TIMEOUT = 30

TG_TOKEN = os.environ.get("TG_TOKEN", "")
TG_CHAT = os.environ.get("TG_CHAT", "")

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


def rsc_get(path):
    req = urllib.request.Request(
        RSC_BASE + path,
        headers={"Authorization": "Bearer " + RSC_API_TOKEN,
                 "User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def rsc_lookup_prices():
    """Возвращает {(watchlist_key): (цена_руб, имя_категории)} или пусто, если нет ключа."""
    if not RSC_API_TOKEN:
        print("[RSC] RSC_API_TOKEN не задан — RSC-цены пропускаем.")
        return {}
    result = {}
    for item in RSC_LOOKUPS:
        try:
            fam = item["family"]
            q = urllib.parse.quote(item["query"])
            cats = rsc_get(f"/{fam}/categories?q={q}").get("data", [])
            if item.get("region_hint"):
                hint = item["region_hint"].lower()
                cats = [c for c in cats if hint in (c.get("category_id", "") + " "
                                                     + c.get("name", "")).lower()]
            found = None
            for cat in cats[:4]:
                cid = cat.get("category_id")
                if not cid:
                    continue
                offers = rsc_get(f"/{fam}/categories/{cid}/offers").get("offers", [])
                rx = re.compile(item["match"], re.IGNORECASE)
                for off in offers:
                    text = str(off.get("offer_id", "")) + " " + str(off.get("name", ""))
                    if rx.search(text):
                        usd = float(off.get("price_usd", "0"))
                        found = (usd * RSC_USD_RATE, cat.get("name", cid))
                        break
                if found:
                    break
            if found:
                result[item["key"]] = found
            else:
                print(f"[RSC] оффер не найден: {item['key']}")
        except Exception as e:
            print(f"[RSC] запрос не прошёл для {item['key']}: {e}")
        time.sleep(2)
    return result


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
    """Точный лейбл пакета: 'A+B' для бонус-пакетов, 'N' для обычных,
    'Welkin'/'Weekly'/'Twilight' для подписок. Номиналы не складываем."""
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
    # Fallback: номинал во второй части деск (например «Другое количество, 50 робуксов, Россия»)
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


def build_watchlist_report(all_rows, rsc_prices):
    """Только рабочие позиции с готовым вердиктом; закупка = лучшая из FZR/RSC."""
    lines = []
    for section, url in SECTIONS:
        rows = [r for r in all_rows if r["section"] == section]
        hits = []
        for (sec, pkg, region, method), buy_fzr in WATCHLIST.items():
            if sec != section:
                continue
            match = next((r for r in rows
                          if r["package"] == pkg and (r["region"] == region or region == "*")
                          and (r["method"] == method or method == "*")), None)
            rsc = rsc_prices.get((sec, pkg, region, method))
            buy = min(buy_fzr, rsc[0]) if rsc else buy_fzr
            src = "RSC" if rsc and rsc[0] < buy_fzr else "FZR"
            hits.append((pkg, region, method, buy_fzr, rsc, src, match))
        if not hits:
            continue
        sec_lines = [f"\n<b>{section}</b>"]
        for pkg, region, method, buy_fzr, rsc, src, match in hits:
            buy = min(buy_fzr, rsc[0]) if rsc else buy_fzr
            entry = round(buy / 0.97, 2)
            if rsc:
                buy_info = f"закуп FZR {fmt_num(buy_fzr)} / RSC {fmt_num(rsc[0])} ({src})"
            else:
                buy_info = f"закуп FZR {fmt_num(buy_fzr)}"
            if match is None:
                sec_lines.append(
                    f"⚪ {pkg} {region}: рынок пуст — поле свободно, "
                    f"точка входа {fmt_num(entry)} · {buy_info}")
                continue
            mn = match["min_rub"]
            if mn < entry - 0.01:
                sec_lines.append(
                    f"🔴 {pkg} {region}: мин {fmt_num(mn)} НИЖЕ точки входа "
                    f"{fmt_num(entry)} — не входить · {buy_info}")
                continue
            pole = round(max(entry, mn - 0.5), 2)
            margin = pole * 0.97 - buy
            pct = margin / buy * 100
            if pct >= GREEN:
                mark = "🟢"
            elif pct >= YELLOW:
                mark = "🟡"
            else:
                mark = "⚪"
            sec_lines.append(
                f"{mark} {pkg} {region}: мин {fmt_num(mn)} → поле {fmt_num(pole)} "
                f"→ <b>+{fmt_num(margin)} ₽ ({pct:+.0f}%)</b> · {buy_info}"
                f" · лотов {match['lots']}")
        lines.extend(sec_lines)
    if not lines:
        return None
    text = ("<b>FunPay сводка</b> · курс FunPay " + str(FUNPAY_USD_RATE)
            + " · курс RSC " + str(RSC_USD_RATE) + "\n"
            "🟢 жила ≥25% · 🟡 10–25% · ⚪ тонко · 🔴 не входить\n"
            "<i>250+25 — новичковый бонус, 275 — обычное пополнение. Это разные товары.</i>\n")
    return text + "\n".join(lines)


def send_telegram(text):
    if not TG_TOKEN or not TG_CHAT:
        print("\n[Telegram] переменные не заданы — печать в лог.")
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
                result = __import__("json").loads(resp.read())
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
        print("Ничего не собрано — возможно, FunPay отдал чек-страницу.")
        send_telegram("⚠️ Скан FunPay не сработал: разделы вернули пусто/капчу.")
        return

    rsc_prices = rsc_lookup_prices()
    report = build_watchlist_report(all_rows, rsc_prices)
    print("\n" + "=" * 70)
    print("СВОДКА ПО WATCHLIST (рубли; RSC-ключ: "
          + ("есть" if RSC_API_TOKEN else "НЕТ") + ")")
    print("=" * 70)
    print(report if report else "(ни одна позиция не найдена — проверь WATCHLIST)")

    if report:
        report += "\n\n<i>Мин — сигнал. Перед закупкой смотри лот глазами.</i>"
        send_telegram(report)


if __name__ == "__main__":
    main()
