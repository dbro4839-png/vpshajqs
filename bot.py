"""
cr'66 — Telegram-бот для выдачи подписок Happ.
Без внешних библиотек: нужен только Python 3.10+.

Структура папки:
    bot.py
    images/menu.jpg      — картинка главного меню
    images/payment.jpg   — картинка оплаты и тарифов
    images/cabinet.png   — картинка кабинета, ключа и устройств

Запуск (Windows, cmd, каждая команда отдельной строкой):
    set BOT_TOKEN=ваш_токен
    python bot.py

Необязательные переменные:
    SUPPORT_USERNAME  ник поддержки без @ (по умолчанию mahed_p2p)
    DEMO_MODE         1 — подписка выдаётся без оплаты (для проверки), 0 — оплата не подключена
    BUTTON_COLORS     1 — цветные кнопки, 0 — обычные
    SELLER_NAME       ваши данные для документов: ФИО или название ИП / самозанятого
    SELLER_INN        ИНН
    SELLER_EMAIL      email для связи
    XUI_URL           адрес панели 3x-ui
    XUI_TOKEN         API-токен панели (Настройки → Безопасность → API Token)
    SUB_BASE_URL      адрес подписки без последней части (см. инструкцию)
    XUI_INBOUND_ID    номера входящих подключений через запятую, например 1,2,3 (по умолчанию — как у вашего клиента)
    XUI_INSECURE      1 — не проверять сертификат панели (только если панель иначе не открывается)
"""

import html
import json
import math
import os
import secrets
import sqlite3
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone

BRAND = "cr'66"

BOT_TOKEN = os.environ["BOT_TOKEN"]
SUPPORT_USERNAME = os.getenv("SUPPORT_USERNAME", "mahed_p2p")
DEMO_MODE = os.getenv("DEMO_MODE", "1") == "1"
BUTTON_COLORS = os.getenv("BUTTON_COLORS", "1") == "1"

SELLER_NAME = os.getenv("SELLER_NAME", "").strip()
SELLER_INN = os.getenv("SELLER_INN", "").strip()
SELLER_EMAIL = os.getenv("SELLER_EMAIL", "").strip()

XUI_URL = os.getenv("XUI_URL", "").strip().rstrip("/")
XUI_TOKEN = os.getenv("XUI_TOKEN", "").strip()
XUI_INBOUND_ID = os.getenv("XUI_INBOUND_ID", "").strip()
XUI_INSECURE = os.getenv("XUI_INSECURE", "0") == "1"
SUB_BASE_URL = os.getenv("SUB_BASE_URL", "").strip().rstrip("/")

API = f"https://api.telegram.org/bot{BOT_TOKEN}"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

IMAGES = {
    "menu": "images/menu.jpg",
    "payment": "images/payment.jpg",
    "cabinet": "images/cabinet.png",
}

MSK = timezone(timedelta(hours=3))
MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля",
          "августа", "сентября", "октября", "ноября", "декабря"]

# Тарифы: число устройств, трафик и цены за 1, 3, 6 и 12 месяцев (в рублях).
# "traffic_gb": 0 — безлимит, любое другое число — ГБ в месяц (например, 500).
# Чтобы поменять цену, измените число в строке "prices".
TARIFFS = {
    "basic":   {"name": "Базовый",  "devices": 1, "traffic_gb": 0, "icon": "👤",
                "prices": {1: 99,  3: 239, 6: 419,  12: 649}},
    "comfort": {"name": "Комфорт",  "devices": 3, "traffic_gb": 0, "icon": "👥",
                "prices": {1: 189, 3: 459, 6: 809,  12: 1249}},
    "family":  {"name": "Семейный", "devices": 5, "traffic_gb": 0, "icon": "👨‍👩‍👧‍👦",
                "prices": {1: 279, 3: 679, 6: 1199, 12: 1849}},
}

# Сроки: сколько дней даёт подписка и подпись на кнопке.
PERIODS = {
    1:  {"days": 30,  "label": "1 месяц"},
    3:  {"days": 90,  "label": "3 месяца"},
    6:  {"days": 180, "label": "6 месяцев"},
    12: {"days": 365, "label": "12 месяцев"},
}


def plan_price(key, months):
    """Цена тарифа за выбранный срок, в рублях."""
    return TARIFFS[key]["prices"][months]


def traffic_text(tariff):
    """Объём трафика тарифа для показа клиенту."""
    gb = tariff.get("traffic_gb", 0)
    return "безлимит" if not gb else f"{gb} ГБ в месяц"


def month_price(key, months):
    """Сколько выходит в месяц при покупке на этот срок."""
    return round(plan_price(key, months) / months)


