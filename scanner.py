#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ICE-EDGE Scanner Engine v4.5.2 (Tight Radar -3.5% + Clean Solo EV+ + Fresh SHARP_CONSENSUS + NHL Specials Filter):
Direct Pinnacle + Action Network + DraftKings + Fonbet -> DB + CSV (МСК+2).

Обновления v4.3:
1. КИБЕРСПОРТ (esports): CS2, Dota 2, LoL, Valorant, StarCraft, R6, Overwatch и др.
   Строгая фильтрация виртуальных симуляторов (FIFA/eSoccer/NBA2K/Cyber Hockey) +
   защита рынков карт (форы |line| <= 3.5, тоталы 1.5..5.5 — без путаницы с раундами/киллами).
2. ЗАЩИТА ОТ ПУСТОГО СКАНА: ретраи Pinnacle + отказ от перезаписи CSV/БД при 0 матчей.
3. ФИЛЬТР 0/0 СПЛИТОВ: пустые рынки (0% билетов / 0% денег) больше не вызывают ложный RLM.
4. ЦЕНОВОЙ ФИЛЬТР СИГНАЛОВ: STEAM / FAST_STEAM / RLM попадают в signals_latest.csv только при
   EV >= STEAM_RLM_MIN_EV (-1.0%), а BOTH_SHARP — при EV >= BOTH_SHARP_MIN_EV (-2.0%).
