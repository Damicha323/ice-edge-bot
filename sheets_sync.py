#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Опциональная синхронизация трекера ставок с Google Sheets."""

import json
import os
from typing import List

import config
from db import IceEdgeDB

SHEET_HEADERS = [
    "ID", f"Created ({config.DISPLAY_TZ_LABEL})", f"Kickoff ({config.DISPLAY_TZ_LABEL})",
    "Sport", "League", "Match", "Market", "Side", "Entry Odds",
    "Pin Open", "Pin Entry Fair", "EV Entry %", "Pin Close Fair", "CLV %",
    "AN Diff", "DK Diff", "Signals", "Stake", "Status", "Final Score",
    "Profit", "Settle Source", "Note",
]


def is_enabled() -> bool:
    return bool(config.GOOGLE_SHEETS_ID and config.GOOGLE_CREDS_JSON)


def sync_tracked_bets(db: IceEdgeDB) -> bool:
    if not is_enabled():
        return False
    try:
        import gspread
        from google.oauth2.service_account import Credentials
    except ImportError:
        return False

    try:
        scopes = ["https://www.googleapis.com/auth/spreadsheets"]
        raw = config.GOOGLE_CREDS_JSON
        if raw.startswith("{"):
            creds = Credentials.from_service_account_info(json.loads(raw), scopes=scopes)
        elif os.path.exists(raw):
            creds = Credentials.from_service_account_file(raw, scopes=scopes)
        else:
            return False

        gc = gspread.authorize(creds)
        sh = gc.open_by_key(config.GOOGLE_SHEETS_ID)
        try:
            ws = sh.worksheet("Tracked_Bets")
        except gspread.WorksheetNotFound:
            ws = sh.add_worksheet(title="Tracked_Bets", rows=1000, cols=len(SHEET_HEADERS))

        bets = db.get_all_bets(limit=1000)
        rows: List[list] = [SHEET_HEADERS]
        for b in reversed(bets):
            rows.append([
                b["id"],
                config.format_display_time(b["created_utc"]),
                config.format_display_time(b["kickoff_utc"]),
                b["sport"], b.get("league") or "",
                b["match_name"], b["market"], b["side"], b["entry_odds"],
                b.get("pin_open") if b.get("pin_open") is not None else "",
                b.get("pin_entry_fair") if b.get("pin_entry_fair") is not None else "",
                b.get("ev_entry") if b.get("ev_entry") is not None else "",
                b.get("pin_close_fair") if b.get("pin_close_fair") is not None else "",
                b.get("clv_pct") if b.get("clv_pct") is not None else "",
                b.get("an_diff") if b.get("an_diff") is not None else "",
                b.get("dk_diff") if b.get("dk_diff") is not None else "",
                b.get("signal_tags") or "", b["stake"], b["status"],
                b.get("final_score") or "",
                b.get("profit") if b.get("profit") is not None else "",
                b.get("settle_source") or "", b.get("note") or "",
            ])
        ws.clear()
        ws.update(range_name="A1", values=rows)
        return True
    except Exception as exc:
        print(f"[Google Sheets sync warning] {exc}")
        return False