# ───────────────────────── База ─────────────────────────

db = sqlite3.connect(os.path.join(BASE_DIR, "cr66.db"))
db.executescript("""
CREATE TABLE IF NOT EXISTS subs (
    user_id INTEGER PRIMARY KEY, tariff TEXT, expires INTEGER, url TEXT);
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER, ts INTEGER, tariff TEXT, amount INTEGER, note TEXT);
CREATE TABLE IF NOT EXISTS files (key TEXT PRIMARY KEY, file_id TEXT);
""")
db.commit()


def get_sub(user_id):
    row = db.execute(
        "SELECT tariff, expires, url FROM subs WHERE user_id = ?", (user_id,)
    ).fetchone()
    if not row or row[0] not in TARIFFS:
        return None
    return {"tariff": row[0], "expires": row[1], "url": row[2]}


def save_sub(user_id, tariff, expires, url):
    db.execute("INSERT OR REPLACE INTO subs VALUES (?, ?, ?, ?)",
               (user_id, tariff, expires, url))
    db.commit()


def add_payment(user_id, tariff, amount, note):
    db.execute(
        "INSERT INTO payments (user_id, ts, tariff, amount, note) VALUES (?, ?, ?, ?, ?)",
        (user_id, int(time.time()), tariff, amount, note))
    db.commit()


def get_payments(user_id, limit=10):
    return db.execute(
        "SELECT ts, tariff, amount, note FROM payments WHERE user_id = ? "
        "ORDER BY id DESC LIMIT ?", (user_id, limit)).fetchall()


# ───────────────────── HTTP ─────────────────────

def request(url, body=None, headers=None, form=False, method=None):
    h = dict(headers or {})
    data = None
    if body is not None:
        if form:
            data = urllib.parse.urlencode(body).encode()
            h["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    with urllib.request.urlopen(req, timeout=70) as resp:
        return json.load(resp)


def tg(method, **params):
    """Запрос к Telegram с повтором при обрывах сети."""
    for attempt in range(4):
        try:
            return request(f"{API}/{method}", params)
        except urllib.error.HTTPError:
            raise
        except Exception:
            if attempt == 3:
                raise
            time.sleep(1.5)


def tg_upload(method, fields, file_field, path):
    """Отправка файла (multipart) без сторонних библиотек."""
    boundary = uuid.uuid4().hex
    mime = "image/png" if path.lower().endswith(".png") else "image/jpeg"
    with open(path, "rb") as f:
        content = f.read()

    parts = []
    for key, value in fields.items():
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'
            .encode("utf-8"))
    parts.append(
        (f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; '
         f'filename="{os.path.basename(path)}"\r\nContent-Type: {mime}\r\n\r\n').encode()
        + content + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    body = b"".join(parts)

    for attempt in range(4):
        try:
            req = urllib.request.Request(
                f"{API}/{method}", data=body,
                headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
            with urllib.request.urlopen(req, timeout=120) as resp:
                return json.load(resp)
        except urllib.error.HTTPError:
            raise
        except Exception:
            if attempt == 3:
                raise
            time.sleep(1.5)


# ───────────────────── Панель 3x-ui (версия 3.x, вход по API-токену) ─────────────────────

BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")

_ctx = ssl.create_default_context()
if XUI_INSECURE:
    _ctx.check_hostname = False
    _ctx.verify_mode = ssl.CERT_NONE
_opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=_ctx))