5. ДЕТЕКТОР drift_1h_% (FAST_STEAM): отслеживает резкие просадки Pinnacle за последние ~60 мин.
6. РАСШИРЕННЫЙ DRAFTKINGS: сбор today + n7days до 6 страниц + парсинг 3-токенных заголовков Away @ Home.
7. ЕДИНОЕ ВРЕМЯ: внутренние расчёты в UTC, выдача в CSV и Telegram — в МСК+2 (UTC+5).
8. ДИАГНОСТИКА /health: проверка всех 4 источников (Pinnacle, AN, DK, Fonbet) с кодами и пингом.
"""

import csv
import datetime as dt
import difflib
import html as html_lib
from html.parser import HTMLParser
import logging
import os
import re
import time
import unicodedata
import zipfile
from typing import Dict, List, Optional, Tuple

import requests

import config
from db import IceEdgeDB
import odds_api

logger = logging.getLogger("ice_edge_bot")

PINNACLE_FALLBACK_IDS = {
    "soccer": 29,
    "basketball": 4,
    "hockey": 19,
    "nfl": 15,
    "esports": 12,
    "tennis": 33,
    "handball": 18,
    "volleyball": 34,
    "baseball": 3,
    "cricket": 8,
    "futsal": 16,
}

PINNACLE_NAME_TO_SPORT = {
    "soccer": "soccer",
    "football": "nfl",
    "american football": "nfl",
    "basketball": "basketball",
    "hockey": "hockey",
    "ice hockey": "hockey",
    "e sports": "esports",
    "esports": "esports",
    "e-sports": "esports",
    "tennis": "tennis",
    "handball": "handball",
    "volleyball": "volleyball",
    "baseball": "baseball",
    "cricket": "cricket",
    "futsal": "futsal",
}

# Виртуальные/симулированные «кибер-симы» (FIFA, NBA 2K, Cyber Hockey) — строго отсекаем!
VIRTUAL_SIM_KEYWORDS = (
    "esoccer", "e-soccer", "ebasketball", "e-basketball", "ehockey", "e-hockey",
    "efootball", "e-football", "fifa", "nba 2k", "nba2k", "nhl 2", "fc 24", "fc 25", "fc 26",
    "gt leagues", "gt sports", "simulated", "virtual", " srl", "battle", "volta",
    "cyber football", "cyber hockey", "cyber basketball", "short football", "penalty",
    "esports battle", "h2h gg", "ebattle",
)

ACTION_NETWORK_LEAGUES = [
    ("nba", "basketball"),
    ("nhl", "hockey"),
    ("nfl", "nfl"),
    ("mlb", "baseball"),
    ("soccer", "soccer"),
]

# Расширенная пагинация DK (до 6 страниц, остановка при пустой/повторной странице)
DK_BASE_GROUPS = [
    ("42648", "basketball", "NBA", 6),
    ("42133", "hockey", "NHL", 6),
    ("88808", "nfl", "NFL", 4),
    ("84240", "baseball", "MLB", 4),
]

FONBET_URLS = [
    "https://line01w.bk6bba-resources.com/events/list?lang=en&scopeMarket=1600",
    "https://line02w.bk6bba-resources.com/events/list?lang=en&scopeMarket=1600",
    "https://line06w.bk6bba-resources.com/events/list?lang=en&scopeMarket=1600",
    "https://line07w.bk6bba-resources.com/events/list?lang=en&scopeMarket=1600",
    "https://line05w.bk6bba-resources.com/events/list?lang=en&scopeMarket=1600",
]

TEAM_ALIASES = {
    # Esports (CS2, Dota 2, LoL, Valorant)
    "navi": "natus vincere", "na vi": "natus vincere", "natus vincere": "natus vincere",
    "vp": "virtus pro", "virtus pro": "virtus pro",
    "nip": "ninjas in pyjamas", "ninjas in pyjamas": "ninjas in pyjamas",
    "bb": "betboom", "bb team": "betboom", "betboom team": "betboom",
    "g2 esports": "g2", "g2": "g2",
    "faze clan": "faze", "faze": "faze",
    "team vitality": "vitality", "vitality": "vitality",
    "team spirit": "spirit", "spirit": "spirit",
    "team liquid": "liquid", "liquid": "liquid",
    "team falcons": "falcons", "falcons": "falcons",
    "tundra esports": "tundra", "tundra": "tundra",
    "the mongolz": "mongolz", "mongolz": "mongolz",
    "mousesports": "mouz", "mouz": "mouz",
    "heroic": "heroic",
    "eternal fire": "eternal fire",
    "aurora gaming": "aurora", "aurora": "aurora",
    "furia esports": "furia", "furia": "furia",
    "complexity gaming": "complexity", "complexity": "complexity",
    "cloud9": "cloud9", "c9": "cloud9",
    "gen g": "geng", "geng": "geng",
    "t1": "t1", "skt t1": "t1",
    "bilibili gaming": "blg", "blg": "blg",
    "top esports": "tes", "tes": "tes",
    "jd gaming": "jdg", "jdg": "jdg",
    "hanwha life": "hle", "hanwha life esports": "hle", "hle": "hle",
    "dplus kia": "dk", "dplus": "dk",
    "parivision": "parivision",
    "xtreme gaming": "xtreme",
    "gg": "gaimin gladiators", "gaimin gladiators": "gaimin gladiators",
    # NFL (32 teams + DK/AN short forms)
    "ari cardinals": "arizona cardinals", "az cardinals": "arizona cardinals", "cardinals nfl": "arizona cardinals",
    "atl falcons": "atlanta falcons", "falcons nfl": "atlanta falcons",
    "bal ravens": "baltimore ravens", "ravens": "baltimore ravens",
    "buf bills": "buffalo bills", "bills": "buffalo bills",
    "car panthers": "carolina panthers",
    "chi bears": "chicago bears", "bears": "chicago bears",
    "cin bengals": "cincinnati bengals", "bengals": "cincinnati bengals",
    "cle browns": "cleveland browns", "browns": "cleveland browns",
    "dal cowboys": "dallas cowboys", "cowboys": "dallas cowboys",
    "den broncos": "denver broncos", "broncos": "denver broncos",
    "det lions": "detroit lions", "lions": "detroit lions",
    "gb packers": "green bay packers", "packers": "green bay packers",
    "hou texans": "houston texans", "texans": "houston texans",
    "ind colts": "indianapolis colts", "colts": "indianapolis colts",
    "jax jaguars": "jacksonville jaguars", "jac jaguars": "jacksonville jaguars", "jaguars": "jacksonville jaguars",
    "kc chiefs": "kansas city chiefs", "chiefs": "kansas city chiefs",
    "lv raiders": "las vegas raiders", "raiders": "las vegas raiders",
    "la chargers": "los angeles chargers", "lac chargers": "los angeles chargers", "chargers": "los angeles chargers",
    "la rams": "los angeles rams", "lar rams": "los angeles rams", "rams": "los angeles rams",
    "mia dolphins": "miami dolphins", "dolphins": "miami dolphins",
    "min vikings": "minnesota vikings", "vikings": "minnesota vikings",
    "ne patriots": "new england patriots", "patriots": "new england patriots",
    "no saints": "new orleans saints", "saints": "new orleans saints",
    "ny giants": "new york giants", "nyg giants": "new york giants",
    "ny jets": "new york jets", "nyj jets": "new york jets",
    "phi eagles": "philadelphia eagles", "eagles": "philadelphia eagles",
    "pit steelers": "pittsburgh steelers", "steelers": "pittsburgh steelers",
    "sf 49ers": "san francisco 49ers", "49ers": "san francisco 49ers",
    "sea seahawks": "seattle seahawks", "seahawks": "seattle seahawks",
    "tb buccaneers": "tampa bay buccaneers", "buccaneers": "tampa bay buccaneers", "bucs": "tampa bay buccaneers",
    "ten titans": "tennessee titans", "titans": "tennessee titans",
    "was commanders": "washington commanders", "wsh commanders": "washington commanders", "commanders": "washington commanders",
    # NBA (полные + короткие + DK/AN коды)
    "atl hawks": "atlanta hawks", "hawks": "atlanta hawks",
    "bos celtics": "boston celtics", "celtics": "boston celtics",
    "bkn nets": "brooklyn nets", "bk nets": "brooklyn nets", "nets": "brooklyn nets",
    "cha hornets": "charlotte hornets", "hornets": "charlotte hornets",
    "chi bulls": "chicago bulls", "bulls": "chicago bulls",
    "cle cavaliers": "cleveland cavaliers", "cle cavs": "cleveland cavaliers", "cavs": "cleveland cavaliers", "cavaliers": "cleveland cavaliers",
    "dal mavericks": "dallas mavericks", "dal mavs": "dallas mavericks", "mavs": "dallas mavericks", "mavericks": "dallas mavericks",
    "den nuggets": "denver nuggets", "nuggets": "denver nuggets",
    "det pistons": "detroit pistons", "pistons": "detroit pistons",
    "gs warriors": "golden state warriors", "gsw warriors": "golden state warriors", "warriors": "golden state warriors",
    "hou rockets": "houston rockets", "rockets": "houston rockets",
    "ind pacers": "indiana pacers", "pacers": "indiana pacers",
    "la clippers": "los angeles clippers", "lac clippers": "los angeles clippers", "clippers": "los angeles clippers",
    "la lakers": "los angeles lakers", "lal lakers": "los angeles lakers", "lakers": "los angeles lakers",
    "mem grizzlies": "memphis grizzlies", "grizzlies": "memphis grizzlies",
    "mia heat": "miami heat", "heat": "miami heat",
    "mil bucks": "milwaukee bucks", "bucks": "milwaukee bucks",
    "min timberwolves": "minnesota timberwolves", "min wolves": "minnesota timberwolves", "timberwolves": "minnesota timberwolves",
    "no pelicans": "new orleans pelicans", "nop pelicans": "new orleans pelicans", "pelicans": "new orleans pelicans",
    "ny knicks": "new york knicks", "nyk knicks": "new york knicks", "knicks": "new york knicks",
    "okc thunder": "oklahoma city thunder", "thunder": "oklahoma city thunder",
    "orl magic": "orlando magic", "magic": "orlando magic",
    "phi 76ers": "philadelphia 76ers", "phila 76ers": "philadelphia 76ers", "phi sixers": "philadelphia 76ers", "76ers": "philadelphia 76ers", "sixers": "philadelphia 76ers",
    "pho suns": "phoenix suns", "phx suns": "phoenix suns", "suns": "phoenix suns",
    "por trail blazers": "portland trail blazers", "por blazers": "portland trail blazers", "trail blazers": "portland trail blazers", "blazers": "portland trail blazers",
    "sac kings": "sacramento kings",
    "sa spurs": "san antonio spurs", "sas spurs": "san antonio spurs",
    "tor raptors": "toronto raptors", "raptors": "toronto raptors",
    "uta jazz": "utah jazz", "jazz": "utah jazz",
    "was wizards": "washington wizards", "wsh wizards": "washington wizards", "wizards": "washington wizards",
    # NHL
    "ana ducks": "anaheim ducks", "ducks": "anaheim ducks",
    "bos bruins": "boston bruins", "bruins": "boston bruins",
    "buf sabres": "buffalo sabres", "sabres": "buffalo sabres",
    "cgy flames": "calgary flames", "cal flames": "calgary flames", "flames": "calgary flames",
    "car hurricanes": "carolina hurricanes", "hurricanes": "carolina hurricanes",
    "chi blackhawks": "chicago blackhawks", "blackhawks": "chicago blackhawks",
    "col avalanche": "colorado avalanche", "avalanche": "colorado avalanche",
    "cbj blue jackets": "columbus blue jackets", "cls blue jackets": "columbus blue jackets", "blue jackets": "columbus blue jackets",
    "dal stars": "dallas stars", "stars": "dallas stars",
    "det red wings": "detroit red wings", "red wings": "detroit red wings",
    "edm oilers": "edmonton oilers", "oilers": "edmonton oilers",
    "fla panthers": "florida panthers",
    "la kings": "los angeles kings", "lak kings": "los angeles kings",
    "min wild": "minnesota wild", "wild": "minnesota wild",
    "mtl canadiens": "montreal canadiens", "mon canadiens": "montreal canadiens", "canadiens": "montreal canadiens",
    "nsh predators": "nashville predators", "nas predators": "nashville predators", "predators": "nashville predators",
    "nj devils": "new jersey devils", "njd devils": "new jersey devils", "devils": "new jersey devils",
    "ny islanders": "new york islanders", "nyi islanders": "new york islanders", "islanders": "new york islanders",
    "ny rangers": "new york rangers", "nyr rangers": "new york rangers",
    "ott senators": "ottawa senators", "senators": "ottawa senators",
    "phi flyers": "philadelphia flyers", "flyers": "philadelphia flyers",
    "pit penguins": "pittsburgh penguins", "penguins": "pittsburgh penguins",
    "sj sharks": "san jose sharks", "sjs sharks": "san jose sharks", "sharks": "san jose sharks",
    "sea kraken": "seattle kraken", "kraken": "seattle kraken",
    "stl blues": "saint louis blues", "st louis blues": "saint louis blues", "blues": "saint louis blues",
    "tb lightning": "tampa bay lightning", "tbl lightning": "tampa bay lightning", "lightning": "tampa bay lightning",
    "tor maple leafs": "toronto maple leafs", "maple leafs": "toronto maple leafs",
    "uta mammoth": "utah mammoth", "utah hockey club": "utah mammoth", "uta hockey club": "utah mammoth", "mammoth": "utah mammoth",
    "van canucks": "vancouver canucks", "canucks": "vancouver canucks",
    "vgk golden knights": "vegas golden knights", "veg golden knights": "vegas golden knights", "golden knights": "vegas golden knights",
    "was capitals": "washington capitals", "wsh capitals": "washington capitals", "capitals": "washington capitals",
    "wpg jets": "winnipeg jets", "win jets": "winnipeg jets",
    # KHL & European Hockey (DEL, Ligue Magnus, EIHL, ICEHL)
    "ska saint petersburg": "ska", "ska st petersburg": "ska", "ska": "ska",
    "cska moscow": "cska", "cska": "cska",
    "spartak moscow": "spartak", "spartak": "spartak",
    "dynamo moscow": "dynamo moscow", "dinamo moscow": "dynamo moscow",
    "dinamo minsk": "dynamo minsk", "dynamo minsk": "dynamo minsk",
    "lokomotiv yaroslavl": "lokomotiv", "lokomotiv": "lokomotiv",
    "metallurg magnitogorsk": "metallurg mg", "metallurg mg": "metallurg mg",
    "avtomobilist yekaterinburg": "avtomobilist", "avtomobilist": "avtomobilist",
    "ak bars kazan": "ak bars", "ak bars": "ak bars",
    "salavat yulaev ufa": "salavat yulaev", "salavat yulaev": "salavat yulaev", "salavat yulayev": "salavat yulaev",
    "hk sochi": "sochi", "shanghai dragons": "kunlun", "kunlun": "kunlun",
    "torpedo nn": "torpedo nn", "ska st petersburg": "ska",
    "oulun karpat": "karpat", "karpat": "karpat", "tps turku": "tps", "tps": "tps",
    "vaasan sport": "vaasan sport", "tappara tampere": "tappara", "tappara": "tappara",
    "fribourg gotteron": "fribourg", "scl tigers": "langnau", "langnau tigers": "langnau",
    "ev zug": "zug", "sc bern": "bern", "hc ajoie": "ajoie", "rapperswill": "rapperswil", "rapperswil jona": "rapperswil",
    "hc ocelari trinec": "trinec", "ocelari trinec": "trinec", "skoda plzen": "plzen", "hc plzen": "plzen",
    "fillah": "villach", "ec vsv": "villach", "villacher sv": "villach", "graz 99ers": "graz", "graz": "graz",
    "nice aigles": "nice", "angers ducs": "angers",
    "traktor chelyabinsk": "traktor", "traktor": "traktor",
    "avangard omsk": "avangard", "avangard": "avangard",
    "torpedo nizhny novgorod": "torpedo nn", "torpedo nn": "torpedo nn",
    "severstal cherepovets": "severstal", "severstal": "severstal",
    "neftekhimik nizhnekamsk": "neftekhimik", "neftekhimik": "neftekhimik",
    "sibir novosibirsk": "sibir", "sibir": "sibir",
    "amur khabarovsk": "amur", "amur": "amur",
    "admiral vladivostok": "admiral", "admiral": "admiral",
    "barys astana": "barys", "barys": "barys",
    "lada togliatti": "lada", "lada": "lada",
    "sochi": "sochi", "kunlun red star": "kunlun",
    # Germany DEL
    "eisbaren berlin": "berlin", "eisbaeren berlin": "berlin",
    "adler mannheim": "mannheim",
    "ehc red bull munchen": "munchen", "red bull munchen": "munchen", "red bull munich": "munchen",
    "fischtown pinguins": "bremerhaven", "fischtown pinguins bremerhaven": "bremerhaven", "pinguins bremerhaven": "bremerhaven",
    "kolner haie": "koln", "koelner haie": "koln", "cologne sharks": "koln",
    "grizzlys wolfsburg": "wolfsburg", "lowen frankfurt": "frankfurt", "loewen frankfurt": "frankfurt",
    "straubing tigers": "straubing", "erc ingolstadt": "ingolstadt",
    "schwenninger wild wings": "schwenninger", "nurnberg ice tigers": "nurnberg",
    "augsburger panther": "augsburg", "iserlohn roosters": "iserlohn",
    "dusseldorfer eg": "dusseldorf", "dresdner eislowen": "dresden",
    # France Ligue Magnus
    "bruleurs de loups de grenoble": "grenoble", "bruleurs de loups": "grenoble", "grenoble": "grenoble",
    "dragons de rouen": "rouen", "rouen": "rouen",
    "gothiques d amiens": "amiens", "gothiques amiens": "amiens", "amiens": "amiens",
    "boxers de bordeaux": "bordeaux", "bordeaux": "bordeaux",
    "ducs d angers": "angers", "ducs angers": "angers", "angers": "angers",
    "rapaces de gap": "gap", "gap": "gap",
    "spartiates de marseille": "marseille", "marseille": "marseille",
    "aigles de nice": "nice", "nice": "nice",
    "pionniers de chamonix": "chamonix", "chamonix mont blanc": "chamonix", "chamonix": "chamonix",
    "jokers de cergy pontoise": "cergy pontoise", "cergy pontoise": "cergy pontoise",
    "diables rouges de briancon": "briancon", "briancon": "briancon",
    "hormadi anglet": "anglet", "anglet": "anglet",
    # UK Elite League
    "sheffield steelers": "sheffield", "belfast giants": "belfast",
    "cardiff devils": "cardiff", "nottingham panthers": "nottingham",
    "guildford flames": "guildford", "coventry blaze": "coventry",
    "glasgow clan": "glasgow", "dundee stars": "dundee",
    "manchester storm": "manchester storm", "fife flyers": "fife",
    # MLB
    "ari diamondbacks": "arizona diamondbacks", "az diamondbacks": "arizona diamondbacks", "diamondbacks": "arizona diamondbacks",
    "atl braves": "atlanta braves", "braves": "atlanta braves",
    "bal orioles": "baltimore orioles", "orioles": "baltimore orioles",
    "bos red sox": "boston red sox", "red sox": "boston red sox",
    "chi cubs": "chicago cubs", "chc cubs": "chicago cubs", "cubs": "chicago cubs",
    "chi white sox": "chicago white sox", "cws white sox": "chicago white sox", "white sox": "chicago white sox",
    "cin reds": "cincinnati reds", "reds": "cincinnati reds",
    "cle guardians": "cleveland guardians", "guardians": "cleveland guardians",
    "col rockies": "colorado rockies", "rockies": "colorado rockies",
    "det tigers": "detroit tigers", "tigers": "detroit tigers",
    "hou astros": "houston astros", "astros": "houston astros",
    "kc royals": "kansas city royals", "royals": "kansas city royals",
    "la angels": "los angeles angels", "laa angels": "los angeles angels", "angels": "los angeles angels",
    "la dodgers": "los angeles dodgers", "lad dodgers": "los angeles dodgers", "dodgers": "los angeles dodgers",
    "mia marlins": "miami marlins", "marlins": "miami marlins",
    "mil brewers": "milwaukee brewers", "brewers": "milwaukee brewers",
    "min twins": "minnesota twins", "twins": "minnesota twins",
    "ny mets": "new york mets", "nym mets": "new york mets", "mets": "new york mets",
    "ny yankees": "new york yankees", "nyy yankees": "new york yankees", "yankees": "new york yankees",
    "ath athletics": "athletics", "oak athletics": "athletics", "sac athletics": "athletics",
    "phi phillies": "philadelphia phillies", "phillies": "philadelphia phillies",
    "pit pirates": "pittsburgh pirates", "pirates": "pittsburgh pirates",
    "sd padres": "san diego padres", "padres": "san diego padres",
    "sf giants": "san francisco giants",
    "sea mariners": "seattle mariners", "mariners": "seattle mariners",
    "stl cardinals": "saint louis cardinals", "st louis cardinals": "saint louis cardinals",
    "tb rays": "tampa bay rays", "rays": "tampa bay rays",
    "tex rangers": "texas rangers",
    "tor blue jays": "toronto blue jays", "blue jays": "toronto blue jays",
    "was nationals": "washington nationals", "wsh nationals": "washington nationals", "nationals": "washington nationals",
    # Soccer
    "man utd": "manchester united", "man united": "manchester united",
    "man city": "manchester city",
    "nottm forest": "nottingham forest", "nott forest": "nottingham forest",
    "sheff utd": "sheffield united", "sheff wed": "sheffield wednesday",
    "wolves": "wolverhampton wanderers", "wolverhampton": "wolverhampton wanderers",
    "spurs": "tottenham hotspur", "tottenham": "tottenham hotspur",
    "newcastle": "newcastle united", "west ham": "west ham united",
    "brighton": "brighton and hove albion",
    "paris st g": "paris saint germain", "paris sg": "paris saint germain", "psg": "paris saint germain",
    "inter": "inter milan", "internazionale": "inter milan",
    "ac milan": "milan",
    "atletico madrid": "atletico de madrid",
    "athletic bilbao": "athletic club",
    "bayern munich": "bayern munchen",
    "bayer leverkusen": "leverkusen",
    "borussia dortmund": "dortmund",
    "mgladbach": "borussia monchengladbach", "monchengladbach": "borussia monchengladbach",
    "rb leipzig": "leipzig",
    "sporting lisbon": "sporting cp",
    "az alkmaar": "alkmaar",
    "olympiakos": "olympiacos",
}

NOISE_TOKENS = {
    "fc", "cf", "sc", "ac", "bc", "hc", "hk", "sk", "fk", "cd", "ud", "sd",
    "rc", "afc", "ssc", "as", "ss", "sv", "vfl", "vfb", "tsg", "tsv", "bsc",
    "fsv", "ogc", "osc", "rcd", "ca", "cs", "cp", "ec", "cr", "se", "nk",
    "gnk", "pfk", "pfc", "bk", "if", "ik", "aik", "kv", "krc", "kaa", "rsc",
    "vc", "vk", "hb", "rk", "thw", "sg", "mt", "tv", "fs", "futsal",
    "esports", "gaming", "team", "clan",
    "st", "de", "la", "el", "club", "calcio", "sporting", "athletic",
}

TAG_MARKERS = {
    "women": ["women", "woman", "fem", "femenino", "ladies", "(w)", " w ", " fe "],
    "academy": ["academy", "young", "youth", "junior", " jr", "nxt", "rising"],
    "u23": ["u23", "u-23", "under 23"],
    "u21": ["u21", "u-21", "under 21"],
    "u20": ["u20", "u-20", "under 20"],
    "u19": ["u19", "u-19", "under 19"],
    "reserves": ["reserves", "reserve", " ii", " b "],
}


def strip_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def extract_special_tags(raw_name: str) -> set:
    s = f" {strip_accents(raw_name).lower()} "
    tags = set()
    for tag, markers in TAG_MARKERS.items():
        if any(m in s for m in markers):
            tags.add(tag)
    return tags


def normalize_name(raw_name: str) -> str:
    if not raw_name:
        return ""
    s = strip_accents(raw_name).lower()
    s = s.replace("&", " and ")
    s = re.sub(r"[\(\)\[\]\.\,\-\/\'\"\_]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if s in TEAM_ALIASES:
        s = TEAM_ALIASES[s]
    tokens = [t for t in s.split() if t not in NOISE_TOKENS]
    cleaned = " ".join(tokens) if tokens else s
    return TEAM_ALIASES.get(cleaned, cleaned)


def team_similarity(name_a: str, name_b: str) -> float:
    if extract_special_tags(name_a) != extract_special_tags(name_b):
        return 0.0
    na = normalize_name(name_a)
    nb = normalize_name(name_b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    if na in nb or nb in na:
        shorter = min(len(na), len(nb))
        longer = max(len(na), len(nb))
        if shorter >= 3:
            return 0.85 + 0.14 * (shorter / longer)
    seq = difflib.SequenceMatcher(None, na, nb).ratio()
    ta, tb = set(na.split()), set(nb.split())
    jaccard = len(ta & tb) / len(ta | tb) if (ta | tb) else 0.0
    return max(seq, 0.5 * seq + 0.5 * jaccard)


def american_to_decimal(price: float) -> Optional[float]:
    if price is None:
        return None
    try:
        p = float(price)
    except (TypeError, ValueError):
        return None
    if p == 0:
        return None
    return round(1.0 + p / 100.0, 4) if p > 0 else round(1.0 + 100.0 / abs(p), 4)


def devig_power(odds_list: List[float]) -> Tuple[List[float], float]:
    if any(o is None or o <= 1.0 for o in odds_list):
        return [], 0.0
    raw = [1.0 / o for o in odds_list]
    overround = sum(raw)
    margin_pct = (overround - 1.0) * 100.0
    if overround <= 1.0:
        return [r / overround for r in raw], margin_pct
    lo, hi = 1.0, 5.0
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        if sum(r ** mid for r in raw) > 1.0:
            lo = mid
        else:
            hi = mid
    k = 0.5 * (lo + hi)
    probs = [r ** k for r in raw]
    s = sum(probs)
    return [p / s for p in probs], margin_pct


def make_session(proxy_url: str = "") -> requests.Session:
    sess = requests.Session()
    sess.headers.update({
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json, text/plain, */*",
    })
    if proxy_url:
        sess.proxies = {"http": proxy_url, "https": proxy_url}
    return sess


def parse_iso_utc(ts_str: str) -> Optional[dt.datetime]:
    if not ts_str:
        return None
    try:
        s = ts_str.replace("Z", "+00:00")
        d = dt.datetime.fromisoformat(s)
        if d.tzinfo is None:
            d = d.replace(tzinfo=dt.timezone.utc)
        return d.astimezone(dt.timezone.utc)
    except ValueError:
        return None


def fmt_line(val: Optional[float]) -> str:
    if val is None:
        return ""
    if abs(val) < 1e-9:
        return "0"
    if float(val).is_integer():
        return f"{int(val):+d}" if val > 0 else f"{int(val)}"
    return f"{val:+.2f}".rstrip("0").rstrip(".")


def fmt_total(val: Optional[float]) -> str:
    if val is None:
        return ""
    if float(val).is_integer():
        return str(int(val))
    return f"{val:.2f}".rstrip("0").rstrip(".")


def parse_market_line_from_key(mkey: str) -> Optional[float]:
    if ":" not in mkey:
        return None
    try:
        return float(mkey.split(":", 1)[1])
    except ValueError:
        return None


def is_virtual_sim(text: str) -> bool:
    low = f" {(text or '').lower()} "
    return any(bad in low for bad in VIRTUAL_SIM_KEYWORDS)


# ============================================================================
# PINNACLE (с ретраями, киберспортом и логированием ошибок)
# ============================================================================

def get_pinnacle_api_key(sess: requests.Session) -> str:
    last_err = None
    for attempt in range(2):
        try:
            resp = sess.get("https://www.pinnacle.com/config/app.json", timeout=config.REQUEST_TIMEOUT)
            resp.raise_for_status()
            key = resp.json().get("api", {}).get("haywire", {}).get("apiKey")
            if key:
                return key
            last_err = RuntimeError("No apiKey in pinnacle config")
        except Exception as exc:
            last_err = exc
            time.sleep(1.5)
    raise RuntimeError(f"Pinnacle config error: {last_err}")


def discover_pinnacle_sport_ids(sess: requests.Session) -> Dict[str, int]:
    resolved: Dict[str, int] = {}
    try:
        r = sess.get("https://guest.api.arcadia.pinnacle.com/0.1/sports", timeout=15)
        if r.status_code == 200:
            for item in r.json():
                raw_name = (item.get("name") or "").strip().lower()
                mapped = PINNACLE_NAME_TO_SPORT.get(raw_name)
                if mapped and mapped in config.ENABLED_SPORTS:
                    resolved[mapped] = int(item["id"])
    except Exception as exc:
        logger.warning("Pinnacle /sports discovery fallback: %s", exc)
    for sp in config.ENABLED_SPORTS:
        if sp not in resolved and sp in PINNACLE_FALLBACK_IDS:
            resolved[sp] = PINNACLE_FALLBACK_IDS[sp]
    return resolved


def parse_pinnacle_sport(
    sport_name: str,
    matchups_raw: list,
    markets_raw: list,
    now_utc: dt.datetime,
    max_utc: dt.datetime,
) -> List[dict]:
    matchups_by_id: Dict[int, dict] = {}
    child_units_map: Dict[int, Tuple[int, str]] = {}
    hockey_reg_child_map: Dict[int, int] = {}

    for m in matchups_raw:
        if m.get("type") != "matchup" or m.get("isLive") or m.get("parentId") is not None:
            continue
        kickoff = parse_iso_utc(m.get("startTime", ""))
        if not kickoff or kickoff < now_utc - dt.timedelta(minutes=5) or kickoff > max_utc:
            continue

        participants = m.get("participants") or []
        home_name, away_name = "", ""
        for p in participants:
            align = (p.get("alignment") or "").lower()
            if align == "home":
                home_name = p.get("name", "")
            elif align == "away":
                away_name = p.get("name", "")
        if not home_name or not away_name:
            continue

        league_name = (m.get("league") or {}).get("name", "")
        lname_low = league_name.lower()
        if any(bad in lname_low for bad in ("corners", "bookings", "cards", "specials", "props", "series", "advance", "futures")):
            continue
        if is_virtual_sim(league_name) or is_virtual_sim(home_name) or is_virtual_sim(away_name):
            continue
        h_low, a_low = home_name.lower(), away_name.lower()
        if any(bad in h_low or bad in a_low for bad in ("home goals", "away goals", "grand salami", "total goals", " games)")):
            continue

        effective_sport = sport_name
        if sport_name == "soccer" and "futsal" in lname_low:
            if "futsal" not in config.ENABLED_SPORTS:
                continue
            effective_sport = "futsal"
        elif sport_name == "nfl":
            if "nfl" not in lname_low:
                continue

        mid = int(m["id"])
        matchups_by_id[mid] = {
            "matchup_id": mid,
            "sport": effective_sport,
            "league": league_name,
            "home": home_name,
            "away": away_name,
            "kickoff_dt": kickoff,
            "kickoff_utc": kickoff.strftime("%Y-%m-%d %H:%M"),
            "units": (m.get("units") or "Regular").lower(),
            "markets": {},
        }

    if sport_name in ("tennis", "volleyball", "hockey"):
        for m in matchups_raw:
            pid = m.get("parentId")
            if pid is None or pid not in matchups_by_id or m.get("isLive"):
                continue
            units = (m.get("units") or "").lower()
            if (sport_name == "tennis" and "game" in units) or (sport_name == "volleyball" and "point" in units):
                child_units_map[int(m["id"])] = (int(pid), units)
            elif sport_name == "hockey":
                spec = m.get("special")
                spec_txt = str(spec).lower() if spec else ""
                if (
                    units in ("", "regular", "regulation", "regulation time")
                    and not any(bad in spec_txt for bad in ("shot", "goal", "penalt", "player", "hit", "save", "point"))
                ):
                    hockey_reg_child_map[int(m["id"])] = int(pid)

    for mk in markets_raw:
        if mk.get("period") != 0 or mk.get("status") not in (None, "open"):
            continue
        raw_mid = mk.get("matchupId")
        if raw_mid is None:
            continue
        raw_mid = int(raw_mid)

        is_child_gp = False
        is_hockey_reg_child = False
        if raw_mid in matchups_by_id:
            mid = raw_mid
            unit_mode = matchups_by_id[mid]["units"]
        elif raw_mid in child_units_map:
            mid, unit_mode = child_units_map[raw_mid]
            is_child_gp = True
        elif raw_mid in hockey_reg_child_map:
            mid = hockey_reg_child_map[raw_mid]
            unit_mode = matchups_by_id[mid]["units"]
            is_hockey_reg_child = True
        else:
            continue

        ev = matchups_by_id[mid]
        sp_name = ev["sport"]
        mtype = (mk.get("type") or "").lower()
        prices = mk.get("prices") or []
        if not prices:
            continue
        target = ev["markets"]

        if mtype == "moneyline" and not is_child_gp:
            by_des = {}
            for pr in prices:
                des = (pr.get("designation") or "").lower()
                dec = american_to_decimal(pr.get("price"))
                if des in ("home", "draw", "away") and dec:
                    by_des[des] = dec

            if len(by_des) == 3 and all(k in by_des for k in ("home", "draw", "away")):
                probs, margin = devig_power([by_des["home"], by_des["draw"], by_des["away"]])
                if probs:
                    p1, px, p2 = probs
                    target["1X2"] = {
                        "1": {"odds": by_des["home"], "fair_prob": p1, "fair_odds": 1.0 / p1, "margin": margin},
                        "X": {"odds": by_des["draw"], "fair_prob": px, "fair_odds": 1.0 / px, "margin": margin},
                        "2": {"odds": by_des["away"], "fair_prob": p2, "fair_odds": 1.0 / p2, "margin": margin},
                    }
                    p1x, px2 = p1 + px, p2 + px
                    target["DC"] = {
                        "1X": {"odds": round(1.0 / p1x, 4), "fair_prob": p1x, "fair_odds": 1.0 / p1x, "margin": margin, "derived": True},
                        "X2": {"odds": round(1.0 / px2, 4), "fair_prob": px2, "fair_odds": 1.0 / px2, "margin": margin, "derived": True},
                    }
                    if sp_name not in ("cricket", "esports") and "SPREAD:0" not in target and (p1 + p2) > 0:
                        pd1, pd2 = p1 / (p1 + p2), p2 / (p1 + p2)
                        target["SPREAD:0"] = {
                            "H1(0)": {"odds": round(1.0 / pd1, 4), "fair_prob": pd1, "fair_odds": 1.0 / pd1, "margin": margin, "derived": True},
                            "H2(0)": {"odds": round(1.0 / pd2, 4), "fair_prob": pd2, "fair_odds": 1.0 / pd2, "margin": margin, "derived": True},
                        }
            elif len(by_des) == 2 and "home" in by_des and "away" in by_des and not is_hockey_reg_child:
                probs, margin = devig_power([by_des["home"], by_des["away"]])
                if probs:
                    p1, p2 = probs
                    target["ML"] = {
                        "1": {"odds": by_des["home"], "fair_prob": p1, "fair_odds": 1.0 / p1, "margin": margin},
                        "2": {"odds": by_des["away"], "fair_prob": p2, "fair_odds": 1.0 / p2, "margin": margin},
                    }

        elif mtype == "spread":
            if sp_name == "cricket" or is_hockey_reg_child:
                continue
            home_pr, away_pr = None, None
            for pr in prices:
                des = (pr.get("designation") or "").lower()
                dec = american_to_decimal(pr.get("price"))
                pts = pr.get("points")
                if dec and pts is not None:
                    if des == "home":
                        home_pr = (float(pts), dec)
                    elif des == "away":
                        away_pr = (float(pts), dec)
            if home_pr and away_pr and abs(home_pr[0] + away_pr[0]) < 1e-6:
                h_pts, h_dec = home_pr
                a_pts, a_dec = away_pr
                if sp_name == "tennis" and not is_child_gp and "game" not in unit_mode:
                    continue
                if sp_name == "volleyball" and not is_child_gp and "point" not in unit_mode and abs(h_pts) <= 2.5:
                    continue
                # В киберспорте берём только форы по КАРТАМ (±1.5 / ±2.5), отсекаем раунды/киллы!
                if sp_name == "esports" and (abs(h_pts) > 3.5 or abs(h_pts) < 0.5):
                    continue
                probs, margin = devig_power([h_dec, a_dec])
                if probs:
                    p1, p2 = probs
                    key = f"SPREAD:{fmt_line(h_pts)}"
                    existing = target.get(key)
                    if not existing or any(v.get("derived") for v in existing.values()):
                        target[key] = {
                            f"H1({fmt_line(h_pts)})": {"odds": h_dec, "fair_prob": p1, "fair_odds": 1.0 / p1, "margin": margin},
                            f"H2({fmt_line(a_pts)})": {"odds": a_dec, "fair_prob": p2, "fair_odds": 1.0 / p2, "margin": margin},
                        }

        elif mtype == "total":
            if sp_name == "cricket" or is_hockey_reg_child:
                continue
            over_pr, under_pr = None, None
            for pr in prices:
                des = (pr.get("designation") or "").lower()
                dec = american_to_decimal(pr.get("price"))
                pts = pr.get("points")
                if dec and pts is not None:
                    if des == "over":
                        over_pr = (float(pts), dec)
                    elif des == "under":
                        under_pr = (float(pts), dec)
            if over_pr and under_pr and abs(over_pr[0] - under_pr[0]) < 1e-6:
                t_pts = over_pr[0]
                if sp_name == "tennis" and t_pts < 12.0:
                    continue
                if sp_name == "volleyball" and t_pts < 100.0:
                    continue
                # В киберспорте берём только тоталы КАРТ (2.5 / 3.5 / 4.5), отсекаем тоталы раундов/киллов!
                if sp_name == "esports" and not (1.5 <= t_pts <= 5.5):
                    continue
                probs, margin = devig_power([over_pr[1], under_pr[1]])
                if probs:
                    po, pu = probs
                    key = f"TOTAL:{fmt_total(t_pts)}"
                    target[key] = {
                        f"OVER({fmt_total(t_pts)})": {"odds": over_pr[1], "fair_prob": po, "fair_odds": 1.0 / po, "margin": margin},
                        f"UNDER({fmt_total(t_pts)})": {"odds": under_pr[1], "fair_prob": pu, "fair_odds": 1.0 / pu, "margin": margin},
                    }

    return [m for m in matchups_by_id.values() if m["markets"]]


def fetch_pinnacle_all(now_utc: dt.datetime, max_utc: dt.datetime) -> List[dict]:
    sess = make_session(config.PROXY_FOREIGN)
    api_key = get_pinnacle_api_key(sess)
    sess.headers.update({"x-api-key": api_key})
    sport_ids = discover_pinnacle_sport_ids(sess)

    all_matches: List[dict] = []
    seen_matchups = set()
    errors: List[str] = []

    for sport_name in config.ENABLED_SPORTS:
        sid = sport_ids.get(sport_name)
        if not sid:
            continue
        ok = False
        last_exc = None
        for attempt in range(2):
            try:
                u_match = f"https://guest.api.arcadia.pinnacle.com/0.1/sports/{sid}/matchups?withSpecials=false"
                u_mkt = f"https://guest.api.arcadia.pinnacle.com/0.1/sports/{sid}/markets/straight"
                r1 = sess.get(u_match, timeout=config.REQUEST_TIMEOUT)
                if r1.status_code == 404:
                    ok = True
                    break
                r1.raise_for_status()
                r2 = sess.get(u_mkt, timeout=config.REQUEST_TIMEOUT)
                r2.raise_for_status()
                parsed = parse_pinnacle_sport(sport_name, r1.json(), r2.json(), now_utc, max_utc)
                for ev in parsed:
                    if ev["matchup_id"] not in seen_matchups:
                        seen_matchups.add(ev["matchup_id"])
                        all_matches.append(ev)
                ok = True
                break
            except Exception as exc:
                last_exc = exc
                time.sleep(1.0)
        if not ok:
            msg = f"{sport_name}: {last_exc}"
            errors.append(msg)
            logger.warning("Pinnacle fetch failed (%s)", msg)

    if not all_matches:
        detail = "; ".join(errors[:3]) if errors else "нет доступных событий"
        raise RuntimeError(f"Pinnacle вернул 0 матчей ({detail}). Проверь регион/PROXY_FOREIGN.")
    return all_matches


# ============================================================================
# ACTION NETWORK (с фильтром нулевых 0/0 сплитов)
# ============================================================================

def _extract_an_bet_info(entry: dict) -> Optional[Tuple[float, float]]:
    bi = entry.get("bet_info")
    if not isinstance(bi, dict):
        return None
    t_pct = (bi.get("tickets") or {}).get("percent")
    m_pct = (bi.get("money") or {}).get("percent")
    if t_pct is None or m_pct is None:
        return None
    try:
        tv, mv = float(t_pct), float(m_pct)
    except (TypeError, ValueError):
        return None
    # FIX v1.3: отбрасываем пустые 0% / 0% рынки!
    if (tv <= 0.0 and mv <= 0.0) or (tv + mv < 1.0):
        return None
    return tv, mv


def parse_action_network_payload(sport_name: str, payload: dict) -> List[dict]:
    out: List[dict] = []
    for g in payload.get("games") or []:
        by_id = {
            t["id"]: (t.get("full_name") or t.get("display_name") or t.get("short_name") or "")
            for t in (g.get("teams") or []) if t.get("id") is not None
        }
        home_id, away_id = g.get("home_team_id"), g.get("away_team_id")
        home_name, away_name = by_id.get(home_id, ""), by_id.get(away_id, "")
        if not home_name or not away_name:
            continue
        kickoff = parse_iso_utc(g.get("start_time", ""))
        markets_dict = g.get("markets") or {}
        if not isinstance(markets_dict, dict):
            continue
        book_block = markets_dict.get("15") or markets_dict.get(15)
        if not book_block:
            for v in markets_dict.values():
                if isinstance(v, dict) and v.get("event"):
                    book_block = v
                    break
        if not isinstance(book_block, dict):
            continue

        ev_block = book_block.get("event") or {}
        splits = {"ml": {}, "spread": [], "total": []}

        for item in ev_block.get("moneyline") or []:
            tm = _extract_an_bet_info(item)
            if not tm:
                continue
            side = (item.get("side") or "").lower()
            tid = item.get("team_id")
            if side == "home" or (tid is not None and tid == home_id):
                splits["ml"]["1"] = tm
            elif side == "away" or (tid is not None and tid == away_id):
                splits["ml"]["2"] = tm
            elif side in ("draw", "tie"):
                splits["ml"]["X"] = tm

        for item in ev_block.get("spread") or []:
            tm = _extract_an_bet_info(item)
            val = item.get("value")
            if not tm or val is None:
                continue
            try:
                line_val = float(val)
            except (TypeError, ValueError):
                continue
            side = (item.get("side") or "").lower()
            tid = item.get("team_id")
            s_code = "1" if (side == "home" or (tid is not None and tid == home_id)) else (
                "2" if (side == "away" or (tid is not None and tid == away_id)) else None
            )
            if s_code:
                splits["spread"].append({"side": s_code, "line": line_val, "tkt": tm[0], "mny": tm[1]})

        for item in ev_block.get("total") or []:
            tm = _extract_an_bet_info(item)
            val = item.get("value")
            if not tm or val is None:
                continue
            try:
                line_val = float(val)
            except (TypeError, ValueError):
                continue
            side = (item.get("side") or "").lower()
            if side in ("over", "under"):
                splits["total"].append({"side": side.upper(), "line": line_val, "tkt": tm[0], "mny": tm[1]})

        if splits["ml"] or splits["spread"] or splits["total"]:
            out.append({
                "source": "AN", "sport": sport_name, "home": home_name,
                "away": away_name, "kickoff_dt": kickoff, "splits": splits,
            })
    return out


def fetch_action_network_all(now_utc: dt.datetime) -> List[dict]:
    sess = make_session(config.PROXY_FOREIGN)
    sess.headers.update({
        "Origin": "https://www.actionnetwork.com",
        "Referer": "https://www.actionnetwork.com/",
    })
    base_date = (now_utc - dt.timedelta(hours=5)).date()
    dates = [(base_date + dt.timedelta(days=i)).strftime("%Y%m%d") for i in range(4)]

    all_recs: List[dict] = []
    seen = set()
    for league_slug, sport_name in ACTION_NETWORK_LEAGUES:
        if sport_name not in config.ENABLED_SPORTS:
            continue
        for dstr in dates:
            url = (
                f"https://api.actionnetwork.com/web/v2/scoreboard/publicbetting/"
                f"{league_slug}?bookIds=15&periods=event&date={dstr}"
            )
            try:
                r = sess.get(url, timeout=18)
                if r.status_code != 200:
                    continue
                for rec in parse_action_network_payload(sport_name, r.json()):
                    k = (rec["sport"], normalize_name(rec["home"]), normalize_name(rec["away"]))
                    if k not in seen:
                        seen.add(k)
                        all_recs.append(rec)
            except Exception:
                break
    return all_recs


# ============================================================================
# DRAFTKINGS NETWORK BETTING SPLITS (расширенная пагинация + 3-токенные заголовки)
# ============================================================================

class DKTextExtractor(HTMLParser):
    SKIP_TAGS = {"script", "style", "noscript", "svg"}

    def __init__(self):
        super().__init__()
        self._skip_depth = 0
        self.tokens: List[str] = []
        self.group_links: List[Tuple[str, str]] = []
        self._curr_eg: Optional[str] = None
        self._curr_eg_text: List[str] = []

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        if t in self.SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        attr_map = dict(attrs)
        if t == "a":
            m = re.search(r"tb_eg=(\d+)", attr_map.get("href") or "")
            if m and m.group(1) != "0":
                self._curr_eg = m.group(1)
                self._curr_eg_text = []
        elif t == "option":
            val = attr_map.get("value") or ""
            if val.isdigit() and val != "0":
                self._curr_eg = val
                self._curr_eg_text = []

    def handle_endtag(self, tag):
        t = tag.lower()
        if t in self.SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth > 0:
            return
        if t in ("a", "option") and self._curr_eg is not None:
            label = " ".join(self._curr_eg_text).strip()
            if label:
                self.group_links.append((self._curr_eg, label))
            self._curr_eg = None
            self._curr_eg_text = []

    def handle_data(self, data):
        if self._skip_depth > 0:
            return
        txt = html_lib.unescape(data).replace("\u2212", "-").replace("\u2013", "-")
        txt = re.sub(r"\s+", " ", txt).strip()
        if not txt:
            return
        self.tokens.append(txt)
        if self._curr_eg is not None:
            self._curr_eg_text.append(txt)


ODDS_RE = re.compile(r"^[+-]\d{3,4}$")
PCT_RE = re.compile(r"^(\d{1,3})%$")
PCT_PAIR_RE = re.compile(r"^(\d{1,3})%\s+(\d{1,3})%$")
SPREAD_SEL_RE = re.compile(r"^(.+?)\s+([+-]\d+(?:\.\d+)?)$")
TOTAL_SEL_RE = re.compile(r"^(Over|Under)\s+(\d+(?:\.\d+)?)$", re.IGNORECASE)
MATCH_AT_RE = re.compile(r"^([A-Za-z0-9\.\'\-\s]{2,35}?)\s+@\s+([A-Za-z0-9\.\'\-\s]{2,35})$")
MATCH_VS_RE = re.compile(r"^([A-Za-z0-9\.\'\-\s]{2,35}?)\s+vs\.?\s+([A-Za-z0-9\.\'\-\s]{2,35})$", re.IGNORECASE)
TEAM_TOKEN_RE = re.compile(r"^[A-Za-z0-9\.\'\-\s]{2,35}$")
SOCCER_DK_KEYWORDS = (
    "premier league", "champions league", "europa league", "conference league",
    "la liga", "bundesliga", "serie a", "ligue 1", "mls", "soccer",
)
BAD_MATCH_WORDS = ("prediction", "pick", "odds for", "best bets", "preview", "betting splits")


def parse_dk_html(html_text: str, sport_name: str) -> Tuple[List[dict], List[Tuple[str, str]]]:
    ext = DKTextExtractor()
    ext.feed(html_text)
    toks = ext.tokens

    records_by_key: Dict[Tuple[str, str], dict] = {}
    curr_game: Optional[dict] = None
    curr_market: Optional[str] = None
    handle_first = True

    def _set_game(away_name: str, home_name: str):
        nonlocal curr_game, curr_market
        gkey = (normalize_name(home_name), normalize_name(away_name))
        if gkey not in records_by_key:
            records_by_key[gkey] = {
                "source": "DK", "sport": sport_name, "home": home_name,
                "away": away_name, "kickoff_dt": None,
                "splits": {"ml": {}, "spread": [], "total": []},
            }
        curr_game = records_by_key[gkey]
        curr_market = None

    i, n = 0, len(toks)
    while i < n:
        tk = toks[i]
        low_tk = tk.lower()

        # Случай 1: заголовок матча в одном токене "GS Warriors @ IND Pacers" / "Arsenal vs Chelsea"
        m_at = MATCH_AT_RE.match(tk)
        m_vs = MATCH_VS_RE.match(tk) if not m_at else None
        if (m_at or m_vs) and len(tk) <= 75 and not any(w in low_tk for w in BAD_MATCH_WORDS):
            if m_at:
                _set_game(m_at.group(1).strip(), m_at.group(2).strip())
            else:
                _set_game(m_vs.group(2).strip(), m_vs.group(1).strip())
            i += 1
            continue

        # Случай 2 (FIX v1.3): 3 отдельных токена [Away, "@", Home] или [Home, "vs", Away]
        if i + 2 < n and toks[i + 1].lower() in ("@", "vs", "vs."):
            a_tok, sep, b_tok = tk.strip(), toks[i + 1].lower(), toks[i + 2].strip()
            if (
                TEAM_TOKEN_RE.match(a_tok) and TEAM_TOKEN_RE.match(b_tok)
                and not ODDS_RE.match(a_tok) and not ODDS_RE.match(b_tok)
                and not any(w in a_tok.lower() or w in b_tok.lower() for w in BAD_MATCH_WORDS)
            ):
                if sep == "@":
                    _set_game(a_tok, b_tok)
                else:
                    _set_game(b_tok, a_tok)
                i += 3
                continue

        if curr_game is not None and low_tk in ("moneyline", "spread", "total", "puck line", "run line"):
            curr_market = "moneyline" if low_tk == "moneyline" else ("spread" if low_tk in ("spread", "puck line", "run line") else "total")
            header_window = [toks[j].lower() for j in range(i + 1, min(i + 6, n))]
            h_idx = next((idx for idx, w in enumerate(header_window) if "handle" in w), None)
            b_idx = next((idx for idx, w in enumerate(header_window) if "bet" in w), None)
            if h_idx is not None and b_idx is not None:
                handle_first = h_idx < b_idx
            i += 1
            continue

        if curr_game is not None and curr_market is not None and i + 2 < n and ODDS_RE.match(toks[i + 1]):
            selection = tk
            pct1, pct2, step = None, None, 0
            mpair = PCT_PAIR_RE.match(toks[i + 2])
            if mpair:
                pct1, pct2, step = float(mpair.group(1)), float(mpair.group(2)), 3
            else:
                m1 = PCT_RE.match(toks[i + 2])
                m2 = PCT_RE.match(toks[i + 3]) if i + 3 < n else None
                if m1 and m2:
                    pct1, pct2, step = float(m1.group(1)), float(m2.group(1)), 4

            if pct1 is not None and pct2 is not None:
                mny_pct, tkt_pct = (pct1, pct2) if handle_first else (pct2, pct1)
                # FIX v1.3: пропускаем пустые 0% / 0% рынки
                if not (tkt_pct <= 0.0 and mny_pct <= 0.0):
                    sp = curr_game["splits"]
                    if curr_market == "moneyline":
                        if selection.lower() in ("draw", "tie"):
                            sp["ml"]["X"] = (tkt_pct, mny_pct)
                        else:
                            sh = team_similarity(selection, curr_game["home"])
                            sa = team_similarity(selection, curr_game["away"])
                            if sh >= sa and sh >= 0.45:
                                sp["ml"]["1"] = (tkt_pct, mny_pct)
                            elif sa > sh and sa >= 0.45:
                                sp["ml"]["2"] = (tkt_pct, mny_pct)
                    elif curr_market == "spread":
                        ms = SPREAD_SEL_RE.match(selection)
                        if ms:
                            tname, lval = ms.group(1).strip(), float(ms.group(2))
                            sh = team_similarity(tname, curr_game["home"])
                            sa = team_similarity(tname, curr_game["away"])
                            if sh >= sa and sh >= 0.45:
                                sp["spread"].append({"side": "1", "line": lval, "tkt": tkt_pct, "mny": mny_pct})
                            elif sa > sh and sa >= 0.45:
                                sp["spread"].append({"side": "2", "line": lval, "tkt": tkt_pct, "mny": mny_pct})
                    elif curr_market == "total":
                        mt = TOTAL_SEL_RE.match(selection)
                        if mt:
                            sp["total"].append({"side": mt.group(1).upper(), "line": float(mt.group(2)), "tkt": tkt_pct, "mny": mny_pct})
                i += step
                continue
        i += 1

    valid = [g for g in records_by_key.values() if g["splits"]["ml"] or g["splits"]["spread"] or g["splits"]["total"]]
    return valid, ext.group_links


def fetch_draftkings_all() -> List[dict]:
    sess = make_session(config.PROXY_FOREIGN)
    sess.headers.update({
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://dknetwork.draftkings.com/",
    })
    all_recs: List[dict] = []
    rec_by_key: Dict[Tuple[str, str, str], dict] = {}
    discovered_soccer: Dict[str, str] = {}

    def _merge_rec(rec: dict) -> bool:
        k = (rec["sport"], normalize_name(rec["home"]), normalize_name(rec["away"]))
        if k not in rec_by_key:
            rec_by_key[k] = rec
            all_recs.append(rec)
            return True
        # Доливаем недостающие рынки, если матч встретился на другой странице
        dst = rec_by_key[k]["splits"]
        src = rec["splits"]
        changed = False
        for side_k, v in src["ml"].items():
            if side_k not in dst["ml"]:
                dst["ml"][side_k] = v
                changed = True
        if not dst["spread"] and src["spread"]:
            dst["spread"].extend(src["spread"])
            changed = True
        if not dst["total"] and src["total"]:
            dst["total"].extend(src["total"])
            changed = True
        return changed

    def _pull(eg_id: str, sport_name: str, max_pages: int, date_windows: Tuple[str, ...]):
        for edate in date_windows:
            for page in range(1, max_pages + 1):
                url = (
                    f"https://dknetwork.draftkings.com/draftkings-sportsbook-betting-splits/"
                    f"?tb_eg={eg_id}&tb_edate={edate}&tb_emt=0&tb_page={page}"
                )
                try:
                    r = sess.get(url, timeout=18)
                    if r.status_code != 200:
                        break
                    recs, links = parse_dk_html(r.text, sport_name)
                    for leg_id, leg_lbl in links:
                        if any(kw in leg_lbl.lower() for kw in SOCCER_DK_KEYWORDS) and leg_id not in discovered_soccer:
                            discovered_soccer[leg_id] = leg_lbl
                    if not recs:
                        break
                    added_page = sum(1 for rec in recs if _merge_rec(rec))
                    if added_page == 0:
                        break
                except Exception:
                    break

    for eg_id, sport_name, _, max_pages in DK_BASE_GROUPS:
        if sport_name in config.ENABLED_SPORTS:
            # Сначала забираем чистый сегодня (today), затем расширяем на 7 дней (n7days)
            windows = ("today", "n7days") if sport_name in ("basketball", "hockey") else ("n7days",)
            _pull(eg_id, sport_name, max_pages, windows)

    if "soccer" in config.ENABLED_SPORTS:
        for eg_id in list(discovered_soccer.keys())[:6]:
            _pull(eg_id, "soccer", 2, ("n7days",))

    return all_recs


def lookup_split_for_market(
    pin_ev: dict,
    market_key: str,
    side: str,
    split_records: List[dict],
) -> Tuple[Optional[float], Optional[float]]:
    if not split_records:
        return None, None
    best_rec, best_score = None, 0.0
    for rec in split_records:
        if rec["sport"] != pin_ev["sport"]:
            continue
        if rec["kickoff_dt"] is not None:
            if abs((rec["kickoff_dt"] - pin_ev["kickoff_dt"]).total_seconds()) / 3600.0 > 18.0:
                continue
        sh = team_similarity(pin_ev["home"], rec["home"])
        sa = team_similarity(pin_ev["away"], rec["away"])
        if sh >= 0.55 and sa >= 0.55:
            sc = 0.5 * (sh + sa)
            if sc > best_score:
                best_score, best_rec = sc, rec
    if not best_rec or best_score < 0.72:
        return None, None

    sp = best_rec["splits"]

    def _clean(tm):
        if not tm:
            return None, None
        t, m = tm[0], tm[1]
        if (t <= 0.0 and m <= 0.0) or (t + m < 1.0):
            return None, None
        return t, m

    if market_key in ("ML", "1X2"):
        return _clean(sp["ml"].get(side))

    tol = 1.5 if pin_ev["sport"] in ("basketball", "nfl") else 0.5
    if market_key.startswith("SPREAD:"):
        side_code = "1" if side.startswith("H1(") else ("2" if side.startswith("H2(") else None)
        m = re.search(r"\(([+-]?\d+(?:\.\d+)?)\)", side)
        if not side_code or not m:
            return None, None
        target_line = float(m.group(1))
        best_item, best_diff = None, 999.0
        for item in sp["spread"]:
            if item["side"] == side_code:
                d = abs(item["line"] - target_line)
                if d <= tol and d < best_diff:
                    best_diff, best_item = d, item
        return _clean((best_item["tkt"], best_item["mny"])) if best_item else (None, None)

    if market_key.startswith("TOTAL:"):
        side_code = "OVER" if side.startswith("OVER") else ("UNDER" if side.startswith("UNDER") else None)
        target_line = parse_market_line_from_key(market_key)
        if not side_code or target_line is None:
            return None, None
        best_item, best_diff = None, 999.0
        for item in sp["total"]:
            if item["side"] == side_code:
                d = abs(item["line"] - target_line)
                if d <= tol and d < best_diff:
                    best_diff, best_item = d, item
        return _clean((best_item["tkt"], best_item["mny"])) if best_item else (None, None)

    return None, None


# ============================================================================
# FONBET (с киберспортом + защитой от виртуальных симов + обход System Proxy)
# ============================================================================

FONBET_SPREAD_PAIRS = [
    (927, 928), (910, 912), (989, 991), (1569, 1572),
    (1672, 1675), (1677, 1678), (1680, 1681), (1683, 1684), (1686, 1687),
]
FONBET_TOTAL_PAIRS = [
    (930, 931), (1696, 1697), (1727, 1728),
    (1730, 1731), (1733, 1734), (1736, 1737), (1739, 1740), (1739, 1791),
]
FONBET_SPORT_ID_MAP = {
    1: "soccer", 2: "hockey", 3: "basketball", 4: "tennis",
    5: "baseball", 7: "nfl", 8: "handball", 9: "volleyball",
    1434: "futsal", 29086: "esports",
}
ESPORTS_NAME_MARKERS = (
    "esport", "e-sport", "cybersport", "counter-strike", "cs2", "cs:go",
    "dota", "league of legends", "valorant", "starcraft", "rainbow six",
    "overwatch", "call of duty", "mobile legends", "king of glory", "honor of kings",
)


def resolve_fonbet_sport_name(root_obj: dict, league_name: str) -> Optional[str]:
    lname = (league_name or "").lower()
    combo = f"{(root_obj.get('name') or '').lower()} {(root_obj.get('alias') or '').lower()}"

    if any(bad in combo for bad in ("table tennis", "beach")) or is_virtual_sim(combo) or is_virtual_sim(lname):
        return None
    if any(m in combo for m in ESPORTS_NAME_MARKERS) or any(m in lname for m in ESPORTS_NAME_MARKERS):
        return "esports"
    if "american football" in combo or ("nfl" in lname and "football" in combo):
        return "nfl" if "nfl" in lname else None
    if "futsal" in combo or "mini-football" in combo or "futsal" in lname:
        return "futsal"
    if "handball" in combo:
        return "handball"
    if "volleyball" in combo:
        return "volleyball"
    if "baseball" in combo:
        return "baseball"
    if "cricket" in combo:
        return "cricket"
    if "ice hockey" in combo or ("hockey" in combo and "field" not in combo and "bandy" not in combo):
        return "hockey"
    if "basketball" in combo and "3x3" not in combo:
        return "basketball"
    if "tennis" in combo:
        return "tennis"
    if ("football" in combo or "soccer" in combo) and "australian" not in combo and "gaelic" not in combo:
        return "soccer"
    mapped = FONBET_SPORT_ID_MAP.get(root_obj.get("id"))
    if mapped == "nfl" and "nfl" not in lname:
        return None
    return mapped


def parse_fonbet_param(fac: dict) -> Optional[float]:
    pt = fac.get("pt")
    if pt is not None and str(pt).strip() != "":
        try:
            return float(str(pt).replace(",", "."))
        except ValueError:
            pass
    p = fac.get("p")
    if p is not None:
        try:
            return float(p) / 100.0
        except (TypeError, ValueError):
            pass
    return None


def is_valid_2way_pair(odd_a: float, odd_b: float) -> bool:
    if odd_a <= 1.01 or odd_b <= 1.01:
        return False
    return 1.01 <= ((1.0 / odd_a) + (1.0 / odd_b)) <= 1.15


def parse_fonbet_payload(payload: dict, now_utc: dt.datetime, max_utc: dt.datetime) -> List[dict]:
    sports_by_id = {s["id"]: s for s in payload.get("sports", [])}

    def resolve_root_sport(sport_id: int) -> Tuple[Optional[str], str]:
        seg = sports_by_id.get(sport_id, {})
        league_name = seg.get("name", "")
        curr, visited = seg, set()
        while curr and curr.get("parentId") and curr["id"] not in visited:
            visited.add(curr["id"])
            parent = sports_by_id.get(curr["parentId"])
            if not parent:
                break
            curr = parent
        return resolve_fonbet_sport_name(curr or seg, league_name), league_name

    factors_by_event: Dict[int, list] = {}
    for cf in payload.get("customFactors", []):
        if cf.get("e") is not None:
            factors_by_event[int(cf["e"])] = cf.get("factors", [])

    events_out: List[dict] = []
    for ev in payload.get("events", []):
        if ev.get("level") != 1 or ev.get("place") not in (None, "line"):
            continue
        team1, team2 = ev.get("team1", ""), ev.get("team2", "")
        start_ts = ev.get("startTime")
        if not team1 or not team2 or not start_ts:
            continue
        if is_virtual_sim(team1) or is_virtual_sim(team2):
            continue
        kickoff = dt.datetime.fromtimestamp(int(start_ts), tz=dt.timezone.utc)
        if kickoff < now_utc - dt.timedelta(minutes=5) or kickoff > max_utc:
            continue
        sport_name, league_name = resolve_root_sport(ev.get("sportId"))
        if not sport_name or sport_name not in config.ENABLED_SPORTS:
            continue

        eid = int(ev["id"])
        flist = factors_by_event.get(eid, [])
        if not flist:
            continue

        f_single: Dict[int, float] = {}
        f_param_map: Dict[int, Dict[float, float]] = {}
        for fac in flist:
            fid, val = fac.get("f"), fac.get("v")
            if fid is None or val is None:
                continue
            try:
                odd = float(val)
            except (TypeError, ValueError):
                continue
            if odd <= 1.0:
                continue
            if fid in (921, 922, 923, 924, 925, 7035, 7036):
                f_single[fid] = odd
            else:
                pts = parse_fonbet_param(fac)
                if pts is not None:
                    f_param_map.setdefault(fid, {})[round(pts, 2)] = odd

        markets: Dict[str, Dict[str, float]] = {}
        if 921 in f_single and 923 in f_single:
            if 922 in f_single:
                markets["1X2"] = {"1": f_single[921], "X": f_single[922], "2": f_single[923]}
            else:
                markets["ML"] = {"1": f_single[921], "2": f_single[923]}
        # Итоговая победа с учётом ОТ/буллитов (в Фонбете на level=1 это факторы 7035 / 7036)
        if "ML" not in markets and 7035 in f_single and 7036 in f_single:
            o1_ml, o2_ml = f_single[7035], f_single[7036]
            if is_valid_2way_pair(o1_ml, o2_ml):
                m_1x2 = markets.get("1X2")
                if not m_1x2 or (o1_ml < m_1x2["1"] and o2_ml < m_1x2["2"]):
                    markets["ML"] = {"1": o1_ml, "2": o2_ml}
        dc = {}
        if 924 in f_single:
            dc["1X"] = f_single[924]
        if 925 in f_single:
            dc["X2"] = f_single[925]
        if dc:
            markets["DC"] = dc

        if sport_name != "cricket":
            for id1, id2 in FONBET_SPREAD_PAIRS:
                m1, m2 = f_param_map.get(id1), f_param_map.get(id2)
                if not m1 or not m2:
                    continue
                for h1_pts, odd1 in m1.items():
                    if sport_name == "esports" and (abs(h1_pts) > 3.5 or abs(h1_pts) < 0.5):
                        continue
                    h2_pts = round(-h1_pts, 2)
                    odd2 = m2.get(h2_pts)
                    if odd2 is not None and is_valid_2way_pair(odd1, odd2):
                        key = f"SPREAD:{fmt_line(h1_pts)}"
                        if key not in markets:
                            markets[key] = {f"H1({fmt_line(h1_pts)})": odd1, f"H2({fmt_line(h2_pts)})": odd2}

            for id_o, id_u in FONBET_TOTAL_PAIRS:
                mo, mu = f_param_map.get(id_o), f_param_map.get(id_u)
                if not mo or not mu:
                    continue
                for t_pts, odd_o in mo.items():
                    odd_u = mu.get(t_pts)
                    if odd_u is None or not is_valid_2way_pair(odd_o, odd_u):
                        continue
                    if sport_name == "tennis" and t_pts < 12.0:
                        continue
                    if sport_name == "volleyball" and t_pts < 100.0:
                        continue
                    if sport_name == "esports" and not (1.5 <= t_pts <= 5.5):
                        continue
                    key = f"TOTAL:{fmt_total(t_pts)}"
                    if key not in markets:
                        markets[key] = {f"OVER({fmt_total(t_pts)})": odd_o, f"UNDER({fmt_total(t_pts)})": odd_u}

        if markets:
            events_out.append({
                "event_id": eid, "sport": sport_name, "league": league_name,
                "home": team1, "away": team2, "kickoff_dt": kickoff,
                "kickoff_utc": kickoff.strftime("%Y-%m-%d %H:%M"), "markets": markets,
            })

    # Добор итоговой победы с ОТ/буллитами (ML) для хоккея из дочерних подсобытий Фонбета (level == 2)
    hockey_by_id = {ev["event_id"]: ev for ev in events_out if ev["sport"] == "hockey"}
    if hockey_by_id:
        for ev in payload.get("events", []):
            if ev.get("level") != 2:
                continue
            pid = ev.get("parentId")
            if pid is None or int(pid) not in hockey_by_id:
                continue
            parent = hockey_by_id[int(pid)]
            if "ML" in parent["markets"]:
                continue
            cname = (ev.get("name") or "").lower()
            is_ot_winner = any(
                k in cname for k in ("overtime", "incl. ot", "with ot", "match winner", "winner of", "shootout", "final")
            )
            has_bad = any(
                b in cname for b in ("1st", "2nd", "3rd", "period", "shot", "penalt", "faceoff", "power", "goal", "hit", "block", "minute")
            )
            if not is_ot_winner or has_bad:
                continue
            sub_flist = factors_by_event.get(int(ev["id"]), [])
            sf: Dict[int, float] = {}
            for fac in sub_flist:
                fid, val = fac.get("f"), fac.get("v")
                if fid in (921, 922, 923) and val is not None:
                    try:
                        odd = float(val)
                        if odd > 1.01:
                            sf[fid] = odd
                    except (TypeError, ValueError):
                        pass
            if 921 in sf and 923 in sf and 922 not in sf:
                o1, o2 = sf[921], sf[923]
                if is_valid_2way_pair(o1, o2):
                    m_1x2 = parent["markets"].get("1X2")
                    if not m_1x2 or (o1 < m_1x2["1"] and o2 < m_1x2["2"]):
                        parent["markets"]["ML"] = {"1": o1, "2": o2}

    return events_out


def fetch_fonbet_all(now_utc: dt.datetime, max_utc: dt.datetime) -> List[dict]:
    attempts = [(config.PROXY_FONBET, True)] if config.PROXY_FONBET else [("", False), ("", True)]
    last_err = None
    for proxy_url, use_env in attempts:
        sess = make_session(proxy_url)
        sess.trust_env = use_env
        sess.headers.update({
            "Origin": "https://fon.bet",
            "Referer": "https://fon.bet/",
            "Accept-Encoding": "gzip, deflate",
        })
        urls_to_try = FONBET_URLS if (not use_env or proxy_url) else FONBET_URLS[:2]
        for url in urls_to_try:
            try:
                r = sess.get(url, timeout=(10, 30))
                r.raise_for_status()
                data = r.json()
                if "events" in data and "customFactors" in data:
                    return parse_fonbet_payload(data, now_utc, max_utc)
            except Exception as exc:
                last_err = exc
    raise RuntimeError(
        f"Фонбет недоступен ({last_err}). "
        "На Railway проверь PROXY_FONBET (российский прокси), на ПК — выключи TUN в Happ."
    )


# ============================================================================
# ДИАГНОСТИКА /health ДЛЯ RAILWAY И ЛОКАЛЬНОГО ПК
# ============================================================================

def run_health_check(db: Optional[IceEdgeDB] = None) -> List[dict]:
    """Проверяет доступность всех 5 источников (Pinnacle, AN, DK, Фонбет, The Odds API)."""
    checks = []

    # 1. Pinnacle
    t0 = time.monotonic()
    try:
        sess = make_session(config.PROXY_FOREIGN)
        key = get_pinnacle_api_key(sess)
        sess.headers.update({"x-api-key": key})
        r = sess.get("https://guest.api.arcadia.pinnacle.com/0.1/sports", timeout=12)
        ms = int((time.monotonic() - t0) * 1000)
        if r.status_code == 200:
            checks.append({"name": "Pinnacle", "ok": True, "detail": f"HTTP 200 ({ms} ms, {len(r.json())} видов спорта)"})
        else:
            hint = " — IP в гео-блоке, задай PROXY_FOREIGN (EU/Asia)" if r.status_code in (401, 403) else ""
            checks.append({"name": "Pinnacle", "ok": False, "detail": f"HTTP {r.status_code} ({ms} ms){hint}"})
    except Exception as exc:
        ms = int((time.monotonic() - t0) * 1000)
        checks.append({"name": "Pinnacle", "ok": False, "detail": f"{type(exc).__name__} ({ms} ms): {str(exc)[:80]}"})

    # 2. Action Network
    t0 = time.monotonic()
    try:
        sess = make_session(config.PROXY_FOREIGN)
        sess.headers.update({"Origin": "https://www.actionnetwork.com", "Referer": "https://www.actionnetwork.com/"})
        dstr = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d")
        r = sess.get(f"https://api.actionnetwork.com/web/v2/scoreboard/publicbetting/nba?bookIds=15&periods=event&date={dstr}", timeout=12)
        ms = int((time.monotonic() - t0) * 1000)
        checks.append({"name": "Action Network", "ok": r.status_code == 200, "detail": f"HTTP {r.status_code} ({ms} ms)"})
    except Exception as exc:
        ms = int((time.monotonic() - t0) * 1000)
        checks.append({"name": "Action Network", "ok": False, "detail": f"{type(exc).__name__} ({ms} ms)"})

    # 3. DraftKings
    t0 = time.monotonic()
    try:
        sess = make_session(config.PROXY_FOREIGN)
        sess.headers.update({"Referer": "https://dknetwork.draftkings.com/"})
        r = sess.get("https://dknetwork.draftkings.com/draftkings-sportsbook-betting-splits/?tb_eg=42648&tb_edate=today&tb_emt=0&tb_page=1", timeout=12)
        ms = int((time.monotonic() - t0) * 1000)
        checks.append({"name": "DraftKings", "ok": r.status_code == 200, "detail": f"HTTP {r.status_code} ({ms} ms)"})
    except Exception as exc:
        ms = int((time.monotonic() - t0) * 1000)
        checks.append({"name": "DraftKings", "ok": False, "detail": f"{type(exc).__name__} ({ms} ms)"})

    # 4. Fonbet
    t0 = time.monotonic()
    try:
        sess = make_session(config.PROXY_FONBET)
        if not config.PROXY_FONBET:
            sess.trust_env = False
        sess.headers.update({"Origin": "https://fon.bet", "Referer": "https://fon.bet/"})
        r = sess.get(FONBET_URLS[0], timeout=(8, 15))
        ms = int((time.monotonic() - t0) * 1000)
        ok = r.status_code == 200 and "events" in r.json()
        checks.append({
            "name": "Фонбет",
            "ok": ok,
            "detail": f"HTTP {r.status_code} ({ms} ms, proxy={'ON' if config.PROXY_FONBET else 'direct'})",
        })
    except Exception as exc:
        ms = int((time.monotonic() - t0) * 1000)
        checks.append({"name": "Фонбет", "ok": False, "detail": f"{type(exc).__name__} ({ms} ms) — проверь PROXY_FONBET"})

    # 5. The Odds API (бесплатная проверка /v4/sports, 0 кредитов)
    checks.append(odds_api.check_odds_api_health(db))

    return checks


# ============================================================================
# СШИВКА, РАСЧЁТ EV%, DRIFT_1H И ПОЛНЫЙ СКАН (С ЗАЩИТОЙ ОТ ПУСТОЙ ПЕРЕЗАПИСИ)
# ============================================================================

CSV_FIELDS = [
    "sport", "league", "kickoff_msk2", "match", "market", "side",
    "pin_open", "pin_now", "pin_drift_%", "pin_drift_1h_%", "pin_margin_%", "pin_fair",
    "fonbet_odds", "ev_%",
    "ext_fair", "ext_books", "ext_ev_%", "ext_status",
    "an_tkt_%", "an_mny_%", "an_diff",
    "dk_tkt_%", "dk_mny_%", "dk_diff",
    "split_conf", "baskets", "confirmations", "data_quality",
    "runs", "signal", "note",
]

SLATE_PRESETS = {
    "all": ("Вся масса (все виды спорта)", None, None),
    "soccer": ("Футбол (все лиги)", "soccer", None),
    "tennis": ("Теннис", "tennis", None),
    "basketball": ("Баскетбол (все лиги)", "basketball", None),
    "nba": ("NBA", "basketball", ("nba",)),
    "euroleague": ("Евролига", "basketball", ("euroleague",)),
    "hockey": ("Хоккей (все лиги)", "hockey", None),
    "nhl": ("NHL", "hockey", ("nhl",)),
    "khl": ("КХЛ", "hockey", ("khl", "кхл")),
    "esports": ("Киберспорт", "esports", None),
    "nfl": ("NFL", "nfl", None),
    "handball": ("Гандбол", "handball", None),
    "volleyball": ("Волейбол", "volleyball", None),
    "baseball": ("Бейсбол", "baseball", None),
    "cricket": ("Крикет", "cricket", None),
    "futsal": ("Футзал", "futsal", None),
}


def match_fonbet_event(pin_ev: dict, fon_by_sport: Dict[str, List[dict]]) -> Optional[dict]:
    best_ev, best_score = None, 0.0
    max_diff_min = 120.0 if pin_ev["sport"] == "esports" else 45.0
    for fev in fon_by_sport.get(pin_ev["sport"], []):
        if abs((fev["kickoff_dt"] - pin_ev["kickoff_dt"]).total_seconds()) / 60.0 > max_diff_min:
            continue
        sh = team_similarity(pin_ev["home"], fev["home"])
        sa = team_similarity(pin_ev["away"], fev["away"])
        if sh >= 0.55 and sa >= 0.55:
            sc = 0.5 * (sh + sa)
            if sc > best_score:
                best_score, best_ev = sc, fev
    return best_ev if (best_ev and best_score >= 0.72) else None


def _compute_split_confidence(
    an_diff: Optional[float],
    dk_diff: Optional[float],
    runs: int,
    drift_pct: float,
) -> str:
    """Оценивает согласованность и устойчивость сплитов (HIGH / MED / LOW / CONFLICT / NONE)."""
    if an_diff is None and dk_diff is None:
        return "NONE"
    if an_diff is not None and dk_diff is not None:
        if (an_diff >= 10.0 and dk_diff <= -10.0) or (dk_diff >= 10.0 and an_diff <= -10.0):
            return "CONFLICT"
        if an_diff >= config.BOTH_SHARP_PP and dk_diff >= config.BOTH_SHARP_PP:
            return "HIGH"
        if an_diff >= 5.0 and dk_diff >= 5.0:
            return "MED"
        if max(an_diff, dk_diff) >= config.SHARP_DIFF_PP and min(an_diff, dk_diff) >= 0.0:
            return "MED"
        return "LOW"

    single = an_diff if an_diff is not None else dk_diff
    if single is not None:
        if single >= 20.0 and runs >= 3 and drift_pct <= -1.5:
            return "HIGH"
        if single >= config.SHARP_DIFF_PP:
            return "MED"
    return "LOW"


def _detect_match_disagreements(match_rows: List[dict]) -> set:
    """
    Выявляет расхождения между независимыми рынками одного матча (MARKET_DISAGREEMENT):
    1. Разница честных вероятностей между ML/1X2 и непроизводным SPREAD:0 (DNB) >= MKT_DISAGREE_PROB_PP.
    2. Противоположный дрифт: ML/1X2 на сторону 1(или 2) сильно падает (<= -4%), пока SPREAD на ту же сторону растёт (>= +2%), и наоборот.
    Возвращает множество (market, side) с обнаруженным расхождением.
    """
    flagged = set()
    by_mkt: Dict[str, Dict[str, dict]] = {}
    for r in match_rows:
        by_mkt.setdefault(r["_market"], {})[r["_side"]] = r

    # 1) Проверка 1X2 / ML vs SPREAD:0 (если SPREAD:0 настоящий, а не derived)
    sp0 = by_mkt.get("SPREAD:0")
    if sp0 and "H1(0)" in sp0 and "H2(0)" in sp0 and not sp0["H1(0)"].get("_derived"):
        base_1x2 = by_mkt.get("1X2")
        base_ml = by_mkt.get("ML")
        p1_dnb_ref = None
        if base_1x2 and "1" in base_1x2 and "2" in base_1x2:
            p1 = base_1x2["1"]["_fair_prob"]
            p2 = base_1x2["2"]["_fair_prob"]
            if (p1 + p2) > 0:
                p1_dnb_ref = p1 / (p1 + p2)
        elif base_ml and "1" in base_ml and "2" in base_ml:
            p1_dnb_ref = base_ml["1"]["_fair_prob"]

        if p1_dnb_ref is not None:
            p1_sp0 = sp0["H1(0)"]["_fair_prob"]
            diff_pp = abs(p1_sp0 - p1_dnb_ref) * 100.0
            if diff_pp >= config.MKT_DISAGREE_PROB_PP:
                flagged.add(("SPREAD:0", "H1(0)"))
                flagged.add(("SPREAD:0", "H2(0)"))
                if base_1x2:
                    flagged.add(("1X2", "1"))
                    flagged.add(("1X2", "2"))
                elif base_ml:
                    flagged.add(("ML", "1"))
                    flagged.add(("ML", "2"))

    # 2) Противоположное движение ML/1X2 vs SPREAD на одну и ту же команду
    base_mkt = "ML" if "ML" in by_mkt else ("1X2" if "1X2" in by_mkt else None)
    if base_mkt:
        for team_idx, sp_prefix in (("1", "H1("), ("2", "H2(")):
            base_r = by_mkt[base_mkt].get(team_idx)
            if not base_r:
                continue
            bd = base_r["_drift"]
            for mkey, sides in by_mkt.items():
                if not mkey.startswith("SPREAD:"):
                    continue
                for sname, sr in sides.items():
                    if not sname.startswith(sp_prefix) or sr.get("_derived"):
                        continue
                    sd = sr["_drift"]
                    if (bd <= -4.0 and sd >= 2.0) or (sd <= -4.0 and bd >= 2.0):
                        flagged.add((base_mkt, team_idx))
                        flagged.add((mkey, sname))
    return flagged


def _market_family_key(r: dict) -> tuple:
    mid = r.get("pinnacle_matchup_id") or r["match"]
    mkt = r["market"]
    side = r["side"]
    if mkt.startswith("SPREAD:"):
        sdir = "H1" if side.startswith("H1(") else ("H2" if side.startswith("H2(") else side)
        return (mid, "SPREAD", sdir)
    if mkt.startswith("TOTAL:"):
        sdir = "OVER" if side.startswith("OVER") else ("UNDER" if side.startswith("UNDER") else side)
        return (mid, "TOTAL", sdir)
    return (mid, mkt, side)


def build_tables(
    pin_events: List[dict],
    fon_events: List[dict],
    an_records: List[dict],
    dk_records: List[dict],
    db: IceEdgeDB,
    now_iso: str,
    now_epoch: int,
    ext_events: Optional[List[dict]] = None,
) -> Tuple[List[dict], List[dict], List[dict], List[dict], int]:
    """
    Возвращает (all_rows, signals, radar, splits_compare, matched_games):
    - all_rows: вся сшитая масса (700+ матчей / 8000+ рынков)
    - radar: широкий радар (6 корзин: EV+, SHARP_MONEY, PUBLIC_TRAP, FAV_DRIFT_UP, STEAM, MKT_DISAGREE) для Ступени 1 AI
    - signals: строгие алерты (Telegram пуши + signals_latest.csv)
    - splits_compare: все строки со сплитами AN/DK
    """
    fon_by_sport: Dict[str, List[dict]] = {}
    for fe in fon_events:
        fon_by_sport.setdefault(fe["sport"], []).append(fe)

    all_rows: List[dict] = []
    matched_games = 0

    for pe in pin_events:
        fe = match_fonbet_event(pe, fon_by_sport)
        if not fe:
            continue
        matched_games += 1
        match_name = f"{pe['home']} - {pe['away']}"
        ko_msk2 = config.format_display_time(pe["kickoff_dt"])

        # Шаг 1: собираем все рынки этого матча целиком, чтобы видеть противоположные стороны и кросс-рынки
        match_raw: List[dict] = []
        by_mkt_side: Dict[Tuple[str, str], dict] = {}
        mkt_sides_list: Dict[str, List[str]] = {}

        for mkey, pin_sides in pe["markets"].items():
            fon_sides = fe["markets"].get(mkey)
            if not fon_sides:
                continue

            is_hockey_ot_mismatch = False
            if pe["sport"] == "hockey":
                if mkey.startswith("TOTAL:"):
                    is_hockey_ot_mismatch = True
                elif mkey.startswith("SPREAD:"):
                    lv = parse_market_line_from_key(mkey)
                    if lv is not None and 0.0 < abs(lv) < 1.5:
                        is_hockey_ot_mismatch = True

            for side, pinfo in pin_sides.items():
                f_odd = fon_sides.get(side)
                if not f_odd:
                    continue

                pin_now = float(pinfo["odds"])
                fair_odds = float(pinfo["fair_odds"])
                fair_prob = float(pinfo["fair_prob"])
                margin = float(pinfo["margin"])

                pin_open, runs = db.record_and_get_open(
                    matchup_id=pe["matchup_id"], market_key=mkey, side=side,
                    sport=pe["sport"], league=pe["league"], match_name=match_name,
                    kickoff_utc=pe["kickoff_utc"], now_odds=pin_now, now_ts=now_iso,
                )
                drift_pct = ((pin_now / pin_open) - 1.0) * 100.0 if pin_open > 0 else 0.0
                drift_1h_pct = db.record_snapshot_and_get_1h_drift(
                    matchup_id=pe["matchup_id"], market_key=mkey, side=side,
                    now_odds=pin_now, now_epoch=now_epoch,
                )

                notes = []
                if is_hockey_ot_mismatch:
                    ev_pct: Optional[float] = None
                    notes.append("OT_vs_REG")
                else:
                    ev_pct = ((f_odd / fair_odds) - 1.0) * 100.0
                    if ev_pct > config.MAX_REALISTIC_EV_PCT:
                        notes.append("CHECK_MKT")

                an_tkt, an_mny = lookup_split_for_market(pe, mkey, side, an_records)
                dk_tkt, dk_mny = lookup_split_for_market(pe, mkey, side, dk_records)
                an_diff = (an_mny - an_tkt) if (an_tkt is not None and an_mny is not None) else None
                dk_diff = (dk_mny - dk_tkt) if (dk_tkt is not None and dk_mny is not None) else None

                ext_fair, ext_books, ext_age_min = odds_api.lookup_external_consensus(
                    pe, mkey, side, ext_events or [], team_similarity, now_epoch=now_epoch
                )
                ext_ev_pct: Optional[float] = None
                ext_status = ""
                if ext_fair is not None and ext_books > 0:
                    if not is_hockey_ot_mismatch:
                        ext_ev_pct = ((float(f_odd) / ext_fair) - 1.0) * 100.0
                    prob_diff_pp = ((1.0 / ext_fair) - fair_prob) * 100.0
                    if prob_diff_pp >= 1.5:
                        ext_status = "SHARPER"
                    elif prob_diff_pp <= -1.5:
                        ext_status = "DISAGREE"
                    else:
                        ext_status = "AGREE"

                rec = {
                    "_market": mkey,
                    "_side": side,
                    "_derived": bool(pinfo.get("derived")),
                    "_fair_prob": fair_prob,
                    "_pin_open": pin_open,
                    "_pin_now": pin_now,
                    "_drift": drift_pct,
                    "_drift_1h": drift_1h_pct,
                    "_margin": margin,
                    "_fair_odds": fair_odds,
                    "_f_odd": float(f_odd),
                    "_ev": ev_pct,
                    "_ext_fair": ext_fair,
                    "_ext_books": ext_books,
                    "_ext_ev": ext_ev_pct,
                    "_ext_status": ext_status,
                    "_ext_age_min": ext_age_min,
                    "_an_tkt": an_tkt,
                    "_an_mny": an_mny,
                    "_an_diff": an_diff,
                    "_dk_tkt": dk_tkt,
                    "_dk_mny": dk_mny,
                    "_dk_diff": dk_diff,
                    "_runs": runs,
                    "_notes": notes,
                }
                match_raw.append(rec)
                by_mkt_side[(mkey, side)] = rec
                mkt_sides_list.setdefault(mkey, []).append(side)

        if not match_raw:
            continue

        # Кросс-рыночные расхождения внутри матча
        disagreements = _detect_match_disagreements(match_raw)

        # Вспомогательный поиск противоположной стороны (для PUBLIC_TRAP и FAV_DRIFT_UP)
        def _get_opposite(mkey: str, side: str) -> Optional[dict]:
            sides = mkt_sides_list.get(mkey, [])
            if mkey in ("ML",) or mkey.startswith("SPREAD:") or mkey.startswith("TOTAL:"):
                others = [s for s in sides if s != side]
                if len(others) == 1:
                    return by_mkt_side.get((mkey, others[0]))
            elif mkey == "1X2":
                if side == "1":
                    return by_mkt_side.get(("1X2", "2"))
                if side == "2":
                    return by_mkt_side.get(("1X2", "1"))
            elif mkey == "DC":
                if side == "X2":
                    return by_mkt_side.get(("1X2", "1"))
                if side == "1X":
                    return by_mkt_side.get(("1X2", "2"))
            return None

        # Шаг 2: расчёт корзин, флагов, независимых подтверждений и Data Quality
        for rec in match_raw:
            mkey = rec["_market"]
            side = rec["_side"]
            ev_pct = rec["_ev"]
            drift_pct = rec["_drift"]
            drift_1h_pct = rec["_drift_1h"]
            margin = rec["_margin"]
            runs = rec["_runs"]
            an_tkt, an_mny, an_diff = rec["_an_tkt"], rec["_an_mny"], rec["_an_diff"]
            dk_tkt, dk_mny, dk_diff = rec["_dk_tkt"], rec["_dk_mny"], rec["_dk_diff"]

            split_conf = _compute_split_confidence(an_diff, dk_diff, runs, drift_pct)
            flags: List[str] = []
            baskets: List[str] = []

            # Корзина 1: EV+
            has_ev_plus = ev_pct is not None and config.MIN_EV_PCT <= ev_pct <= config.MAX_REALISTIC_EV_PCT
            if has_ev_plus:
                flags.append("EV+")
                baskets.append("EV+")

            # Корзина 2: STEAM (разделяем EARLY_STEAM и CONFIRMED_STEAM)
            has_early_steam = drift_1h_pct is not None and drift_1h_pct <= config.MIN_FAST_STEAM_PCT
            has_confirmed_steam = drift_pct <= config.MIN_STEAM_PCT and (
                runs >= 3
                or (an_diff is not None and an_diff >= config.BOTH_SHARP_PP)
                or (dk_diff is not None and dk_diff >= config.BOTH_SHARP_PP)
                or (drift_1h_pct is not None and drift_1h_pct <= -2.0)
            )
            if has_early_steam:
                flags.append("EARLY_STEAM")
            if has_confirmed_steam:
                flags.append("CONFIRMED_STEAM")
            elif drift_pct <= config.MIN_STEAM_PCT:
                flags.append("STEAM")
            if has_early_steam or has_confirmed_steam or drift_pct <= config.MIN_STEAM_PCT:
                baskets.append("STEAM")

            # RLM (классический)
            tkt_vals = [v for v in (an_tkt, dk_tkt) if v is not None and v > 0.0]
            has_rlm = bool(tkt_vals and min(tkt_vals) <= 35.0 and drift_pct <= -3.0)
            if has_rlm:
                flags.append("RLM")

            # Корзина 3: SHARP_MONEY (занос денег даже при drift == 0%!)
            has_both_sharp = (
                an_diff is not None and dk_diff is not None
                and an_diff >= config.BOTH_SHARP_PP and dk_diff >= config.BOTH_SHARP_PP
            )
            has_an_sharp = an_diff is not None and an_diff >= config.SHARP_DIFF_PP
            has_dk_sharp = dk_diff is not None and dk_diff >= config.SHARP_DIFF_PP
            if has_both_sharp:
                flags.append("BOTH_SHARP")
                baskets.append("SHARP_MONEY")
            else:
                if has_an_sharp:
                    flags.append("AN_SHARP")
                if has_dk_sharp:
                    flags.append("DK_SHARP")
                if has_an_sharp or has_dk_sharp:
                    baskets.append("SHARP_MONEY")

            # Корзина 4: PUBLIC_TRAP (игра ПРОТИВ перегретой толпы на противоположной стороне)
            opp = _get_opposite(mkey, side)
            has_public_trap = False
            if opp is not None:
                opp_tkt_vals = [v for v in (opp["_an_tkt"], opp["_dk_tkt"]) if v is not None and v > 0.0]
                opp_diff_vals = [v for v in (opp["_an_diff"], opp["_dk_diff"]) if v is not None]
                opp_overloaded = bool(opp_tkt_vals and max(opp_tkt_vals) >= config.PUBLIC_TRAP_MIN_TKT)
                if opp_overloaded:
                    money_fading_crowd = bool(opp_diff_vals and min(opp_diff_vals) <= config.PUBLIC_TRAP_DIFF_PP)
                    book_resisting = (opp["_drift"] >= 1.5) or (runs >= 3 and opp["_drift"] >= 0.0 and drift_pct <= -1.0)
                    if money_fading_crowd or book_resisting:
                        has_public_trap = True
                        flags.append("PUBLIC_TRAP")
                        baskets.append("PUBLIC_TRAP")

            # Корзина 5: FAV_DRIFT_UP (v1.5: строго только ML и 1X2, убран шум с фор и тоталов!)
            has_fav_drift_up = False
            if opp is not None and mkey in ("ML", "1X2"):
                opp_open = opp["_pin_open"]
                opp_dr = opp["_drift"]
                opp_dr1h = opp["_drift_1h"]
                if config.FAV_OPEN_MIN_ODDS <= opp_open <= config.FAV_OPEN_MAX_ODDS:
                    if opp_dr >= config.FAV_DRIFT_UP_MIN_PCT or (opp_dr1h is not None and opp_dr1h >= config.FAV_DRIFT_UP_1H_PCT):
                        has_fav_drift_up = True
                        flags.append("FAV_DRIFT_UP")
                        baskets.append("FAV_DRIFT_UP")

            # Корзина 6: MKT_DISAGREE (расхождение рынков внутри матча)
            has_mkt_disagree = (mkey, side) in disagreements
            if has_mkt_disagree:
                flags.append("MKT_DISAGREE")
                baskets.append("MKT_DISAGREE")

            # Корзина 7: SHARP_CONSENSUS (подтверждение свежим независимым эталоном The Odds API)
            ext_fair = rec["_ext_fair"]
            ext_books = rec["_ext_books"]
            ext_ev_pct = rec["_ext_ev"]
            ext_status = rec["_ext_status"]
            ext_age_min = rec.get("_ext_age_min")
            # Защита v1.5.2: отсекаем ложный SHARP_CONSENSUS по устаревшему кэшу (когда Pinnacle уже ушёл вверх против нас!)
            ext_is_fresh = (ext_age_min is None) or (ext_age_min <= config.ODDS_API_MAX_AGE_SHARP_MIN)
            pin_not_against = (drift_pct <= 2.0) and (drift_1h_pct is None or drift_1h_pct <= 1.5)
            has_sharp_consensus = False
            if ext_books >= 1 and ext_ev_pct is not None and ext_is_fresh and pin_not_against:
                if (ext_ev_pct >= 0.5 and ext_status in ("SHARPER", "AGREE")) or (
                    ext_status == "SHARPER"
                    and ev_pct is not None and ev_pct >= -2.0
                    and (has_ev_plus or has_early_steam or has_confirmed_steam or has_public_trap or has_both_sharp)
                ):
                    has_sharp_consensus = True
                    flags.append("SHARP_CONSENSUS")
                    baskets.append("SHARP_CONSENSUS")

            # Независимые подтверждения (0..4 — исключает двойной счёт пересекающихся флагов!)
            p_price = 1 if (ev_pct is not None and ev_pct >= 1.5 and margin <= 5.5) else 0
            p_flow = 1 if (has_early_steam or has_confirmed_steam or has_fav_drift_up) else 0
            p_splits = 1 if (split_conf in ("HIGH", "MED") or has_rlm or has_public_trap) else 0
            p_cross = 1 if (has_mkt_disagree or has_both_sharp or has_sharp_consensus) else 0
            confirmations = p_price + p_flow + p_splits + p_cross

            # Data Quality Score (0..100)
            dq = 40
            if margin <= 3.5:
                dq += 20
            elif margin <= 5.0:
                dq += 12
            elif margin > 6.0:
                dq -= 8

            if runs >= 4:
                dq += 15
            elif runs >= 2:
                dq += 8

            if split_conf == "HIGH":
                dq += 15
            elif split_conf == "MED":
                dq += 8
            elif split_conf == "CONFLICT":
                dq -= 15

            if ext_books >= 2 and ext_status in ("SHARPER", "AGREE"):
                dq += 10
            elif ext_books == 1 and ext_status in ("SHARPER", "AGREE"):
                dq += 5
            elif ext_books >= 2 and ext_status == "DISAGREE":
                dq -= 10

            dq += confirmations * 5
            dq = max(0, min(100, dq))

            all_rows.append({
                "pinnacle_matchup_id": pe["matchup_id"],
                "fonbet_event_id": fe["event_id"],
                "sport": pe["sport"],
                "league": pe["league"],
                "kickoff_utc": pe["kickoff_utc"],
                "kickoff_msk2": ko_msk2,
                "match": match_name,
                "market": mkey,
                "side": side,
                "pin_open": round(rec["_pin_open"], 3),
                "pin_now": round(rec["_pin_now"], 3),
                "pin_drift_%": round(drift_pct, 2),
                "pin_drift_1h_%": round(drift_1h_pct, 2) if drift_1h_pct is not None else "",
                "pin_margin_%": round(margin, 2),
                "pin_fair": round(rec["_fair_odds"], 3),
                "fonbet_odds": round(rec["_f_odd"], 3),
                "ev_%": round(ev_pct, 2) if ev_pct is not None else "",
                "ext_fair": round(ext_fair, 3) if ext_fair is not None else "",
                "ext_books": ext_books if ext_books > 0 else "",
                "ext_ev_%": round(ext_ev_pct, 2) if ext_ev_pct is not None else "",
                "ext_status": ext_status,
                "an_tkt_%": f"{an_tkt:.0f}" if an_tkt is not None else "",
                "an_mny_%": f"{an_mny:.0f}" if an_mny is not None else "",
                "an_diff": f"{an_diff:+.0f}" if an_diff is not None else "",
                "dk_tkt_%": f"{dk_tkt:.0f}" if dk_tkt is not None else "",
                "dk_mny_%": f"{dk_mny:.0f}" if dk_mny is not None else "",
                "dk_diff": f"{dk_diff:+.0f}" if dk_diff is not None else "",
                "split_conf": split_conf,
                "baskets": " | ".join(baskets),
                "confirmations": confirmations,
                "data_quality": dq,
                "runs": runs,
                "signal": " | ".join(flags),
                "note": " | ".join(rec["_notes"]),
            })

    def _sort_key(r: dict):
        ev_val = r["ev_%"] if isinstance(r["ev_%"], (int, float)) else -5.0
        return (
            1 if r["note"] != "CHECK_MKT" else 0,
            r["confirmations"],
            1 if "EV+" in r["baskets"] else 0,
            r["data_quality"],
            ev_val,
            -r["pin_drift_%"],
        )

    all_rows.sort(key=_sort_key, reverse=True)

    # Строгие сигналы (signals_latest.csv + Telegram пуши/карточки)
    signals: List[dict] = []
    seen_sig_families = set()

    # Широкий радар для Ступени 1 AI (radar_latest.csv — включает биг-маркеты NBA/NHL/Топ-5/Теннис/КХЛ!)
    radar: List[dict] = []
    seen_radar_families = set()

    for r in all_rows:
        if r["note"] == "CHECK_MKT":
            continue
        fon_odd = float(r["fonbet_odds"])
        if fon_odd > config.MAX_ODDS or fon_odd < config.MIN_ODDS_EV_PLUS:
            continue
        margin_cap = config.MAX_PIN_MARGIN_ESPORTS if r["sport"] == "esports" else config.MAX_PIN_MARGIN
        if r["pin_margin_%"] > margin_cap:
            continue

        sig_txt = r["signal"]
        baskets_txt = r["baskets"]
        ev_val = r["ev_%"]
        ev_is_num = isinstance(ev_val, (int, float))

        # Гибкий порог v1.5: диапазон 1.35..1.59 допускается ТОЛЬКО для сильных чистых EV+ (>= +2.5%)
        is_low_odds = fon_odd < config.MIN_ODDS
        if is_low_odds:
            if not (ev_is_num and config.MIN_EV_LOW_ODDS_PCT <= float(ev_val) <= config.MAX_REALISTIC_EV_PCT):
                continue
            r_clean = dict(r)
            allowed_b = [b for b in baskets_txt.split(" | ") if b in ("EV+", "SHARP_CONSENSUS")]
            r_clean["baskets"] = " | ".join(allowed_b) if allowed_b else "EV+"
            fkey = _market_family_key(r_clean)
            if fkey not in seen_radar_families:
                seen_radar_families.add(fkey)
                radar.append(r_clean)
            if fkey not in seen_sig_families:
                seen_sig_families.add(fkey)
                signals.append(r_clean)
            continue

        # Отсекаем слабые одиночные EV+ без подтверждений (confs==0 и EV < +2.5% — по базе давали -28.8% ROI)
        is_weak_solo_ev = (
            baskets_txt == "EV+"
            and int(r["confirmations"]) == 0
            and ev_is_num
            and float(ev_val) < config.MIN_EV_SOLO_PCT
        )

        # 1) Попадание в радар (любая из 7 корзин при EV >= RADAR_MIN_EV (-3.5%) или OT_vs_REG)
        if baskets_txt and not is_weak_solo_ev and ((not ev_is_num) or float(ev_val) >= config.RADAR_MIN_EV):
            if not (baskets_txt == "SHARP_MONEY" and r["split_conf"] == "CONFLICT"):
                fkey = _market_family_key(r)
                if fkey not in seen_radar_families:
                    seen_radar_families.add(fkey)
                    radar.append(r)

        # 2) Попадание в строгие сигналы (Telegram)
        ev_ok_steam = (not ev_is_num) or (float(ev_val) >= config.STEAM_RLM_MIN_EV)
        ev_ok_both = (not ev_is_num) or (float(ev_val) >= config.BOTH_SHARP_MIN_EV)
        ev_ok_contrarian = (not ev_is_num) or (float(ev_val) >= config.CONTRARIAN_SIGNAL_MIN_EV)
        ev_ok_strict = ("EV+" in sig_txt) and (not is_weak_solo_ev)

        is_strict = (
            ev_ok_strict
            or (("EARLY_STEAM" in sig_txt or "CONFIRMED_STEAM" in sig_txt or "STEAM" in sig_txt or "RLM" in sig_txt) and ev_ok_steam)
            or ("BOTH_SHARP" in sig_txt and ev_ok_both)
            or ("SHARP_CONSENSUS" in baskets_txt and r["confirmations"] >= 2 and ev_ok_both)
            or (("PUBLIC_TRAP" in baskets_txt or "FAV_DRIFT_UP" in baskets_txt) and r["confirmations"] >= 2 and ev_ok_contrarian)
        )
        if is_strict:
            fkey = _market_family_key(r)
            if fkey not in seen_sig_families:
                seen_sig_families.add(fkey)
                signals.append(r)

    splits_compare = [
        r for r in all_rows
        if (r["an_tkt_%"] != "" or r["dk_tkt_%"] != "")
        and config.MIN_ODDS <= r["fonbet_odds"] <= config.MAX_ODDS
    ]
    return all_rows, signals, radar, splits_compare, matched_games


def _save_csv(path: str, rows: List[dict]):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    # Чистый utf-8 без BOM — убирает артефакт ï»¿sport в Excel/мобильных просмотрщиках
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def export_sport_slate(preset_key: str, out_dir: str) -> Tuple[Optional[str], int, str]:
    """
    Экспортирует из full_matched_latest.csv всю массу ('all' -> .zip) или
    полный срез по выбранному спорту/лиге ('tennis', 'soccer', 'nba', 'nhl', 'khl', 'esports', ...).
    Возвращает (path_to_file, row_count, human_label).
    """
    key = (preset_key or "all").strip().lower()
    full_csv = os.path.join(out_dir, "full_matched_latest.csv")
    if not os.path.exists(full_csv):
        return None, 0, key

    if key == "all":
        zip_path = os.path.join(out_dir, "full_matched_latest.zip")
        row_cnt = 0
        with open(full_csv, "r", encoding="utf-8", newline="") as f:
            row_cnt = max(0, sum(1 for _ in f) - 1)
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.write(full_csv, arcname="full_matched_latest.csv")
        return zip_path, row_cnt, "Вся масса (все виды спорта)"

    if key in SLATE_PRESETS:
        label, sp_filter, lg_keywords = SLATE_PRESETS[key]
    else:
        label, sp_filter, lg_keywords = f"Фильтр: {key}", None, (key,)

    filtered: List[dict] = []
    with open(full_csv, "r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            sp = (row.get("sport") or "").lower()
            lg = (row.get("league") or "").lower()
            if sp_filter and sp != sp_filter:
                continue
            if lg_keywords and not any(kw in lg or kw in sp for kw in lg_keywords):
                continue
            filtered.append(row)

    safe_key = re.sub(r"[^a-z0-9_]+", "_", key)
    dst_csv = os.path.join(out_dir, f"slate_{safe_key}_latest.csv")
    _save_csv(dst_csv, filtered)
    return dst_csv, len(filtered), label


def group_signals_by_match(signals: List[dict]) -> List[Tuple[dict, List[dict]]]:
    order: List[str] = []
    buckets: Dict[str, List[dict]] = {}
    for s in signals:
        mid = s.get("pinnacle_matchup_id")
        mname = s.get("match_name") or s.get("match") or ""
        mkey = f"id:{mid}" if mid else f"name:{mname}|{s.get('kickoff_utc', '')}"
        if mkey not in buckets:
            order.append(mkey)
            buckets[mkey] = []
        buckets[mkey].append(s)
    return [(buckets[k][0], buckets[k][1:]) for k in order]


def run_full_scan(db: IceEdgeDB, force_odds_api: bool = False) -> dict:
    """Выполняет полный скан. При 0 матчей НЕ перезаписывает прошлые сигналы и CSV!"""
    now_utc = dt.datetime.now(dt.timezone.utc)
    now_epoch = int(now_utc.timestamp())
    max_utc = now_utc + dt.timedelta(hours=config.HOURS_AHEAD)
    now_iso = now_utc.strftime("%Y-%m-%d %H:%M:%S")
    now_disp = config.format_display_time(now_utc)

    pin_events = fetch_pinnacle_all(now_utc, max_utc)
    clv_updated = db.update_clv_from_pinnacle(pin_events, now_utc)
    journal_clv_updated = db.update_journal_from_pinnacle(pin_events, now_utc, now_epoch)

    ext_events, odds_api_stats = odds_api.fetch_odds_api_consensus(
        db, pin_events, now_utc, now_epoch, force=force_odds_api
    )

    an_records = fetch_action_network_all(now_utc)
    dk_records = fetch_draftkings_all()
    fon_events = fetch_fonbet_all(now_utc, max_utc)

    cutoff = (now_utc - dt.timedelta(days=3)).strftime("%Y-%m-%d %H:%M")
    db.cleanup_old(cutoff, now_epoch)

    all_rows, signals, radar, splits_compare, matched_games = build_tables(
        pin_events, fon_events, an_records, dk_records, db, now_iso, now_epoch, ext_events=ext_events
    )

    if matched_games == 0:
        raise RuntimeError(
            f"Сшито 0 матчей (Pinnacle={len(pin_events)}, Фонбет={len(fon_events)}). "
            "Предыдущие сигналы и CSV сохранены."
        )

    stored_signals = db.replace_latest_signals(signals, now_iso)
    journal_logged = db.log_journal_entries(radar, now_iso, now_epoch)
    db.set_meta("last_scan_utc", now_iso)
    db.set_meta("last_scan_matched", str(matched_games))
    db.set_meta("last_radar_count", str(len(radar)))

    sig_latest = os.path.join(config.OUT_DIR, "signals_latest.csv")
    radar_latest = os.path.join(config.OUT_DIR, "radar_latest.csv")
    cmp_latest = os.path.join(config.OUT_DIR, "splits_compare_latest.csv")
    full_latest = os.path.join(config.OUT_DIR, "full_matched_latest.csv")
    _save_csv(sig_latest, signals)
    _save_csv(radar_latest, radar)
    _save_csv(cmp_latest, splits_compare)
    _save_csv(full_latest, all_rows)

    grouped_matches = group_signals_by_match(stored_signals)
    new_alerts = [
        {"primary": primary, "extras": extras}
        for primary, extras in grouped_matches
        if db.should_push_alert(primary, config.AUTO_PUSH_MIN_EV, now_iso)
    ]

    esports_matched = sum(1 for r in all_rows if r["sport"] == "esports")
    return {
        "scan_utc": now_iso,
        "scan_display": now_disp,
        "pinnacle_games": len(pin_events),
        "fonbet_games": len(fon_events),
        "an_games": len(an_records),
        "dk_games": len(dk_records),
        "odds_api_stats": odds_api_stats,
        "matched_games": matched_games,
        "total_markets": len(all_rows),
        "esports_markets": esports_matched,
        "signals_count": len(stored_signals),
        "radar_count": len(radar),
        "unique_matches_count": len(grouped_matches),
        "clv_updated": clv_updated,
        "journal_logged": journal_logged,
        "journal_clv_updated": journal_clv_updated,
        "signals": stored_signals,
        "radar": radar,
        "new_alerts": new_alerts,
        "signals_csv": sig_latest,
        "radar_csv": radar_latest,
        "splits_csv": cmp_latest,
    }
