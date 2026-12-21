# -*- coding: utf-8 -*-
"""
Автоскан FunPay по расписанию (для GitHub Actions).
Снимает лоты заданных разделов, группирует по (номинал, регион, способ),
пересчитывает долларовые цены в рубли и шлёт сводку в Telegram.

СЕКРЕТЫ: токен бота и chat_id берутся из переменных окружения
TG_TOKEN и TG_CHAT — никогда не вписываются в код.
"""

import os
import re
import time
import urllib.request
import urllib.parse
from html.parser import HTMLParser
from statistics import median

# ================================================================
# НАСТРОЙКИ — МЕНЯЙ ЗДЕСЬ
# ================================================================

# Курс пересчёта: FunPay для зарубежного IP отдаёт цены в USD.
# Контрольная калибровка: лот "250+25 RU" = 461,91 RUB = 5,73 USD -> 80,6.
# Проверяй раз в неделю на одном живом лоте и правь число при необходимости.
FUNPAY_USD_RATE = 80.6

# Разделы для скана: (название, url). Слаги разделов у FunPay стабильны.
SECTIONS = [
    ("MLBB алмазы", "https://funpay.com/lots/948/"),
    ("PUBG UC", "https://funpay.com/lots/1013/"),
    ("Genshin Луна", "https://funpay.com/lots/3491/"),
]

# Точные токены регионов, которые FunPay проставляет в описании лота
REGION_TOKENS = {"RU", "Global", "CIS", "EU", "Turkey", "Прочее"}

# Минимум лотов в группе, чтобы попадать в сводку (борьба с мусором)
MIN_LOTS = 3

# Регионы в сводке: только наши рабочие. Экзотика отфильтровывается отдельно.
REGIONS_SHOWN = {"RU", "Global", "CIS", "EU", "Turkey"}

# Экзотика, которую всегда выкидываем (по правилам проекта)
EXOTIC_WORDS = [
    "индонез", "indonesia", "бразил", "brazil", "вьетнам", "vietnam",
    "малайз", "malaysia", "сингапур", "singapore", "египет", "egypt",
    "пакистан", "pakistan", "таиланд", "thailand", "филипп", "philipp",
]

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
PAUSE_SECONDS = 6          # пауза между разделами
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


VOID_TAGS = {"br", "img", "hr", "meta", "link", "input", "source"}


class LotParser(HTMLParser):
    """Вытаскивает лоты <a class="tc-item">: desc, price, data-auto."""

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
    """('461,91 ₽' | '5,73 $') -> (461.91, 'RUB') или (5.73, 'USD')."""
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
        return value * FUNPAY_USD_RATE * 1.07  # грубая оценка, обновляй при необходимости
    return None


def extract_nominal(desc):
    """Номинал берём только из НАЧАЛА описания (до первой запятой),
    предварительно выкинув паттерны '24/7' и т.п."""
    if not desc:
        return None
    head = desc.split(",")[0]
    head = re.sub(r"\d+\s*/\s*\d+", " ", head)          # 24/7 -> мусор
    m = re.search(r"(\d+)\s*\+\s*(\d+)", head)          # N+M -> сумма
    if m:
        return int(m.group(1)) + int(m.group(2))
    m = re.search(r"(\d[\d\u00a0\u202f ]{0,7})\s*[\u0430-\u044fA-Za-z]", head)
    if m:                                                # первое число перед буквой
        num = m.group(1).replace("\u00a0", "").replace("\u202f", "").replace(" ", "")
        if num.isdigit():
            return int(num)
    return None


def extract_region(desc):
    """Регион — по точным токенам между запятыми (FunPay сам их проставляет)."""
    low = desc.lower()
    if any(w in low for w in EXOTIC_WORDS):
        return "EXOTIC"
    parts = [p.strip() for p in desc.split(",")]
    for p in parts:
        if p in REGION_TOKENS:
            return p
    for p in parts:
        if p in {"РФ", "РОССИЯ", "Россия", "RU", "ru"}:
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
    skipped = 0
    for lot in p.lots:
        price, currency = parse_price(lot["price"])
        rub = to_rub(price, currency)
        nom = extract_nominal(lot["desc"])
        region = extract_region(lot["desc"])
        method = extract_method(lot["desc"])
        if rub is None or nom is None:
            skipped += 1
            continue
        key = (nom, region, method)
        g = groups.setdefault(key, {"prices": [], "auto": 0, "currency": currency})
        g["prices"].append(rub)
        if lot["auto"]:
            g["auto"] += 1
    rows = []
    for (nom, region, method), g in groups.items():
        if len(g["prices"]) < MIN_LOTS:
            continue
        if region == "EXOTIC":
            continue
        rows.append({
            "section": name,
            "nominal": nom,
            "region": region,
            "method": method,
            "lots": len(g["prices"]),
            "auto": g["auto"],
            "min_rub": round(min(g["prices"]), 2),
            "median_rub": round(median(g["prices"]), 2),
            "currency_seen": g["currency"],
        })
    rows.sort(key=lambda r: r["nominal"])
    print(f"  лотов: {len(p.lots)}, групп: {len(rows)}, пропущено: {skipped}")
    return rows


def format_report(all_rows):
    lines = []
    cur_section = None
    for r in all_rows:
        if r["section"] != cur_section:
            cur_section = r["section"]
            lines.append(f"\n<b>{cur_section}</b>")
        lines.append(
            f"{r['nominal']} · {r['region']}/{r['method']} · "
            f"мин {r['min_rub']:.2f} · мед {r['median_rub']:.2f} · "
            f"лотов {r['lots']} · авто {r['auto']}"
        )
    text = "\n".join(lines)
    text = f"<b>FunPay скан</b> (курс USD→RUB {FUNPAY_USD_RATE})\n{text}"
    return text


def send_telegram(text):
    """Режёт текст на куски до 4000 символов и шлёт. HTML parse_mode."""
    if not TG_TOKEN or not TG_CHAT:
        print("\n[Telegram] переменные TG_TOKEN/TG_CHAT не заданы — печать в лог.")
        return
    chunks = []
    while text:
        chunks.append(text[:4000])
        text = text[4000:]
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
        print("Ничего не собрано — возможно, FunPay отдал чек-страницу.")
        return

    print("\n" + "=" * 90)
    print(f"ИТОГ (рубли; если у источника USD — пересчитано по {FUNPAY_USD_RATE})")
    print("=" * 90)
    for r in all_rows:
        print(f"{r['section']:<15} | {r['nominal']:>6} | {r['region']:<7} | {r['method']:<4} "
              f"| мин {r['min_rub']:>9.2f} | мед {r['median_rub']:>9.2f} "
              f"| лотов {r['lots']:>3} | авто {r['auto']}")

    send_telegram(format_report(all_rows))


if __name__ == "__main__":
    main()