def xui_call(method, path, body=None):
    """Запрос к API панели с токеном. Возвращает поле obj из ответа."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"{XUI_URL}{path}", data=data, method=method)
    req.add_header("User-Agent", BROWSER_UA)
    req.add_header("Accept", "application/json, text/plain, */*")
    req.add_header("Authorization", f"Bearer {XUI_TOKEN}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with _opener.open(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8", "ignore")[:200].replace("\n", " ")
        raise RuntimeError(f"HTTP {e.code} {e.reason}: {text}") from None
    try:
        result = json.loads(raw)
    except ValueError:
        raise RuntimeError(f"Панель вернула не JSON: {raw[:200]}") from None
    if not result.get("success", False):
        raise RuntimeError(result.get("msg") or "Панель вернула ошибку")
    return result.get("obj")


def xui_inbounds():
    return xui_call("GET", "/panel/api/inbounds/list") or []


def xui_clients():
    """Все клиенты панели в виде простых словарей (email, subId, flow, ...)."""
    items = xui_call("GET", "/panel/api/clients/list") or []
    clients = []
    for item in items:
        if isinstance(item, dict):
            clients.append(item.get("client", item) if isinstance(item.get("client"), dict) else item)
    return clients


def xui_find_client(email):
    return next((c for c in xui_clients() if c.get("email") == email), None)


def xui_template_client(clients):
    """Образец: первый клиент панели, созданный не ботом (например, ваш собственный)."""
    return next((c for c in clients if not str(c.get("email", "")).startswith("cr66_")), None)


def xui_target_inbounds(inbounds, template=None):
    """В какие входящие подключения добавлять новых клиентов.
    1) XUI_INBOUND_ID (можно списком: 1,2,3); 2) как у образца (ваш клиент); 3) все включённые."""
    known = {ib["id"]: ib for ib in inbounds}
    if XUI_INBOUND_ID:
        ids = [int(x) for x in XUI_INBOUND_ID.replace(" ", "").split(",") if x]
        missing = [i for i in ids if i not in known]
        if missing:
            raise RuntimeError(f"Входящее подключение {missing} не найдено")
        return ids
    if template and isinstance(template.get("inboundIds"), list):
        ids = [i for i in template["inboundIds"] if i in known]
        if ids:
            return ids
    ids = [ib["id"] for ib in inbounds
           if ib.get("enable") and ib.get("protocol") in ("vless", "vmess", "trojan")]
    if not ids:
        raise RuntimeError("В панели нет подходящего входящего подключения")
    return ids


def xui_upsert(email, user_id, devices, expires, traffic_gb=0):
    """Создаёт клиента в панели или обновляет срок и лимит устройств. Возвращает subId."""
    expiry_ms = expires * 1000
    safe_email = urllib.parse.quote(email, safe="")
    existing = xui_find_client(email)

    if existing:  # продление / смена тарифа
        xui_call("POST", f"/panel/api/clients/update/{safe_email}",
                 {"totalGB": traffic_gb * 1024 ** 3, "reset": 30 if traffic_gb else 0,
                  "expiryTime": expiry_ms, "enable": True, "limitIp": devices})
        return existing.get("subId") or (xui_find_client(email) or {}).get("subId")

    inbounds = xui_inbounds()
    all_clients = xui_clients()
    template = xui_template_client(all_clients)
    inbound_ids = xui_target_inbounds(inbounds, template)
    protocol = next(ib["protocol"] for ib in inbounds if ib["id"] == inbound_ids[0])

    client = {
        "email": email,
        "limitIp": devices,
        "totalGB": traffic_gb * 1024 ** 3,  # 0 = безлимит
        "reset": 30 if traffic_gb else 0,   # лимит обновляется раз в 30 дней
        "expiryTime": expiry_ms,
        "enable": True,
        "subId": secrets.token_hex(8),
        "comment": f"tg:{user_id}",
    }
    if protocol == "trojan":
        client["password"] = secrets.token_urlsafe(12)
    else:
        client["id"] = str(uuid.uuid4())
        if protocol == "vless":
            flow = (template or {}).get("flow") or next(
                (c.get("flow") for c in all_clients if c.get("flow")), "")
            client["flow"] = flow
    xui_call("POST", "/panel/api/clients/add", {"inboundIds": inbound_ids, "client": client})
    created = xui_find_client(email) or {}
    return created.get("subId") or client["subId"]


def xui_delete(email):
    xui_call("POST", f"/panel/api/clients/del/{urllib.parse.quote(email, safe='')}")


def create_subscription(user_id, expires, devices, traffic_gb=0):
    """Выдаёт (или продлевает) подписку в панели и возвращает ссылку для Happ.
    Без XUI_URL вернёт демо-ссылку, чтобы можно было проверить интерфейс."""
    if not XUI_URL:
        return "https://example.com/sub/DEMO"
    if not XUI_TOKEN or not SUB_BASE_URL:
        raise RuntimeError("Не заданы XUI_TOKEN или SUB_BASE_URL")
    sub_id = xui_upsert(f"cr66_{user_id}", user_id, devices, expires, traffic_gb)
    return f"{SUB_BASE_URL}/{sub_id}"


# ───────────────────── Устройства ─────────────────────

def get_devices(user_id):
    """Список привязанных устройств: [{'id': 'abc', 'title': 'Android · 0cb012'}].
    Лимит устройств задаётся в панели (limitIp) и считает IP-адреса, а список
    устройств 3x-ui не ведёт, поэтому здесь пока пусто."""
    return []


def delete_device(user_id, device_id):
    """Освободить место устройства (пока заглушка)."""
    return None


# ───────────────────── Подписка ─────────────────────

def activate(user_id, key, months=1):
    """Оформляет или продлевает подписку на выбранный срок.
    Тот же тариф — срок прибавляется к текущему. Другой тариф — новый срок
    считается от сегодняшнего дня (остаток старого тарифа не переносится).
    После подключения оплаты вызывайте эту функцию, когда платёж подтверждён."""
    tariff = TARIFFS[key]
    period = PERIODS[months]
    now = int(time.time())
    sub = get_sub(user_id)
    same_tariff = bool(sub) and sub["tariff"] == key
    base = max(now, sub["expires"]) if same_tariff else now
    expires = base + period["days"] * 86400
    url = create_subscription(user_id, expires, tariff["devices"], tariff.get("traffic_gb", 0))
    save_sub(user_id, key, expires, url)
    if DEMO_MODE:
        add_payment(user_id, key, 0, f"{period['label']}, демо без оплаты")
    else:
        add_payment(user_id, key, plan_price(key, months), period["label"])


def short_date(ts):
    return datetime.fromtimestamp(ts, MSK).strftime("%d.%m.%Y")


def long_date(ts):
    d = datetime.fromtimestamp(ts, MSK)
    return f"{d.day} {MONTHS[d.month - 1]} {d.year} года, {d:%H:%M}"


def left_text(ts):
    seconds = ts - int(time.time())
    if seconds <= 0:
        return "срок истёк"
    return f"осталось {math.ceil(seconds / 86400)} д."


# ───────────────────── Кнопки и картинки ─────────────────────

def btn(text, data, style=None):
    b = {"text": text}
    if data.startswith("http"):
        b["url"] = data
    elif data.startswith("copy:"):
        b["copy_text"] = {"text": data[5:]}
    else:
        b["callback_data"] = data
    if style and BUTTON_COLORS:
        b["style"] = style  # success = зелёная, primary = синяя
    return b


def kb(*rows):
    """Строки кнопок: ('Текст', 'данные') или ('Текст', 'данные', 'стиль')."""
    return {"inline_keyboard": [[btn(*item) for item in row] for row in rows]}


SUPPORT_URL = f"https://t.me/{SUPPORT_USERNAME}"


def image_path(name):
    path = os.path.join(BASE_DIR, IMAGES[name])
    return path if os.path.exists(path) else None


def cache_key(name, path):
    return f"{name}:{int(os.path.getmtime(path))}"


def cached_file_id(key):
    row = db.execute("SELECT file_id FROM files WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def remember_file_id(key, result):
    try:
        file_id = result["result"]["photo"][-1]["file_id"]
        db.execute("INSERT OR REPLACE INTO files VALUES (?, ?)", (key, file_id))
        db.commit()
    except (KeyError, IndexError, TypeError):
        pass


def send_screen(chat_id, screen):
    name, caption, markup = screen
    path = image_path(name)
    if not path:
        print(f"Нет картинки {IMAGES[name]} — отправляю без неё")
        return tg("sendMessage", chat_id=chat_id, text=caption,
                  parse_mode="HTML", reply_markup=markup)

    key = cache_key(name, path)
    file_id = cached_file_id(key)
    if file_id:
        return tg("sendPhoto", chat_id=chat_id, photo=file_id, caption=caption,
                  parse_mode="HTML", reply_markup=markup)
    result = tg_upload(
        "sendPhoto",
        {"chat_id": str(chat_id), "caption": caption, "parse_mode": "HTML",
         "reply_markup": json.dumps(markup)},
        "photo", path)
    remember_file_id(key, result)
    return result


def edit_screen(chat_id, message_id, screen):
    name, caption, markup = screen
    path = image_path(name)
    if not path:
        return send_screen(chat_id, screen)

    key = cache_key(name, path)
    file_id = cached_file_id(key)
    try:
        if file_id:
            tg("editMessageMedia", chat_id=chat_id, message_id=message_id,
               media={"type": "photo", "media": file_id,
                      "caption": caption, "parse_mode": "HTML"},
               reply_markup=markup)
        else:
            media = {"type": "photo", "media": "attach://photo",
                     "caption": caption, "parse_mode": "HTML"}
            result = tg_upload(
                "editMessageMedia",
                {"chat_id": str(chat_id), "message_id": str(message_id),
                 "media": json.dumps(media), "reply_markup": json.dumps(markup)},
                "photo", path)
            remember_file_id(key, result)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "ignore")
        if "not modified" in body:
            return
        print("Не удалось изменить сообщение, отправляю новое:", body)
        send_screen(chat_id, screen)


# ───────────────────── Экраны ─────────────────────

def screen_menu():
    return ("menu", "<i>Все разделы — ниже.</i>", kb(
        [("👤 Открыть кабинет", "cab", "success")],
        [("🔄 Продлить подписку", "pay", "primary")],
        [("📋 Инструкции", "help", "primary"),
         ("🔑 Ключ и устройства", "devs", "primary")],
        [("🛟 Поддержка", SUPPORT_URL, "primary"),
         ("📄 Документы", "docs", "primary")],
    ))


def screen_pay(user_id):
    caption = (
        "💳 <b>Оплата</b>\n\n"
        "Выберите действие. Продление идёт по текущему тарифу, "
        "поэтому случайно сменить его не получится.\n\n"
        "<i>Тариф меняется отдельной кнопкой.</i>")
    sub = get_sub(user_id)
    if sub:
        t = TARIFFS[sub["tariff"]]
        rows = [
            [(f"🔄 Продлить · {t['name']} · до {short_date(sub['expires'])}",
              f"plan:{sub['tariff']}", "primary")],
            [(f"🔀 Сменить тариф · {t['name']}", "tariffs", "primary")],
        ]
    else:
        rows = [[("➕ Новая подписка", "tariffs", "primary")]]
    rows.append([("↩️ В главное меню", "menu")])
    return ("payment", caption, kb(*rows))


def screen_tariffs():
    lines = ["💳 <b>Тарифы</b>\n"]
    for t in TARIFFS.values():
        lines.append(f"{t['icon']} <b>{t['name']}</b> — {t['devices']} устр. · {traffic_text(t)} · {t['prices'][1]} ₽/мес")
    rows = [[(f"{t['icon']} {t['name']} · {t['prices'][1]} ₽/мес", f"plan:{key}", "primary")]
            for key, t in TARIFFS.items()]
    rows.append([("↩️ Назад", "pay")])
    return ("payment", "\n".join(lines), kb(*rows))


def screen_period(user_id, key):
    t = TARIFFS[key]
    year = month_price(key, 12)
    caption = (
        "🗓 <b>Выберите срок</b>\n\n"
        f"Тариф: <b>{t['name']}</b> ({t['devices']} устр., трафик: {traffic_text(t)})\n"
        f"За год выходит {year} ₽/мес вместо {t['prices'][1]} ₽.")
    sub = get_sub(user_id)
    if sub and sub["tariff"] != key:
        caption += "\n\n⚠️ При смене тарифа оставшиеся дни прежнего тарифа не переносятся."
    rows = [[(f"{p['label']} · {plan_price(key, m):,} ₽".replace(",", " "),
              f"buy:{key}:{m}", "primary")] for m, p in PERIODS.items()]
    rows.append([("📄 Оферта и условия", "docs")])
    back = "pay" if sub and sub["tariff"] == key else "tariffs"
    rows.append([("↩️ Назад", back)])
    rows.append([("↩️ В главное меню", "menu")])
    return ("payment", caption, kb(*rows))


def screen_pay_stub():
    return ("payment",
            "Приём оплаты скоро появится.\nЧтобы оформить подписку сейчас, напишите в поддержку.",
            kb([("🛟 Поддержка", SUPPORT_URL, "primary")], [("↩️ Назад", "pay")]))


def screen_error():
    return ("payment",
            "Не получилось оформить подписку. Попробуйте позже или напишите в поддержку.",
            kb([("🛟 Поддержка", SUPPORT_URL, "primary")], [("↩️ Назад", "pay")]))


def screen_cabinet(user):
    sub = get_sub(user["id"])
    caption = (f"👑 <b>Профиль:</b>\n"
               f"📝 Имя: {html.escape(user['name'] or '—')}\n"
               f"🆔 {user['id']}\n\n")
    if sub:
        t = TARIFFS[sub["tariff"]]
        used = len(get_devices(user["id"]))
        caption += (
            "🔑 <b>Ваша подписка:</b>\n\n"
            f"🎁 Тариф: {t['name']}\n"
            f"📶 Трафик: {traffic_text(t)}\n"
            f"<code>{sub['url']}</code>\n"
            f"📱 Устройств: {used} из {t['devices']}\n"
            f"⏳ До {long_date(sub['expires'])} (МСК) — {left_text(sub['expires'])}")
    else:
        caption += "У вас пока нет подписки."
    return ("cabinet", caption, kb(
        [("🔄 Продлить подписку", "pay", "success")],
        [("💻 Устройства", "devs", "primary"), ("💳 Платежи", "pays", "primary")],
        [("⚙️ Настройки", "settings", "primary")],
        [("📄 Документы", "docs", "primary")],
        [("↩️ Назад", "menu")],
    ))


def screen_devices(user_id):
    sub = get_sub(user_id)
    if not sub:
        return ("cabinet", "У вас пока нет подписки.", kb(
            [("➕ Получить подписку", "tariffs", "primary")],
            [("↩️ Назад", "menu")]))

    limit = TARIFFS[sub["tariff"]]["devices"]
    devices = get_devices(user_id)
    free = max(0, limit - len(devices))
    caption = f"Привязано: {len(devices)} / {limit} устройств (свободно {free}).\n\n"
    if devices:
        caption += ("Старое устройство занимает место? Нажмите на него, и место освободится. "
                    "Остальные устройства и ключ не изменятся.")
    else:
        caption += "Устройства появятся здесь после первого подключения."
    rows = [[(f"🗑 {d['title']}", f"deldev:{d['id']}")] for d in devices]
    rows.append([("📋 Скопировать ключ", f"copy:{sub['url']}", "success")])
    rows.append([("↩️ Назад", "cab")])
    return ("cabinet", caption, kb(*rows))


def screen_help():
    return ("menu",
            "📋 <b>Как подключить</b>\n\n"
            "1. Установите приложение <b>Happ</b>\n"
            "2. Откройте «Ключ и устройства» и нажмите «Скопировать ключ»\n"
            "3. В Happ нажмите «+» → «Вставить из буфера»\n"
            "4. Выберите сервер и включите",
            kb([("Скачать Happ", "https://www.happ.su/main", "primary")],
               [("↩️ Назад", "menu")]))


def screen_payments(user_id):
    rows = get_payments(user_id)
    if rows:
        lines = ["💳 <b>Платежи</b>\n"]
        for ts, tariff, amount, note in rows:
            name = TARIFFS.get(tariff, {}).get("name", tariff)
            extra = f" ({note})" if note else ""
            lines.append(f"{short_date(ts)} · {name} · {amount} ₽{extra}")
        caption = "\n".join(lines)
    else:
        caption = "💳 <b>Платежи</b>\n\nПлатежей пока нет."
    return ("payment", caption, kb([("↩️ Назад", "cab")]))


def screen_settings():
    return ("cabinet", "⚙️ <b>Настройки</b>\n\nПока здесь пусто.", kb([("↩️ Назад", "cab")]))


# ───────────────────── Документы ─────────────────────

def _seller(value, hint):
    return html.escape(value) if value else f"[укажите {hint}]"


def _seller_block():
    name = _seller(SELLER_NAME, "ФИО или название ИП / самозанятого (SELLER_NAME)")
    inn = _seller(SELLER_INN, "ИНН (SELLER_INN)")
    email = _seller(SELLER_EMAIL, "email (SELLER_EMAIL)")
    return name, inn, email


def doc_tariffs():
    lines = ["📋 <b>Тарифы и условия</b>\n",
             "Подписку можно оформить на 1, 3, 6 или 12 месяцев "
             "(30, 90, 180 и 365 дней). Цены указаны в рублях.\n"]
    for t in TARIFFS.values():
        prices = " · ".join(f"{PERIODS[m]['label']} — {p} ₽" for m, p in t["prices"].items())
        lines.append(f"{t['icon']} <b>{t['name']}</b>\n"
                     f"Устройств: {t['devices']} · Трафик: {traffic_text(t)}\n{prices}\n")
    lines.append("Что входит: доступ к VPN-сервису и ссылка-подписка для приложения Happ. "
                 "Ссылка выдаётся в боте сразу после оплаты.")
    return "\n".join(lines)


def doc_offer():
    name, inn, email = _seller_block()
    return f"""📄 <b>Публичная оферта</b>
