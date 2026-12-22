#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ICE-EDGE Telegram Bot v1.5 (Engine v4.5.2 — Odds API Consensus + Hockey 1X2/ML + Silent Mode + Flexible EV+ + МСК+2).

Новое в v1.4:
- Поднят MIN_ODDS = 1.65 (убирает «тяжёлые» короткие кэфы).
- Двухступенчатый радар (7 корзин): EV+, SHARP_MONEY, PUBLIC_TRAP (против толпы),
  FAV_DRIFT_UP (контрарный для тенниса/КХЛ/кубков), EARLY_STEAM / CONFIRMED_STEAM и MKT_DISAGREE.
- Оценка качества сигнала: независимые подтверждения (confirmations 0..4), DATA_QUALITY (0..100)
  и SPLIT_CONFIDENCE (HIGH/MED/LOW/CONFLICT).
- Авто-журнал signal_journal: фиксирует каждый сигнал радара, дописывает кэф через 1ч,
  закрывающий CLV и реальный исход матча (авто-доказательство эффективности корзин).
- Выгрузка полной массы и срезов по видам спорта в 1 клик (📤 Экспорт для AI или /export tennis|soccer|nba|nhl|khl|esports|all|log).
"""

import asyncio
import datetime as dt
import html
import logging
import os
import socket
import sys
import time
import urllib.request
from typing import List, Optional

import requests
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramNetworkError
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)

import config
from db import IceEdgeDB
from scanner import export_sport_slate, group_signals_by_match, run_full_scan, run_health_check
from settler import auto_settle_pending, run_settle_diagnostic
import sheets_sync

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("ice_edge_bot")

router = Router()
db: Optional[IceEdgeDB] = None
scan_lock = asyncio.Lock()
settle_lock = asyncio.Lock()
last_error_notify_ts: float = 0.0

MAIN_KB = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="📡 Скан сейчас"), KeyboardButton(text="🎯 Сигналы")],
        [KeyboardButton(text="📌 Мои ставки"), KeyboardButton(text="📊 Статистика")],
        [KeyboardButton(text="📤 Экспорт для AI"), KeyboardButton(text="🔄 Проверить результаты")],
    ],
    resize_keyboard=True,
)


def is_authorized(user_id: int) -> bool:
    if not config.ALLOWED_USER_IDS:
        return True
    return user_id in config.ALLOWED_USER_IDS


def get_notify_chat_ids() -> List[int]:
    if config.ALLOWED_USER_IDS:
        return list(config.ALLOWED_USER_IDS)
    saved = db.get_meta("last_chat_id", "") if db else ""
    return [int(saved)] if saved.lstrip("-").isdigit() else []


def _short_market_label(s: dict) -> str:
    mkt = str(s.get("market") or "")
    side = str(s.get("side") or "")
    if mkt in ("ML", "1X2"):
        return f"{mkt} {side}"
    return side


def fmt_signal_card(s: dict, extras: Optional[List[dict]] = None) -> str:
    ev = s.get("ev_pct") if "ev_pct" in s else s.get("ev_%")
    ev_str = f"<b>{float(ev):+.2f}%</b>" if isinstance(ev, (int, float)) else "<i>OT/REG</i>"

    drift = float(s.get("pin_drift_pct") if "pin_drift_pct" in s else s.get("pin_drift_%") or 0.0)
    drift_str = f"{drift:+.1f}%" if abs(drift) >= 0.1 else "0%"

    d1h = s.get("pin_drift_1h_pct") if "pin_drift_1h_pct" in s else s.get("pin_drift_1h_%")
    d1h_str = f" | 1ч: <b>{float(d1h):+.1f}%</b>" if isinstance(d1h, (int, float)) and abs(float(d1h)) >= 0.1 else ""

    an_t = s.get("an_tkt") if "an_tkt" in s else s.get("an_tkt_%")
    an_m = s.get("an_mny") if "an_mny" in s else s.get("an_mny_%")
    dk_t = s.get("dk_tkt") if "dk_tkt" in s else s.get("dk_tkt_%")
    dk_m = s.get("dk_mny") if "dk_mny" in s else s.get("dk_mny_%")
    sconf = str(s.get("split_conf") or "NONE")

    split_parts = []
    if an_t not in (None, "") and an_m not in (None, ""):
        diff = float(an_m) - float(an_t)
        split_parts.append(f"AN {float(an_t):.0f}/{float(an_m):.0f} ({diff:+.0f})")
    if dk_t not in (None, "") and dk_m not in (None, ""):
        diff = float(dk_m) - float(dk_t)
        split_parts.append(f"DK {float(dk_t):.0f}/{float(dk_m):.0f} ({diff:+.0f})")
    sconf_badge = f" [{sconf}]" if sconf not in ("", "NONE") else ""
    splits_line = f"\n📊 Сплиты: {' | '.join(split_parts)}{sconf_badge}" if split_parts else ""

    ext_books = int(s.get("ext_books") or 0) if str(s.get("ext_books") or "").isdigit() else 0
    ext_fair = s.get("ext_fair")
    ext_ev = s.get("ext_ev_pct") if "ext_ev_pct" in s else s.get("ext_ev_%")
    ext_st = str(s.get("ext_status") or "")
    ext_line = ""
    if ext_books > 0 and ext_fair not in (None, ""):
        ext_ev_s = f", EV {float(ext_ev):+.1f}%" if isinstance(ext_ev, (int, float)) else ""
        st_b = f" [{ext_st}]" if ext_st else ""
        ext_line = f"\n🌐 Консенсус ({ext_books} БК): fair {float(ext_fair):.2f}{ext_ev_s}{st_b}"

    extras_line = ""
    if extras:
        ex_parts = []
        for ex in extras[:3]:
            ex_ev = ex.get("ev_pct") if "ev_pct" in ex else ex.get("ev_%")
            ex_ev_s = f"{float(ex_ev):+.1f}%" if isinstance(ex_ev, (int, float)) else "OT/REG"
            ex_lbl = html.escape(_short_market_label(ex))
            ex_parts.append(f"{ex_lbl} @ {float(ex['fonbet_odds']):.2f} ({ex_ev_s})")
        more = f" (+{len(extras) - 3})" if len(extras) > 3 else ""
        extras_line = f"\n📎 Ещё в матче: {' | '.join(ex_parts)}{more}"

    match_name = html.escape(str(s.get("match_name") or s.get("match") or ""))
    league = html.escape(str(s.get("league") or ""))
    side = html.escape(_short_market_label(s))
    sig_tags = html.escape(str(s.get("signal") or ""))
    note = html.escape(str(s.get("note") or ""))
    note_str = f" [{note}]" if note else ""

    ko_disp = s.get("kickoff_msk2") or config.format_display_time(s.get("kickoff_utc"))
    pin_now = float(s.get("pin_now") or 0)
    pin_fair = float(s.get("pin_fair") or 0)
    fon = float(s.get("fonbet_odds") or 0)
    margin = float(s.get("pin_margin_pct") if "pin_margin_pct" in s else s.get("pin_margin_%") or 0)
    dq = int(s.get("data_quality") or 50)
    confs = int(s.get("confirmations") or 0)

    return (
        f"🎯 <b>[{str(s['sport']).upper()}]</b> {league}\n"
        f"🏟 <b>{match_name}</b> ({ko_disp} {config.DISPLAY_TZ_LABEL})\n"
        f"👉 Ставка: <b>{side}</b> @ <b>{fon:.2f}</b> (Фонбет)\n"
        f"📈 Pin: {pin_now:.2f} (fair {pin_fair:.2f}, маржа {margin:.1f}%) | EV: {ev_str} | Дрифт: {drift_str}{d1h_str}\n"
        f"🛡 Качество: <b>DQ {dq}/100</b> | Подтв.: <b>{confs}/4</b>"
        f"{ext_line}"
        f"{splits_line}"
        f"{extras_line}\n"
        f"🏷 <code>{sig_tags}{note_str}</code>"
    )


def signal_track_kb(primary: dict, extras: Optional[List[dict]] = None) -> InlineKeyboardMarkup:
    sig_id = primary["sig_id"]
    if extras:
        p_lbl = _short_market_label(primary)
        rows = [[
            InlineKeyboardButton(text=f"➕ {p_lbl} (1.0u)"[:32], callback_data=f"track:{sig_id}:1.0"),
            InlineKeyboardButton(text="➕ (0.5u)", callback_data=f"track:{sig_id}:0.5"),
        ]]
        alt_row = []
        for ex in extras[:2]:
            ex_lbl = f"➕ {_short_market_label(ex)} @ {float(ex['fonbet_odds']):.2f}"
            alt_row.append(InlineKeyboardButton(text=ex_lbl[:32], callback_data=f"track:{ex['sig_id']}:1.0"))
        if alt_row:
            rows.append(alt_row)
        return InlineKeyboardMarkup(inline_keyboard=rows)

    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="➕ В трекер (1.0u)", callback_data=f"track:{sig_id}:1.0"),
        InlineKeyboardButton(text="➕ В трекер (0.5u)", callback_data=f"track:{sig_id}:0.5"),
    ]])


def pending_bet_kb(bet_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ WIN", callback_data=f"settle:{bet_id}:WIN"),
        InlineKeyboardButton(text="❌ LOSS", callback_data=f"settle:{bet_id}:LOSS"),
        InlineKeyboardButton(text="♻️ PUSH", callback_data=f"settle:{bet_id}:PUSH"),
        InlineKeyboardButton(text="🗑", callback_data=f"delbet:{bet_id}"),
    ]])


def export_slate_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="📦 Вся масса (.zip)", callback_data="slate:all"),
            InlineKeyboardButton(text="📈 Журнал CLV (CSV)", callback_data="slate:log"),
        ],
        [
            InlineKeyboardButton(text="⚽ Футбол", callback_data="slate:soccer"),
            InlineKeyboardButton(text="🎾 Теннис", callback_data="slate:tennis"),
            InlineKeyboardButton(text="🎮 Киберспорт", callback_data="slate:esports"),
        ],
        [
            InlineKeyboardButton(text="🏀 NBA", callback_data="slate:nba"),
            InlineKeyboardButton(text="🏒 NHL", callback_data="slate:nhl"),
            InlineKeyboardButton(text="🏒 КХЛ", callback_data="slate:khl"),
        ],
        [
            InlineKeyboardButton(text="🏀 Весь баскет", callback_data="slate:basketball"),
            InlineKeyboardButton(text="🏒 Весь хоккей", callback_data="slate:hockey"),
        ],
        [
            InlineKeyboardButton(text="🏐 Волейбол", callback_data="slate:volleyball"),
            InlineKeyboardButton(text="🤾 Гандбол", callback_data="slate:handball"),
        ],
        [
            InlineKeyboardButton(text="🌐 Сверка Odds API", callback_data="oddsapi:sync"),
        ],
    ])


# ============================================================================
# КОМАНДЫ И ОБРАБОТЧИКИ
# ============================================================================

@router.message(Command("start", "help"))
async def cmd_start(message: Message):
    if not is_authorized(message.from_user.id):
        await message.answer(f"⛔ Доступ закрыт. Твой user_id: <code>{message.from_user.id}</code>")
        return
    db.set_meta("last_chat_id", str(message.chat.id))
    last_scan_raw = db.get_meta("last_scan_utc", "")
    last_scan_disp = f"{config.format_display_time(last_scan_raw)} {config.DISPLAY_TZ_LABEL}" if last_scan_raw else "ещё не было"
    pending_cnt = len(db.get_pending_bets())
    radar_cnt = db.get_meta("last_radar_count", "0")
    gs_status = "подключена ✅" if sheets_sync.is_enabled() else "выключена (SQLite)"
    push_status = "ВКЛ 🔔" if db.is_auto_push_enabled() else "ВЫКЛ 🔕 (тихий сбор)"
    today_utc = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    oapi_spent = db.get_odds_api_daily_spent(today_utc)
    oapi_rem = db.get_meta("odds_api_remaining", "?")
    oapi_status = (
        f"план <b>{config.ODDS_API_PLAN}</b> (сегодня {oapi_spent}/{config.ODDS_API_DAILY_BUDGET}, ост. {oapi_rem})"
        if config.ODDS_API_KEY else "выключен (нет ODDS_API_KEY)"
    )

    text = (
        "⚡ <b>ICE-EDGE Bot v1.5.2 (Engine v4.5.2 · Sharp Consensus · Railway 24/7)</b>\n\n"
        f"• Твой ID: <code>{message.from_user.id}</code>\n"
        f"• Время: <b>{config.DISPLAY_TZ_LABEL}</b> | Мин. кэф: <b>{config.MIN_ODDS:.2f}</b> (EV+ от <b>{config.MIN_ODDS_EV_PLUS:.2f}</b> при +{config.MIN_EV_LOW_ODDS_PCT:.1f}%)\n"
        f"• Авто-пуши: <b>{push_status}</b> (команда <code>/push on|off</code>)\n"
        f"• The Odds API: {oapi_status}\n"
        f"• Автоскан: каждые <b>{config.SCAN_INTERVAL_MIN} мин</b> (посл.: {last_scan_disp}, радар: {radar_cnt})\n"
        f"• Авто-расчёт: каждые <b>{config.SETTLE_INTERVAL_MIN} мин</b> | В игре: <b>{pending_cnt}</b>\n"
        f"• Google Таблица: {gs_status}\n\n"
        "<b>Команды v1.5.2:</b>\n"
        "• <code>/export</code> — пакет AI (Дайджест + Радар 7 корзин + Сигналы + кнопки срезов, включая Волейбол и Гандбол)\n"
        "• <code>/oddsapi</code> — статус квоты и ручная сверка The Odds API\n"
        "• <code>/push on</code> / <code>/push off</code> — включить/выключить авто-уведомления\n"
        "• <code>/health</code> — диагностика всех 5 источников и остатка кредитов\n"
        "• <code>/backup</code> — скачать копию <code>ice_edge.db</code> | <code>/track</code> — ручная ставка"
    )
    await message.answer(text, reply_markup=MAIN_KB)


@router.message(Command("health"))
async def cmd_health(message: Message):
    if not is_authorized(message.from_user.id):
        return
    msg = await message.answer("🩺 Проверяю связь со всеми 5 источниками...")
    checks = await asyncio.to_thread(run_health_check, db)
    push_st = "ON" if db.is_auto_push_enabled() else "OFF (silent)"
    lines = [
        "🩺 <b>Диагностика источников ICE-EDGE v1.5.2</b>",
        f"• PROXY_FOREIGN: <code>{'ON' if config.PROXY_FOREIGN else 'direct'}</code> | PROXY_FONBET: <code>{'ON' if config.PROXY_FONBET else 'direct'}</code>",
        f"• MIN_ODDS: <code>{config.MIN_ODDS:.2f}</code> (EV+ от <code>{config.MIN_ODDS_EV_PLUS:.2f}</code>) | RADAR_MIN_EV: <code>{config.RADAR_MIN_EV:+.1f}%</code> | Solo EV+: <code>≥+{config.MIN_EV_SOLO_PCT:.1f}%</code>",
        f"• Авто-пуши: <code>{push_st}</code> | Посл. расчёт: <code>{html.escape(db.get_meta('last_settle_diag', 'ещё не было'))}</code>",
        f"• Хранилище: <code>{html.escape(config.DB_PATH)}</code>",
        "",
    ]
    for c in checks:
        icon = "✅" if c["ok"] else "❌"
        lines.append(f"{icon} <b>{c['name']}</b>: {html.escape(c['detail'])}")
    await msg.edit_text("\n".join(lines))


@router.message(Command("push"))
async def cmd_push_toggle(message: Message):
    if not is_authorized(message.from_user.id):
        return
    parts = (message.text or "").strip().split()
    if len(parts) >= 2:
        arg = parts[1].lower()
        if arg in ("on", "1", "true", "вкл"):
            db.set_auto_push_enabled(True)
            await message.answer("🔔 Авто-пуши сигналов в Telegram <b>ВКЛЮЧЕНЫ</b>.")
            return
        if arg in ("off", "0", "false", "выкл"):
            db.set_auto_push_enabled(False)
            await message.answer("🔕 Авто-пуши сигналов <b>ВЫКЛЮЧЕНЫ</b> (тихий сбор базы 24/7).")
            return
    cur = "ВКЛ 🔔" if db.is_auto_push_enabled() else "ВЫКЛ 🔕"
    await message.answer(
        f"Текущий режим авто-пушей: <b>{cur}</b>\n"
        "Используй <code>/push on</code> или <code>/push off</code>."
    )


async def _run_oddsapi_sync(target_msg: Message):
    if not config.ODDS_API_KEY:
        await target_msg.answer(
            "ℹ️ <b>The Odds API не подключён.</b>\n"
            "Добавь <code>ODDS_API_KEY</code> (и при необходимости <code>ODDS_API_PLAN=free</code> или <code>20k</code>) в Railway Variables."
        )
        return
    if scan_lock.locked():
        await target_msg.answer("⏳ Скан уже идёт, подожди 15–20 секунд...")
        return
    wait_msg = await target_msg.answer(
        f"🌐 Запускаю скан с принудительной сверкой The Odds API (план <b>{config.ODDS_API_PLAN}</b>)..."
    )
    async with scan_lock:
        try:
            res = await asyncio.to_thread(run_full_scan, db, True)
        except Exception as exc:
            await wait_msg.edit_text(f"⚠️ Ошибка сверки Odds API: <code>{html.escape(str(exc))}</code>")
            return
    st = res.get("odds_api_stats") or {}
    await wait_msg.edit_text(
        f"✅ <b>Сверка The Odds API завершена ({res['scan_display']} {config.DISPLAY_TZ_LABEL})</b>\n"
        f"• План: <b>{st.get('plan', config.ODDS_API_PLAN)}</b> | Потрачено за вызов: <b>{st.get('credits_spent_run', 0)}</b> кр.\n"
        f"• За сегодня: <b>{st.get('daily_spent', 0)}/{st.get('daily_budget', config.ODDS_API_DAILY_BUDGET)}</b> | Остаток квоты: <b>{st.get('remaining', '?')}</b>\n"
        f"• Обновлено лиг: <b>{st.get('fetched_leagues', 0)}</b> | Из кэша: <b>{st.get('cached_leagues', 0)}</b> | Событий консенсуса: <b>{st.get('events_count', 0)}</b>\n"
        f"• В радаре: <b>{res['radar_count']}</b> | Строгих сигналов: <b>{res['signals_count']}</b>\n"
        "Жми <b>📤 Экспорт для AI</b>, чтобы скачать обновлённый <code>radar_latest.csv</code>."
    )


@router.message(Command("oddsapi"))
async def cmd_oddsapi(message: Message):
    if not is_authorized(message.from_user.id):
        return
    await _run_oddsapi_sync(message)


@router.callback_query(F.data == "oddsapi:sync")
async def cb_oddsapi_sync(call: CallbackQuery):
    if not is_authorized(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    await call.answer("Запускаю сверку Odds API...")
    await _run_oddsapi_sync(call.message)


@router.message(Command("backup"))
async def cmd_backup(message: Message):
    if not is_authorized(message.from_user.id):
        return
    stamp = config.format_display_time(dt.datetime.now(dt.timezone.utc), "%Y%m%d_%H%M")
    bkp_path = os.path.join(config.OUT_DIR, f"ice_edge_backup_{stamp}.db")
    try:
        await asyncio.to_thread(db.create_backup_file, bkp_path)
        await message.answer_document(
            FSInputFile(bkp_path),
            caption=f"💾 Резервная копия БД ({stamp} {config.DISPLAY_TZ_LABEL})",
        )
    except Exception as exc:
        await message.answer(f"❌ Не удалось сделать бэкап: <code>{html.escape(str(exc))}</code>")


@router.message(Command("scan"))
@router.message(F.text == "📡 Скан сейчас")
async def cmd_scan(message: Message):
    if not is_authorized(message.from_user.id):
        return
    if scan_lock.locked():
        await message.answer("⏳ Скан уже выполняется, подожди 10–20 секунд...")
        return
    wait_msg = await message.answer("📡 Запускаю скан (Pinnacle + Action Network + DraftKings + Фонбет)...")
    async with scan_lock:
        try:
            res = await asyncio.to_thread(run_full_scan, db)
        except Exception as exc:
            await wait_msg.edit_text(
                f"⚠️ <b>Скан прерван (прошлые сигналы сохранены):</b>\n<code>{html.escape(str(exc))}</code>\n\n"
                "Запусти <code>/health</code> для диагностики источников."
            )
            return

    ost = res.get("odds_api_stats") or {}
    oapi_line = ""
    if ost.get("enabled"):
        oapi_line = (
            f"\n• Odds API: событий <b>{ost.get('events_count', 0)}</b> "
            f"(запрос +{ost.get('credits_spent_run', 0)}, день {ost.get('daily_spent', 0)}/{ost.get('daily_budget', 0)}, ост. {ost.get('remaining', '?')})"
        )
    summary = (
        f"✅ <b>Скан завершён ({res['scan_display']} {config.DISPLAY_TZ_LABEL})</b>\n"
        f"• Pinnacle: {res['pinnacle_games']} | Фонбет: {res['fonbet_games']}\n"
        f"• Сплиты AN: {res['an_games']} | DK: {res['dk_games']}{oapi_line}\n"
        f"• Сшито матчей: <b>{res['matched_games']}</b> ({res['total_markets']} рынков, киберспорт: {res['esports_markets']})\n"
        f"• Строгих сигналов: <b>{res['signals_count']}</b> (матчей: <b>{res['unique_matches_count']}</b>) | В радаре (7 корзин): <b>{res['radar_count']}</b>\n"
        f"• Обновлено CLV: трекер {res['clv_updated']} / журнал {res['journal_clv_updated']} (+{res['journal_logged']} нов.)"
    )
    await wait_msg.edit_text(summary)

    grouped = group_signals_by_match(res["signals"])
    if grouped:
        for primary, extras in grouped[:5]:
            await message.answer(
                fmt_signal_card(primary, extras),
                reply_markup=signal_track_kb(primary, extras),
            )
        if len(grouped) > 5:
            await message.answer(
                f"Показаны Топ-5 матчей из {len(grouped)} ({res['signals_count']} рынков). "
                "Жми <b>🎯 Сигналы</b> для списка или <b>📤 Экспорт для AI</b> для полного радара."
            )


@router.message(Command("signals"))
@router.message(F.text == "🎯 Сигналы")
async def cmd_signals(message: Message):
    if not is_authorized(message.from_user.id):
        return
    await _send_signals_page(message, page=0)


async def _send_signals_page(target, page: int = 0, edit: bool = False):
    per_page = 5
    total = db.count_latest_signals()
    if total == 0:
        txt = "📭 Строгих сигналов по текущим фильтрам нет. Проверь <b>📤 Экспорт для AI</b> (там широкий радар на 7 корзин) или нажми <b>📡 Скан сейчас</b>."
        if edit:
            await target.edit_text(txt)
        else:
            await target.answer(txt)
        return

    sigs = db.get_latest_signals(limit=per_page, offset=page * per_page)
    last_ts = config.format_display_time(db.get_meta("last_scan_utc", ""))
    pages = (total + per_page - 1) // per_page

    lines = [
        f"🎯 <b>Сигналы (стр. {page + 1}/{pages}, всего {total})</b>\n"
        f"<i>Срез: {last_ts} {config.DISPLAY_TZ_LABEL} | Мин. кэф: {config.MIN_ODDS:.2f}</i>\n"
    ]
    buttons = []
    for s in sigs:
        ev = s["ev_pct"]
        ev_s = f"{ev:+.1f}%" if ev is not None else "OT?"
        ko_disp = config.format_display_time(s["kickoff_utc"], "%d.%m %H:%M")
        d1h = s.get("pin_drift_1h_pct")
        d1h_txt = f", 1ч {d1h:+.1f}%" if d1h is not None and abs(d1h) >= 1.0 else ""
        dq = int(s.get("data_quality") or 50)
        confs = int(s.get("confirmations") or 0)
        lines.append(
            f"<b>#{s['sig_id']}</b> [{s['sport']}] ({ko_disp}) {html.escape(s['match_name'])}\n"
            f"   👉 {html.escape(_short_market_label(s))} @ <b>{s['fonbet_odds']:.2f}</b> "
            f"(fair {s['pin_fair']:.2f}, EV {ev_s}{d1h_txt}, DQ {dq}, {confs}/4) · <code>{html.escape(s['signal'])}</code>"
        )
        short_lbl = f"➕ #{s['sig_id']} {_short_market_label(s)} @ {s['fonbet_odds']:.2f}"
        buttons.append([InlineKeyboardButton(text=short_lbl[:60], callback_data=f"track:{s['sig_id']}:1.0")])

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️ Назад", callback_data=f"sigpage:{page - 1}"))
    if page + 1 < pages:
        nav.append(InlineKeyboardButton(text="Вперёд ➡️", callback_data=f"sigpage:{page + 1}"))
    if nav:
        buttons.append(nav)

    kb = InlineKeyboardMarkup(inline_keyboard=buttons)
    text = "\n".join(lines)
    if edit:
        await target.edit_text(text, reply_markup=kb)
    else:
        await target.answer(text, reply_markup=kb)


@router.callback_query(F.data.startswith("sigpage:"))
async def cb_sigpage(call: CallbackQuery):
    if not is_authorized(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    page = int(call.data.split(":")[1])
    await _send_signals_page(call.message, page=page, edit=True)
    await call.answer()


@router.callback_query(F.data.startswith("track:"))
async def cb_track(call: CallbackQuery):
    if not is_authorized(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    parts = call.data.split(":")
    sig_id = int(parts[1])
    stake = float(parts[2]) if len(parts) > 2 else config.DEFAULT_STAKE
    sig = db.get_signal_by_id(sig_id)
    if not sig:
        await call.answer("Сигнал устарел (был новый скан). Открой свежие сигналы.", show_alert=True)
        return

    bet_id, created = db.track_from_signal(sig, stake=stake)
    if created:
        await asyncio.to_thread(sheets_sync.sync_tracked_bets, db)
        ko_disp = config.format_display_time(sig["kickoff_utc"])
        await call.answer(f"✅ Добавлено в трекер (#{bet_id}, {stake}u)!", show_alert=False)
        await call.message.answer(
            f"📌 <b>Ставка #{bet_id} зафиксирована в трекере ({stake}u)</b>\n"
            f"[{sig['sport']}] <b>{html.escape(sig['match_name'])}</b> ({ko_disp} {config.DISPLAY_TZ_LABEL})\n"
            f"👉 {html.escape(_short_market_label(sig))} @ <b>{sig['fonbet_odds']:.2f}</b> (fair {sig['pin_fair']:.2f})\n"
            f"<i>CLV и результат соберутся автоматически.</i>"
        )
    else:
        await call.answer(f"Уже в трекере (#{bet_id})", show_alert=True)


@router.message(Command("track"))
async def cmd_track_manual(message: Message):
    if not is_authorized(message.from_user.id):
        return
    raw = (message.text or "").replace("/track", "", 1).strip()
    if not raw or "|" not in raw:
        await message.answer(
            "✍️ <b>Ручное добавление ставки в трекер:</b>\n"
            "<code>/track sport | Home - Away | market | side | odds | stake</code>\n\n"
            "Примеры:\n"
            "<code>/track basketball | Barcelona - Virtus Bologna | SPREAD:-6.5 | H2(+6.5) | 1.92 | 1.0</code>\n"
            "<code>/track tennis | Sinner - Alcaraz | ML | 2 | 2.15 | 0.5</code>\n"
            "<code>/track hockey | Barys - Traktor | SPREAD:0 | H2(0) | 1.90 | 0.5</code>"
        )
        return
    parts = [p.strip() for p in raw.split("|")]
    if len(parts) < 5:
        await message.answer("❌ Нужно минимум 5 полей через `|`: sport | match | market | side | odds")
        return
    try:
        sport, match_name, market, side = parts[0], parts[1], parts[2], parts[3]
        odds = float(parts[4].replace(",", "."))
        stake = float(parts[5].replace(",", ".")) if len(parts) >= 6 else config.DEFAULT_STAKE
    except ValueError:
        await message.answer("❌ Проверь формат коэффициента и стейка (числа через точку).")
        return

    bet_id = db.track_manual_bet(sport, match_name, market, side, odds, stake=stake)
    await asyncio.to_thread(sheets_sync.sync_tracked_bets, db)
    await message.answer(
        f"📌 <b>Ручная ставка #{bet_id} добавлена ({stake}u)</b>\n"
        f"[{html.escape(sport)}] <b>{html.escape(match_name)}</b> | {html.escape(side)} @ <b>{odds:.2f}</b>"
    )


@router.message(Command("pending"))
@router.message(F.text == "📌 Мои ставки")
async def cmd_pending(message: Message):
    if not is_authorized(message.from_user.id):
        return
    pending = db.get_pending_bets()
    if not pending:
        await message.answer("📭 Активных ставок (PENDING) сейчас нет.")
        return

    await message.answer(f"📌 <b>Активных ставок в трекере: {len(pending)}</b> (время {config.DISPLAY_TZ_LABEL})")
    for b in pending[:15]:
        ev_s = f"{b['ev_entry']:+.2f}%" if b["ev_entry"] is not None else "n/a"
        clv_s = f"{b['clv_pct']:+.2f}%" if b["clv_pct"] is not None else "n/a"
        ko_disp = config.format_display_time(b["kickoff_utc"])
        txt = (
            f"<b>#{b['id']}</b> [{b['sport'].upper()}] {html.escape(b['match_name'])}\n"
            f"⏰ {ko_disp} {config.DISPLAY_TZ_LABEL} | 👉 <b>{html.escape(b['side'])}</b> @ <b>{b['entry_odds']:.2f}</b> ({b['stake']}u)\n"
            f"EV входа: {ev_s} | Текущий CLV: <b>{clv_s}</b> | <code>{html.escape(b['signal_tags'] or '')}</code>"
        )
        await message.answer(txt, reply_markup=pending_bet_kb(b["id"]))


@router.callback_query(F.data.startswith("settle:"))
async def cb_manual_settle(call: CallbackQuery):
    if not is_authorized(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    _, bet_id_s, status = call.data.split(":")
    updated = db.settle_bet(int(bet_id_s), status, final_score="manual", source="MANUAL")
    if not updated:
        await call.answer("Ставка не найдена", show_alert=True)
        return
    await asyncio.to_thread(sheets_sync.sync_tracked_bets, db)
    emoji = "✅" if status == "WIN" else ("❌" if status == "LOSS" else "♻️")
    await call.message.edit_text(
        f"{emoji} <b>#{updated['id']} рассчитана вручную: {status} ({float(updated['profit'] or 0):+.2f}u)</b>\n"
        f"{html.escape(updated['match_name'])} | {html.escape(updated['side'])} @ {updated['entry_odds']:.2f}"
    )
    await call.answer("Рассчитано!")


@router.callback_query(F.data.startswith("delbet:"))
async def cb_delbet(call: CallbackQuery):
    if not is_authorized(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    bet_id = int(call.data.split(":")[1])
    if db.delete_bet(bet_id):
        await asyncio.to_thread(sheets_sync.sync_tracked_bets, db)
        await call.message.edit_text(f"🗑 Ставка #{bet_id} удалена из трекера.")
    await call.answer()


@router.message(Command("stats"))
@router.message(F.text == "📊 Статистика")
async def cmd_stats(message: Message):
    if not is_authorized(message.from_user.id):
        return
    digest = db.build_feedback_digest()
    await message.answer(f"<pre>{html.escape(digest[:3900])}</pre>")


@router.message(Command("debug_settle"))
async def cmd_debug_settle(message: Message):
    if not is_authorized(message.from_user.id):
        return
    msg = await message.answer("🛠 Диагностирую фиды результатов (Фонбет, NHL API, ESPN)...")
    try:
        report = await asyncio.to_thread(run_settle_diagnostic, db)
        await msg.edit_text(report)
    except Exception as exc:
        await msg.edit_text(f"❌ Ошибка диагностики: <code>{html.escape(str(exc))}</code>")


@router.message(Command("settle"))
@router.message(F.text == "🔄 Проверить результаты")
async def cmd_settle(message: Message):
    if not is_authorized(message.from_user.id):
        return
    if settle_lock.locked():
        await message.answer("⏳ Проверка результатов уже идёт...")
        return
    msg = await message.answer("🔄 Проверяю завершённые матчи (Фонбет Results + ESPN + Odds API)...")
    async with settle_lock:
        try:
            settled, j_settled = await asyncio.to_thread(auto_settle_pending, db)
        except Exception as exc:
            await msg.edit_text(f"❌ Ошибка проверки результатов: <code>{html.escape(str(exc))}</code>")
            return

    diag_s = db.get_meta("last_settle_diag", "")
    diag_line = f"\n<i>Фиды: {html.escape(diag_s)}</i>" if diag_s else ""
    if not settled:
        pend = len(db.get_pending_bets())
        j_txt = f"\n📈 В журнале радара авто-рассчитано: <b>{j_settled}</b>." if j_settled else ""
        await msg.edit_text(
            f"ℹ️ Новых завершённых личных ставок не найдено (PENDING: {pend}).{j_txt}\n"
            f"Если редкая лига не попала в фид — можно рассчитать кнопками в <b>📌 Мои ставки</b>.{diag_line}"
        )
        return

    await asyncio.to_thread(sheets_sync.sync_tracked_bets, db)
    j_txt = f" | В журнале радара: +{j_settled}" if j_settled else ""
    lines = [f"🏁 <b>Рассчитано личных ставок: {len(settled)}{j_txt}</b>\n"]
    for b in settled:
        emoji = "✅" if b["status"] == "WIN" else ("❌" if b["status"] == "LOSS" else "♻️")
        clv_s = f"{b['clv_pct']:+.1f}%" if b["clv_pct"] is not None else "n/a"
        lines.append(
            f"{emoji} <b>#{b['id']} {b['status']}</b> ({float(b['profit'] or 0):+.2f}u | CLV {clv_s})\n"
            f"   {html.escape(b['match_name'])} — счёт <b>{html.escape(b['final_score'] or '-')}</b> [{b['settle_source']}]"
        )
    await msg.edit_text("\n".join(lines))


async def _send_slate_export(target_msg: Message, key: str):
    key = (key or "all").strip().lower()
    last_disp = config.format_display_time(db.get_meta("last_scan_utc", ""))

    if key == "log":
        j_path = os.path.join(config.OUT_DIR, "signal_journal.csv")
        cnt = await asyncio.to_thread(db.export_journal_csv, j_path)
        if cnt == 0:
            await target_msg.answer("📭 Журнал сигналов пока пуст — он наполняется автоматически на каждом скане.")
            return
        await target_msg.answer_document(
            FSInputFile(j_path),
            caption=f"📈 Журнал радара: {cnt} наблюдений (CLV + исходы по корзинам)",
        )
        return

    path, cnt, label = await asyncio.to_thread(export_sport_slate, key, config.OUT_DIR)
    if not path:
        await target_msg.answer("⚠️ Полная база ещё не собрана — нажми сначала <b>📡 Скан сейчас</b>.")
        return
    if cnt == 0:
        await target_msg.answer(f"📭 По фильтру <b>{html.escape(label)}</b> сейчас нет сшитых матчей в окне 48 ч.")
        return
    await target_msg.answer_document(
        FSInputFile(path),
        caption=f"📂 Срез для Ступени 1 AI: {label} ({cnt} рынков · {last_disp} {config.DISPLAY_TZ_LABEL})",
    )


@router.message(Command("export"))
@router.message(F.text == "📤 Экспорт для AI")
async def cmd_export(message: Message):
    if not is_authorized(message.from_user.id):
        return

    # Поддержка прямого аргумента: /export tennis, /export soccer, /export nba, /export all, /export log
    raw_txt = (message.text or "").strip()
    if raw_txt.startswith("/export"):
        parts = raw_txt.split(maxsplit=1)
        if len(parts) == 2 and parts[1].strip():
            await _send_slate_export(message, parts[1].strip())
            return

    os.makedirs(config.OUT_DIR, exist_ok=True)
    digest_path = os.path.join(config.OUT_DIR, "ai_feedback_digest.md")
    with open(digest_path, "w", encoding="utf-8") as f:
        f.write(db.build_feedback_digest())

    radar_csv = os.path.join(config.OUT_DIR, "radar_latest.csv")
    sig_csv = os.path.join(config.OUT_DIR, "signals_latest.csv")
    last_disp = config.format_display_time(db.get_meta("last_scan_utc", ""))

    await message.answer(
        f"📤 <b>Двухступенчатый пакет для AI готов ({config.DISPLAY_TZ_LABEL}).</b>\n"
        "Закинь <b>radar_latest.csv</b> + <b>ai_feedback_digest.md</b> в чат (там все 7 корзин, включая биг-маркеты, PUBLIC_TRAP, SHARP_MONEY и Data Quality):"
    )
    await message.answer_document(
        FSInputFile(digest_path),
        caption="1/3 📊 Статистика трекера + Авто-журнал корзин (Feedback Digest)",
    )
    if os.path.exists(radar_csv):
        await message.answer_document(
            FSInputFile(radar_csv),
            caption=f"2/3 📡 Широкий радар (7 корзин · {last_disp} {config.DISPLAY_TZ_LABEL})",
        )
    if os.path.exists(sig_csv):
        await message.answer_document(
            FSInputFile(sig_csv),
            caption=f"3/3 🎯 Строгие сигналы ({last_disp} {config.DISPLAY_TZ_LABEL})",
        )
    else:
        await message.answer("⚠️ Файлы скана ещё не созданы — нажми <b>📡 Скан сейчас</b>.")

    await message.answer(
        "🔎 <b>Нужен разбор конкретного вида спорта или вся масса (700+ матчей)?</b>\n"
        "Нажми кнопку ниже — пришлю полный срез без обрезки по EV:",
        reply_markup=export_slate_kb(),
    )


@router.callback_query(F.data.startswith("slate:"))
async def cb_slate_export(call: CallbackQuery):
    if not is_authorized(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    key = call.data.split(":", 1)[1]
    await call.answer("Готовлю файл...")
    await _send_slate_export(call.message, key)


# ============================================================================
# ФОНОВЫЕ ЦИКЛЫ 24/7 (АВТОСКАН + CLV + АВТО-РАСЧЁТ)
# ============================================================================

async def background_scan_loop(bot: Bot):
    global last_error_notify_ts
    await asyncio.sleep(5)
    while True:
        try:
            async with scan_lock:
                logger.info("Running scheduled scan...")
                res = await asyncio.to_thread(run_full_scan, db)
                logger.info(
                    "Scan done: matched=%d, signals=%d, radar=%d, esports=%d, alerts=%d, j_logged=%d",
                    res["matched_games"], res["signals_count"], res["radar_count"],
                    res["esports_markets"], len(res["new_alerts"]), res["journal_logged"],
                )
            if res["new_alerts"] and db.is_auto_push_enabled():
                chat_ids = get_notify_chat_ids()
                for cid in chat_ids:
                    for alert_grp in res["new_alerts"][:6]:
                        primary = alert_grp["primary"]
                        extras = alert_grp["extras"]
                        try:
                            await bot.send_message(
                                cid,
                                "🔔 <b>Новый сигнал ICE-EDGE</b>\n" + fmt_signal_card(primary, extras),
                                reply_markup=signal_track_kb(primary, extras),
                            )
                            await asyncio.sleep(0.3)
                        except Exception as send_err:
                            logger.warning("Push failed to %s: %s", cid, send_err)
        except Exception as exc:
            logger.error("Background scan error: %s", exc)
            now_m = time.monotonic()
            if now_m - last_error_notify_ts > 7200:
                last_error_notify_ts = now_m
                for cid in get_notify_chat_ids():
                    try:
                        await bot.send_message(
                            cid,
                            f"⚠️ <b>Автоскан не прошёл (прошлые сигналы сохранены):</b>\n"
                            f"<code>{html.escape(str(exc)[:300])}</code>\n"
                            "Проверь сеть через <code>/health</code>.",
                        )
                    except Exception:
                        pass
        await asyncio.sleep(max(5, config.SCAN_INTERVAL_MIN) * 60)


async def background_settle_loop(bot: Bot):
    await asyncio.sleep(30)
    while True:
        try:
            async with settle_lock:
                settled, j_settled = await asyncio.to_thread(auto_settle_pending, db)
            if j_settled:
                logger.info("Background settle: journal entries settled=%d", j_settled)
            if settled:
                await asyncio.to_thread(sheets_sync.sync_tracked_bets, db)
                chat_ids = get_notify_chat_ids()
                lines = [f"🏁 <b>Авто-расчёт результатов ({len(settled)})</b>\n"]
                for b in settled:
                    emoji = "✅" if b["status"] == "WIN" else ("❌" if b["status"] == "LOSS" else "♻️")
                    clv_s = f"{b['clv_pct']:+.1f}%" if b["clv_pct"] is not None else "n/a"
                    lines.append(
                        f"{emoji} <b>#{b['id']} {b['status']}</b> ({float(b['profit'] or 0):+.2f}u | CLV {clv_s})\n"
                        f"   {html.escape(b['match_name'])} | {html.escape(b['side'])} @ {b['entry_odds']:.2f} "
                        f"→ счёт <b>{html.escape(b['final_score'] or '-')}</b>"
                    )
                msg_text = "\n".join(lines)
                for cid in chat_ids:
                    try:
                        await bot.send_message(cid, msg_text)
                    except Exception as send_err:
                        logger.warning("Settle notify failed: %s", send_err)
        except Exception as exc:
            logger.error("Background settle error: %s", exc)
        await asyncio.sleep(max(5, config.SETTLE_INTERVAL_MIN) * 60)


class IPv4AiohttpSession(AiohttpSession):
    def __init__(self, proxy: Optional[str] = None, **kwargs):
        super().__init__(proxy=proxy, **kwargs)
        self._connector_init["family"] = socket.AF_INET


def resolve_telegram_proxy() -> Optional[str]:
    raw = config.PROXY_TELEGRAM.strip()
    if not raw:
        sys_proxies = urllib.request.getproxies()
        raw = (
            sys_proxies.get("https")
            or sys_proxies.get("http")
            or sys_proxies.get("all")
            or sys_proxies.get("socks")
            or ""
        ).strip()
    if not raw:
        return None
    if "://" not in raw:
        raw = "http://" + raw
    if raw.lower().startswith("socks5h://"):
        raw = "socks5://" + raw[len("socks5h://"):]
    return raw


def preflight_telegram_check(proxy_url: Optional[str]) -> bool:
    url = f"https://api.telegram.org/bot{config.BOT_TOKEN}/getMe"
    sess = requests.Session()
    if proxy_url:
        req_proxy = proxy_url.replace("socks5://", "socks5h://", 1) if proxy_url.startswith("socks5://") else proxy_url
        sess.proxies = {"http": req_proxy, "https": req_proxy}
    try:
        r = sess.get(url, timeout=12)
        if r.status_code == 200 and r.json().get("ok"):
            uname = r.json().get("result", {}).get("username", "unknown")
            logger.info("Связь с Telegram API подтверждена! Бот: @%s (proxy=%s)", uname, proxy_url or "direct")
            return True
        logger.error("Telegram API ответил HTTP %s: %s", r.status_code, r.text[:200])
        return False
    except Exception as exc:
        logger.error("Не удалось подключиться к api.telegram.org: %s", exc)
        return False


async def main():
    global db
    if not config.BOT_TOKEN:
        print("[ОШИБКА] Не задан BOT_TOKEN! Задай переменную BOT_TOKEN в Railway Variables или в файле .env.")
        sys.exit(1)

    tg_proxy = resolve_telegram_proxy()
    logger.info(
        "Запуск ICE-EDGE Bot v1.5.2 (DB=%s, TZ=%s, MIN_ODDS=%.2f, TG proxy=%s)",
        config.DB_PATH, config.DISPLAY_TZ_LABEL, config.MIN_ODDS, tg_proxy or "direct",
    )

    ok = await asyncio.to_thread(preflight_telegram_check, tg_proxy)
    if not ok:
        logger.warning("Повторная попытка подключения к Telegram через 5 сек...")
        await asyncio.sleep(5)

    db = IceEdgeDB(config.DB_PATH)
    session = IPv4AiohttpSession(proxy=tg_proxy)
    bot = Bot(
        token=config.BOT_TOKEN,
        session=session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher()
    dp.include_router(router)

    while True:
        try:
            me = await bot.me()
            logger.info("Авторизован как @%s (id=%s). Запускаю polling и фоновые задачи 24/7...", me.username, me.id)
            break
        except TelegramNetworkError as exc:
            logger.error("Ошибка подключения к Telegram API: %s | Повтор через 10 сек...", exc)
            await asyncio.sleep(10)

    scan_task = asyncio.create_task(background_scan_loop(bot))
    settle_task = asyncio.create_task(background_settle_loop(bot))

    try:
        await dp.start_polling(bot)
    finally:
        scan_task.cancel()
        settle_task.cancel()
        await bot.session.close()
        db.close()


if __name__ == "__main__":
    if sys.platform == "win32":
        try:
            asyncio.run(main(), loop_factory=asyncio.SelectorEventLoop)
        except TypeError:
            asyncio.run(main())
    else:
        asyncio.run(main())
