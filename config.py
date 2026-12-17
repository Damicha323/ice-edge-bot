#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Конфигурация ICE-EDGE Telegram Bot v1.3 (Engine v4.3 — Railway 24/7 + Esports + МСК+2)."""

import datetime as dt
import os
from typing import List, Union


def _load_dotenv(path: str):
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_load_dotenv(os.path.join(BASE_DIR, ".env"))


def _get_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)).strip())
    except ValueError:
        return default


def _get_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)).strip())
    except ValueError:
        return default


def _get_list(name: str, default: List[str]) -> List[str]:
    val = os.getenv(name, "").strip()
    if not val:
        return default
    return [x.strip() for x in val.split(",") if x.strip()]


# Telegram
BOT_TOKEN: str = os.getenv("BOT_TOKEN", "").strip()
ALLOWED_USER_IDS: List[int] = [
    int(x) for x in _get_list("ALLOWED_USER_IDS", []) if x.lstrip("-").isdigit()
]

# Прокси (раздельные маршруты для зарубежных источников, Фонбета и Telegram):
# - На Railway (регион EU/Asia): PROXY_FOREIGN="", PROXY_TELEGRAM="", PROXY_FONBET="http://user:pass@ru-ip:port"
# - На Railway (если регион US и Pinnacle даёт 403): добавь PROXY_FOREIGN="http://user:pass@eu-ip:port"
# - На российском VPS с локальным VLESS: PROXY_FOREIGN="socks5h://127.0.0.1:10808", PROXY_FONBET=""
# - На локальном ПК с Happ Proxy: все 3 можно оставить пустыми ""
PROXY_FOREIGN: str = os.getenv("PROXY_FOREIGN", "").strip()
PROXY_FONBET: str = os.getenv("PROXY_FONBET", "").strip()
PROXY_TELEGRAM: str = os.getenv("PROXY_TELEGRAM", "").strip() or PROXY_FOREIGN

# Часовой пояс отображения (по умолчанию МСК+2 = UTC+5)
DISPLAY_TZ_OFFSET_HOURS: int = _get_int("DISPLAY_TZ_OFFSET_HOURS", 5)
DISPLAY_TZ_LABEL: str = os.getenv("DISPLAY_TZ_LABEL", "МСК+2").strip() or f"UTC+{DISPLAY_TZ_OFFSET_HOURS}"
DISPLAY_TZ = dt.timezone(dt.timedelta(hours=DISPLAY_TZ_OFFSET_HOURS))

# Расписание (минуты)
SCAN_INTERVAL_MIN: int = _get_int("SCAN_INTERVAL_MIN", 45)
SETTLE_INTERVAL_MIN: int = _get_int("SETTLE_INTERVAL_MIN", 30)

# Пороги сканера v4.3
HOURS_AHEAD: int = _get_int("HOURS_AHEAD", 48)
MIN_EV_PCT: float = _get_float("MIN_EV_PCT", 1.0)
AUTO_PUSH_MIN_EV: float = _get_float("AUTO_PUSH_MIN_EV", 2.0)
MAX_REALISTIC_EV_PCT: float = _get_float("MAX_REALISTIC_EV_PCT", 15.0)

# Пороги цены для не-EV сигналов (убирает «ушедший поезд» с EV -5%..-15%)
STEAM_RLM_MIN_EV: float = _get_float("STEAM_RLM_MIN_EV", -1.0)
BOTH_SHARP_MIN_EV: float = _get_float("BOTH_SHARP_MIN_EV", -2.0)

# Пороги движения линии и сплитов
MIN_STEAM_PCT: float = _get_float("MIN_STEAM_PCT", -6.0)
MIN_FAST_STEAM_PCT: float = _get_float("MIN_FAST_STEAM_PCT", -4.0)
SHARP_DIFF_PP: float = _get_float("SHARP_DIFF_PP", 15.0)
BOTH_SHARP_PP: float = _get_float("BOTH_SHARP_PP", 12.0)

MIN_ODDS: float = _get_float("MIN_ODDS", 1.45)
MAX_ODDS: float = _get_float("MAX_ODDS", 5.00)
MAX_PIN_MARGIN: float = _get_float("MAX_PIN_MARGIN", 6.5)
MAX_PIN_MARGIN_ESPORTS: float = _get_float("MAX_PIN_MARGIN_ESPORTS", 8.0)
DEFAULT_STAKE: float = _get_float("DEFAULT_STAKE", 1.0)

ENABLED_SPORTS: List[str] = _get_list(
    "ENABLED_SPORTS",
    [
        "soccer",
        "basketball",
        "hockey",
        "nfl",
        "esports",
        "tennis",
        "handball",
        "volleyball",
        "baseball",
        "cricket",
        "futsal",
    ],
)

# Хранилище (на Railway: подключи Volume в /data и задай DATA_DIR=/data)
DATA_DIR: str = os.getenv("DATA_DIR", os.path.join(BASE_DIR, "data")).strip()
OUT_DIR: str = os.path.join(DATA_DIR, "output")
DB_PATH: str = os.path.join(DATA_DIR, "ice_edge.db")

# Опциональная синхронизация с Google Sheets
GOOGLE_SHEETS_ID: str = os.getenv("GOOGLE_SHEETS_ID", "").strip()
GOOGLE_CREDS_JSON: str = os.getenv("GOOGLE_CREDS_JSON", "").strip()

REQUEST_TIMEOUT: int = _get_int("REQUEST_TIMEOUT", 25)


def format_display_time(val: Union[dt.datetime, str, None], fmt: str = "%Y-%m-%d %H:%M") -> str:
    """Конвертирует UTC datetime или строку 'YYYY-MM-DD HH:MM[:SS]' в часовой пояс отображения (МСК+2)."""
    if not val:
        return ""
    d: dt.datetime
    if isinstance(val, dt.datetime):
        d = val if val.tzinfo is not None else val.replace(tzinfo=dt.timezone.utc)
    else:
        s = str(val).strip()
        parsed = None
        for pattern in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
            try:
                parsed = dt.datetime.strptime(s, pattern).replace(tzinfo=dt.timezone.utc)
                break
            except ValueError:
                continue
        if parsed is None:
            return s
        d = parsed
    return d.astimezone(DISPLAY_TZ).strftime(fmt)