на оказание услуг доступа к VPN-сервису «{BRAND}»

<b>1. Общие положения</b>
1.1. Настоящий документ — предложение (оферта) {name}, ИНН {inn} (далее — Исполнитель), любому дееспособному лицу (далее — Клиент) заключить договор на оказание услуг на условиях, изложенных ниже.
1.2. Акцептом оферты является оплата выбранного тарифа в Telegram-боте «{BRAND}». С момента оплаты договор считается заключённым.
1.3. Актуальная версия оферты всегда доступна в боте в разделе «Документы».

<b>2. Предмет договора</b>
2.1. Исполнитель предоставляет Клиенту доступ к VPN-сервису на выбранный тариф и срок: ссылку-подписку для приложения Happ (и совместимых приложений), которую Клиент получает в боте.
2.2. Тарифы, количество устройств, объём трафика и цены указаны в разделе «Документы» → «Тарифы и условия» и на экранах выбора тарифа.

<b>3. Стоимость и порядок оплаты</b>
3.1. Стоимость услуги указана в российских рублях и зависит от тарифа и срока (1, 3, 6 или 12 месяцев — 30, 90, 180 и 365 дней соответственно).
3.2. Оплата производится через платёжный сервис, подключённый в боте. Доступ активируется автоматически после подтверждения платежа.
3.3. При продлении того же тарифа новый срок прибавляется к текущему. При смене тарифа новый срок отсчитывается с момента оплаты, остаток прежнего тарифа не переносится.

