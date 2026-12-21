#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SQLite база v1.5: история Pinnacle, кэш The Odds API, сигналы, радар, трекер, CLV, Signal Journal."""

import csv
import datetime as dt
import os
import sqlite3
from typing import Any, Dict, List, Optional, Tuple

import config


class IceEdgeDB:
    def __init__(self, path: str):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.path = path
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self):
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS pinnacle_odds (
                matchup_id INTEGER NOT NULL,
                market_key TEXT NOT NULL,
                side TEXT NOT NULL,
                sport TEXT,
                league TEXT,
                match_name TEXT,
                kickoff_utc TEXT,
                open_odds REAL NOT NULL,
                open_ts TEXT NOT NULL,
                last_odds REAL NOT NULL,
                last_ts TEXT NOT NULL,
                runs INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY (matchup_id, market_key, side)
            );

            CREATE TABLE IF NOT EXISTS pinnacle_snapshots (
                matchup_id INTEGER NOT NULL,
                market_key TEXT NOT NULL,
                side TEXT NOT NULL,
                ts_epoch INTEGER NOT NULL,
                odds REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_pin_snap_lookup
                ON pinnacle_snapshots (matchup_id, market_key, side, ts_epoch);

            CREATE TABLE IF NOT EXISTS odds_api_cache (
                sport_key TEXT PRIMARY KEY,
                fetched_epoch INTEGER NOT NULL,
                payload_json TEXT NOT NULL,
                events_count INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS latest_signals (
                sig_id INTEGER PRIMARY KEY AUTOINCREMENT,
                scan_ts TEXT NOT NULL,
                pinnacle_matchup_id INTEGER,
                fonbet_event_id INTEGER,
                sport TEXT,
                league TEXT,
                kickoff_utc TEXT,
                match_name TEXT,
                market TEXT,
                side TEXT,
                pin_open REAL,
                pin_now REAL,
                pin_drift_pct REAL,
                pin_drift_1h_pct REAL,
                pin_margin_pct REAL,
                pin_fair REAL,
                fonbet_odds REAL,
                ev_pct REAL,
                ext_fair REAL,
                ext_books INTEGER DEFAULT 0,
                ext_ev_pct REAL,
                ext_status TEXT,
                an_tkt REAL,
                an_mny REAL,
                an_diff REAL,
                dk_tkt REAL,
                dk_mny REAL,
                dk_diff REAL,
                runs INTEGER,
                signal TEXT,
                baskets TEXT,
                confirmations INTEGER DEFAULT 0,
                data_quality INTEGER DEFAULT 50,
                split_conf TEXT,
                note TEXT
            );

            CREATE TABLE IF NOT EXISTS pushed_alerts (
                alert_key TEXT PRIMARY KEY,
                last_ev REAL,
                last_drift REAL,
                pushed_utc TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS tracked_bets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_utc TEXT NOT NULL,
                kickoff_utc TEXT NOT NULL,
                sport TEXT NOT NULL,
                league TEXT,
                match_name TEXT NOT NULL,
                market TEXT NOT NULL,
                side TEXT NOT NULL,
                pinnacle_matchup_id INTEGER,
                fonbet_event_id INTEGER,
                entry_odds REAL NOT NULL,
                pin_open REAL,
                pin_entry_fair REAL,
                pin_margin_pct REAL,
                ev_entry REAL,
                pin_close_fair REAL,
                clv_pct REAL,
                an_tkt REAL,
                an_mny REAL,
                an_diff REAL,
                dk_tkt REAL,
                dk_mny REAL,
                dk_diff REAL,
                signal_tags TEXT,
                stake REAL NOT NULL DEFAULT 1.0,
                status TEXT NOT NULL DEFAULT 'PENDING',
                final_score TEXT,
                profit REAL,
                settled_utc TEXT,
                settle_source TEXT,
                note TEXT
            );

            CREATE TABLE IF NOT EXISTS signal_journal (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                alert_key TEXT UNIQUE NOT NULL,
                detected_utc TEXT NOT NULL,
                detected_epoch INTEGER NOT NULL,
                kickoff_utc TEXT NOT NULL,
                sport TEXT NOT NULL,
                league TEXT,
                match_name TEXT NOT NULL,
                market TEXT NOT NULL,
                side TEXT NOT NULL,
                pinnacle_matchup_id INTEGER,
                fonbet_event_id INTEGER,
                baskets TEXT,
                signal_tags TEXT,
                confirmations INTEGER DEFAULT 0,
                data_quality INTEGER DEFAULT 50,
                split_conf TEXT,
                fonbet_at_detect REAL NOT NULL,
                pin_at_detect REAL,
                pin_fair_at_detect REAL,
                ev_at_detect REAL,
                ext_fair REAL,
                ext_books INTEGER DEFAULT 0,
                ext_status TEXT,
                pin_after_1h REAL,
                pin_close_fair REAL,
                clv_close_pct REAL,
                an_diff REAL,
                dk_diff REAL,
                status TEXT NOT NULL DEFAULT 'PENDING',
                final_score TEXT,
                hypothetical_profit REAL,
                settled_utc TEXT,
                settle_source TEXT,
                note TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_journal_status ON signal_journal (status, kickoff_utc);

            CREATE TABLE IF NOT EXISTS bot_meta (
                key TEXT PRIMARY KEY,
                value TEXT
            );
        """)

        # Безопасная миграция со старых версий БД (v1.0 - v1.4)
        self._ensure_columns("latest_signals", [
            ("pinnacle_matchup_id", "INTEGER"),
            ("fonbet_event_id", "INTEGER"),
            ("pin_drift_1h_pct", "REAL"),
            ("an_tkt", "REAL"),
            ("an_mny", "REAL"),
            ("an_diff", "REAL"),
            ("dk_tkt", "REAL"),
            ("dk_mny", "REAL"),
            ("dk_diff", "REAL"),
            ("baskets", "TEXT"),
            ("confirmations", "INTEGER DEFAULT 0"),
            ("data_quality", "INTEGER DEFAULT 50"),
            ("split_conf", "TEXT"),
            ("ext_fair", "REAL"),
            ("ext_books", "INTEGER DEFAULT 0"),
            ("ext_ev_pct", "REAL"),
            ("ext_status", "TEXT"),
        ])
        self._ensure_columns("signal_journal", [
            ("ext_fair", "REAL"),
            ("ext_books", "INTEGER DEFAULT 0"),
            ("ext_status", "TEXT"),
        ])
        self.conn.commit()

    def _ensure_columns(self, table: str, migrations: List[Tuple[str, str]]):
        cols = {row["name"] for row in self.conn.execute(f"PRAGMA table_info({table})").fetchall()}
        for col_name, col_type in migrations:
            if col_name not in cols:
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_type}")

    def set_meta(self, key: str, value: str):
        self.conn.execute(
            "INSERT OR REPLACE INTO bot_meta (key, value) VALUES (?, ?)", (key, value)
        )
        self.conn.commit()

    def get_meta(self, key: str, default: str = "") -> str:
        row = self.conn.execute("SELECT value FROM bot_meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def is_auto_push_enabled(self) -> bool:
        val = self.get_meta("auto_push_enabled", "")
        if val == "1":
            return True
        if val == "0":
            return False
        return config.AUTO_PUSH_ENABLED

    def set_auto_push_enabled(self, enabled: bool):
        self.set_meta("auto_push_enabled", "1" if enabled else "0")

    def create_backup_file(self, dst_path: str):
        os.makedirs(os.path.dirname(os.path.abspath(dst_path)), exist_ok=True)
        if os.path.exists(dst_path):
            os.remove(dst_path)
        dst_conn = sqlite3.connect(dst_path)
        try:
            self.conn.backup(dst_conn)
        finally:
            dst_conn.close()

    # --- The Odds API Cache & Daily Quota ---

    def get_odds_api_cache(self, sport_key: str) -> Optional[dict]:
        row = self.conn.execute(
            "SELECT sport_key, fetched_epoch, payload_json, events_count FROM odds_api_cache WHERE sport_key = ?",
            (sport_key,),
        ).fetchone()
        return dict(row) if row else None

    def set_odds_api_cache(self, sport_key: str, fetched_epoch: int, payload_json: str, events_count: int):
        self.conn.execute(
            """INSERT OR REPLACE INTO odds_api_cache
               (sport_key, fetched_epoch, payload_json, events_count)
               VALUES (?, ?, ?, ?)""",
            (sport_key, int(fetched_epoch), payload_json, int(events_count)),
        )
        self.conn.commit()

    def get_all_odds_api_cache(self, max_age_sec: int, now_epoch: int) -> List[dict]:
        cutoff = int(now_epoch) - int(max_age_sec)
        rows = self.conn.execute(
            "SELECT sport_key, fetched_epoch, payload_json, events_count FROM odds_api_cache WHERE fetched_epoch >= ?",
            (cutoff,),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_odds_api_daily_spent(self, utc_date_str: str) -> int:
        raw = self.get_meta(f"odds_api_spent_{utc_date_str}", "0")
        try:
            return int(raw)
        except ValueError:
            return 0

    def add_odds_api_daily_spent(self, utc_date_str: str, delta: int) -> int:
        cur = self.get_odds_api_daily_spent(utc_date_str)
        new_val = cur + max(0, int(delta))
        self.set_meta(f"odds_api_spent_{utc_date_str}", str(new_val))
        return new_val

    # --- Pinnacle History & Rolling 1h Snapshots ---

    def record_and_get_open(
        self,
        matchup_id: int,
        market_key: str,
        side: str,
        sport: str,
        league: str,
        match_name: str,
        kickoff_utc: str,
        now_odds: float,
        now_ts: str,
    ) -> Tuple[float, int]:
        row = self.conn.execute(
            "SELECT open_odds, runs FROM pinnacle_odds "
            "WHERE matchup_id = ? AND market_key = ? AND side = ?",
            (matchup_id, market_key, side),
        ).fetchone()
        if row is None:
            self.conn.execute(
                """INSERT INTO pinnacle_odds
                   (matchup_id, market_key, side, sport, league, match_name,
                    kickoff_utc, open_odds, open_ts, last_odds, last_ts, runs)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)""",
                (matchup_id, market_key, side, sport, league, match_name,
                 kickoff_utc, now_odds, now_ts, now_odds, now_ts),
            )
            return now_odds, 1
        open_odds, runs = float(row["open_odds"]), int(row["runs"]) + 1
        self.conn.execute(
            """UPDATE pinnacle_odds
               SET last_odds = ?, last_ts = ?, runs = ?
               WHERE matchup_id = ? AND market_key = ? AND side = ?""",
            (now_odds, now_ts, runs, matchup_id, market_key, side),
        )
        return open_odds, runs

    def record_snapshot_and_get_1h_drift(
        self,
        matchup_id: int,
        market_key: str,
        side: str,
        now_odds: float,
        now_epoch: int,
    ) -> Optional[float]:
        rows = self.conn.execute(
            """SELECT ts_epoch, odds FROM pinnacle_snapshots
               WHERE matchup_id = ? AND market_key = ? AND side = ? AND ts_epoch >= ?
               ORDER BY ts_epoch DESC""",
            (matchup_id, market_key, side, now_epoch - 7800),
        ).fetchall()

        should_insert = True
        if rows and (now_epoch - int(rows[0]["ts_epoch"])) < 600:
            should_insert = False

        if should_insert:
            self.conn.execute(
                """INSERT INTO pinnacle_snapshots (matchup_id, market_key, side, ts_epoch, odds)
                   VALUES (?, ?, ?, ?, ?)""",
                (matchup_id, market_key, side, now_epoch, now_odds),
            )

        target_ts = now_epoch - 3600
        best_odds: Optional[float] = None
        best_dist = 999999
        for r in rows:
            age = now_epoch - int(r["ts_epoch"])
            if 1800 <= age <= 7200:
                dist = abs(int(r["ts_epoch"]) - target_ts)
                if dist < best_dist:
                    best_dist = dist
                    best_odds = float(r["odds"])

        if best_odds and best_odds > 0:
            return round(((now_odds / best_odds) - 1.0) * 100.0, 2)
        return None

    def cleanup_old(self, cutoff_iso: str, now_epoch: int):
        self.conn.execute("DELETE FROM pinnacle_odds WHERE kickoff_utc < ?", (cutoff_iso,))
        self.conn.execute("DELETE FROM pushed_alerts WHERE pushed_utc < ?", (cutoff_iso,))
        self.conn.execute("DELETE FROM pinnacle_snapshots WHERE ts_epoch < ?", (now_epoch - 14400,))
        self.conn.execute("DELETE FROM odds_api_cache WHERE fetched_epoch < ?", (now_epoch - 172800,))
        journal_cutoff = (
            dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=config.JOURNAL_RETENTION_DAYS)
        ).strftime("%Y-%m-%d %H:%M")
        self.conn.execute("DELETE FROM signal_journal WHERE kickoff_utc < ?", (journal_cutoff,))
        self.conn.commit()

    # --- Latest Signals ---

    def replace_latest_signals(self, signals: List[dict], scan_ts: str) -> List[dict]:
        self.conn.execute("DELETE FROM latest_signals")
        stored: List[dict] = []
        for s in signals:
            d1h = s.get("pin_drift_1h_%")
            cur = self.conn.execute(
                """INSERT INTO latest_signals (
                    scan_ts, pinnacle_matchup_id, fonbet_event_id,
                    sport, league, kickoff_utc, match_name, market, side,
                    pin_open, pin_now, pin_drift_pct, pin_drift_1h_pct, pin_margin_pct, pin_fair,
                    fonbet_odds, ev_pct, ext_fair, ext_books, ext_ev_pct, ext_status,
                    an_tkt, an_mny, an_diff,
                    dk_tkt, dk_mny, dk_diff, runs, signal, baskets, confirmations, data_quality, split_conf, note
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    scan_ts,
                    s.get("pinnacle_matchup_id"),
                    s.get("fonbet_event_id"),
                    s["sport"], s["league"], s["kickoff_utc"], s["match"], s["market"], s["side"],
                    s["pin_open"], s["pin_now"], s["pin_drift_%"],
                    float(d1h) if isinstance(d1h, (int, float)) else None,
                    s["pin_margin_%"], s["pin_fair"],
                    s["fonbet_odds"],
                    s["ev_%"] if isinstance(s["ev_%"], (int, float)) else None,
                    _opt_float(s.get("ext_fair")),
                    int(s.get("ext_books") or 0),
                    _opt_float(s.get("ext_ev_%")),
                    s.get("ext_status", ""),
                    _opt_float(s.get("an_tkt_%")), _opt_float(s.get("an_mny_%")), _opt_float(s.get("an_diff")),
                    _opt_float(s.get("dk_tkt_%")), _opt_float(s.get("dk_mny_%")), _opt_float(s.get("dk_diff")),
                    s["runs"], s["signal"],
                    s.get("baskets", ""),
                    int(s.get("confirmations") or 0),
                    int(s.get("data_quality") or 50),
                    s.get("split_conf", "NONE"),
                    s.get("note", ""),
                ),
            )
            item = dict(s)
            item["sig_id"] = cur.lastrowid
            stored.append(item)
        self.conn.commit()
        return stored

    def get_latest_signals(self, limit: int = 50, offset: int = 0) -> List[dict]:
        rows = self.conn.execute(
            "SELECT * FROM latest_signals ORDER BY sig_id ASC LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
        return [dict(r) for r in rows]

    def count_latest_signals(self) -> int:
        row = self.conn.execute("SELECT COUNT(*) AS c FROM latest_signals").fetchone()
        return int(row["c"]) if row else 0

    def get_signal_by_id(self, sig_id: int) -> Optional[dict]:
        row = self.conn.execute(
            "SELECT * FROM latest_signals WHERE sig_id = ?", (sig_id,)
        ).fetchone()
        return dict(row) if row else None

    def should_push_alert(self, sig: dict, min_ev_push: float, now_iso: str) -> bool:
        ev = sig.get("ev_%")
        ev_is_num = isinstance(ev, (int, float))
        ev_val = float(ev) if ev_is_num else -99.0
        drift = float(sig.get("pin_drift_%") or 0.0)
        tags = sig.get("signal", "")
        baskets = sig.get("baskets", "")
        confs = int(sig.get("confirmations") or 0)
        fon_odds = float(sig.get("fonbet_odds") or 0.0)

        ev_ok_steam = (not ev_is_num) or (ev_val >= config.STEAM_RLM_MIN_EV)
        ev_ok_both = (not ev_is_num) or (ev_val >= config.BOTH_SHARP_MIN_EV)
        ev_ok_contrarian = (not ev_is_num) or (ev_val >= config.CONTRARIAN_SIGNAL_MIN_EV)

        if fon_odds < config.MIN_ODDS:
            qualifies = ev_is_num and ev_val >= max(min_ev_push, config.MIN_EV_LOW_ODDS_PCT)
        else:
            qualifies = (
                (ev_is_num and ev_val >= min_ev_push)
                or (("EARLY_STEAM" in tags or "CONFIRMED_STEAM" in tags or "RLM" in tags) and ev_ok_steam)
                or ("BOTH_SHARP" in tags and ev_ok_both)
                or ("SHARP_CONSENSUS" in baskets and confs >= 2 and ev_ok_both)
                or (("PUBLIC_TRAP" in baskets or "FAV_DRIFT_UP" in baskets) and confs >= 2 and ev_ok_contrarian)
            )
        if not qualifies:
            return False

        mid = sig.get("pinnacle_matchup_id")
        mname = sig.get("match_name") or sig.get("match") or ""
        key = f"match:{mid}" if mid else f"match:{mname}|{sig.get('kickoff_utc', '')}"
        row = self.conn.execute(
            "SELECT last_ev, last_drift FROM pushed_alerts WHERE alert_key = ?", (key,)
        ).fetchone()
        if row is None:
            self.conn.execute(
                "INSERT INTO pushed_alerts (alert_key, last_ev, last_drift, pushed_utc) VALUES (?, ?, ?, ?)",
                (key, ev_val, drift, now_iso),
            )
            self.conn.commit()
            return True

        old_ev = float(row["last_ev"])
        old_drift = float(row["last_drift"])
        if (ev_is_num and ev_val >= old_ev + 2.0 and ev_val >= min_ev_push) or (drift <= old_drift - 4.0 and ev_ok_steam):
            self.conn.execute(
                "UPDATE pushed_alerts SET last_ev = ?, last_drift = ?, pushed_utc = ? WHERE alert_key = ?",
                (ev_val, drift, now_iso, key),
            )
            self.conn.commit()
            return True
        return False

    # --- Signal Journal ---

    def log_journal_entries(self, radar_rows: List[dict], now_iso: str, now_epoch: int) -> int:
        inserted = 0
        for r in radar_rows:
            mid = r.get("pinnacle_matchup_id")
            if not mid:
                continue
            akey = f"{mid}|{r['market']}|{r['side']}"
            ev_val = r.get("ev_%")
            ev_num = float(ev_val) if isinstance(ev_val, (int, float)) else None
            cur = self.conn.execute(
                """INSERT OR IGNORE INTO signal_journal (
                    alert_key, detected_utc, detected_epoch, kickoff_utc,
                    sport, league, match_name, market, side,
                    pinnacle_matchup_id, fonbet_event_id,
                    baskets, signal_tags, confirmations, data_quality, split_conf,
                    fonbet_at_detect, pin_at_detect, pin_fair_at_detect, ev_at_detect,
                    ext_fair, ext_books, ext_status,
                    pin_close_fair, clv_close_pct, an_diff, dk_diff, status, note
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?)""",
                (
                    akey, now_iso, now_epoch, r["kickoff_utc"],
                    r["sport"], r.get("league", ""), r["match"], r["market"], r["side"],
                    mid, r.get("fonbet_event_id"),
                    r.get("baskets", ""), r.get("signal", ""),
                    int(r.get("confirmations") or 0), int(r.get("data_quality") or 50),
                    r.get("split_conf", "NONE"),
                    float(r["fonbet_odds"]), float(r["pin_now"]), float(r["pin_fair"]), ev_num,
                    _opt_float(r.get("ext_fair")), int(r.get("ext_books") or 0), r.get("ext_status", ""),
                    float(r["pin_fair"]), ev_num,
                    _opt_float(r.get("an_diff")), _opt_float(r.get("dk_diff")),
                    r.get("note", ""),
                ),
            )
            if cur.rowcount > 0:
                inserted += 1
        if inserted:
            self.conn.commit()
        return inserted

    def update_journal_from_pinnacle(
        self,
        pin_events: List[dict],
        now_utc: dt.datetime,
        now_epoch: int,
    ) -> int:
        pending = self.get_pending_journal()
        if not pending:
            return 0
        by_mid = {int(ev["matchup_id"]): ev for ev in pin_events}
        updated = 0
        for row in pending:
            mid = row.get("pinnacle_matchup_id")
            if not mid or int(mid) not in by_mid:
                continue
            ev = by_mid[int(mid)]
            if ev["kickoff_dt"] < now_utc - dt.timedelta(minutes=2):
                continue
            mkt = ev["markets"].get(row["market"])
            if not mkt:
                continue
            sinfo = mkt.get(row["side"])
            if not sinfo:
                continue

            pin_now = round(float(sinfo["odds"]), 3)
            close_fair = round(float(sinfo["fair_odds"]), 3)
            entry_odds = float(row["fonbet_at_detect"])
            if "OT_vs_REG" in (row.get("note") or ""):
                clv = None
            else:
                clv = round(((entry_odds / close_fair) - 1.0) * 100.0, 2)

            pin_1h = row.get("pin_after_1h")
            if pin_1h is None and (now_epoch - int(row["detected_epoch"])) >= 3000:
                pin_1h = pin_now

            self.conn.execute(
                """UPDATE signal_journal
                   SET pin_after_1h = ?, pin_close_fair = ?, clv_close_pct = ?
                   WHERE id = ?""",
                (pin_1h, close_fair, clv, row["id"]),
            )
            updated += 1
        if updated:
            self.conn.commit()
        return updated

    def get_pending_journal(self) -> List[dict]:
        rows = self.conn.execute(
            "SELECT * FROM signal_journal WHERE status = 'PENDING' ORDER BY kickoff_utc ASC"
        ).fetchall()
        return [dict(r) for r in rows]

    def get_all_journal(self, limit: int = 3000) -> List[dict]:
        rows = self.conn.execute(
            "SELECT * FROM signal_journal ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def settle_journal_entry(
        self,
        jid: int,
        status: str,
        final_score: str = "",
        source: str = "AUTO",
    ):
        row = self.conn.execute("SELECT fonbet_at_detect FROM signal_journal WHERE id = ?", (jid,)).fetchone()
        if not row:
            return
        st = status.upper()
        odds = float(row["fonbet_at_detect"])
        if st == "WIN":
            profit = round(odds - 1.0, 3)
        elif st == "LOSS":
            profit = -1.0
        else:
            profit = 0.0
        now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        self.conn.execute(
            """UPDATE signal_journal
               SET status = ?, final_score = ?, hypothetical_profit = ?, settled_utc = ?, settle_source = ?
               WHERE id = ?""",
            (st, final_score, profit, now_iso, source, jid),
        )
        self.conn.commit()

    def export_journal_csv(self, dst_path: str) -> int:
        rows = self.get_all_journal(limit=5000)
        os.makedirs(os.path.dirname(os.path.abspath(dst_path)), exist_ok=True)
        fields = [
            "id", "detected_msk2", "kickoff_msk2", "sport", "league", "match_name",
            "market", "side", "baskets", "signal_tags", "confirmations", "data_quality", "split_conf",
            "fonbet_at_detect", "pin_at_detect", "pin_fair_at_detect", "ev_at_detect",
            "ext_fair", "ext_books", "ext_status",
            "pin_after_1h", "pin_close_fair", "clv_close_pct", "an_diff", "dk_diff",
            "status", "final_score", "hypothetical_profit", "settle_source", "note",
        ]
        with open(dst_path, "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            for r in rows:
                out = dict(r)
                out["detected_msk2"] = config.format_display_time(r["detected_utc"])
                out["kickoff_msk2"] = config.format_display_time(r["kickoff_utc"])
                writer.writerow(out)
        return len(rows)

    # --- Tracked Bets & CLV ---

    def track_from_signal(self, sig: dict, stake: float = 1.0) -> Tuple[int, bool]:
        existing = self.conn.execute(
            """SELECT id FROM tracked_bets
               WHERE status = 'PENDING' AND match_name = ? AND market = ? AND side = ?
               AND kickoff_utc = ?""",
            (sig["match_name"], sig["market"], sig["side"], sig["kickoff_utc"]),
        ).fetchone()
        if existing:
            return int(existing["id"]), False

        now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        cur = self.conn.execute(
            """INSERT INTO tracked_bets (
                created_utc, kickoff_utc, sport, league, match_name, market, side,
                pinnacle_matchup_id, fonbet_event_id,
                entry_odds, pin_open, pin_entry_fair, pin_margin_pct, ev_entry,
                pin_close_fair, clv_pct,
                an_tkt, an_mny, an_diff, dk_tkt, dk_mny, dk_diff,
                signal_tags, stake, status, note
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?)""",
            (
                now_iso, sig["kickoff_utc"], sig["sport"], sig.get("league", ""),
                sig["match_name"], sig["market"], sig["side"],
                sig.get("pinnacle_matchup_id"), sig.get("fonbet_event_id"),
                sig["fonbet_odds"], sig.get("pin_open"), sig.get("pin_fair"),
                sig.get("pin_margin_pct"), sig.get("ev_pct"),
                sig.get("pin_fair"), sig.get("ev_pct"),
                sig.get("an_tkt"), sig.get("an_mny"), sig.get("an_diff"),
                sig.get("dk_tkt"), sig.get("dk_mny"), sig.get("dk_diff"),
                sig.get("signal", ""), stake, sig.get("note", ""),
            ),
        )
        self.conn.commit()
        return int(cur.lastrowid), True

    def track_manual_bet(
        self,
        sport: str,
        match_name: str,
        market: str,
        side: str,
        entry_odds: float,
        stake: float = 1.0,
        kickoff_utc: Optional[str] = None,
        note: str = "MANUAL",
    ) -> int:
        now_utc = dt.datetime.now(dt.timezone.utc)
        now_iso = now_utc.strftime("%Y-%m-%d %H:%M:%S")
        ko = kickoff_utc or now_utc.strftime("%Y-%m-%d %H:%M")
        cur = self.conn.execute(
            """INSERT INTO tracked_bets (
                created_utc, kickoff_utc, sport, league, match_name, market, side,
                entry_odds, signal_tags, stake, status, note
            ) VALUES (?, ?, ?, '', ?, ?, ?, ?, 'MANUAL', ?, 'PENDING', ?)""",
            (now_iso, ko, sport.lower(), match_name, market.upper(), side, entry_odds, stake, note),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def update_clv_from_pinnacle(self, pin_events: List[dict], now_utc: dt.datetime) -> int:
        pending = self.get_pending_bets()
        if not pending:
            return 0
        by_mid = {int(ev["matchup_id"]): ev for ev in pin_events}
        updated = 0
        for bet in pending:
            mid = bet.get("pinnacle_matchup_id")
            if not mid or int(mid) not in by_mid:
                continue
            ev = by_mid[int(mid)]
            if ev["kickoff_dt"] < now_utc - dt.timedelta(minutes=2):
                continue
            mkt = ev["markets"].get(bet["market"])
            if not mkt:
                continue
            sinfo = mkt.get(bet["side"])
            if not sinfo:
                continue
            close_fair = round(float(sinfo["fair_odds"]), 3)
            entry_odds = float(bet["entry_odds"])
            if "OT_vs_REG" in (bet.get("note") or ""):
                clv = None
            else:
                clv = round(((entry_odds / close_fair) - 1.0) * 100.0, 2)
            self.conn.execute(
                "UPDATE tracked_bets SET pin_close_fair = ?, clv_pct = ? WHERE id = ?",
                (close_fair, clv, bet["id"]),
            )
            updated += 1
        if updated:
            self.conn.commit()
        return updated

    def get_pending_bets(self) -> List[dict]:
        rows = self.conn.execute(
            "SELECT * FROM tracked_bets WHERE status = 'PENDING' ORDER BY kickoff_utc ASC"
        ).fetchall()
        return [dict(r) for r in rows]

    def get_all_bets(self, limit: int = 500) -> List[dict]:
        rows = self.conn.execute(
            "SELECT * FROM tracked_bets ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_bet_by_id(self, bet_id: int) -> Optional[dict]:
        row = self.conn.execute("SELECT * FROM tracked_bets WHERE id = ?", (bet_id,)).fetchone()
        return dict(row) if row else None

    def settle_bet(
        self,
        bet_id: int,
        status: str,
        final_score: str = "",
        source: str = "MANUAL",
    ) -> Optional[dict]:
        bet = self.get_bet_by_id(bet_id)
        if not bet:
            return None
        status = status.upper()
        stake = float(bet["stake"])
        odds = float(bet["entry_odds"])
        if status == "WIN":
            profit = round(stake * (odds - 1.0), 3)
        elif status == "LOSS":
            profit = round(-stake, 3)
        else:
            profit = 0.0

        now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        self.conn.execute(
            """UPDATE tracked_bets
               SET status = ?, final_score = ?, profit = ?, settled_utc = ?, settle_source = ?
               WHERE id = ?""",
            (status, final_score, profit, now_iso, source, bet_id),
        )
        self.conn.commit()
        return self.get_bet_by_id(bet_id)

    def delete_bet(self, bet_id: int) -> bool:
        cur = self.conn.execute("DELETE FROM tracked_bets WHERE id = ?", (bet_id,))
        self.conn.commit()
        return cur.rowcount > 0

    # --- Feedback Digest (всё время в МСК+2 + статистика Signal Journal + диапазоны кэфов) ---

    def build_feedback_digest(self) -> str:
        bets = self.get_all_bets(limit=1000)
        settled = [b for b in bets if b["status"] in ("WIN", "LOSS", "PUSH")]
        pending = [b for b in bets if b["status"] == "PENDING"]
        journal = self.get_all_journal(limit=3000)

        lines: List[str] = []
        now_disp = config.format_display_time(dt.datetime.now(dt.timezone.utc))
        tz_lbl = config.DISPLAY_TZ_LABEL
        lines.append(f"# ICE-EDGE FEEDBACK DIGEST v1.5 ({now_disp} {tz_lbl})")
        lines.append("")

        if not settled:
            lines.append(f"Рассчитанных личных ставок пока нет. Активных в трекере (PENDING): {len(pending)}.")
            if pending:
                lines.append("")
                lines.append(f"## Активные ставки (PENDING, время {tz_lbl})")
                for b in pending:
                    clv_s = f"{b['clv_pct']:+.2f}%" if b["clv_pct"] is not None else "n/a"
                    ko_disp = config.format_display_time(b["kickoff_utc"])
                    lines.append(
                        f"- #{b['id']} [{b['sport']}] ({ko_disp}) {b['match_name']} | {b['side']} @ {b['entry_odds']:.2f} "
                        f"| EV:{b['ev_entry'] if b['ev_entry'] is not None else 'n/a'} | CLV:{clv_s} | {b['signal_tags']}"
                    )
        else:
            def _agg(subset: List[dict]) -> Dict[str, Any]:
                w = sum(1 for b in subset if b["status"] == "WIN")
                l = sum(1 for b in subset if b["status"] == "LOSS")
                p = sum(1 for b in subset if b["status"] == "PUSH")
                staked = sum(float(b["stake"]) for b in subset if b["status"] in ("WIN", "LOSS"))
                prof = sum(float(b["profit"] or 0.0) for b in subset)
                roi = (prof / staked * 100.0) if staked > 0 else 0.0
                wr = (w / (w + l) * 100.0) if (w + l) > 0 else 0.0
                clvs = [float(b["clv_pct"]) for b in subset if b["clv_pct"] is not None]
                avg_clv = sum(clvs) / len(clvs) if clvs else None
                evs = [float(b["ev_entry"]) for b in subset if b["ev_entry"] is not None]
                avg_ev = sum(evs) / len(evs) if evs else None
                return {
                    "n": len(subset), "w": w, "l": l, "p": p,
                    "wr": wr, "profit": prof, "roi": roi,
                    "avg_clv": avg_clv, "avg_ev": avg_ev,
                }

            ov = _agg(settled)
            clv_txt = f"{ov['avg_clv']:+.2f}%" if ov["avg_clv"] is not None else "n/a"
            ev_txt = f"{ov['avg_ev']:+.2f}%" if ov["avg_ev"] is not None else "n/a"

            lines.append("## 1. Общий итог (личный трекер)")
            lines.append(
                f"- Рассчитано: **{ov['n']}** (`{ov['w']}W - {ov['l']}L - {ov['p']}P`, Winrate **{ov['wr']:.1f}%**) | В игре: {len(pending)}"
            )
            lines.append(
                f"- Профит: **{ov['profit']:+.2f} u** | ROI: **{ov['roi']:+.2f}%** | Avg EV входа: **{ev_txt}** | Avg CLV: **{clv_txt}**"
            )
            lines.append("")

            lines.append("## 2. Разбивка по видам спорта")
            lines.append("| Спорт | Ставок (W-L-P) | Профит | ROI% | Avg CLV% | Статус |")
            lines.append("| :--- | :---: | :---: | :---: | :---: | :---: |")
            for sp in sorted({b["sport"] for b in settled}):
                a = _agg([b for b in settled if b["sport"] == sp])
                c_s = f"{a['avg_clv']:+.2f}%" if a["avg_clv"] is not None else "n/a"
                badge = "нейтрально"
                if a["n"] >= 5 and a["roi"] <= -10.0 and (a["avg_clv"] is None or a["avg_clv"] < 0):
                    badge = "COLD (осторожно)"
                elif a["n"] >= 5 and a["roi"] >= 5.0 and (a["avg_clv"] is None or a["avg_clv"] >= 0):
                    badge = "HOT (приоритет)"
                lines.append(
                    f"| {sp} | {a['n']} ({a['w']}-{a['l']}-{a['p']}) | {a['profit']:+.2f}u | {a['roi']:+.1f}% | {c_s} | {badge} |"
                )
            lines.append("")

            lines.append("## 3. Эффективность сигналов (личный трекер)")
            lines.append("| Сигнал | Ставок (W-L-P) | Профит | ROI% | Avg CLV% |")
            lines.append("| :--- | :---: | :---: | :---: | :---: |")
            for tag in ("EV+", "SHARP_CONSENSUS", "EARLY_STEAM", "CONFIRMED_STEAM", "STEAM", "RLM", "PUBLIC_TRAP", "FAV_DRIFT_UP", "BOTH_SHARP", "MANUAL"):
                sub = [b for b in settled if tag in (b.get("signal_tags") or "")]
                if not sub:
                    continue
                a = _agg(sub)
                c_s = f"{a['avg_clv']:+.2f}%" if a["avg_clv"] is not None else "n/a"
                lines.append(
                    f"| {tag} | {a['n']} ({a['w']}-{a['l']}-{a['p']}) | {a['profit']:+.2f}u | {a['roi']:+.1f}% | {c_s} |"
                )
            lines.append("")

            lines.append("## 4. Диапазоны коэффициентов (личный трекер)")
            buckets = [
                ("1.35 - 1.60", lambda o: o <= 1.60),
                ("1.61 - 2.00", lambda o: 1.60 < o <= 2.00),
                ("2.01 - 3.00", lambda o: 2.00 < o <= 3.00),
                ("3.01+", lambda o: o > 3.00),
            ]
            for label, fn in buckets:
                sub = [b for b in settled if fn(float(b["entry_odds"]))]
                if not sub:
                    continue
                a = _agg(sub)
                c_s = f"{a['avg_clv']:+.2f}%" if a["avg_clv"] is not None else "n/a"
                lines.append(
                    f"- `{label}`: {a['n']} ст. ({a['w']}-{a['l']}-{a['p']}) | {a['profit']:+.2f}u | ROI {a['roi']:+.1f}% | CLV {c_s}"
                )
            lines.append("")

            if pending:
                lines.append(f"## 5. Активные ставки (PENDING, {tz_lbl})")
                for b in pending:
                    clv_s = f"{b['clv_pct']:+.1f}%" if b["clv_pct"] is not None else "n/a"
                    ko_disp = config.format_display_time(b["kickoff_utc"])
                    lines.append(
                        f"- #{b['id']} [{b['sport']}] ({ko_disp}) {b['match_name']} | {b['side']} @ {b['entry_odds']:.2f} "
                        f"(CLV {clv_s}) [{b['signal_tags']}]"
                    )
                lines.append("")

            lines.append("## 6. Последние рассчитанные прогнозы")
            for b in settled[:15]:
                clv_s = f"{b['clv_pct']:+.1f}%" if b["clv_pct"] is not None else "n/a"
                sc = b["final_score"] or "-"
                lines.append(
                    f"- #{b['id']} [{b['sport']}] {b['match_name']} | {b['side']} @ {b['entry_odds']:.2f} -> "
                    f"**{b['status']}** ({sc}, {float(b['profit'] or 0):+.2f}u, CLV {clv_s}) [{b['signal_tags']}]"
                )

        # Раздел 7: Авто-журнал радара по корзинам и диапазонам кэфов
        if journal:
            j_settled = [r for r in journal if r["status"] in ("WIN", "LOSS", "PUSH")]
            lines.append("")
            lines.append(f"## 7. Журнал радара (авто-проверка корзин: всего {len(journal)}, рассчитано {len(j_settled)})")
            lines.append("| Корзина | Всего | Рассчитано (W-L-P) | Hyp. ROI% | Avg CLV% |")
            lines.append("| :--- | :---: | :---: | :---: | :---: |")
            for bname in ("EV+", "SHARP_CONSENSUS", "SHARP_MONEY", "PUBLIC_TRAP", "FAV_DRIFT_UP", "STEAM", "MKT_DISAGREE"):
                sub_all = [r for r in journal if bname in (r.get("baskets") or "")]
                if not sub_all:
                    continue
                sub_set = [r for r in sub_all if r["status"] in ("WIN", "LOSS", "PUSH")]
                w = sum(1 for r in sub_set if r["status"] == "WIN")
                l = sum(1 for r in sub_set if r["status"] == "LOSS")
                p = sum(1 for r in sub_set if r["status"] == "PUSH")
                staked = w + l
                prof = sum(float(r["hypothetical_profit"] or 0.0) for r in sub_set)
                roi_s = f"{(prof / staked * 100.0):+.1f}%" if staked > 0 else "n/a"
                clvs = [float(r["clv_close_pct"]) for r in sub_all if r["clv_close_pct"] is not None]
                clv_s = f"{(sum(clvs) / len(clvs)):+.2f}%" if clvs else "n/a"
                lines.append(
                    f"| {bname} | {len(sub_all)} | {len(sub_set)} ({w}-{l}-{p}) | {roi_s} | {clv_s} |"
                )

            lines.append("")
            lines.append("### 7.1 Журнал радара по диапазонам коэффициентов")
            lines.append("| Диапазон кэфов | Всего | Рассчитано (W-L-P) | Hyp. ROI% | Avg CLV% |")
            lines.append("| :--- | :---: | :---: | :---: | :---: |")
            j_buckets = [
                ("1.35 - 1.60", lambda o: o <= 1.60),
                ("1.61 - 2.00", lambda o: 1.60 < o <= 2.00),
                ("2.01 - 3.00", lambda o: 2.00 < o <= 3.00),
                ("3.01+", lambda o: o > 3.00),
            ]
            for label, fn in j_buckets:
                sub_all = [r for r in journal if fn(float(r["fonbet_at_detect"]))]
                if not sub_all:
                    continue
                sub_set = [r for r in sub_all if r["status"] in ("WIN", "LOSS", "PUSH")]
                w = sum(1 for r in sub_set if r["status"] == "WIN")
                l = sum(1 for r in sub_set if r["status"] == "LOSS")
                p = sum(1 for r in sub_set if r["status"] == "PUSH")
                staked = w + l
                prof = sum(float(r["hypothetical_profit"] or 0.0) for r in sub_set)
                roi_s = f"{(prof / staked * 100.0):+.1f}%" if staked > 0 else "n/a"
                clvs = [float(r["clv_close_pct"]) for r in sub_all if r["clv_close_pct"] is not None]
                clv_s = f"{(sum(clvs) / len(clvs)):+.2f}%" if clvs else "n/a"
                lines.append(
                    f"| {label} | {len(sub_all)} | {len(sub_set)} ({w}-{l}-{p}) | {roi_s} | {clv_s} |"
                )

        return "\n".join(lines)

    def close(self):
        self.conn.commit()
        self.conn.close()


def _opt_float(val) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None
