#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Конфигурация ICE-EDGE Telegram Bot v1.5.2 (Engine v4.5.2 — Fixed Fonbet Settler + Tight Radar EV -3.5% + Clean EV+ + Fresh Consensus)."""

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


def _get_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    if raw in ("1", "true", "yes", "on", "y"):
        return True
    if raw in ("0", "false", "no", "off", "n"):
        return False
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

# Авто-пуши сигналов в Telegram (в v1.5 по умолчанию ВЫКЛ — тихий сбор базы; переключается командой /push on|off)
AUTO_PUSH_ENABLED: bool = _get_bool("AUTO_PUSH_ENABLED", False)

# Прокси (раздельные маршруты для зарубежных источников, Фонбета и Telegram)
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

# Пороги сканера v4.5
HOURS_AHEAD: int = _get_int("HOURS_AHEAD", 48)
MIN_EV_PCT: float = _get_float("MIN_EV_PCT", 1.0)
AUTO_PUSH_MIN_EV: float = _get_float("AUTO_PUSH_MIN_EV", 2.0)
MAX_REALISTIC_EV_PCT: float = _get_float("MAX_REALISTIC_EV_PCT", 15.0)

# Пороги цены для строгих алертов (signals_latest.csv / Telegram)
STEAM_RLM_MIN_EV: float = _get_float("STEAM_RLM_MIN_EV", -1.0)
BOTH_SHARP_MIN_EV: float = _get_float("BOTH_SHARP_MIN_EV", -2.0)
CONTRARIAN_SIGNAL_MIN_EV: float = _get_float("CONTRARIAN_SIGNAL_MIN_EV", -2.5)

# Широкий радар для Ступени 1 AI (radar_latest.csv)
RADAR_MIN_EV: float = _get_float("RADAR_MIN_EV", -3.5)

# Пороги корзин (EV+ / SHARP_CONSENSUS / SHARP_MONEY / PUBLIC_TRAP / FAV_DRIFT_UP / STEAM / MKT_DISAGREE)
MIN_STEAM_PCT: float = _get_float("MIN_STEAM_PCT", -6.0)
MIN_FAST_STEAM_PCT: float = _get_float("MIN_FAST_STEAM_PCT", -3.5)
SHARP_DIFF_PP: float = _get_float("SHARP_DIFF_PP", 15.0)
BOTH_SHARP_PP: float = _get_float("BOTH_SHARP_PP", 12.0)
PUBLIC_TRAP_MIN_TKT: float = _get_float("PUBLIC_TRAP_MIN_TKT", 72.0)
PUBLIC_TRAP_DIFF_PP: float = _get_float("PUBLIC_TRAP_DIFF_PP", -12.0)
FAV_DRIFT_UP_MIN_PCT: float = _get_float("FAV_DRIFT_UP_MIN_PCT", 4.0)
FAV_DRIFT_UP_1H_PCT: float = _get_float("FAV_DRIFT_UP_1H_PCT", 3.0)
FAV_OPEN_MIN_ODDS: float = _get_float("FAV_OPEN_MIN_ODDS", 1.35)
FAV_OPEN_MAX_ODDS: float = _get_float("FAV_OPEN_MAX_ODDS", 1.95)
MKT_DISAGREE_PROB_PP: float = _get_float("MKT_DISAGREE_PROB_PP", 2.5)

# Гибкие пороги кэфов v1.5:
# - Для общих/шумных корзин (STEAM, FAV_DRIFT_UP и т.д.): MIN_ODDS = 1.60
# - Для чистых перекосов EV+: MIN_ODDS_EV_PLUS = 1.35 при перевесе >= MIN_EV_LOW_ODDS_PCT (+2.5%)
MIN_ODDS: float = _get_float("MIN_ODDS", 1.60)
MIN_ODDS_EV_PLUS: float = _get_float("MIN_ODDS_EV_PLUS", 1.35)
MIN_EV_LOW_ODDS_PCT: float = _get_float("MIN_EV_LOW_ODDS_PCT", 2.5)
# Одиночный EV+ без подтверждений (confs == 0) пускаем только от +2.5% (отсекает слабые 1.0..2.4%)
MIN_EV_SOLO_PCT: float = _get_float("MIN_EV_SOLO_PCT", 2.5)
MAX_ODDS: float = _get_float("MAX_ODDS", 5.00)
MAX_PIN_MARGIN: float = _get_float("MAX_PIN_MARGIN", 6.5)
MAX_PIN_MARGIN_ESPORTS: float = _get_float("MAX_PIN_MARGIN_ESPORTS", 8.0)
DEFAULT_STAKE: float = _get_float("DEFAULT_STAKE", 1.0)
JOURNAL_RETENTION_DAYS: int = _get_int("JOURNAL_RETENTION_DAYS", 90)

