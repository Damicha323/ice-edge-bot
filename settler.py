#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Автоматический сборщик результатов v1.5.2 (4 уровня покрытия + живая диагностика):
1. Fonbet Results JSON: все рабочие зеркала (line01w/02w/06w/07w + clientsapi01w/02w/51w),
   форматы v2/getByDate (с scopeMarket=1600 и без) + results.json.php (en + ru, т.к. сшивка
   по fonbet_event_id не зависит от языка!), sticky-кэш рабочего зеркала и разбор всех форматов JSON.
2. Расширенный ESPN Public Scoreboard API (NBA, NCAAB, NBL, NHL, NFL, MLB, 38+ футбольных лиг).
3. Официальный бесплатный NHL API (api-web.nhle.com/v1/score/{date}) с точным разделением REG vs OT/SO.
4. Резервный The Odds API /scores (Евролига, гандбол Бундеслига, SHL, Liiga, AHL и топ-лиги).
5. Точный грейдинг 1X2, ML, 1X/X2, SPREAD (включая возвраты) и TOTAL (в т.ч. очки волейбола и геймы тенниса).
"""

import datetime as dt
import logging
import re
from typing import Dict, List, Optional, Tuple

import config
from db import IceEdgeDB
import odds_api
from scanner import make_session, parse_market_line_from_key, team_similarity

logger = logging.getLogger("ice_edge_bot")

# Все рабочие зеркала и пути Fonbet Results (en + ru: ID-сшивка по fonbet_event_id не зависит от языка!)
FONBET_RESULTS_URLS = [
    "https://line01w.bk6bba-resources.com/results/results.json.php?locale=en&lineDate={date}",
    "https://line02w.bk6bba-resources.com/results/results.json.php?locale=en&lineDate={date}",
    "https://line06w.bk6bba-resources.com/results/results.json.php?locale=en&lineDate={date}",
    "https://line07w.bk6bba-resources.com/results/results.json.php?locale=en&lineDate={date}",
    "https://clientsapi01w.bk6bba-resources.com/results/results.json.php?locale=en&lineDate={date}",
    "https://clientsapi02w.bk6bba-resources.com/results/results.json.php?locale=en&lineDate={date}",
    "https://clientsapi51w.bk6bba-resources.com/results/results.json.php?locale=en&lineDate={date}",
    "https://line01w.bk6bba-resources.com/results/v2/getByDate?lang=en&lineDate={date}&scopeMarket=1600",
    "https://line02w.bk6bba-resources.com/results/v2/getByDate?lang=en&lineDate={date}&scopeMarket=1600",
    "https://clientsapi01w.bk6bba-resources.com/results/v2/getByDate?lang=en&lineDate={date}&scopeMarket=1600",
    "https://clientsapi02w.bk6bba-resources.com/results/v2/getByDate?lang=en&lineDate={date}&scopeMarket=1600",
    "https://line01w.bk6bba-resources.com/results/results.json.php?locale=ru&lineDate={date}",
    "https://clientsapi01w.bk6bba-resources.com/results/results.json.php?locale=ru&lineDate={date}",
    "https://line01w.bk6bba-resources.com/results/v2/getByDate?lang=ru&lineDate={date}&scopeMarket=1600",
    "https://clientsapi01w.bk6bba-resources.com/results/v2/getByDate?lang=ru&lineDate={date}&scopeMarket=1600",
]

ESPN_LEAGUES = {
    "basketball": [
        ("basketball/nba", ""),
        ("basketball/mens-college-basketball", "&groups=50&limit=300"),
        ("basketball/womens-college-basketball", "&groups=50&limit=200"),
        ("basketball/wnba", ""),
        ("basketball/nbl", ""),
    ],
    "hockey": [
        ("hockey/nhl", ""),
        ("hockey/mens-college-hockey", ""),
    ],
    "nfl": [("football/nfl", "")],
    "baseball": [("baseball/mlb", "")],
    "soccer": [
        ("soccer/eng.1", ""), ("soccer/eng.2", ""), ("soccer/eng.3", ""), ("soccer/eng.4", ""),
        ("soccer/eng.5", ""), ("soccer/eng.fa", ""), ("soccer/eng.league_cup", ""), ("soccer/eng.trophy", ""),
        ("soccer/esp.1", ""), ("soccer/esp.2", ""), ("soccer/esp.copa_del_rey", ""),
        ("soccer/ita.1", ""), ("soccer/ita.2", ""), ("soccer/ita.super_cup", ""),
        ("soccer/ger.1", ""), ("soccer/ger.2", ""),
        ("soccer/fra.1", ""), ("soccer/fra.2", ""),
        ("soccer/ned.1", ""), ("soccer/por.1", ""), ("soccer/bel.1", ""),
        ("soccer/tur.1", ""), ("soccer/gre.1", ""), ("soccer/sui.1", ""),
        ("soccer/sco.1", ""), ("soccer/aut.1", ""), ("soccer/den.1", ""),
        ("soccer/swe.1", ""), ("soccer/nor.1", ""), ("soccer/rus.1", ""),
        ("soccer/rou.1", ""), ("soccer/isr.1", ""), ("soccer/rsa.1", ""),
        ("soccer/usa.1", ""), ("soccer/mex.1", ""), ("soccer/bra.1", ""),
        ("soccer/arg.1", ""), ("soccer/aus.1", ""), ("soccer/ksa.1", ""),
        ("soccer/jpn.1", ""), ("soccer/ind.1", ""),
        ("soccer/uefa.champions", ""), ("soccer/uefa.europa", ""), ("soccer/uefa.europa.conf", ""),
    ],
}

SCORE_PAIR_RE = re.compile(r"(\d+)\s*[:\-]\s*(\d+)")
TEAM_SPLIT_RE = re.compile(r"\s+[\-–—]\s+|\s+vs\.?\s+", re.IGNORECASE)


def parse_score_string(
    raw: str,
) -> Tuple[Optional[Tuple[int, int]], Optional[Tuple[int, int]], Optional[Tuple[int, int]]]:
    """
    Парсит строку счёта вроде:
    - '3:2 (1:0, 0:1, 1:1, 1:0) OT' -> full=(3,2), reg=(2,2), sub=(3,2)
    - '3:1 (25:20, 22:25, 25:18, 25:19)' -> full=(3,1), reg=(3,1), sub=(97,82)
    - '2:1 (6:4, 4:6, 7:5)' -> full=(2,1), reg=(2,1), sub=(17,15)
    """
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
        if any(k in low for k in ("ot", "so", "pen", "ap", "et", "от", "бул", "пен", "дв")) and len(parts) >= 4:
            r1 = sum(int(a) for a, _ in parts[:3])
            r2 = sum(int(b) for _, b in parts[:3])
            if r1 == r2:
                reg = (r1, r2)
        elif any(k in low for k in ("ot", "so", "pen", "ap", "et", "от", "бул", "пен", "дв")) and len(parts) == 3:
            r1 = sum(int(a) for a, _ in parts[:2])
            r2 = sum(int(b) for _, b in parts[:2])
            if r1 == r2:
                reg = (r1, r2)
    return full, reg, sub


def _extract_fonbet_events_list(data: object) -> List[dict]:
    """Извлекает события из любого формата ответа Fonbet Results (v1 list/dict, v2 sections/events, data wrapper)."""
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if not isinstance(data, dict):
        return []

    # Разворачиваем обёртку {"data": ...} или {"result": ...}
    for wrap_key in ("data", "result"):
        if isinstance(data.get(wrap_key), dict) and "events" in data[wrap_key]:
            data = data[wrap_key]
            break

    out: List[dict] = []
    seen_ids = set()

    def _add(ev_obj: dict, fallback_id=None):
        if not isinstance(ev_obj, dict):
            return
        eid = ev_obj.get("id") or ev_obj.get("eventId") or fallback_id
        if eid is not None:
            key = str(eid)
            if key in seen_ids:
                return
            seen_ids.add(key)
            if ev_obj.get("id") is None:
                ev_obj = dict(ev_obj)
                ev_obj["id"] = eid
        out.append(ev_obj)

    evs = data.get("events")
    if isinstance(evs, list):
        for item in evs:
            _add(item)
    elif isinstance(evs, dict):
        for k, item in evs.items():
            if isinstance(item, dict):
                _add(item, fallback_id=k)

    for sec in data.get("sections") or []:
        if not isinstance(sec, dict):
            continue
        sevs = sec.get("events")
        if isinstance(sevs, list):
            for item in sevs:
                if isinstance(item, dict):
                    _add(item)
        elif isinstance(sevs, dict):
            for k, item in sevs.items():
                if isinstance(item, dict):
                    _add(item, fallback_id=k)

    return out


def _parse_fonbet_event_rec(ev: dict) -> Optional[dict]:
    eid_raw = ev.get("id") or ev.get("eventId")
    if eid_raw is None:
        return None
    try:
        eid = int(str(eid_raw).strip())
    except ValueError:
        return None

    st = ev.get("status")
    st_str = str(st).strip().lower() if st is not None else ""
    # Отсекаем явно неначавшиеся / лайв / отменённые матчи
    if st in (1, 2, 4, "1", "2", "4") or st_str in ("planned", "live", "active", "canceled", "cancelled", "postponed", "abandoned"):
        return None

    score = ev.get("score") or ev.get("scoreComment") or ev.get("result") or ev.get("extraScore") or ""
    if not score and ev.get("score1") is not None and ev.get("score2") is not None:
        score = f"{ev['score1']}:{ev['score2']}"
        if ev.get("comment"):
            score = f"{score} ({ev['comment']})"
    elif score and ev.get("comment") and "(" not in str(score):
        score = f"{score} ({ev['comment']})"

    score_s = str(score).strip()
    if not score_s or not SCORE_PAIR_RE.search(score_s):
        return None

    is_done = (
        st in (3, "3", "finished", "ended", "completed", "done")
        or st_str in ("3", "finished", "ended", "completed", "done")
        or (st is None)
    )
    if not is_done:
        return None

    name = str(ev.get("name") or "").strip()
    t1 = str(ev.get("team1") or ev.get("home") or "").strip()
    t2 = str(ev.get("team2") or ev.get("away") or "").strip()
    if (not t1 or not t2) and name:
        parts = TEAM_SPLIT_RE.split(name, maxsplit=1)
        if len(parts) == 2:
            t1, t2 = parts[0].strip(), parts[1].strip()

    return {
        "id": eid,
        "status": st,
        "score": score_s,
        "name": name,
        "team1": t1,
        "team2": t2,
    }


def fetch_fonbet_results_for_dates(
    dates: List[str],
    diag: Optional[dict] = None,
) -> Tuple[Dict[int, dict], List[dict]]:
    """
    Возвращает ({event_id: rec}, [all_finished_recs]) для поиска по ID и резервного поиска по именам.
    Использует тот же маршрут прокси/direct->env, что и fetch_fonbet_all в scanner.py.
    """
    attempts = [(config.PROXY_FONBET, True)] if config.PROXY_FONBET else [("", False), ("", True)]
    by_id: Dict[int, dict] = {}
    all_recs: List[dict] = []
    sticky_cfg: Optional[Tuple[str, str, bool]] = None  # (url_tpl, proxy_url, use_env)
    errors_log: List[str] = []

    def _try_fetch(url_tpl: str, dstr: str, proxy_url: str, use_env: bool) -> Tuple[int, str]:
        sess = make_session(proxy_url)
        sess.trust_env = use_env
        sess.headers.update({
            "Origin": "https://fon.bet",
            "Referer": "https://fon.bet/",
            "Accept-Encoding": "gzip, deflate",
        })
        url = url_tpl.format(date=dstr)
        try:
            r = sess.get(url, timeout=(8, 18))
            if r.status_code != 200:
                return 0, f"HTTP {r.status_code}"
            data = r.json()
            ev_list = _extract_fonbet_events_list(data)
            if not ev_list:
                keys = list(data.keys())[:6] if isinstance(data, dict) else type(data).__name__
                return 0, f"HTTP 200 empty (keys={keys})"
            added = 0
            for ev in ev_list:
                rec = _parse_fonbet_event_rec(ev)
                if rec:
                    by_id[rec["id"]] = rec
                    all_recs.append(rec)
                    added += 1
            if added == 0:
                sample_ev = ev_list[0] if isinstance(ev_list[0], dict) else {}
                return 0, f"HTTP 200 parsed=0/{len(ev_list)} (sample_keys={list(sample_ev.keys())[:8]}, st={sample_ev.get('status')}, sc={sample_ev.get('score')})"
            return added, f"OK ({added})"
        except Exception as exc:
            return 0, f"{type(exc).__name__}: {str(exc)[:60]}"

    for dstr in dates:
        fetched_date = False
        if sticky_cfg is not None:
            tpl, p_url, u_env = sticky_cfg
            cnt, msg = _try_fetch(tpl, dstr, p_url, u_env)
            if cnt > 0:
                fetched_date = True
                continue

        for p_url, u_env in attempts:
            urls = FONBET_RESULTS_URLS if (not u_env or p_url) else FONBET_RESULTS_URLS[:6]
            for tpl in urls:
                cnt, msg = _try_fetch(tpl, dstr, p_url, u_env)
                if cnt > 0:
                    sticky_cfg = (tpl, p_url, u_env)
                    fetched_date = True
                    if diag is not None:
                        diag["fonbet_working_tpl"] = tpl
                        diag["fonbet_trust_env"] = u_env
                    break
                elif len(errors_log) < 8:
                    short_host = tpl.split("/")[2].split(".")[0]
                    short_path = tpl.split(".com/")[1].split("?")[0]
                    errors_log.append(f"{dstr} {short_host}/{short_path} (env={u_env}): {msg}")
            if fetched_date:
                break

    if diag is not None:
        diag["fonbet_events"] = len(by_id)
        diag["fonbet_errors"] = errors_log
    if not by_id and errors_log:
        logger.warning("Fonbet results returned 0 events: %s", " | ".join(errors_log[:3]))
    return by_id, all_recs


def fetch_nhl_official_scores(dates: List[str]) -> List[dict]:
    """Бесплатный официальный NHL API (api-web.nhle.com/v1/score/{date}) с точным REG vs OT/SO."""
    sess = make_session(config.PROXY_FOREIGN)
    results: List[dict] = []
    seen = set()
    for dstr in dates:
        try:
            r = sess.get(f"https://api-web.nhle.com/v1/score/{dstr}", timeout=12)
            if r.status_code != 200:
                continue
            for g in r.json().get("games") or []:
                state = str(g.get("gameState") or "").upper()
                if state not in ("FINAL", "OFF"):
                    continue
                gid = g.get("id")
                if gid in seen:
                    continue
                seen.add(gid)
                ht = g.get("homeTeam") or {}
                at = g.get("awayTeam") or {}
                h_name = (ht.get("name") or {}).get("default") or ht.get("abbrev") or ""
                a_name = (at.get("name") or {}).get("default") or at.get("abbrev") or ""
                if not h_name or not a_name:
                    continue
                hs = int(ht.get("score", 0))
                as_ = int(at.get("score", 0))
                ptype = ((g.get("periodDescriptor") or {}).get("periodType") or "REG").upper()
                if ptype in ("OT", "SO"):
                    m = min(hs, as_)
                    reg = (m, m)
                else:
                    reg = (hs, as_)
                results.append({
                    "sport": "hockey",
                    "home": h_name,
                    "away": a_name,
                    "full": (hs, as_),
                    "reg": reg,
                    "sub": None,
                    "score_str": f"{hs}:{as_}" + (f" ({ptype}, reg {reg[0]}:{reg[1]})" if ptype in ("OT", "SO") else ""),
                })
        except Exception:
            continue
    return results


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
    nhl_recs: List[dict],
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

        if item["sport"] == "hockey" and nhl_recs:
            best_n, _ = _match_in_list(h_name, a_name, "hockey", nhl_recs, min_pair_sim=0.72)
            if best_n:
                return best_n["full"], best_n["reg"], None, best_n["score_str"], "AUTO_NHL"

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


def run_settle_diagnostic(db: IceEdgeDB) -> str:
    """Живая диагностика всех 4 источников результатов прямо на сервере (/debug_settle)."""
    now_utc = dt.datetime.now(dt.timezone.utc)
    d_today = now_utc.strftime("%Y-%m-%d")
    d_yest = (now_utc - dt.timedelta(days=1)).strftime("%Y-%m-%d")
    diag: dict = {}

    fon_by_id, fon_all = fetch_fonbet_results_for_dates([d_yest, d_today], diag=diag)
    nhl_recs = fetch_nhl_official_scores([d_yest, d_today])
    espn_dates = [d_yest.replace("-", ""), d_today.replace("-", "")]
    espn_b = len(fetch_espn_finished_for_sport("basketball", espn_dates))
    espn_s = len(fetch_espn_finished_for_sport("soccer", espn_dates))

    # Проверка, сколько зависших записей журнала бьётся по fonbet_event_id
    pending_j = db.get_pending_journal()
    cutoff = now_utc - dt.timedelta(minutes=95)
    stuck_j = []
    for j in pending_j:
        try:
            ko = dt.datetime.strptime(j["kickoff_utc"], "%Y-%m-%d %H:%M").replace(tzinfo=dt.timezone.utc)
            if ko <= cutoff:
                stuck_j.append(j)
        except ValueError:
            pass
    id_hits = sum(1 for j in stuck_j if j.get("fonbet_event_id") and int(j["fonbet_event_id"]) in fon_by_id)

    lines = [
        f"🛠 <b>Диагностика авто-расчёта ({d_yest} .. {d_today} UTC)</b>",
        f"• <b>Fonbet Results:</b> {len(fon_by_id)} событий (совпадений по ID в журнале: <b>{id_hits}/{len(stuck_j)}</b>)",
    ]
    if diag.get("fonbet_working_tpl"):
        lines.append(f"  └ Рабочее зеркало: <code>{diag['fonbet_working_tpl']}</code> (env={diag.get('fonbet_trust_env')})")
    elif diag.get("fonbet_errors"):
        lines.append("  └ <b>Ошибки зеркал Фонбета:</b>")
        for err in diag["fonbet_errors"][:5]:
            lines.append(f"    • <code>{err}</code>")
    lines.append(f"• <b>NHL Official API:</b> {len(nhl_recs)} матчей")
    lines.append(f"• <b>ESPN API:</b> баскетбол={espn_b}, футбол={espn_s}")
    lines.append(f"• <b>Odds API /scores:</b> {'ВКЛ' if config.ODDS_API_SCORES_ENABLED else 'только личные (free)'}")
    return "\n".join(lines)


def auto_settle_pending(db: IceEdgeDB) -> Tuple[List[dict], int]:
    """
    Рассчитывает личные tracked_bets И фоновый signal_journal за один проход API
    (Fonbet Results -> NHL Official API -> ESPN -> The Odds API /scores).
    """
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

    # Берём до 10 уникальных дат, чтобы быстро разобрать весь накопившийся хвост
    combined_dates = list(sorted(bet_dates))
    for d in sorted(journal_dates, reverse=True):
        if d not in combined_dates:
            combined_dates.append(d)
    sorted_dates = sorted(combined_dates[-10:])

    diag: dict = {}
    fon_by_id, fon_all = fetch_fonbet_results_for_dates(sorted_dates, diag=diag)
    nhl_recs = fetch_nhl_official_scores(sorted_dates) if "hockey" in sports_needed else []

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
        full_sc, reg_sc, sub_sc, score_str, src = _resolve_match_score(
            b, fon_by_id, fon_all, espn_by_sport, nhl_recs, oapi_by_sport
        )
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
        full_sc, reg_sc, sub_sc, score_str, src = _resolve_match_score(
            b, fon_by_id, fon_all, espn_by_sport, nhl_recs, oapi_by_sport
        )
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
        full_sc, reg_sc, sub_sc, score_str, src = _resolve_match_score(
            j, fon_by_id, fon_all, espn_by_sport, nhl_recs, oapi_by_sport
        )
        if full_sc is None or reg_sc is None:
            continue
        outcome = grade_bet(
            sport=j["sport"], market=j["market"], side=j["side"],
            full_score=full_sc, reg_score=reg_sc, note=j.get("note") or "", sub_score=sub_sc,
        )
        if outcome:
            db.settle_journal_entry(j["id"], outcome, final_score=score_str, source=src)
            journal_settled += 1

    db.set_meta(
        "last_settle_diag",
        f"fon={len(fon_by_id)}, nhl={len(nhl_recs)}, espn={sum(len(v) for v in espn_by_sport.values())}, j+={journal_settled}",
    )
    return settled_out, journal_settled
