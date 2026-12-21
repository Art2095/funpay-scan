# -*- coding: utf-8 -*-
"""
Автоскан FunPay по расписанию (для GitHub Actions). ВЕРСИЯ 2 — «понятная сводка».
Скрипт снимает лоты разделов, сверяет только РАБОЧИЕ номиналы из WATCHLIST
(вшиты закупочные цены FZR) и шлёт в Telegram готовый вердикт:
мин рынка → рекомендуемое поле → маржа в рублях и процентах.

СЕКРЕТЫ: токен бота и chat_id берутся из переменных окружения
TG_TOKEN и TG_CHAT — никогда не вписываются в код.
"""

import os
import re
import time
import urllib.request
import urllib.parse
import json
from html.parser import HTMLParser
from statistics import median

# ================================================================
# НАСТРОЙКИ — МЕНЯЙ ЗДЕСЬ
# ================================================================

# Курс пересчёта: FunPay для зарубежного IP отдаёт цены в USD.
# Контрольная калибровка: лот "250+25 RU" = 461,91 RUB = 5,73 USD -> 80,6.
FUNPAY_USD_RATE = 80.6

# RSC (ReSellCodes): цены в USD списываются балансом USDT -> рубли считаем
# по рабочему курсу пользователя. Правь при изменении курса.
RSC_USD_RATE = 86.05
RSC_API_TOKEN = os.environ.get("RSC_API_TOKEN", "")
RSC_BASE = "https://resell.codes/api/v1"

# RSC-закупки для позиций WATCHLIST: по какому семейству API и как искать оффер.
# "match" — regex по offer_id/card_id ИЛИ названию (без учёта регистра).
# "region_hint" — фильтр категорий по подстроке (ru/global); None — все.
RSC_LOOKUPS = [
    {"key": ("PUBG UC", 60, "OTHER", "ID"), "family": "top-ups",
     "query": "pubg", "match": r"^60[_ \\+]?uc|^60\\s*uc", "region_hint": None},
    {"key": ("Genshin Луна", 30, "OTHER", "ID"), "family": "top-ups",
     "query": "genshin", "match": r"welkin|moon", "region_hint": None},
    {"key": ("MLBB алмазы", 275, "RU", "ID"), "family": "top-ups",
     "query": "mobile legends", "match": r"^275[_ ]diamonds|^275 \\+? ?", "region_hint": "ru"},
    {"key": ("MLBB алмазы", 565, "RU", "ID"), "family": "top-ups",
     "query": "mobile legends", "match": r"^565[_ ]diamonds|^565 \\+? ?", "region_hint": "ru"},
    {"key": ("MLBB алмазы", 706, "Global", "ID"), "family": "top-ups",
     "query": "mobile legends", "match": r"625.{0,4}81", "region_hint": "global"},
    {"key": ("MLBB алмазы", 172, "RU", "ID"), "family": "top-ups",
     "query": "mobile legends", "match": r"156.{0,4}16", "region_hint": "ru"},
    {"key": ("MLBB алмазы", 3688, "Global", "ID"), "family": "top-ups",
     "query": "mobile legends", "match": r"3099", "region_hint": "global"},
]

# Разделы для скана: (название, url)
SECTIONS = [
    ("MLBB алмазы", "https://funpay.com/lots/948/"),
    ("PUBG UC", "https://funpay.com/lots/1013/"),
    ("Genshin Луна", "https://funpay.com/lots/3491/"),
]

# ================================================================
# СПИСОК РАБОЧИХ ПОЗИЦИЙ — ТО, ЧТО ПОПАДАЁТ В СВОДКУ
# Ключ: (раздел, номинал, регион, способ) -> закупка ₽ из FZR.
# Добавляешь новую позицию = добавляешь одну строку сюда.
# Номинал = сумма пакета (156+16 -> 172; 250+25 -> 275).
# ================================================================
WATCHLIST = {
    ("MLBB алмазы", 172, "RU", "ID"): 175.50,
    ("MLBB алмазы", 275, "RU", "ID"): 319.20,
    ("MLBB алмазы", 565, "RU", "ID"): 640.20,
    ("MLBB алмазы", 706, "Global", "ID"): 701.30,
    ("MLBB алмазы", 3688, "Global", "ID"): 3507.00,
    ("Genshin Луна", 30, "OTHER", "ID"): 344.83,      # Welkin (30 дней)
    ("PUBG UC", 60, "OTHER", "ID"): 68.80,
}