<b>4. Условия использования</b>
4.1. Количество одновременно подключённых устройств и объём трафика определяются выбранным тарифом.
4.2. Клиенту запрещается использовать сервис для противоправных действий, рассылки спама и сетевых атак, передавать ссылку-подписку третьим лицам сверх лимита устройств, а также пытаться нарушить работу сервиса.
4.3. При нарушении условий Исполнитель вправе ограничить или прекратить доступ без возврата оплаты за оставшийся срок.
4.4. Клиент самостоятельно отвечает за соблюдение законодательства страны, в которой он находится, при использовании сервиса.

<b>5. Качество услуги</b>
5.1. Исполнитель прилагает разумные усилия для стабильной работы сервиса, но не гарантирует отсутствие перерывов. Скорость и доступность зависят в том числе от сети Клиента, оператора связи и действий третьих лиц.
5.2. Плановые и аварийные работы могут кратковременно ограничивать доступ.

<b>6. Возврат средств</b>
6.1. Порядок возврата описан в разделе «Документы» → «Возврат средств».

<b>7. Ответственность</b>
7.1. Ответственность Исполнителя ограничена суммой, уплаченной Клиентом за текущий срок.
7.2. Исполнитель не отвечает за действия Клиента, за блокировки и ограничения со стороны третьих лиц, а также за убытки, вызванные невозможностью использования сервиса по независящим от Исполнителя причинам.