# ============================================================================
# THE ODDS API v4 (Второй независимый эталон + резервные результаты /scores)
# ============================================================================
ODDS_API_KEY: str = os.getenv("ODDS_API_KEY", "").strip()
ODDS_API_PLAN: str = os.getenv("ODDS_API_PLAN", "free").strip().lower()  # "free" (500/mo) или "20k" (20000/mo)
ODDS_API_AUTO_ENABLED: bool = _get_bool("ODDS_API_AUTO_ENABLED", True)

_IS_20K = ODDS_API_PLAN in ("20k", "paid", "pro", "100k")

# Жёсткий дневной лимит кредитов и несгораемый резерв
ODDS_API_DAILY_BUDGET: int = _get_int("ODDS_API_DAILY_BUDGET", 550 if _IS_20K else 15)
ODDS_API_MIN_REMAINING: int = _get_int("ODDS_API_MIN_REMAINING", 100 if _IS_20K else 15)

# TTL кэша в часах (повторные 45-мин сканы читают из SQLite бесплатно!)
ODDS_API_TTL_HOURS_T1: float = _get_float("ODDS_API_TTL_HOURS_T1", 2.0 if _IS_20K else 18.0)
ODDS_API_TTL_HOURS_T2: float = _get_float("ODDS_API_TTL_HOURS_T2", 4.0 if _IS_20K else 24.0)
# Максимальный возраст кэша Odds API (мин) для выдачи флага SHARP_CONSENSUS (защита от устаревшего 18ч кэша)
ODDS_API_MAX_AGE_SHARP_MIN: int = _get_int("ODDS_API_MAX_AGE_SHARP_MIN", 180)

# До 10 букмекеров в bookmakers= тарифицируются как 1 регион!
_DEFAULT_BOOKS_FREE = ["betfair_ex_eu", "matchbook", "betonlineag", "lowvig", "pinnacle"]
_DEFAULT_BOOKS_20K = ["circasports", "betfair_ex_eu", "matchbook", "betonlineag", "lowvig", "pinnacle", "kalshi"]
ODDS_API_BOOKMAKERS: List[str] = _get_list(
    "ODDS_API_BOOKMAKERS",
    _DEFAULT_BOOKS_20K if _IS_20K else _DEFAULT_BOOKS_FREE,
)

# Рынки (каждый рынок = 1 кредит на лигу)
ODDS_API_MARKETS: List[str] = _get_list("ODDS_API_MARKETS", ["h2h", "spreads", "totals"])

# Лиги Тир-1 и Тир-2
_DEFAULT_T1_FREE = [
    "basketball_nba",
    "icehockey_nhl",
    "soccer_epl",
    "soccer_spain_la_liga",
    "soccer_italy_serie_a",
    "soccer_germany_bundesliga",
    "soccer_uefa_champs_league",
    "basketball_euroleague",
]
_DEFAULT_T1_20K = [
    "basketball_nba",
    "icehockey_nhl",
    "soccer_epl",
    "soccer_spain_la_liga",
    "soccer_italy_serie_a",
    "soccer_germany_bundesliga",
    "soccer_france_ligue_one",
    "soccer_uefa_champs_league",
]
_DEFAULT_T2_20K = [
    "basketball_euroleague",
    "icehockey_ahl",
    "icehockey_sweden_hockey_league",
    "icehockey_liiga",
    "handball_germany_bundesliga",
    "soccer_uefa_europa_league",
    "soccer_efl_champ",
    "soccer_netherlands_eredivisie",
    "soccer_portugal_primeira_liga",
    "americanfootball_nfl",
]
ODDS_API_LEAGUES_T1: List[str] = _get_list(
    "ODDS_API_LEAGUES_T1",
    _DEFAULT_T1_20K if _IS_20K else _DEFAULT_T1_FREE,
)
ODDS_API_LEAGUES_T2: List[str] = _get_list(
    "ODDS_API_LEAGUES_T2",
    _DEFAULT_T2_20K if _IS_20K else [],
)

# Использовать ли /scores The Odds API для авто-расчёта
ODDS_API_SCORES_ENABLED: bool = _get_bool("ODDS_API_SCORES_ENABLED", _IS_20K)
ODDS_API_SCORES_PERSONAL_FALLBACK: bool = _get_bool("ODDS_API_SCORES_PERSONAL_FALLBACK", True)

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

# Хранилище (на Railway: Volume /data + DATA_DIR=/data)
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