# Пороги цветовых меток (процент маржи от закупки)
GREEN = 25.0    # >=25% — жирная жила
YELLOW = 10.0   # 10-25% — рабочая
# ниже 10% — красная, ниже точки входа — пропуск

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


def extract_nominal(desc):
    if not desc:
        return None
    head = desc.split(",")[0]
    head = re.sub(r"\d+\s*/\s*\d+", " ", head)
    m = re.search(r"(\d+)\s*\+\s*(\d+)", head)
    if m:
        return int(m.group(1)) + int(m.group(2))
    m = re.search(r"(\d[\d\u00a0\u202f ]{0,7})\s*[\u0430-\u044fA-Za-z]", head)
    if m:
        num = m.group(1).replace("\u00a0", "").replace("\u202f", "").replace(" ", "")
        if num.isdigit():
            return int(num)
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
    parts = [p.strip() for p in desc.split(",")]
    for p in parts:
        if p in {"RU", "Global", "CIS", "EU", "Turkey", "Прочее"}:
            return p
    for p in parts:
        if p in {"РФ", "РОССИЯ", "Россия"}:
            return "RU"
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
        price, currency = parse_price(lot["price"])
        rub = to_rub(price, currency)
        nom = extract_nominal(lot["desc"])
        region = extract_region(lot["desc"])
        method = extract_method(lot["desc"])
        if rub is None or nom is None or region == "EXOTIC":
            continue
        key = (nom, region, method)
        g = groups.setdefault(key, {"prices": [], "auto": 0})
        g["prices"].append(rub)
        if lot["auto"]:
            g["auto"] += 1
    rows = []
    for (nom, region, method), g in groups.items():
        if len(g["prices"]) < 2:
            continue
        rows.append({
            "section": name, "nominal": nom, "region": region, "method": method,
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
        for (sec, nom, region, method), buy_fzr in WATCHLIST.items():
            if sec != section:
                continue
            match = next((r for r in rows
                          if r["nominal"] == nom and r["region"] == region
                          and r["method"] == method), None)
            rsc = rsc_prices.get((sec, nom, region, method))
            buy = min(buy_fzr, rsc[0]) if rsc else buy_fzr
            src = "FZR" if buy == buy_fzr and (not rsc or buy_fzr <= rsc[0]) else "RSC"
            hits.append((nom, region, method, buy_fzr, rsc, src, match))
        if not hits:
            continue
        sec_lines = [f"\n<b>{section}</b>"]
        for nom, region, method, buy_fzr, rsc, src, match in hits:
            buy = min(buy_fzr, rsc[0]) if rsc else buy_fzr
            entry = round(buy / 0.97, 2)
            if rsc:
                buy_info = f"закуп FZR {fmt_num(buy_fzr)} / RSC {fmt_num(rsc[0])} ({src})"
            else:
                buy_info = f"закуп FZR {fmt_num(buy_fzr)}"
            if match is None:
                sec_lines.append(
                    f"⚪ {nom} {region}: рынок пуст — поле свободно, "
                    f"точка входа {fmt_num(entry)} · {buy_info}")
                continue
            mn = match["min_rub"]
            if mn < entry - 0.01:
                sec_lines.append(
                    f"🔴 {nom} {region}: мин {fmt_num(mn)} НИЖЕ точки входа "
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
                f"{mark} {nom} {region}: мин {fmt_num(mn)} → поле {fmt_num(pole)} "
                f"→ <b>+{fmt_num(margin)} ₽ ({pct:+.0f}%)</b> · {buy_info}"
                f" · лотов {match['lots']}")
        lines.extend(sec_lines)
    if not lines:
        return None
    text = ("<b>FunPay сводка</b> · курс FunPay " + str(FUNPAY_USD_RATE)
            + " · курс RSC " + str(RSC_USD_RATE) + "\n"
            "🟢 жила ≥25% · 🟡 10–25% · ⚪ тонко · 🔴 не входить\n")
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