<b>8. Персональные данные</b>
8.1. Обработка данных Клиента описана в «Политике конфиденциальности».

<b>9. Срок действия и изменения</b>
9.1. Оферта действует бессрочно. Исполнитель вправе изменять условия; новая версия публикуется в боте и применяется к оплатам, совершённым после публикации.

<b>10. Контакты и реквизиты Исполнителя</b>
{name}, ИНН {inn}
Email: {email}
Поддержка в Telegram: @{html.escape(SUPPORT_USERNAME)}"""


def doc_privacy():
    name, inn, email = _seller_block()
    return f"""🔒 <b>Политика конфиденциальности</b>

<b>1. Оператор</b>
{name}, ИНН {inn}, email: {email}.

<b>2. Какие данные мы обрабатываем</b>
• Telegram ID, имя в профиле и username (если указан).
• Данные подписки: тариф, срок действия, идентификатор клиента в панели управления.
• История платежей: дата, сумма, тариф.
• Служебные данные подключений (например, IP-адреса и объём переданного трафика) — для ограничения числа устройств, учёта трафика и защиты от злоупотреблений.

<b>3. Цели обработки</b>
Оказание услуги, выдача и продление подписки, приём платежей, ограничение числа устройств и объёма трафика по тарифу, связь с Клиентом, защита от злоупотреблений.

