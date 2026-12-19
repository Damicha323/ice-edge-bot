#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Автоматический сборщик результатов v1.3:
1. Основной источник: Fonbet Results JSON (по точному fonbet_event_id + резервный поиск по названиям команд,
   покрывает все 11 видов спорта, включая киберспорт, гандбол, волейбол, футзал и крикет).
2. Резервный источник: ESPN Public Scoreboard API (с параметром groups=50&limit=300 для полной NCAA D1!).
3. Точный грейдинг 1X2, ML, 1X/X2, SPREAD (включая целые возвраты) и TOTAL.
"""

import datetime as dt
import re
from typing import Dict, List, Optional, Tuple

import config
from db import IceEdgeDB
from scanner import make_session, parse_market_line_from_key, team_similarity

FONBET_RESULTS_URLS = [
    "https://clientsapi01w.bk6bba-resources.com/results/results.json.php?locale=en&lineDate={date}",
    "https://clientsapi02w.bk6bba-resources.com/results/results.json.php?locale=en&lineDate={date}",
    "https://line01w.bk6bba-resources.com/results/results.json.php?locale=en&lineDate={date}",
]

ESPN_LEAGUES = {
    "basketball": [
        ("basketball/nba", ""),
        ("basketball/mens-college-basketball", "&groups=50&limit=300"),
    ],
    "hockey": [("hockey/nhl", "")],
    "nfl": [("football/nfl", "")],
    "baseball": [("baseball/mlb", "")],
    "soccer": [
        ("soccer/eng.1", ""), ("soccer/esp.1", ""), ("soccer/ita.1", ""),
        ("soccer/ger.1", ""), ("soccer/fra.1", ""),
        ("soccer/uefa.champions", ""), ("soccer/uefa.europa", ""),
        ("soccer/uefa.europa.conf", ""), ("soccer/eng.league_cup", ""),
        ("soccer/esp.copa_del_rey", ""),
    ],
}

SCORE_PAIR_RE = re.compile(r"(\d+)\s*:\s*(\d+)")


def parse_score_string(raw: str) -> Tuple[Optional[Tuple[int, int]], Optional[Tuple[int, int]]]:
    if not raw:
        return None, None
    s = str(raw).strip()
    m_main = SCORE_PAIR_RE.search(s)
    if not m_main:
        return None, None
    full = (int(m_main.group(1)), int(m_main.group(2)))
    reg = full

    paren = re.search(r"\(([^)]+)\)", s)
    if paren:
        parts = SCORE_PAIR_RE.findall(paren.group(1))
        low = s.lower()
        if any(k in low for k in ("ot", "so", "pen", "ap", "et")) and len(parts) >= 4:
            r1 = sum(int(a) for a, _ in parts[:3])
            r2 = sum(int(b) for _, b in parts[:3])
            if r1 == r2:
                reg = (r1, r2)
    return full, reg


def fetch_fonbet_results_for_dates(dates: List[str]) -> Tuple[Dict[int, dict], List[dict]]:
    """Возвращает ({event_id: rec}, [all_finished_recs]) для поиска по ID и резервного поиска по именам."""
    sess = make_session(config.PROXY_FONBET)
    if not config.PROXY_FONBET:
        sess.trust_env = False
    sess.headers.update({"Origin": "https://fon.bet", "Referer": "https://fon.bet/"})

    by_id: Dict[int, dict] = {}
    all_recs: List[dict] = []

    for dstr in dates:
        for tpl in FONBET_RESULTS_URLS:
            url = tpl.format(date=dstr)
            try:
                r = sess.get(url, timeout=(8, 18))
                if r.status_code != 200:
                    continue
                data = r.json()
                for ev in data.get("events") or []:
                    eid = ev.get("id")
                    if eid is None:
                        continue
                    st = ev.get("status")
                    score = ev.get("score") or ev.get("scoreComment") or ""
                    if st == 3 or (score and st in (3, "finished", "ended")):
                        rec = {
                            "id": int(eid),
                            "status": st,
                            "score": str(score),
                            "name": ev.get("name", ""),
                            "team1": ev.get("team1", ""),
                            "team2": ev.get("team2", ""),
                        }
                        if not rec["team1"] and " - " in rec["name"]:
                            t1, t2 = rec["name"].split(" - ", 1)
                            rec["team1"], rec["team2"] = t1.strip(), t2.strip()
                        by_id[int(eid)] = rec
                        all_recs.append(rec)
                break
            except Exception:
                continue
    return by_id, all_recs


def fetch_espn_finished_for_sport(sport: str, dates_yyyymmdd: List[str]) -> List[dict]:
    leagues = ESPN_LEAGUES.get(sport, [])
    if not leagues:
        return []
    sess = make_session(config.PROXY_FOREIGN)
    results: List[dict] = []

    for lg, extra_qs in leagues:
        for dstr in dates_yyyymmdd:
            url = f"https://site.api.espn.com/apis/site/v2/sports/{lg}/scoreboard?dates={dstr}{extra_qs}"
            try:
                r = sess.get(url, timeout=14)
                if r.status_code != 200:
                    continue
                for ev in r.json().get("events") or []:
                    comps = ev.get("competitions") or []
                    if not comps:
                        continue
                    comp = comps[0]
                    st_type = ((comp.get("status") or {}).get("type") or {})
                    if not st_type.get("completed"):
                        continue

                    home_t, away_t = None, None
                    for c in comp.get("competitors") or []:
                        if c.get("homeAway") == "home":
                            home_t = c
                        elif c.get("homeAway") == "away":
                            away_t = c
                    if not home_t or not away_t:
                        continue

                    h_name = (home_t.get("team") or {}).get("displayName", "")
                    a_name = (away_t.get("team") or {}).get("displayName", "")
                    try:
                        hs = int(float(home_t.get("score", 0)))
                        as_ = int(float(away_t.get("score", 0)))
                    except (TypeError, ValueError):
                        continue

                    reg_hs, reg_as = hs, as_
                    detail = (st_type.get("shortDetail") or "").lower()
                    if any(k in detail for k in ("ot", "so", "pen", "aet")):
                        h_ls = home_t.get("linescores") or []
                        a_ls = away_t.get("linescores") or []
                        reg_periods = 3 if sport == "hockey" else (2 if sport == "soccer" else 4)
                        if len(h_ls) >= reg_periods and len(a_ls) >= reg_periods:
                            try:
                                reg_hs = sum(int(float(x.get("value", 0))) for x in h_ls[:reg_periods])
                                reg_as = sum(int(float(x.get("value", 0))) for x in a_ls[:reg_periods])
                            except (TypeError, ValueError):
                                pass

                    results.append({
                        "sport": sport,
                        "home": h_name,
                        "away": a_name,
                        "full": (hs, as_),
                        "reg": (reg_hs, reg_as),
                        "score_str": f"{hs}:{as_}" + (f" (reg {reg_hs}:{reg_as})" if (hs, as_) != (reg_hs, reg_as) else ""),
                    })
            except Exception:
                continue
    return results


def grade_bet(
    sport: str,
    market: str,
    side: str,
    full_score: Tuple[int, int],
    reg_score: Tuple[int, int],
    note: str = "",
) -> Optional[str]:
    use_reg = False
    if sport in ("soccer", "futsal", "handball"):
        use_reg = True
    elif sport == "hockey":
        if market in ("1X2", "DC", "SPREAD:0") or "OT_vs_REG" in (note or ""):
            use_reg = True

    h, a = reg_score if use_reg else full_score
    m = market.upper()

    if m == "1X2":
        if side == "1":
            return "WIN" if h > a else "LOSS"
        if side == "X":
            return "WIN" if h == a else "LOSS"
        if side == "2":
            return "WIN" if a > h else "LOSS"

    if m == "ML":
        if h == a:
            return "PUSH"
        if side == "1":
            return "WIN" if h > a else "LOSS"
        if side == "2":
            return "WIN" if a > h else "LOSS"

    if m == "DC":
        if side == "1X":
            return "WIN" if h >= a else "LOSS"
        if side == "X2":
            return "WIN" if a >= h else "LOSS"

    if m.startswith("SPREAD:"):
        lm = re.search(r"\(([+-]?\d+(?:\.\d+)?)\)", side)
        if not lm:
            return None
        line = float(lm.group(1))
        if side.startswith("H1("):
            diff = (h + line) - a
        elif side.startswith("H2("):
            diff = (a + line) - h
        else:
            return None
        if abs(diff) < 1e-6:
            return "PUSH"
        return "WIN" if diff > 0 else "LOSS"

    if m.startswith("TOTAL:"):
        line = parse_market_line_from_key(m)
        if line is None:
            return None
        tot = h + a
        if abs(tot - line) < 1e-6:
            return "PUSH"
        if side.startswith("OVER"):
            return "WIN" if tot > line else "LOSS"
        if side.startswith("UNDER"):
            return "WIN" if tot < line else "LOSS"

    return None


def _resolve_match_score(
    item: dict,
    fon_by_id: Dict[int, dict],
    fon_all: List[dict],
    espn_by_sport: Dict[str, List[dict]],
) -> Tuple[Optional[Tuple[int, int]], Optional[Tuple[int, int]], str, str]:
    full_sc, reg_sc = None, None
    score_str, src = "", ""

    feid = item.get("fonbet_event_id")
    if feid and int(feid) in fon_by_id:
        res = fon_by_id[int(feid)]
        full_sc, reg_sc = parse_score_string(res["score"])
        if full_sc:
            return full_sc, reg_sc, res["score"], "AUTO_FONBET"

    if fon_all and " - " in item["match_name"]:
        h_name, a_name = item["match_name"].split(" - ", 1)
        best_f, best_sc = None, 0.0
        for fr in fon_all:
            if not fr["team1"] or not fr["team2"]:
                continue
            sh = team_similarity(h_name, fr["team1"])
            sa = team_similarity(a_name, fr["team2"])
            if sh >= 0.65 and sa >= 0.65:
                sc = 0.5 * (sh + sa)
                if sc > best_sc:
                    best_sc, best_f = sc, fr
        if best_f and best_sc >= 0.78:
            full_sc, reg_sc = parse_score_string(best_f["score"])
            if full_sc:
                return full_sc, reg_sc, best_f["score"], "AUTO_FONBET_NAME"

    if item["sport"] in espn_by_sport and " - " in item["match_name"]:
        h_name, a_name = item["match_name"].split(" - ", 1)
        best_m, best_sc = None, 0.0
        for er in espn_by_sport[item["sport"]]:
            sh = team_similarity(h_name, er["home"])
            sa = team_similarity(a_name, er["away"])
            if sh >= 0.60 and sa >= 0.60:
                sc = 0.5 * (sh + sa)
                if sc > best_sc:
                    best_sc, best_m = sc, er
        if best_m and best_sc >= 0.72:
            return best_m["full"], best_m["reg"], best_m["score_str"], "AUTO_ESPN"

    return None, None, "", ""


def auto_settle_pending(db: IceEdgeDB) -> Tuple[List[dict], int]:
    """
    Рассчитывает личные tracked_bets И фоновый signal_journal за один проход API.
    Возвращает (settled_bets, settled_journal_count).
    """
    pending_bets = db.get_pending_bets()
    pending_journal = db.get_pending_journal()
    if not pending_bets and not pending_journal:
        return [], 0

    now_utc = dt.datetime.now(dt.timezone.utc)
    cutoff = now_utc - dt.timedelta(minutes=95)
    dates_needed = set()
    sports_needed = set()

    eligible_bets = []
    for b in pending_bets:
        try:
            ko = dt.datetime.strptime(b["kickoff_utc"], "%Y-%m-%d %H:%M").replace(tzinfo=dt.timezone.utc)
        except ValueError:
            continue
        if ko <= cutoff:
            eligible_bets.append(b)
            for d_off in (-1, 0, 1):
                dates_needed.add((ko + dt.timedelta(days=d_off)).strftime("%Y-%m-%d"))
            sports_needed.add(b["sport"])

    eligible_journal = []
    for j in pending_journal:
        try:
            ko = dt.datetime.strptime(j["kickoff_utc"], "%Y-%m-%d %H:%M").replace(tzinfo=dt.timezone.utc)
        except ValueError:
            continue
        if ko <= cutoff:
            eligible_journal.append(j)
            for d_off in (-1, 0, 1):
                dates_needed.add((ko + dt.timedelta(days=d_off)).strftime("%Y-%m-%d"))
            sports_needed.add(j["sport"])

    if not eligible_bets and not eligible_journal:
        return [], 0

    # Ограничиваем глубину дат (последние 5 уникальных дат, чтобы не перегружать API)
    sorted_dates = sorted(dates_needed)[-5:]
    fon_by_id, fon_all = fetch_fonbet_results_for_dates(sorted_dates)

    espn_dates = sorted({d.replace("-", "") for d in sorted_dates})
    espn_by_sport: Dict[str, List[dict]] = {}
    for sp in sports_needed:
        if sp in ESPN_LEAGUES:
            espn_by_sport[sp] = fetch_espn_finished_for_sport(sp, espn_dates)

    settled_out: List[dict] = []
    for b in eligible_bets:
        full_sc, reg_sc, score_str, src = _resolve_match_score(b, fon_by_id, fon_all, espn_by_sport)
        if full_sc is None or reg_sc is None:
            continue
        outcome = grade_bet(
            sport=b["sport"], market=b["market"], side=b["side"],
            full_score=full_sc, reg_score=reg_sc, note=b.get("note") or "",
        )
        if outcome:
            updated = db.settle_bet(b["id"], outcome, final_score=score_str, source=src)
            if updated:
                settled_out.append(updated)

    journal_settled = 0
    for j in eligible_journal:
        full_sc, reg_sc, score_str, src = _resolve_match_score(j, fon_by_id, fon_all, espn_by_sport)
        if full_sc is None or reg_sc is None:
            continue
        outcome = grade_bet(
            sport=j["sport"], market=j["market"], side=j["side"],
            full_score=full_sc, reg_score=reg_sc, note=j.get("note") or "",
        )
        if outcome:
            db.settle_journal_entry(j["id"], outcome, final_score=score_str, source=src)
            journal_settled += 1

    return settled_out, journal_settled
