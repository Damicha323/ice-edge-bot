#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Автоматический сборщик результатов v1.5.4 (исправление коллизий ID Fonbet + защита от дочерних рынков + стабильный ESPN):
1. Fonbet Results JSON (results.json.php): в этом эндпоинте поле `id` — локальный порядковый счётчик ('1','2','3'...),
   а не `fonbet_event_id`! Поэтому v1.5.4:
   - дедуплицирует события по (line_date, start_ts, name, score), НЕ перезаписывая прошлые дни!
   - пишет в fon_by_id только настоящие 7+ значные ID (>= 1_000_000);
   - отбрасывает служебные подсобытия без разделителя команд (Corners, Yellow cards, 1st half и т.д.);
   - безопасно проверяет ОТ/буллиты по границам слов (чтобы '90-min' или 'total' не считались овертаймом).
2. Инвертированный индекс (_IndexedRecords) + кэш по матчу (score_cache) + окно MAX_FONBET_DATES_PER_CYCLE = 7.
3. Стабильный параллельный ESPN (max_workers=4, timeout=(6, 15) + 1 ретрай, без троттлинга на mens-college-basketball).
4. Официальный бесплатный NHL API (api-web.nhle.com/v1/score/{date}) с точным REG vs OT/SO.
5. /debug_settle проверяет реальные даты зависших записей журнала (а не только вчера/сегодня).
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime as dt
import difflib
import html as html_lib
import logging
import re
import time
from typing import Dict, List, Optional, Set, Tuple

import requests

import config
from db import IceEdgeDB
import odds_api
from scanner import (
    extract_special_tags,
    make_session,
    normalize_name,
    parse_market_line_from_key,
    team_similarity,
)

logger = logging.getLogger("ice_edge_bot")

