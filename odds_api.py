#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Модуль The Odds API v4 для ICE-EDGE v1.5:
- Второй независимый эталон (Circa Sports, Betfair Exchange, Matchbook, BetOnline, LowVig, Kalshi).
- Умный SQLite-кэш + жёсткий дневной лимит кредитов (free: 15 кр/день, 20k: 550 кр/день).
- Пропускает лиги, у которых нет матчей у Pinnacle на ближайшие 48ч (0 лишних трат).
- Вычисляет независимый консенсус-кэф (ext_fair, исключая Pinnacle) для сверки SHARP_CONSENSUS.
- Поддерживает резервный сбор результатов /scores для авто-расчёта (settler.py).
"""

import datetime as dt
import json
import logging
import time
from typing import Dict, List, Optional, Tuple

import requests

import config
from db import IceEdgeDB

logger = logging.getLogger("ice_edge_bot")

ODDS_API_BASE = "https://api.the-odds-api.com/v4"

SPORT_KEY_MAP: Dict[str, Tuple[str, Tuple[str, ...]]] = {
    "basketball_nba": ("basketball", ("nba",)),
    "basketball_euroleague": ("basketball", ("euroleague",)),
    "basketball_ncaab": ("basketball", ("ncaa",)),
    "icehockey_nhl": ("hockey", ("nhl",)),
    "icehockey_ahl": ("hockey", ("american hockey", "ahl")),
    "icehockey_sweden_hockey_league": ("hockey", ("shl", "sweden")),
    "icehockey_liiga": ("hockey", ("liiga", "finland")),
    "americanfootball_nfl": ("nfl", ("nfl",)),
    "handball_germany_bundesliga": ("handball", ("bundesliga", "germany")),
    "soccer_epl": ("soccer", ("premier league", "england")),
    "soccer_spain_la_liga": ("soccer", ("la liga", "spain")),
    "soccer_italy_serie_a": ("soccer", ("serie a", "italy")),
    "soccer_germany_bundesliga": ("soccer", ("bundesliga", "germany")),
    "soccer_france_ligue_one": ("soccer", ("ligue 1", "france")),
    "soccer_uefa_champs_league": ("soccer", ("champions league",)),
    "soccer_uefa_europa_league": ("soccer", ("europa league",)),
    "soccer_uefa_europa_conference_league": ("soccer", ("conference league",)),
    "soccer_efl_champ": ("soccer", ("championship",)),
    "soccer_netherlands_eredivisie": ("soccer", ("eredivisie", "netherlands")),
    "soccer_portugal_primeira_liga": ("soccer", ("primeira", "portugal")),
    "soccer_belgium_first_div": ("soccer", ("pro league", "belgium")),
    "soccer_turkey_super_league": ("soccer", ("super lig", "super league", "turkey")),
}

SHARP_BOOK_WEIGHTS: Dict[str, float] = {
    "circasports": 1.6,
    "betfair_ex_eu": 1.35,
    "betfair_ex_uk": 1.35,
    "matchbook": 1.25,
    "smarkets": 1.15,
    "kalshi": 1.1,
    "betonlineag": 1.0,
    "lowvig": 1.05,
    "bookmaker": 1.1,
    "bovada": 0.85,
}


def _make_session() -> requests.Session:
    sess = requests.Session()
    sess.headers.update({
        "User-Agent": "ICE-EDGE-Bot/1.5",
        "Accept": "application/json",
    })
    if config.PROXY_FOREIGN:
        sess.proxies = {"http": config.PROXY_FOREIGN, "https": config.PROXY_FOREIGN}
    return sess


def _devig_power_local(odds_list: List[float]) -> Tuple[List[float], float]:
    if any(o is None or o <= 1.01 for o in odds_list):
        return [], 0.0
    raw = [1.0 / o for o in odds_list]
    overround = sum(raw)
    margin_pct = (overround - 1.0) * 100.0
    if overround <= 1.0:
        return [r / overround for r in raw], margin_pct
    lo, hi = 1.0, 5.0
    for _ in range(50):
        mid = 0.5 * (lo + hi)
        if sum(r ** mid for r in raw) > 1.0:
            lo = mid
        else:
            hi = mid
    k = 0.5 * (lo + hi)
    probs = [r ** k for r in raw]
    s = sum(probs)
    return [p / s for p in probs], margin_pct


def _parse_iso(ts_str: str) -> Optional[dt.datetime]:
    if not ts_str:
        return None
    try:
        d = dt.datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=dt.timezone.utc)
        return d.astimezone(dt.timezone.utc)
    except ValueError:
        return None


def _fmt_line(val: float) -> str:
    if abs(val) < 1e-9:
        return "0"
    if float(val).is_integer():
        return f"{int(val):+d}" if val > 0 else f"{int(val)}"
    return f"{val:+.2f}".rstrip("0").rstrip(".")


def _fmt_total(val: float) -> str:
    if float(val).is_integer():
        return str(int(val))
    return f"{val:.2f}".rstrip("0").rstrip(".")


def _sport_key_to_internal_sport(sport_key: str) -> str:
    if sport_key in SPORT_KEY_MAP:
        return SPORT_KEY_MAP[sport_key][0]
    sk = sport_key.lower()
    if sk.startswith("soccer_"):
        return "soccer"
    if sk.startswith("basketball_"):
        return "basketball"
    if sk.startswith("icehockey_"):
        return "hockey"
    if sk.startswith("americanfootball_"):
        return "nfl"
    if sk.startswith("handball_"):
        return "handball"
    if sk.startswith("baseball_"):
        return "baseball"
    if sk.startswith("tennis_"):
        return "tennis"
    return "other"


def _has_matching_pinnacle_events(sport_key: str, pin_events: Optional[List[dict]]) -> bool:
    if pin_events is None:
        return True
    if not pin_events:
        return False
    sp_info = SPORT_KEY_MAP.get(sport_key)
    target_sport = sp_info[0] if sp_info else _sport_key_to_internal_sport(sport_key)
    kws = sp_info[1] if sp_info else ()
    for ev in pin_events:
        if ev.get("sport") != target_sport:
            continue
        if not kws:
            return True
        lg_low = (ev.get("league") or "").lower()
        if any(kw in lg_low for kw in kws):
            return True
    return False


def _save_quota_headers(db: IceEdgeDB, headers: dict, utc_date_str: str) -> int:
    rem = headers.get("x-requests-remaining") or headers.get("X-Requests-Remaining")
    used = headers.get("x-requests-used") or headers.get("X-Requests-Used")
    last_cost_raw = headers.get("x-requests-last") or headers.get("X-Requests-Last")
    if rem is not None:
        db.set_meta("odds_api_remaining", str(rem).strip())
    if used is not None:
        db.set_meta("odds_api_used", str(used).strip())
    cost = 0
    if last_cost_raw is not None:
        try:
            cost = int(float(str(last_cost_raw).strip()))
        except ValueError:
            cost = 0
    if cost > 0:
        db.add_odds_api_daily_spent(utc_date_str, cost)
    db.set_meta("odds_api_last_sync_utc", dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S"))
    return cost


def parse_odds_api_events(sport_key: str, raw_events: list, fetched_epoch: Optional[int] = None) -> List[dict]:
    """
    Парсит ответ /v4/sports/{sport_key}/odds в нормализованные события с независимым
    взвешенным консенсусом (ext_fair, ext_books) по рынкам 1X2 / ML / SPREAD / TOTAL.
    Букмекер pinnacle намеренно исключается из ext_fair, чтобы сверка была независимой.
    """
    internal_sport = _sport_key_to_internal_sport(sport_key)
    out: List[dict] = []

    for ev in raw_events or []:
        home = (ev.get("home_team") or "").strip()
        away = (ev.get("away_team") or "").strip()
        if not home or not away:
            continue
        kickoff = _parse_iso(ev.get("commence_time", ""))
        bookmakers = ev.get("bookmakers") or []
        if not bookmakers:
            continue

        acc: Dict[Tuple[str, str], List[Tuple[float, float, str]]] = {}

        for bk in bookmakers:
            bkey = (bk.get("key") or "").lower().strip()
            if not bkey or bkey == "pinnacle" or bkey.endswith("_lay"):
                continue
            weight = SHARP_BOOK_WEIGHTS.get(bkey, 0.9)

            for mkt in bk.get("markets") or []:
                mkey_raw = (mkt.get("key") or "").lower()
                outcomes = mkt.get("outcomes") or []
                if not outcomes:
                    continue

                if mkey_raw == "h2h":
                    o_home, o_away, o_draw = None, None, None
                    for oc in outcomes:
                        nm = (oc.get("name") or "").strip()
                        pr = oc.get("price")
                        if pr is None:
                            continue
                        try:
                            dec = float(pr)
                        except (TypeError, ValueError):
                            continue
                        if nm == home:
                            o_home = dec
                        elif nm == away:
                            o_away = dec
                        elif nm.lower() in ("draw", "tie"):
                            o_draw = dec

                    if o_home and o_away and o_draw:
                        probs, _ = _devig_power_local([o_home, o_draw, o_away])
                        if probs:
                            p1, px, p2 = probs
                            acc.setdefault(("1X2", "1"), []).append((p1, weight, bkey))
                            acc.setdefault(("1X2", "X"), []).append((px, weight, bkey))
                            acc.setdefault(("1X2", "2"), []).append((p2, weight, bkey))
                            acc.setdefault(("DC", "1X"), []).append((p1 + px, weight, bkey))
                            acc.setdefault(("DC", "X2"), []).append((p2 + px, weight, bkey))
                            if (p1 + p2) > 0:
                                acc.setdefault(("SPREAD:0", "H1(0)"), []).append((p1 / (p1 + p2), weight, bkey))
                                acc.setdefault(("SPREAD:0", "H2(0)"), []).append((p2 / (p1 + p2), weight, bkey))
                    elif o_home and o_away:
                        probs, _ = _devig_power_local([o_home, o_away])
                        if probs:
                            p1, p2 = probs
                            acc.setdefault(("ML", "1"), []).append((p1, weight, bkey))
                            acc.setdefault(("ML", "2"), []).append((p2, weight, bkey))

                elif mkey_raw == "spreads":
                    h_pr, a_pr = None, None
                    for oc in outcomes:
                        nm = (oc.get("name") or "").strip()
                        pr, pt = oc.get("price"), oc.get("point")
                        if pr is None or pt is None:
                            continue
                        try:
                            dec, pts = float(pr), float(pt)
                        except (TypeError, ValueError):
                            continue
                        if nm == home:
                            h_pr = (pts, dec)
                        elif nm == away:
                            a_pr = (pts, dec)
                    if h_pr and a_pr and abs(h_pr[0] + a_pr[0]) < 1e-6:
                        probs, _ = _devig_power_local([h_pr[1], a_pr[1]])
                        if probs:
                            p1, p2 = probs
                            mk = f"SPREAD:{_fmt_line(h_pr[0])}"
                            acc.setdefault((mk, f"H1({_fmt_line(h_pr[0])})"), []).append((p1, weight, bkey))
                            acc.setdefault((mk, f"H2({_fmt_line(a_pr[0])})"), []).append((p2, weight, bkey))

                elif mkey_raw == "totals":
                    ov_pr, un_pr = None, None
                    for oc in outcomes:
                        nm = (oc.get("name") or "").strip().lower()
                        pr, pt = oc.get("price"), oc.get("point")
                        if pr is None or pt is None:
                            continue
                        try:
                            dec, pts = float(pr), float(pt)
                        except (TypeError, ValueError):
                            continue
                        if nm == "over":
                            ov_pr = (pts, dec)
                        elif nm == "under":
                            un_pr = (pts, dec)
                    if ov_pr and un_pr and abs(ov_pr[0] - un_pr[0]) < 1e-6:
                        probs, _ = _devig_power_local([ov_pr[1], un_pr[1]])
                        if probs:
                            po, pu = probs
                            mk = f"TOTAL:{_fmt_total(ov_pr[0])}"
                            acc.setdefault((mk, f"OVER({_fmt_total(ov_pr[0])})"), []).append((po, weight, bkey))
                            acc.setdefault((mk, f"UNDER({_fmt_total(ov_pr[0])})"), []).append((pu, weight, bkey))

        markets_out: Dict[str, Dict[str, dict]] = {}
        for (mk, sd), entries in acc.items():
            by_b: Dict[str, Tuple[float, float]] = {}
            for prob, w, bkey in entries:
                if bkey not in by_b:
                    by_b[bkey] = (prob, w)
            if not by_b:
                continue
            w_sum = sum(w for _, w in by_b.values())
            avg_prob = sum(p * w for p, w in by_b.values()) / w_sum if w_sum > 0 else 0.0
            if avg_prob <= 0.01 or avg_prob >= 0.99:
                continue
            markets_out.setdefault(mk, {})[sd] = {
                "fair_prob": avg_prob,
                "fair_odds": round(1.0 / avg_prob, 3),
                "books": len(by_b),
                "book_list": sorted(by_b.keys()),
            }

        if markets_out:
            out.append({
                "sport_key": sport_key,
                "sport": internal_sport,
                "home": home,
                "away": away,
                "kickoff_dt": kickoff,
                "fetched_epoch": fetched_epoch,
                "markets": markets_out,
            })
    return out


def fetch_odds_api_consensus(
    db: IceEdgeDB,
    pin_events: Optional[List[dict]],
    now_utc: dt.datetime,
    now_epoch: int,
    force: bool = False,
) -> Tuple[List[dict], dict]:
    """
    Возвращает (consensus_events, stats_dict).
    Экономно расходует квоту: сначала проверяет кэш SQLite, наличие матчей у Pinnacle и дневной бюджет.
    """
    today_str = now_utc.strftime("%Y-%m-%d")
    stats = {
        "enabled": bool(config.ODDS_API_KEY),
        "plan": config.ODDS_API_PLAN,
        "fetched_leagues": 0,
        "cached_leagues": 0,
        "skipped_empty": 0,
        "skipped_budget": 0,
        "credits_spent_run": 0,
        "daily_spent": db.get_odds_api_daily_spent(today_str),
        "daily_budget": config.ODDS_API_DAILY_BUDGET,
        "remaining": db.get_meta("odds_api_remaining", "?"),
        "events_count": 0,
    }
    if not config.ODDS_API_KEY:
        return [], stats

    plan_leagues: List[Tuple[str, float]] = []
    seen_sk = set()
    for sk in config.ODDS_API_LEAGUES_T1:
        if sk not in seen_sk:
            seen_sk.add(sk)
            plan_leagues.append((sk, config.ODDS_API_TTL_HOURS_T1 * 3600.0))
    for sk in config.ODDS_API_LEAGUES_T2:
        if sk not in seen_sk:
            seen_sk.add(sk)
            plan_leagues.append((sk, config.ODDS_API_TTL_HOURS_T2 * 3600.0))

    books = config.ODDS_API_BOOKMAKERS[:10]
    markets = config.ODDS_API_MARKETS or ["h2h", "spreads", "totals"]
    est_cost = len(markets)

    rem_known: Optional[int] = None
    try:
        if stats["remaining"] not in ("", "?"):
            rem_known = int(float(stats["remaining"]))
    except ValueError:
        rem_known = None

    sess = _make_session()
    all_events: List[dict] = []

    for sk, ttl_sec in plan_leagues:
        cached = db.get_odds_api_cache(sk)
        cache_fresh = bool(cached and (now_epoch - int(cached["fetched_epoch"])) < ttl_sec)

        if cache_fresh and not force:
            try:
                raw_ev = json.loads(cached["payload_json"])
                all_events.extend(parse_odds_api_events(sk, raw_ev, fetched_epoch=int(cached["fetched_epoch"]) if (cache_fresh and not force) else now_epoch))
                stats["cached_leagues"] += 1
            except Exception:
                pass
            continue

        if not _has_matching_pinnacle_events(sk, pin_events):
            stats["skipped_empty"] += 1
            if cached and (now_epoch - int(cached["fetched_epoch"])) < 86400:
                try:
                    all_events.extend(parse_odds_api_events(sk, json.loads(cached["payload_json"]), fetched_epoch=int(cached["fetched_epoch"])))
                    stats["cached_leagues"] += 1
                except Exception:
                    pass
            continue

        allow_network = force or config.ODDS_API_AUTO_ENABLED
        cur_spent = db.get_odds_api_daily_spent(today_str)
        budget_ok = (cur_spent + est_cost) <= config.ODDS_API_DAILY_BUDGET
        rem_ok = (rem_known is None) or (rem_known - est_cost >= config.ODDS_API_MIN_REMAINING)

        if not allow_network or not budget_ok or not rem_ok:
            stats["skipped_budget"] += 1
            if cached and (now_epoch - int(cached["fetched_epoch"])) < 86400:
                try:
                    all_events.extend(parse_odds_api_events(sk, json.loads(cached["payload_json"]), fetched_epoch=int(cached["fetched_epoch"])))
                    stats["cached_leagues"] += 1
                except Exception:
                    pass
            continue

        url = f"{ODDS_API_BASE}/sports/{sk}/odds"
        params = {
            "apiKey": config.ODDS_API_KEY,
            "bookmakers": ",".join(books),
            "markets": ",".join(markets),
            "oddsFormat": "decimal",
            "dateFormat": "iso",
        }
        try:
            r = sess.get(url, params=params, timeout=18)
            cost = _save_quota_headers(db, r.headers, today_str)
            stats["credits_spent_run"] += cost
            rem_hdr = r.headers.get("x-requests-remaining") or r.headers.get("X-Requests-Remaining")
            if rem_hdr is not None:
                stats["remaining"] = str(rem_hdr).strip()
                try:
                    rem_known = int(float(stats["remaining"]))
                except ValueError:
                    pass
            if r.status_code == 200:
                raw_ev = r.json()
                if isinstance(raw_ev, list):
                    db.set_odds_api_cache(sk, now_epoch, json.dumps(raw_ev, ensure_ascii=False), len(raw_ev))
                    all_events.extend(parse_odds_api_events(sk, raw_ev, fetched_epoch=int(cached["fetched_epoch"]) if (cache_fresh and not force) else now_epoch))
                    stats["fetched_leagues"] += 1
            elif r.status_code in (401, 402, 429):
                logger.warning("Odds API HTTP %s for %s: stopping batch", r.status_code, sk)
                break
            else:
                logger.warning("Odds API HTTP %s for %s: %s", r.status_code, sk, r.text[:120])
        except Exception as exc:
            logger.warning("Odds API request failed (%s): %s", sk, exc)

    stats["daily_spent"] = db.get_odds_api_daily_spent(today_str)
    stats["events_count"] = len(all_events)
    return all_events, stats


def lookup_external_consensus(
    pin_ev: dict,
    market_key: str,
    side: str,
    ext_events: List[dict],
    team_sim_fn,
    now_epoch: Optional[int] = None,
) -> Tuple[Optional[float], int, Optional[int]]:
    """Ищет независимый консенсус-кэф (ext_fair, ext_books, age_min) среди событий The Odds API."""
    if not ext_events:
        return None, 0, None
    best_ev, best_score = None, 0.0
    for ev in ext_events:
        if ev["sport"] != pin_ev["sport"]:
            continue
        if ev["kickoff_dt"] is not None:
            if abs((ev["kickoff_dt"] - pin_ev["kickoff_dt"]).total_seconds()) / 3600.0 > 12.0:
                continue
        sh = team_sim_fn(pin_ev["home"], ev["home"])
        sa = team_sim_fn(pin_ev["away"], ev["away"])
        if sh >= 0.55 and sa >= 0.55:
            sc = 0.5 * (sh + sa)
            if sc > best_score:
                best_score, best_ev = sc, ev
    if not best_ev or best_score < 0.72:
        return None, 0, None

    mkt = best_ev["markets"].get(market_key)
    if not mkt:
        return None, 0, None
    info = mkt.get(side)
    if not info:
        return None, 0, None

    age_min: Optional[int] = None
    f_ep = best_ev.get("fetched_epoch")
    if f_ep is not None and now_epoch is not None:
        age_min = max(0, int((now_epoch - int(f_ep)) // 60))
    return float(info["fair_odds"]), int(info["books"]), age_min


def fetch_odds_api_scores(
    db: IceEdgeDB,
    sports_needed: set,
    now_utc: dt.datetime,
    now_epoch: int,
    allow_spend: bool = True,
) -> Dict[str, List[dict]]:
    """
    Забирает завершённые матчи из /v4/sports/{sport_key}/scores?daysFrom=2 (2 кредита за лигу).
    Кэшируется на 2 часа в SQLite, строго соблюдает дневной бюджет.
    """
    if not config.ODDS_API_KEY or not sports_needed:
        return {}

    today_str = now_utc.strftime("%Y-%m-%d")
    all_keys = list(dict.fromkeys(config.ODDS_API_LEAGUES_T1 + config.ODDS_API_LEAGUES_T2))
    extra_score_keys = [
        "basketball_euroleague",
        "handball_germany_bundesliga",
        "icehockey_sweden_hockey_league",
        "icehockey_liiga",
        "icehockey_ahl",
    ]
    for k in extra_score_keys:
        if k not in all_keys:
            all_keys.append(k)

    rem_known: Optional[int] = None
    rem_meta = db.get_meta("odds_api_remaining", "")
    if rem_meta:
        try:
            rem_known = int(float(rem_meta))
        except ValueError:
            rem_known = None

    sess = _make_session()
    by_sport: Dict[str, List[dict]] = {}

    for sk in all_keys:
        sp = _sport_key_to_internal_sport(sk)
        if sp not in sports_needed:
            continue
        cache_key = f"scores:{sk}"
        cached = db.get_odds_api_cache(cache_key)
        raw_list = None
        if cached and (now_epoch - int(cached["fetched_epoch"])) < 7200:
            try:
                raw_list = json.loads(cached["payload_json"])
            except Exception:
                raw_list = None
        elif allow_spend:
            cur_spent = db.get_odds_api_daily_spent(today_str)
            budget_ok = (cur_spent + 2) <= config.ODDS_API_DAILY_BUDGET
            rem_ok = (rem_known is None) or (rem_known - 2 >= config.ODDS_API_MIN_REMAINING)
            if budget_ok and rem_ok:
                try:
                    url = f"{ODDS_API_BASE}/sports/{sk}/scores"
                    r = sess.get(url, params={"apiKey": config.ODDS_API_KEY, "daysFrom": 2, "dateFormat": "iso"}, timeout=15)
                    _save_quota_headers(db, r.headers, today_str)
                    rem_hdr = r.headers.get("x-requests-remaining") or r.headers.get("X-Requests-Remaining")
                    if rem_hdr is not None:
                        try:
                            rem_known = int(float(str(rem_hdr).strip()))
                        except ValueError:
                            pass
                    if r.status_code == 200:
                        raw_list = r.json()
                        if isinstance(raw_list, list):
                            db.set_odds_api_cache(cache_key, now_epoch, json.dumps(raw_list, ensure_ascii=False), len(raw_list))
                    elif r.status_code in (401, 402, 429):
                        break
                except Exception as exc:
                    logger.warning("Odds API scores failed (%s): %s", sk, exc)

        if not isinstance(raw_list, list):
            continue
        for ev in raw_list:
            if not ev.get("completed"):
                continue
            home = (ev.get("home_team") or "").strip()
            away = (ev.get("away_team") or "").strip()
            scores = ev.get("scores") or []
            if not home or not away or not scores:
                continue
            hs, as_ = None, None
            for sc in scores:
                nm = (sc.get("name") or "").strip()
                val = sc.get("score")
                if val is None:
                    continue
                try:
                    ival = int(float(str(val)))
                except (TypeError, ValueError):
                    continue
                if nm == home:
                    hs = ival
                elif nm == away:
                    as_ = ival
            if hs is not None and as_ is not None:
                by_sport.setdefault(sp, []).append({
                    "sport": sp,
                    "home": home,
                    "away": away,
                    "full": (hs, as_),
                    "reg": (hs, as_),
                    "sub": None,
                    "score_str": f"{hs}:{as_}",
                })
    return by_sport


def check_odds_api_health(db: Optional[IceEdgeDB] = None) -> dict:
    """Бесплатная проверка /v4/sports (0 кредитов!) + остаток квоты и статус кэша."""
    if not config.ODDS_API_KEY:
        return {
            "name": "The Odds API",
            "ok": True,
            "detail": "выключен (задай ODDS_API_KEY в Variables Railway для активации)",
        }
    t0 = time.monotonic()
    today_str = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    spent_today = db.get_odds_api_daily_spent(today_str) if db else 0
    rem_cached = db.get_meta("odds_api_remaining", "?") if db else "?"
    try:
        sess = _make_session()
        r = sess.get(f"{ODDS_API_BASE}/sports", params={"apiKey": config.ODDS_API_KEY}, timeout=12)
        ms = int((time.monotonic() - t0) * 1000)
        rem_hdr = r.headers.get("x-requests-remaining") or r.headers.get("X-Requests-Remaining")
        if rem_hdr is not None and db:
            db.set_meta("odds_api_remaining", str(rem_hdr).strip())
            rem_cached = str(rem_hdr).strip()
        if r.status_code == 200:
            n_sp = len(r.json()) if isinstance(r.json(), list) else 0
            return {
                "name": "The Odds API",
                "ok": True,
                "detail": (
                    f"HTTP 200 ({ms} ms, {n_sp} лиг, план={config.ODDS_API_PLAN}, "
                    f"сегодня={spent_today}/{config.ODDS_API_DAILY_BUDGET}, ост.={rem_cached})"
                ),
            }
        return {
            "name": "The Odds API",
            "ok": False,
            "detail": f"HTTP {r.status_code} ({ms} ms, ост.={rem_cached})",
        }
    except Exception as exc:
        ms = int((time.monotonic() - t0) * 1000)
        return {
            "name": "The Odds API",
            "ok": False,
            "detail": f"{type(exc).__name__} ({ms} ms): {str(exc)[:60]}",
        }
