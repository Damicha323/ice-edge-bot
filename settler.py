#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Автоматический сборщик результатов v1.5 (3 уровня покрытия):
1. Основной источник: Fonbet Results JSON (обновлённые зеркала v2/getByDate + results.json.php,
   поддержка всех 11 видов спорта + извлечение очков/геймов из скобок для волейбола и тенниса).
2. Второй источник: расширенный ESPN Public Scoreboard API (NBA, NCAAB, NHL, NFL, MLB, 30+ футбольных лиг).
3. Третий источник: The Odds API /scores (Евролига, гандбольная Бундеслига, SHL, Liiga, AHL и топ-лиги).
4. Точный грейдинг 1X2, ML, 1X/X2, SPREAD (включая целые возвраты) и TOTAL (в т.ч. очки волейбола и геймы тенниса).
"""

import datetime as dt
import re
from typing import Dict, List, Optional, Tuple

import config
from db import IceEdgeDB
import odds_api
from scanner import make_session, parse_market_line_from_key, team_similarity

FONBET_RESULTS_URLS = [
    "https://clientsapi01w.bk6bba-resources.com/results/v2/getByDate?lang=en&lineDate={date}",
    "https://clientsapi02w.bk6bba-resources.com/results/v2/getByDate?lang=en&lineDate={date}",
    "https://line01w.bk6bba-resources.com/results/v2/getByDate?lang=en&lineDate={date}",
    "https://clientsapi01w.bk6bba-resources.com/results/results.json.php?locale=en&lineDate={date}",
    "https://clientsapi02w.bk6bba-resources.com/results/results.json.php?locale=en&lineDate={date}",
    "https://line01w.bk6bba-resources.com/results/results.json.php?locale=en&lineDate={date}",
    "https://line02w.bk6bba-resources.com/results/results.json.php?locale=en&lineDate={date}",
]

ESPN_LEAGUES = {
    "basketball": [
        ("basketball/nba", ""),
        ("basketball/mens-college-basketball", "&groups=50&limit=300"),
        ("basketball/womens-college-basketball", "&groups=50&limit=200"),
        ("basketball/wnba", ""),
    ],
    "hockey": [
        ("hockey/nhl", ""),
        ("hockey/mens-college-hockey", ""),
    ],
    "nfl": [("football/nfl", "")],
    "baseball": [("baseball/mlb", "")],
    "soccer": [
        ("soccer/eng.1", ""), ("soccer/eng.2", ""), ("soccer/eng.fa", ""), ("soccer/eng.league_cup", ""),
        ("soccer/esp.1", ""), ("soccer/esp.2", ""), ("soccer/esp.copa_del_rey", ""),
        ("soccer/ita.1", ""), ("soccer/ita.2", ""),
        ("soccer/ger.1", ""), ("soccer/ger.2", ""),
        ("soccer/fra.1", ""), ("soccer/fra.2", ""),
        ("soccer/ned.1", ""), ("soccer/por.1", ""), ("soccer/bel.1", ""),
        ("soccer/tur.1", ""), ("soccer/gre.1", ""), ("soccer/sui.1", ""),
        ("soccer/sco.1", ""), ("soccer/aut.1", ""), ("soccer/den.1", ""),
        ("soccer/swe.1", ""), ("soccer/nor.1", ""), ("soccer/rus.1", ""),
        ("soccer/usa.1", ""), ("soccer/mex.1", ""), ("soccer/bra.1", ""),
        ("soccer/arg.1", ""), ("soccer/aus.1", ""), ("soccer/ksa.1", ""),
        ("soccer/uefa.champions", ""), ("soccer/uefa.europa", ""), ("soccer/uefa.europa.conf", ""),
    ],
}

SCORE_PAIR_RE = re.compile(r"(\d+)\s*[:\-]\s*(\d+)")


def parse_score_string(
    raw: str,
) -> Tuple[Optional[Tuple[int, int]], Optional[Tuple[int, int]], Optional[Tuple[int, int]]]:
    if not raw:
        return None, None, None
    s = str(raw).strip()
    m_main = SCORE_PAIR_RE.search(s)
    if not m_main:
        return None, None, None
    full = (int(m_main.group(1)), int(m_main.group(2)))
    reg = full
    sub: Optional[Tuple[int, int]] = None

    paren = re.search(r"\(([^)]+)\)", s)
    if paren:
        parts = SCORE_PAIR_RE.findall(paren.group(1))
        if parts:
            s1 = sum(int(a) for a, _ in parts)
            s2 = sum(int(b) for _, b in parts)
            sub = (s1, s2)
        low = s.lower()
        if any(k in low for k in ("ot", "so", "pen", "ap", "et", "от", "бул", "пен")) and len(parts) >= 4:
            r1 = sum(int(a) for a, _ in parts[:3])
            r2 = sum(int(b) for _, b in parts[:3])
            if r1 == r2:
                reg = (r1, r2)
        elif any(k in low for k in ("ot", "so", "pen", "ap", "et", "от", "бул", "пен")) and len(parts) == 3:
            r1 = sum(int(a) for a, _ in parts[:2])
            r2 = sum(int(b) for _, b in parts[:2])
            if r1 == r2:
                reg = (r1, r2)
    return full, reg, sub


def _extract_fonbet_events_list(data: dict) -> List[dict]:
    if not isinstance(data, dict):
        return []
    evs = data.get("events")
    if isinstance(evs, list):
        return evs
    if isinstance(evs, dict):
        return list(evs.values())
    collected: List[dict] = []
    for sec in data.get("sections") or []:
        if isinstance(sec, dict) and isinstance(sec.get("events"), list):
            collected.extend(sec["events"])
    return collected


def fetch_fonbet_results_for_dates(dates: List[str]) -> Tuple[Dict[int, dict], List[dict]]:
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
                ev_list = _extract_fonbet_events_list(data)
                if not ev_list:
                    continue
                added_here = 0
                for ev in ev_list:
                    if not isinstance(ev, dict):
                        continue
                    eid = ev.get("id") or ev.get("eventId")
                    if eid is None:
                        continue
                    st = ev.get("status")
                    st_str = str(st).lower() if st is not None else ""
                    score = ev.get("score") or ev.get("scoreComment") or ev.get("result") or ""
                    if not score and ev.get("score1") is not None and ev.get("score2") is not None:
                        score = f"{ev['score1']}:{ev['score2']}"
                        if ev.get("comment"):
                            score = f"{score} ({ev['comment']})"
                    is_done = (
                        st in (3, "3", "finished", "ended")
                        or st_str in ("3", "finished", "ended", "completed")
                        or (bool(score) and st is None)
                    )
                    if is_done and score:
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
                        added_here += 1
                if added_here > 0:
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
                        "sub": None,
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
    sub_score: Optional[Tuple[int, int]] = None,
) -> Optional[str]:
    use_reg = False
    if sport in ("soccer", "futsal", "handball"):
        use_reg = True
    elif sport == "hockey":
        if market in ("1X2", "DC", "SPREAD:0") or "OT_vs_REG" in (note or ""):
            use_reg = True

    h, a = reg_score if use_reg else full_score
    m = market.upper()

    if sport == "volleyball":
        if m.startswith("TOTAL:"):
            line = parse_market_line_from_key(m)
            if line is not None and line >= 50.0:
                if sub_score is None:
                    return None
                h, a = sub_score
        elif m.startswith("SPREAD:"):
            lm = re.search(r"\(([+-]?\d+(?:\.\d+)?)\)", side)
            if lm and abs(float(lm.group(1))) >= 3.5:
                if sub_score is None:
                    return None
                h, a = sub_score

    elif sport == "tennis":
        if m.startswith("TOTAL:"):
            line = parse_market_line_from_key(m)
            if line is not None and line >= 10.0:
                if sub_score is None:
                    return None
                h, a = sub_score
        elif m.startswith("SPREAD:"):
            if sub_score is None:
                return None
            h, a = sub_score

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


def _match_in_list(
    h_name: str,
    a_name: str,
    sport: str,
    records: List[dict],
    min_pair_sim: float = 0.72,
    h_key: str = "home",
    a_key: str = "away",
) -> Tuple[Optional[dict], bool]:
    best_m, best_sc, swapped = None, 0.0, False
    allow_swap = sport in ("tennis", "esports")
    for rec in records:
        t1, t2 = rec.get(h_key) or "", rec.get(a_key) or ""
        if not t1 or not t2:
            continue
        sh = team_similarity(h_name, t1)
        sa = team_similarity(a_name, t2)
        if sh >= 0.60 and sa >= 0.60:
            sc = 0.5 * (sh + sa)
            if sc > best_sc:
                best_sc, best_m, swapped = sc, rec, False
        if allow_swap:
            sh2 = team_similarity(h_name, t2)
            sa2 = team_similarity(a_name, t1)
            if sh2 >= 0.78 and sa2 >= 0.78:
                sc2 = 0.5 * (sh2 + sa2)
                if sc2 > best_sc:
                    best_sc, best_m, swapped = sc2, rec, True
    if best_m and best_sc >= min_pair_sim:
        return best_m, swapped
    return None, False


def _swap_tuple(t: Optional[Tuple[int, int]]) -> Optional[Tuple[int, int]]:
    return (t[1], t[0]) if t is not None else None


def _resolve_match_score(
    item: dict,
    fon_by_id: Dict[int, dict],
    fon_all: List[dict],
    espn_by_sport: Dict[str, List[dict]],
    oapi_by_sport: Dict[str, List[dict]],
) -> Tuple[Optional[Tuple[int, int]], Optional[Tuple[int, int]], Optional[Tuple[int, int]], str, str]:
    feid = item.get("fonbet_event_id")
    if feid and int(feid) in fon_by_id:
        res = fon_by_id[int(feid)]
        full_sc, reg_sc, sub_sc = parse_score_string(res["score"])
        if full_sc:
            return full_sc, reg_sc, sub_sc, res["score"], "AUTO_FONBET"

    if " - " in item["match_name"]:
        h_name, a_name = item["match_name"].split(" - ", 1)

        if fon_all:
            best_f, swapped = _match_in_list(
                h_name, a_name, item["sport"], fon_all, min_pair_sim=0.76, h_key="team1", a_key="team2"
            )
            if best_f:
                full_sc, reg_sc, sub_sc = parse_score_string(best_f["score"])
                if full_sc:
                    if swapped:
                        full_sc, reg_sc, sub_sc = _swap_tuple(full_sc), _swap_tuple(reg_sc), _swap_tuple(sub_sc)
                    return full_sc, reg_sc, sub_sc, best_f["score"], "AUTO_FONBET_NAME"

        if item["sport"] in espn_by_sport:
            best_m, swapped = _match_in_list(
                h_name, a_name, item["sport"], espn_by_sport[item["sport"]], min_pair_sim=0.72
            )
            if best_m:
                fsc, rsc, ssc = best_m["full"], best_m["reg"], best_m.get("sub")
                if swapped:
                    fsc, rsc, ssc = _swap_tuple(fsc), _swap_tuple(rsc), _swap_tuple(ssc)
                return fsc, rsc, ssc, best_m["score_str"], "AUTO_ESPN"

        if item["sport"] in oapi_by_sport:
            best_o, swapped = _match_in_list(
                h_name, a_name, item["sport"], oapi_by_sport[item["sport"]], min_pair_sim=0.72
            )
            if best_o:
                fsc, rsc, ssc = best_o["full"], best_o["reg"], best_o.get("sub")
                if swapped:
                    fsc, rsc, ssc = _swap_tuple(fsc), _swap_tuple(rsc), _swap_tuple(ssc)
                return fsc, rsc, ssc, best_o["score_str"], "AUTO_ODDSAPI"

    return None, None, None, "", ""


def auto_settle_pending(db: IceEdgeDB) -> Tuple[List[dict], int]:
    pending_bets = db.get_pending_bets()
    pending_journal = db.get_pending_journal()
    if not pending_bets and not pending_journal:
        return [], 0

    now_utc = dt.datetime.now(dt.timezone.utc)
    now_epoch = int(now_utc.timestamp())
    cutoff = now_utc - dt.timedelta(minutes=95)
    bet_dates = set()
    journal_dates = set()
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
                bet_dates.add((ko + dt.timedelta(days=d_off)).strftime("%Y-%m-%d"))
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
                journal_dates.add((ko + dt.timedelta(days=d_off)).strftime("%Y-%m-%d"))
            sports_needed.add(j["sport"])

    if not eligible_bets and not eligible_journal:
        return [], 0

    combined_dates = list(sorted(bet_dates))
    for d in sorted(journal_dates, reverse=True):
        if d not in combined_dates:
            combined_dates.append(d)
    sorted_dates = sorted(combined_dates[-7:])

    fon_by_id, fon_all = fetch_fonbet_results_for_dates(sorted_dates)

    espn_dates = sorted({d.replace("-", "") for d in sorted_dates})
    espn_by_sport: Dict[str, List[dict]] = {}
    for sp in sports_needed:
        if sp in ESPN_LEAGUES:
            espn_by_sport[sp] = fetch_espn_finished_for_sport(sp, espn_dates)

    oapi_by_sport: Dict[str, List[dict]] = {}
    unresolved_personal_sports = set()
    settled_out: List[dict] = []
    remaining_bets: List[dict] = []

    for b in eligible_bets:
        full_sc, reg_sc, sub_sc, score_str, src = _resolve_match_score(b, fon_by_id, fon_all, espn_by_sport, oapi_by_sport)
        if full_sc is None or reg_sc is None:
            remaining_bets.append(b)
            unresolved_personal_sports.add(b["sport"])
            continue
        outcome = grade_bet(
            sport=b["sport"], market=b["market"], side=b["side"],
            full_score=full_sc, reg_score=reg_sc, note=b.get("note") or "", sub_score=sub_sc,
        )
        if outcome:
            updated = db.settle_bet(b["id"], outcome, final_score=score_str, source=src)
            if updated:
                settled_out.append(updated)

    need_oapi_scores = config.ODDS_API_SCORES_ENABLED or (
        config.ODDS_API_SCORES_PERSONAL_FALLBACK and bool(unresolved_personal_sports)
    )
    if config.ODDS_API_KEY and need_oapi_scores:
        target_sp = sports_needed if config.ODDS_API_SCORES_ENABLED else unresolved_personal_sports
        oapi_by_sport = odds_api.fetch_odds_api_scores(
            db, target_sp, now_utc, now_epoch, allow_spend=True
        )

    for b in remaining_bets:
        full_sc, reg_sc, sub_sc, score_str, src = _resolve_match_score(b, fon_by_id, fon_all, espn_by_sport, oapi_by_sport)
        if full_sc is None or reg_sc is None:
            continue
        outcome = grade_bet(
            sport=b["sport"], market=b["market"], side=b["side"],
            full_score=full_sc, reg_score=reg_sc, note=b.get("note") or "", sub_score=sub_sc,
        )
        if outcome:
            updated = db.settle_bet(b["id"], outcome, final_score=score_str, source=src)
            if updated:
                settled_out.append(updated)

    journal_settled = 0
    for j in eligible_journal:
        full_sc, reg_sc, sub_sc, score_str, src = _resolve_match_score(j, fon_by_id, fon_all, espn_by_sport, oapi_by_sport)
        if full_sc is None or reg_sc is None:
            continue
        outcome = grade_bet(
            sport=j["sport"], market=j["market"], side=j["side"],
            full_score=full_sc, reg_score=reg_sc, note=j.get("note") or "", sub_score=sub_sc,
        )
        if outcome:
            db.settle_journal_entry(j["id"], outcome, final_score=score_str, source=src)
            journal_settled += 1

    return settled_out, journal_settled