# Рабочие зеркала и пути Fonbet Results (clientsapi01w подтверждён на Railway)
FONBET_RESULTS_URLS = [
    "https://clientsapi01w.bk6bba-resources.com/results/results.json.php?locale=en&lineDate={date}",
    "https://clientsapi02w.bk6bba-resources.com/results/results.json.php?locale=en&lineDate={date}",
    "https://clientsapi51w.bk6bba-resources.com/results/results.json.php?locale=en&lineDate={date}",
    "https://line01w.bk6bba-resources.com/results/results.json.php?locale=en&lineDate={date}",
    "https://line02w.bk6bba-resources.com/results/results.json.php?locale=en&lineDate={date}",
    "https://line06w.bk6bba-resources.com/results/results.json.php?locale=en&lineDate={date}",
    "https://line07w.bk6bba-resources.com/results/results.json.php?locale=en&lineDate={date}",
    "https://clientsapi01w.bk6bba-resources.com/results/v2/getByDate?lang=en&lineDate={date}&scopeMarket=1600",
    "https://clientsapi02w.bk6bba-resources.com/results/v2/getByDate?lang=en&lineDate={date}&scopeMarket=1600",
    "https://line01w.bk6bba-resources.com/results/v2/getByDate?lang=en&lineDate={date}&scopeMarket=1600",
    "https://line02w.bk6bba-resources.com/results/v2/getByDate?lang=en&lineDate={date}&scopeMarket=1600",
    "https://clientsapi01w.bk6bba-resources.com/results/results.json.php?locale=ru&lineDate={date}",
    "https://line01w.bk6bba-resources.com/results/results.json.php?locale=ru&lineDate={date}",
    "https://clientsapi01w.bk6bba-resources.com/results/v2/getByDate?lang=ru&lineDate={date}&scopeMarket=1600",
    "https://line01w.bk6bba-resources.com/results/v2/getByDate?lang=ru&lineDate={date}&scopeMarket=1600",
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
OT_MARKER_RE = re.compile(
    r"(?<!\w)(?:ot|so|pen|penalties|shootout|aet|ap|et|extra\s+time|overtime|от|бул|буллиты|пен|пенальти|дв)(?!\w)",
    re.IGNORECASE,
)
BAD_STAT_NAMES = (
    "corners", "yellow card", "red card", "bookings", "shots on", "shots",
    "offsides", "fouls", "throw-in", "throw in", "goal kick", "saves", "hits",
    "blocks", "face off", "faceoff", "penalty min", "2-min", "power play",
    "1st half", "2nd half", "1st period", "2nd period", "3rd period",
    "1st quarter", "2nd quarter", "3rd quarter", "4th quarter",
    "1st set", "2nd set", "3rd set", "4th set", "5th set",
    "угловые", "жёлтые карточки", "желтые карточки", "удары в створ",
    "офсайды", "фолы", "вбрасывания", "штрафное время",
)
GENERIC_INDEX_TOKENS = {
    "united", "city", "town", "state", "real", "inter", "dynamo", "dinamo",
    "spartak", "torpedo", "hapoel", "maccabi", "sporting", "atletico", "athletic",
    "central", "north", "south", "east", "west", "saint", "san", "new", "los",
    "club", "youth", "women", "reserves", "academy",
}
REAL_FONBET_ID_MIN = 1_000_000
MAX_FONBET_DATES_PER_CYCLE = 7


def parse_score_string(
    raw: str,
    extra_note: str = "",
) -> Tuple[Optional[Tuple[int, int]], Optional[Tuple[int, int]], Optional[Tuple[int, int]]]:
    """
    Парсит строку счёта вроде:
    - '0:1 (0-0 0-1)' -> full=(0,1), reg=(0,1), sub=(0,1)
    - '3:2 (1-0 0-1 1-1 1-0) OT' -> full=(3,2), reg=(2,2), sub=(3,2)
    - '3:2 (1-0 0-1 1-1) SO' -> full=(3,2), reg=(2,2), sub=(2,2)
    - '3:1 (25-20 22-25 25-18 25-19)' -> full=(3,1), reg=(3,1), sub=(97,82)
    - '2:1 (6-4 4-6 7-5)' -> full=(2,1), reg=(2,1), sub=(17,15)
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

    has_ot = bool(OT_MARKER_RE.search(f"{s} {extra_note or ''}"))
    paren = re.search(r"\(([^)]+)\)", s)
    if paren:
        parts = SCORE_PAIR_RE.findall(paren.group(1))
        if parts:
            s1 = sum(int(a) for a, _ in parts)
            s2 = sum(int(b) for _, b in parts)
            sub = (s1, s2)
            if has_ot:
                if len(parts) >= 4:
                    r1 = sum(int(a) for a, _ in parts[:3])
                    r2 = sum(int(b) for _, b in parts[:3])
                    if r1 == r2:
                        reg = (r1, r2)
                elif len(parts) == 3:
                    # Хоккей с буллитами: '3:2 (1-0 0-1 1-1)' -> сумма 3 периодов равна 2:2
                    if s1 == s2 and abs(full[0] - full[1]) == 1 and max(full) == s1 + 1:
                        reg = (s1, s2)
                    else:
                        r1 = sum(int(a) for a, _ in parts[:2])
                        r2 = sum(int(b) for _, b in parts[:2])
                        if r1 == r2:
                            reg = (r1, r2)
                elif len(parts) == 2 and s1 == s2:
                    reg = (s1, s2)
    elif has_ot and abs(full[0] - full[1]) == 1:
        # Фолбэк: '3:2 OT' без росписи периодов -> основное время было ничьей
        m = min(full[0], full[1])
        reg = (m, m)

    return full, reg, sub


def _fast_sim_norm(na: str, ta: frozenset, nb: str, tb: frozenset) -> float:
    if ta != tb or not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    if na in nb or nb in na:
        shorter = min(len(na), len(nb))
        longer = max(len(na), len(nb))
        if shorter >= 3:
            return 0.85 + 0.14 * (shorter / longer)
    seq = difflib.SequenceMatcher(None, na, nb).ratio()
    toks_a, toks_b = set(na.split()), set(nb.split())
    jaccard = len(toks_a & toks_b) / len(toks_a | toks_b) if (toks_a | toks_b) else 0.0
    return max(seq, 0.5 * seq + 0.5 * jaccard)


def _index_keys(norm_s: str) -> Set[str]:
    keys: Set[str] = set()
    toks = [t for t in norm_s.split() if len(t) >= 3]
    for t in toks:
        keys.add(t)
        if len(t) >= 4:
            keys.add(f"p:{t[:4]}")
    if not keys and len(norm_s) >= 2:
        keys.add(norm_s)
    return keys


class _IndexedRecords:
    """Быстрый инвертированный индекс по записям результатов (Fonbet / ESPN / NHL / Odds API)."""

    def __init__(self, records: List[dict], h_key: str = "home", a_key: str = "away"):
        self.records: List[dict] = []
        self.meta: List[Tuple[str, frozenset, str, frozenset, Optional[str], Optional[int]]] = []
        self.idx: Dict[str, List[int]] = {}
        self.prefix_idx: Dict[str, List[int]] = {}
        self._norm_cache: Dict[str, Tuple[str, frozenset, Set[str]]] = {}

        for rec in records:
            t1 = str(rec.get(h_key) or "").strip()
            t2 = str(rec.get(a_key) or "").strip()
            if not t1 or not t2:
                continue
            nh, th, kh = self._prep(t1)
            na, ta, ka = self._prep(t2)
            if not nh or not na:
                continue
            pos = len(self.records)
            self.records.append(rec)
            self.meta.append((nh, th, na, ta, rec.get("line_date"), rec.get("start_ts")))
            for k in kh | ka:
                if k.startswith("p:"):
                    self.prefix_idx.setdefault(k, []).append(pos)
                else:
                    self.idx.setdefault(k, []).append(pos)

    def _prep(self, raw_name: str) -> Tuple[str, frozenset, Set[str]]:
        cached = self._norm_cache.get(raw_name)
        if cached is not None:
            return cached
        n = normalize_name(raw_name)
        t = frozenset(extract_special_tags(raw_name))
        k = _index_keys(n)
        res = (n, t, k)
        if len(self._norm_cache) < 50000:
            self._norm_cache[raw_name] = res
        return res

    def _get_candidates(self, keys_h: Set[str], keys_a: Set[str]) -> Set[int]:
        exact_h = [k for k in keys_h if not k.startswith("p:")]
        exact_a = [k for k in keys_a if not k.startswith("p:")]

        set_h: Set[int] = set()
        for k in exact_h:
            lst = self.idx.get(k)
            if lst and len(lst) <= 450:
                set_h.update(lst)
        set_a: Set[int] = set()
        for k in exact_a:
            lst = self.idx.get(k)
            if lst and len(lst) <= 450:
                set_a.update(lst)

        cands = set_h & set_a
        if cands:
            return cands

        for k in exact_h + exact_a:
            if k in GENERIC_INDEX_TOKENS:
                continue
            lst = self.idx.get(k)
            if lst and len(lst) <= 150:
                cands.update(lst)
        if cands:
            return cands

        ph_set: Set[int] = set()
        for k in keys_h:
            if k.startswith("p:"):
                lst = self.prefix_idx.get(k)
                if lst and len(lst) <= 600:
                    ph_set.update(lst)
        pa_set: Set[int] = set()
        for k in keys_a:
            if k.startswith("p:"):
                lst = self.prefix_idx.get(k)
                if lst and len(lst) <= 600:
                    pa_set.update(lst)
        return (ph_set & pa_set) if (ph_set and pa_set) else set()

    def find_match(
        self,
        h_name: str,
        a_name: str,
        sport: str,
        min_pair_sim: float = 0.72,
        ko_utc_str: str = "",
    ) -> Tuple[Optional[dict], bool]:
        if not self.records:
            return None, False

        nh, th, kh = self._prep(h_name)
        na, ta, ka = self._prep(a_name)
        if not nh or not na:
            return None, False

        ko_dt: Optional[dt.datetime] = None
        ko_ts: Optional[int] = None
        if ko_utc_str:
            try:
                ko_dt = dt.datetime.strptime(ko_utc_str, "%Y-%m-%d %H:%M").replace(tzinfo=dt.timezone.utc)
                ko_ts = int(ko_dt.timestamp())
            except ValueError:
                pass

        cands = self._get_candidates(kh, ka)
        if not cands:
            return None, False

        allow_swap = sport in ("tennis", "esports")
        best_m: Optional[dict] = None
        best_sc = 0.0
        swapped = False

        for pos in cands:
            m_nh, m_th, m_na, m_ta, m_date, m_ts = self.meta[pos]
            if ko_ts is not None and m_ts is not None:
                if abs(m_ts - ko_ts) > 30 * 3600:
                    continue
            elif ko_dt is not None and m_date:
                try:
                    rd = dt.datetime.strptime(m_date, "%Y-%m-%d").date()
                    if abs((rd - ko_dt.date()).days) > 1:
                        continue
                except ValueError:
                    pass

            sh = _fast_sim_norm(nh, th, m_nh, m_th)
            sa = _fast_sim_norm(na, ta, m_na, m_ta)
            if sh >= 0.60 and sa >= 0.60:
                sc = 0.5 * (sh + sa)
                if sc > best_sc:
                    best_sc, best_m, swapped = sc, self.records[pos], False
            if allow_swap:
                sh2 = _fast_sim_norm(nh, th, m_na, m_ta)
                sa2 = _fast_sim_norm(na, ta, m_nh, m_th)
                if sh2 >= 0.78 and sa2 >= 0.78:
                    sc2 = 0.5 * (sh2 + sa2)
                    if sc2 > best_sc:
                        best_sc, best_m, swapped = sc2, self.records[pos], True

        if best_m is not None and best_sc >= min_pair_sim:
            return best_m, swapped
        return None, False


def _extract_fonbet_events_list(data: object) -> List[dict]:
    """
    Извлекает события из любого формата Fonbet Results БЕЗ дедупликации по `id`,
    поскольку в `results.json.php` поле `id` — локальный счётчик ('1','2','3'...).
    """
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if not isinstance(data, dict):
        return []

    for wrap_key in ("data", "result"):
        if isinstance(data.get(wrap_key), dict) and "events" in data[wrap_key]:
            data = data[wrap_key]
            break

    out: List[dict] = []

    def _push(ev_obj: dict, fallback_id=None):
        if not isinstance(ev_obj, dict):
            return
        if ev_obj.get("id") is None and ev_obj.get("eventId") is None and fallback_id is not None:
            ev_obj = dict(ev_obj)
            ev_obj["id"] = fallback_id
        out.append(ev_obj)

    evs = data.get("events")
    if isinstance(evs, list):
        for item in evs:
            _push(item)
    elif isinstance(evs, dict):
        for k, item in evs.items():
            if isinstance(item, dict):
                _push(item, fallback_id=k)

    for sec in data.get("sections") or []:
        if not isinstance(sec, dict):
            continue
        sevs = sec.get("events")
        if isinstance(sevs, list):
            for item in sevs:
                _push(item)
        elif isinstance(sevs, dict):
            for k, item in sevs.items():
                if isinstance(item, dict):
                    _push(item, fallback_id=k)

    return out


def _parse_fonbet_event_rec(ev: dict, line_date: str = "") -> Optional[dict]:
    name = str(ev.get("name") or "").strip()
    t1 = str(ev.get("team1") or ev.get("home") or "").strip()
    t2 = str(ev.get("team2") or ev.get("away") or "").strip()

    if (not t1 or not t2) and name:
        nlow = name.lower()
        if any(bad in nlow for bad in BAD_STAT_NAMES):
            return None
        parts = TEAM_SPLIT_RE.split(name, maxsplit=1)
        if len(parts) == 2:
            t1, t2 = parts[0].strip(), parts[1].strip()

    if not t1 or not t2:
        return None

    st = ev.get("status")
    st_str = str(st).strip().lower() if st is not None else ""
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

    eid_val: Optional[int] = None
    eid_raw = ev.get("eventId") or ev.get("id")
    if eid_raw is not None:
        try:
            cand_id = int(str(eid_raw).strip())
            if cand_id >= REAL_FONBET_ID_MIN:
                eid_val = cand_id
        except ValueError:
            pass

    start_ts: Optional[int] = None
    raw_ts = ev.get("startTime") or ev.get("start_time")
    if raw_ts is not None:
        try:
            start_ts = int(raw_ts)
        except (TypeError, ValueError):
            pass

    extra_note = " ".join(str(ev.get(k) or "") for k in ("comment", "comment1", "comment2", "comment3")).strip()

    return {
        "id": eid_val,
        "status": st,
        "score": score_s,
        "extra_note": extra_note,
        "name": name or f"{t1} - {t2}",
        "team1": t1,
        "team2": t2,
        "line_date": line_date,
        "start_ts": start_ts,
    }


def fetch_fonbet_results_for_dates(
    dates: List[str],
    diag: Optional[dict] = None,
) -> Tuple[Dict[int, dict], List[dict]]:
    """
    Возвращает ({real_fonbet_event_id: rec}, [all_unique_match_recs]).
    НЕ теряет события из-за локального счётчика `id` ('1','2','3'...) в results.json.php!
    """
    attempts = [(config.PROXY_FONBET, True)] if config.PROXY_FONBET else [("", False), ("", True)]
    sessions: Dict[Tuple[str, bool], requests.Session] = {}

    def _get_sess(p_url: str, u_env: bool) -> requests.Session:
        k = (p_url, u_env)
        if k not in sessions:
            s = make_session(p_url)
            s.trust_env = u_env
            s.headers.update({
                "Origin": "https://fon.bet",
                "Referer": "https://fon.bet/",
                "Accept-Encoding": "gzip, deflate",
            })
            sessions[k] = s
        return sessions[k]

    by_id: Dict[int, dict] = {}
    all_recs: List[dict] = []
    seen_keys: Set[tuple] = set()
    sticky_cfg: Optional[Tuple[str, str, bool]] = None
    errors_log: List[str] = []
    raw_samples: List[dict] = []
    per_date_counts: Dict[str, int] = {}

    def _try_fetch(url_tpl: str, dstr: str, proxy_url: str, use_env: bool) -> Tuple[int, str]:
        sess = _get_sess(proxy_url, use_env)
        url = url_tpl.format(date=dstr)
        try:
            r = sess.get(url, timeout=(6, 15))
            if r.status_code != 200:
                return 0, f"HTTP {r.status_code}"
            data = r.json()
            ev_list = _extract_fonbet_events_list(data)
            if not ev_list:
                keys = list(data.keys())[:6] if isinstance(data, dict) else type(data).__name__
                return 0, f"HTTP 200 empty (keys={keys})"
            added = 0
            for ev in ev_list:
                rec = _parse_fonbet_event_rec(ev, line_date=dstr)
                if not rec:
                    continue
                if len(raw_samples) < 2:
                    raw_samples.append({k: ev.get(k) for k in list(ev.keys())[:10]})
                dkey = (rec["line_date"], rec["start_ts"], rec["team1"].lower(), rec["team2"].lower(), rec["score"])
                if dkey in seen_keys:
                    continue
                seen_keys.add(dkey)
                all_recs.append(rec)
                if rec["id"] is not None:
                    by_id[rec["id"]] = rec
                added += 1
            if added == 0:
                sample_ev = ev_list[0] if isinstance(ev_list[0], dict) else {}
                return 0, f"HTTP 200 parsed=0/{len(ev_list)} (keys={list(sample_ev.keys())[:8]})"
            per_date_counts[dstr] = per_date_counts.get(dstr, 0) + added
            return added, f"OK ({added})"
        except Exception as exc:
            return 0, f"{type(exc).__name__}: {str(exc)[:60]}"

    try:
        for dstr in dates:
            fetched_date = False
            if sticky_cfg is not None:
                tpl, p_url, u_env = sticky_cfg
                cnt, _ = _try_fetch(tpl, dstr, p_url, u_env)
                if cnt > 0:
                    continue

            for p_url, u_env in attempts:
                urls = FONBET_RESULTS_URLS if (not u_env or p_url) else FONBET_RESULTS_URLS[:7]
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
    finally:
        for s in sessions.values():
            try:
                s.close()
            except Exception:
                pass

    if diag is not None:
        diag["fonbet_events"] = len(all_recs)
        diag["fonbet_real_ids"] = len(by_id)
        diag["fonbet_per_date"] = per_date_counts
        diag["fonbet_errors"] = errors_log
        diag["fonbet_raw_samples"] = raw_samples
    if not all_recs and errors_log:
        logger.warning("Fonbet results returned 0 events: %s", " | ".join(errors_log[:3]))
    return by_id, all_recs


def fetch_nhl_official_scores(dates: List[str]) -> List[dict]:
    sess = make_session(config.PROXY_FOREIGN)
    results: List[dict] = []
    seen = set()
    try:
        for dstr in dates:
            try:
                r = sess.get(f"https://api-web.nhle.com/v1/score/{dstr}", timeout=(5, 10))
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
                        "line_date": dstr,
                        "score_str": f"{hs}:{as_}" + (f" ({ptype}, reg {reg[0]}:{reg[1]})" if ptype in ("OT", "SO") else ""),
                    })
            except Exception:
                continue
    finally:
        sess.close()
    return results


def _fetch_one_espn(sport: str, lg: str, extra_qs: str, dstr: str) -> List[dict]:
    sess = make_session(config.PROXY_FOREIGN)
    url = f"https://site.api.espn.com/apis/site/v2/sports/{lg}/scoreboard?dates={dstr}{extra_qs}"
    line_date = f"{dstr[:4]}-{dstr[4:6]}-{dstr[6:8]}" if len(dstr) == 8 else ""
    try:
        data = None
        for attempt in range(2):
            try:
                r = sess.get(url, timeout=(6, 15))
                if r.status_code == 200:
                    data = r.json()
                    break
                if r.status_code in (429, 500, 502, 503, 504) and attempt == 0:
                    time.sleep(0.6)
                    continue
                return []
            except Exception:
                if attempt == 0:
                    time.sleep(0.6)
                    continue
                return []
        if not data:
            return []

        out: List[dict] = []
        for ev in data.get("events") or []:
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
            if OT_MARKER_RE.search(detail):
                h_ls = home_t.get("linescores") or []
                a_ls = away_t.get("linescores") or []
                reg_periods = 3 if sport == "hockey" else (2 if sport == "soccer" else 4)
                if len(h_ls) >= reg_periods and len(a_ls) >= reg_periods:
                    try:
                        reg_hs = sum(int(float(x.get("value", 0))) for x in h_ls[:reg_periods])
                        reg_as = sum(int(float(x.get("value", 0))) for x in a_ls[:reg_periods])
                    except (TypeError, ValueError):
                        pass

            out.append({
                "sport": sport,
                "home": h_name,
                "away": a_name,
                "full": (hs, as_),
                "reg": (reg_hs, reg_as),
                "sub": None,
                "line_date": line_date,
                "score_str": f"{hs}:{as_}" + (f" (reg {reg_hs}:{reg_as})" if (hs, as_) != (reg_hs, reg_as) else ""),
            })
        return out
    finally:
        sess.close()


def fetch_espn_finished_for_sport(sport: str, dates_yyyymmdd: List[str], max_workers: int = 4) -> List[dict]:
    leagues = ESPN_LEAGUES.get(sport, [])
    if not leagues or not dates_yyyymmdd:
        return []
    tasks = [(sport, lg, extra_qs, dstr) for lg, extra_qs in leagues for dstr in dates_yyyymmdd]
    results: List[dict] = []
    if len(tasks) == 1:
        return _fetch_one_espn(*tasks[0])
    with ThreadPoolExecutor(max_workers=min(max_workers, len(tasks))) as pool:
        futs = [pool.submit(_fetch_one_espn, *t) for t in tasks]
        for fut in as_completed(futs):
            try:
                results.extend(fut.result())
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


def _swap_tuple(t: Optional[Tuple[int, int]]) -> Optional[Tuple[int, int]]:
    return (t[1], t[0]) if t is not None else None


def _resolve_match_score(
    item: dict,
    fon_by_id: Dict[int, dict],
    fon_idx: _IndexedRecords,
    espn_idx_by_sport: Dict[str, _IndexedRecords],
    nhl_idx: Optional[_IndexedRecords],
    oapi_idx_by_sport: Dict[str, _IndexedRecords],
    score_cache: Dict[tuple, tuple],
) -> Tuple[Optional[Tuple[int, int]], Optional[Tuple[int, int]], Optional[Tuple[int, int]], str, str]:
    ckey = (item.get("sport"), item.get("match_name"), item.get("kickoff_utc", ""), item.get("fonbet_event_id"))
    if ckey in score_cache:
        return score_cache[ckey]

    res_tuple: Tuple[Optional[Tuple[int, int]], Optional[Tuple[int, int]], Optional[Tuple[int, int]], str, str] = (
        None, None, None, "", ""
    )

    feid = item.get("fonbet_event_id")
    if feid and int(feid) in fon_by_id:
        res = fon_by_id[int(feid)]
        full_sc, reg_sc, sub_sc = parse_score_string(res["score"], res.get("extra_note", ""))
        if full_sc:
            res_tuple = (full_sc, reg_sc, sub_sc, res["score"], "AUTO_FONBET")
            score_cache[ckey] = res_tuple
            return res_tuple

    mname = item.get("match_name") or ""
    ko_str = item.get("kickoff_utc") or ""
    if " - " in mname:
        h_name, a_name = mname.split(" - ", 1)
        sport = item["sport"]

        if fon_idx.records:
            best_f, swapped = fon_idx.find_match(h_name, a_name, sport, min_pair_sim=0.76, ko_utc_str=ko_str)
            if best_f:
                full_sc, reg_sc, sub_sc = parse_score_string(best_f["score"], best_f.get("extra_note", ""))
                if full_sc:
                    if swapped:
                        full_sc, reg_sc, sub_sc = _swap_tuple(full_sc), _swap_tuple(reg_sc), _swap_tuple(sub_sc)
                    res_tuple = (full_sc, reg_sc, sub_sc, best_f["score"], "AUTO_FONBET_NAME")
                    score_cache[ckey] = res_tuple
                    return res_tuple

        if sport == "hockey" and nhl_idx is not None and nhl_idx.records:
            best_n, _ = nhl_idx.find_match(h_name, a_name, "hockey", min_pair_sim=0.72, ko_utc_str=ko_str)
            if best_n:
                res_tuple = (best_n["full"], best_n["reg"], None, best_n["score_str"], "AUTO_NHL")
                score_cache[ckey] = res_tuple
                return res_tuple

        e_idx = espn_idx_by_sport.get(sport)
        if e_idx is not None and e_idx.records:
            best_m, swapped = e_idx.find_match(h_name, a_name, sport, min_pair_sim=0.72, ko_utc_str=ko_str)
            if best_m:
                fsc, rsc, ssc = best_m["full"], best_m["reg"], best_m.get("sub")
                if swapped:
                    fsc, rsc, ssc = _swap_tuple(fsc), _swap_tuple(rsc), _swap_tuple(ssc)
                res_tuple = (fsc, rsc, ssc, best_m["score_str"], "AUTO_ESPN")
                score_cache[ckey] = res_tuple
                return res_tuple

        o_idx = oapi_idx_by_sport.get(sport)
        if o_idx is not None and o_idx.records:
            best_o, swapped = o_idx.find_match(h_name, a_name, sport, min_pair_sim=0.72, ko_utc_str=ko_str)
            if best_o:
                fsc, rsc, ssc = best_o["full"], best_o["reg"], best_o.get("sub")
                if swapped:
                    fsc, rsc, ssc = _swap_tuple(fsc), _swap_tuple(rsc), _swap_tuple(ssc)
                res_tuple = (fsc, rsc, ssc, best_o["score_str"], "AUTO_ODDSAPI")
                score_cache[ckey] = res_tuple
                return res_tuple

    score_cache[ckey] = res_tuple
    return res_tuple


def run_settle_diagnostic(db: IceEdgeDB) -> str:
    """Живая диагностика фидов по реальным датам зависших записей журнала (/debug_settle)."""
    t0 = time.monotonic()
    now_utc = dt.datetime.now(dt.timezone.utc)
    cutoff = now_utc - dt.timedelta(minutes=95)

    pending_j = db.get_pending_journal()
    stuck_j = []
    stuck_dates: Set[str] = set()
    for j in pending_j:
        try:
            ko = dt.datetime.strptime(j["kickoff_utc"], "%Y-%m-%d %H:%M").replace(tzinfo=dt.timezone.utc)
            if ko <= cutoff:
                stuck_j.append(j)
                stuck_dates.add(ko.strftime("%Y-%m-%d"))
        except ValueError:
            pass

    d_today = now_utc.strftime("%Y-%m-%d")
    d_yest = (now_utc - dt.timedelta(days=1)).strftime("%Y-%m-%d")
    check_dates = sorted(stuck_dates | {d_yest, d_today})[-MAX_FONBET_DATES_PER_CYCLE:]

    diag: dict = {}
    fon_by_id, fon_all = fetch_fonbet_results_for_dates(check_dates, diag=diag)
    fon_idx = _IndexedRecords(fon_all, h_key="team1", a_key="team2")
    nhl_recs = fetch_nhl_official_scores([d_yest, d_today])
    espn_dates = [d_yest.replace("-", ""), d_today.replace("-", "")]
    espn_b = len(fetch_espn_finished_for_sport("basketball", espn_dates, max_workers=4))
    espn_s = len(fetch_espn_finished_for_sport("soccer", espn_dates, max_workers=4))

    id_hits = 0
    name_hits = 0
    sample_hits = []
    for j in stuck_j:
        feid = j.get("fonbet_event_id")
        if feid and int(feid) in fon_by_id:
            id_hits += 1
            if len(sample_hits) < 3:
                sample_hits.append(f"ID: {j['match_name']} → {fon_by_id[int(feid)]['score']}")
            continue
        if " - " in (j.get("match_name") or ""):
            h_name, a_name = j["match_name"].split(" - ", 1)
            best_f, _ = fon_idx.find_match(h_name, a_name, j["sport"], min_pair_sim=0.76, ko_utc_str=j.get("kickoff_utc") or "")
            if best_f:
                name_hits += 1
                if len(sample_hits) < 3:
                    sample_hits.append(f"NAME: {j['match_name']} → {best_f.get('team1')} - {best_f.get('team2')} ({best_f['score']})")

    elapsed = time.monotonic() - t0
    per_d = diag.get("fonbet_per_date") or {}
    per_d_str = ", ".join(f"{k[5:]}:{v}" for k, v in sorted(per_d.items())) or "0"
    lines = [
        f"🛠 <b>Диагностика авто-расчёта ({check_dates[0]} .. {check_dates[-1]} UTC, {elapsed:.1f}с)</b>",
        f"• <b>Fonbet Results:</b> {len(fon_all)} матчей (без угловых/стат., реал. ID={len(fon_by_id)})",
        f"  └ По датам: <code>{per_d_str}</code>",
        f"  └ Совпадений в журнале: по ID=<b>{id_hits}</b>, по имени=<b>{name_hits}</b> (из {len(stuck_j)})",
    ]
    if diag.get("fonbet_working_tpl"):
        lines.append(f"  └ Зеркало: <code>{html_lib.escape(diag['fonbet_working_tpl'])}</code> (env={diag.get('fonbet_trust_env')})")
    elif diag.get("fonbet_errors"):
        lines.append("  └ <b>Ошибки зеркал Фонбета:</b>")
        for err in diag["fonbet_errors"][:5]:
            lines.append(f"    • <code>{html_lib.escape(err)}</code>")

    raw_s = diag.get("fonbet_raw_samples") or []
    if raw_s:
        lines.append("• <b>Пример матча Фонбета:</b>")
        lines.append(f"  <code>{html_lib.escape(str(raw_s[0])[:220])}</code>")

    if stuck_j:
        uniq_stuck = []
        seen_sm = set()
        for sm_j in stuck_j:
            mk = (sm_j.get("match_name"), sm_j.get("kickoff_utc"))
            if mk not in seen_sm:
                seen_sm.add(mk)
                uniq_stuck.append(sm_j)
            if len(uniq_stuck) >= 3:
                break
        lines.append("• <b>Уникальные зависшие в журнале:</b>")
        for sm_j in uniq_stuck:
            lines.append(
                f"  <code>{html_lib.escape(str(sm_j.get('sport')))} | {html_lib.escape(str(sm_j.get('match_name')))} ({sm_j.get('kickoff_utc')})</code>"
            )

    if sample_hits:
        lines.append("• <b>Примеры сшивки:</b>")
        for sh in sample_hits:
            lines.append(f"  • <code>{html_lib.escape(sh[:140])}</code>")

    lines.append(f"• <b>NHL Official API:</b> {len(nhl_recs)} матчей")
    lines.append(f"• <b>ESPN API:</b> баскетбол={espn_b}, футбол={espn_s}")
    lines.append(f"• <b>Odds API /scores:</b> {'ВКЛ' if config.ODDS_API_SCORES_ENABLED else 'только личные (free)'}")
    lines.append(f"• <b>Посл. расчёт:</b> <code>{html_lib.escape(db.get_meta('last_settle_diag', 'ещё не было'))}</code>")
    return "\n".join(lines)


def auto_settle_pending(db: IceEdgeDB) -> Tuple[List[dict], int]:
    t0 = time.monotonic()
    pending_bets = db.get_pending_bets()
    pending_journal = db.get_pending_journal()
    if not pending_bets and not pending_journal:
        return [], 0

    now_utc = dt.datetime.now(dt.timezone.utc)
    now_epoch = int(now_utc.timestamp())
    cutoff = now_utc - dt.timedelta(minutes=95)
    bet_dates: Set[str] = set()
    journal_dates: Set[str] = set()
    dates_by_sport: Dict[str, Set[str]] = {}

    eligible_bets = []
    for b in pending_bets:
        try:
            ko = dt.datetime.strptime(b["kickoff_utc"], "%Y-%m-%d %H:%M").replace(tzinfo=dt.timezone.utc)
        except ValueError:
            continue
        if ko <= cutoff:
            eligible_bets.append(b)
            sp = b["sport"]
            dates_by_sport.setdefault(sp, set())
            for d_off in (-1, 0):
                ds = (ko + dt.timedelta(days=d_off)).strftime("%Y-%m-%d")
                bet_dates.add(ds)
                dates_by_sport[sp].add(ds)
            bet_dates.add((ko + dt.timedelta(days=1)).strftime("%Y-%m-%d"))

    eligible_journal = []
    for j in pending_journal:
        try:
            ko = dt.datetime.strptime(j["kickoff_utc"], "%Y-%m-%d %H:%M").replace(tzinfo=dt.timezone.utc)
        except ValueError:
            continue
        if ko <= cutoff:
            eligible_journal.append(j)
            sp = j["sport"]
            dates_by_sport.setdefault(sp, set())
            ds0 = ko.strftime("%Y-%m-%d")
            ds_prev = (ko - dt.timedelta(days=1)).strftime("%Y-%m-%d")
            journal_dates.add(ds0)
            dates_by_sport[sp].add(ds0)
            dates_by_sport[sp].add(ds_prev)

    if not eligible_bets and not eligible_journal:
        return [], 0

    today_s = now_utc.strftime("%Y-%m-%d")
    combined_dates = list(sorted(bet_dates))
    for d in sorted(journal_dates, reverse=True):
        if d not in combined_dates:
            combined_dates.append(d)
    if today_s not in combined_dates:
        combined_dates.append(today_s)
    sorted_dates = sorted(combined_dates)[-MAX_FONBET_DATES_PER_CYCLE:]

    diag: dict = {}
    fon_by_id, fon_all = fetch_fonbet_results_for_dates(sorted_dates, diag=diag)
    fon_idx = _IndexedRecords(fon_all, h_key="team1", a_key="team2")

    nhl_recs = fetch_nhl_official_scores(sorted_dates) if "hockey" in dates_by_sport else []
    nhl_idx = _IndexedRecords(nhl_recs) if nhl_recs else None

    espn_idx_by_sport: Dict[str, _IndexedRecords] = {}
    espn_total = 0
    for sp, dset in dates_by_sport.items():
        if sp in ESPN_LEAGUES:
            sp_dates = sorted({d.replace("-", "") for d in dset})[-4:]
            recs = fetch_espn_finished_for_sport(sp, sp_dates, max_workers=4)
            if recs:
                espn_idx_by_sport[sp] = _IndexedRecords(recs)
                espn_total += len(recs)

    oapi_idx_by_sport: Dict[str, _IndexedRecords] = {}
    score_cache: Dict[tuple, tuple] = {}
    unresolved_personal_sports: Set[str] = set()
    settled_out: List[dict] = []
    remaining_bets: List[dict] = []

    for b in eligible_bets:
        full_sc, reg_sc, sub_sc, score_str, src = _resolve_match_score(
            b, fon_by_id, fon_idx, espn_idx_by_sport, nhl_idx, oapi_idx_by_sport, score_cache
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
        target_sp = set(dates_by_sport.keys()) if config.ODDS_API_SCORES_ENABLED else unresolved_personal_sports
        oapi_raw = odds_api.fetch_odds_api_scores(
            db, target_sp, now_utc, now_epoch, allow_spend=True
        )
        for sp, rlist in oapi_raw.items():
            if rlist:
                oapi_idx_by_sport[sp] = _IndexedRecords(rlist)
        score_cache = {k: v for k, v in score_cache.items() if v[0] is not None}

    for b in remaining_bets:
        full_sc, reg_sc, sub_sc, score_str, src = _resolve_match_score(
            b, fon_by_id, fon_idx, espn_idx_by_sport, nhl_idx, oapi_idx_by_sport, score_cache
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
    src_counts: Dict[str, int] = {}
    for j in eligible_journal:
        full_sc, reg_sc, sub_sc, score_str, src = _resolve_match_score(
            j, fon_by_id, fon_idx, espn_idx_by_sport, nhl_idx, oapi_idx_by_sport, score_cache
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
            src_counts[src] = src_counts.get(src, 0) + 1

    elapsed = time.monotonic() - t0
    src_str = ",".join(f"{k.replace('AUTO_', '')}:{v}" for k, v in sorted(src_counts.items())) or "0"
    diag_msg = f"fon={len(fon_all)}, nhl={len(nhl_recs)}, espn={espn_total}, j+={journal_settled} ({src_str}), {elapsed:.1f}s"
    logger.info("auto_settle_pending done: %s", diag_msg)
    db.set_meta("last_settle_diag", diag_msg)
    return settled_out, journal_settled