<b>4. Передача третьим лицам</b>
Данные могут передаваться платёжному сервису (для приёма оплаты) и хостинг-провайдеру (для работы сервиса) в объёме, необходимом для оказания услуги, а также по требованию закона.

<b>5. Срок хранения</b>
Данные хранятся, пока действует подписка, и далее в течение срока, необходимого для расчётов и защиты прав сторон. После этого они удаляются.

<b>6. Права Клиента</b>
Вы можете запросить сведения о ваших данных, их исправление или удаление, написав в поддержку: @{html.escape(SUPPORT_USERNAME)}.

<b>7. Изменения</b>
Актуальная версия политики всегда доступна в боте в разделе «Документы». Продолжая пользоваться ботом, вы соглашаетесь с её условиями."""


def doc_refund():
    name, inn, email = _seller_block()
    return f"""💸 <b>Возврат средств</b>

1. Если сервис не работает по вине Исполнителя и проблему не удалось устранить в разумный срок (до 3 суток после обращения), возвращаем стоимость неиспользованной части оплаченного срока.

2. Если вы передумали, возвращаем полную стоимость, когда с момента оплаты прошло не более 3 суток и вы практически не пользовались сервисом (передано менее 100 МБ трафика).

3. В остальных случаях оплата за уже использованный период не возвращается.

4. Деньги не возвращаются, если доступ ограничен за нарушение условий публичной оферты.

<b>Как оформить возврат</b>
Напишите в поддержку @{html.escape(SUPPORT_USERNAME)} и укажите ваш Telegram ID, дату и сумму платежа. Обращение рассматривается в течение 10 дней. Возврат производится тем же способом, которым была оплата.

Исполнитель: {name}, ИНН {inn}, email: {email}."""


DOCS = {"tariffs": doc_tariffs, "offer": doc_offer, "privacy": doc_privacy, "refund": doc_refund}


def split_text(text, limit=3800):
    chunks, current = [], ""
    for paragraph in text.split("\n\n"):
        if current and len(current) + len(paragraph) + 2 > limit:
            chunks.append(current)
            current = paragraph
        else:
            current = f"{current}\n\n{paragraph}" if current else paragraph
    if current:
        chunks.append(current)
    return chunks


def send_doc(chat_id, key):
    chunks = split_text(DOCS[key]())
    for i, chunk in enumerate(chunks):
        params = {"chat_id": chat_id, "text": chunk, "parse_mode": "HTML",
                  "disable_web_page_preview": True}
        if i == len(chunks) - 1:
            params["reply_markup"] = kb([("📄 К документам", "docs")],
                                        [("↩️ В главное меню", "menu")])
        tg("sendMessage", **params)


def screen_docs():
    return ("menu", "📄 <b>Документы</b>\n\nУсловия услуги, оплата, возврат и обработка данных.", kb(
        [("📋 Тарифы и условия", "doc:tariffs", "primary")],
        [("📄 Публичная оферта", "doc:offer", "primary")],
        [("🔒 Политика конфиденциальности", "doc:privacy", "primary")],
        [("💸 Возврат средств", "doc:refund", "primary")],
        [("↩️ Назад", "menu")],
    ))


# ───────────────────── Обработчики ─────────────────────

def build_screen(data, user):
    if data == "menu":
        return screen_menu()
    if data == "docs":
        return screen_docs()
    if data == "cab":
        return screen_cabinet(user)
    if data == "pay":
        return screen_pay(user["id"])
    if data == "tariffs":
        return screen_tariffs()
    if data == "devs" or data.startswith("deldev:"):
        return screen_devices(user["id"])
    if data == "help":
        return screen_help()
    if data == "pays":
        return screen_payments(user["id"])
    if data == "settings":
        return screen_settings()
    if data.startswith("plan:") and data[5:] in TARIFFS:
        return screen_period(user["id"], data[5:])
    if data.startswith("buy:"):
        return screen_pay_stub()  # режим без оплаты (DEMO_MODE=0)
    return None


def on_callback(cq):
    data = cq["data"]
    chat_id = cq["message"]["chat"]["id"]
    message_id = cq["message"]["message_id"]
    user = {"id": cq["from"]["id"], "name": cq["from"].get("first_name", "")}
    print("Нажата кнопка:", data)

    if data.startswith("buy:") and DEMO_MODE:
        parts = data.split(":")
        key = parts[1] if len(parts) > 1 else ""
        months = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        if key in TARIFFS and months in PERIODS:
            tg("answerCallbackQuery", callback_query_id=cq["id"], text="Оформляю…")
            try:
                activate(user["id"], key, months)
            except Exception as e:
                print("Ошибка оформления:", e)
                edit_screen(chat_id, message_id, screen_error())
                return
            edit_screen(chat_id, message_id, screen_cabinet(user))
            return

    if data.startswith("doc:") and data[4:] in DOCS:
        tg("answerCallbackQuery", callback_query_id=cq["id"])
        send_doc(chat_id, data[4:])
        return

    if data.startswith("deldev:"):
        delete_device(user["id"], data[7:])

    tg("answerCallbackQuery", callback_query_id=cq["id"])
    screen = build_screen(data, user)
    if screen:
        edit_screen(chat_id, message_id, screen)


def on_message(msg):
    if (msg.get("text") or "").startswith("/start"):
        send_screen(msg["chat"]["id"], screen_menu())


# ───────────────────── Запуск ─────────────────────

def main():
    mode = "демо (подписка без оплаты)" if DEMO_MODE else "оплата не подключена"
    print(f"{BRAND}: бот запущен, режим: {mode}. Остановить: CTRL + C")
    if not (SELLER_NAME and SELLER_INN and SELLER_EMAIL):
        print("ВНИМАНИЕ: не заполнены SELLER_NAME, SELLER_INN или SELLER_EMAIL — "
              "в документах бота будут пустые места.")
    offset = None
    while True:
        try:
            params = {"timeout": 50}
            if offset:
                params["offset"] = offset
            updates = tg("getUpdates", **params)["result"]
        except Exception as e:
            print("Сеть:", e)
            time.sleep(3)
            continue

        for u in updates:
            offset = u["update_id"] + 1
            try:
                if "callback_query" in u:
                    on_callback(u["callback_query"])
                elif "message" in u:
                    on_message(u["message"])
            except Exception as e:
                print("Ошибка:", e)


if __name__ == "__main__":
    main()
