#!/usr/bin/env python3
"""
NFL 2026 Passing / Rushing / Receiving Tracker
----------------------------------------------
Pulls every completed regular-season game from ESPN's public API, parses box scores and
play-by-play text, computes player / game / contextual metrics, and writes:
  * data/parsed/<game_id>.json     (per-game cache, so each run only fetches new games)
  * output/nfl_tracker.xlsx        (full workbook) + output/*.csv
  * Google Sheet (if gws is authenticated; id from --sheet-id, data/config.json, or Drive lookup by title)

Run:  python3 nfl_tracker/tracker.py [--no-sheets] [--sheet-id ID]
"""
import argparse, json, os, re, sys, time, subprocess, datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests

ROOT = Path(__file__).resolve().parent
# League profile: the same script serves the NFL (default) and FBS college football (TRACKER_LEAGUE=cfb).
LEAGUE = os.environ.get("TRACKER_LEAGUE", "nfl").lower()
PROFILES = {
    "nfl": dict(label="NFL", espn="https://site.api.espn.com/apis/site/v2/sports/football/nfl", season_year=2026, weeks=range(1, 19),
                title="NFL 2026 Passing, Rushing & Receiving Tracker", sb_params={"limit": 100}, tracked_conf=None, subdir="", min_team_games=6,
                post_weeks=(1, 2, 3, 4), post_offset=18),     # playoffs: ESPN postseason weeks 1-4 (wild card .. Super Bowl) are logged as weeks 19-22
    # FBS scoreboard (groups=80). FBS conference ids: 1 ACC, 4 Big 12, 5 Big Ten, 8 SEC, 9 Pac-12, 12 C-USA, 15 MAC, 17 Mountain West, 18 Independents, 37 Sun Belt, 151 AAC.
    "cfb": dict(label="College Football", espn="https://site.api.espn.com/apis/site/v2/sports/football/college-football", season_year=2026, weeks=range(1, 16),
                title="College Football 2026 Passing, Rushing & Receiving Tracker", sb_params={"groups": "80", "limit": 300},
                tracked_conf={"1", "4", "5", "8", "9", "12", "15", "17", "18", "37", "151"}, subdir="cfb", min_team_games=6,
                post_weeks=(1,), post_offset=15),             # bowls and the playoff are all ESPN postseason week 1, logged as week 16
}
PROF = PROFILES[LEAGUE]
DATA = ROOT / PROF["subdir"] / "data" if PROF["subdir"] else ROOT / "data"
OUT = ROOT / PROF["subdir"] / "output" if PROF["subdir"] else ROOT / "output"
PARSED = DATA / "parsed"
for p in (DATA, PARSED, OUT): p.mkdir(parents=True, exist_ok=True)
CONFIG = DATA / "config.json"
TRACKED_F = DATA / "tracked_teams.json"
TRACKED = set(json.loads(TRACKED_F.read_text())) if TRACKED_F.exists() else set()   # FBS team abbreviations (college only)

SEASON_YEAR = PROF["season_year"]
SEASON_TYPE = 2
WEEKS = PROF["weeks"]
TZ = ZoneInfo("America/Chicago")
ESPN = PROF["espn"]
HDRS = {"User-Agent": "Mozilla/5.0 (compatible; gridiron-tracker/1.0)"}
SHEET_TITLE = PROF["title"]
XLSX = f"{LEAGUE}_tracker.xlsx"


def is_tracked_event(e):
    """College: keep games where at least one team is FBS (and remember those teams)."""
    if not PROF["tracked_conf"]: return True
    hit = False
    for c in e["competitions"][0]["competitors"]:
        if str(c["team"].get("conferenceId")) in PROF["tracked_conf"]:
            hit = True; TRACKED.add(c["team"]["abbreviation"])
    return hit


def save_tracked():
    if PROF["tracked_conf"]: TRACKED_F.write_text(json.dumps(sorted(TRACKED)))


CFB_FORMATION_RE = re.compile(r"^(?:(?:No Huddle|Shotgun|Under Center|Pistol|Wildcat|Hurry Up|Heavy|Jumbo|Empty)(?:-(?:No Huddle|Shotgun|Under Center|Pistol|Wildcat|Hurry Up|Heavy|Jumbo|Empty))*\s+)+")
CFB_RUSH_DIR = {"left": "left end", "middle": "up the middle", "right": "right end"}


def normalize_cfb_text(txt):
    """Rewrite ESPN college play text into the NFL phrasing the parser understands."""
    t = re.sub(r"#\d+\s+", "", txt)                                   # jersey numbers
    t = re.sub(r"^\(\d+:\d+\)\s*", "", t)                           # clock
    t = CFB_FORMATION_RE.sub("", t)                                    # formation words
    t = t.replace("pass complete ", "pass ")
    t = re.sub(r" for (\d+) yards? loss", r" for a loss of \1 yards", t)
    t = re.sub(r" for loss of (\d+) yards?", r" for a loss of \1 yards", t)
    t = re.sub(r" for (\d+) yards? gain", r" for \1 yards", t)
    t = re.sub(r" rush (left|middle|right) ", lambda m: f" {CFB_RUSH_DIR[m.group(1)]} ", t)
    t = re.sub(r" rush for ", " up the middle for ", t)
    return t
UPCOMING = []  # (week, scoreboard event) for non-final games in the next 8 days, filled by discover_games()

# ----------------------------------------------------------------------------- fetch

def get_json(url, params=None, tries=3):
    for i in range(tries):
        try:
            r = requests.get(url, params=params, headers=HDRS, timeout=30)
            if r.status_code == 200: return r.json()
        except requests.RequestException:
            pass
        time.sleep(1.5 * (i + 1))
    return None


def discover_games():
    """Return {game_id: week}. Weeks that are entirely final and in the past are cached."""
    cache_f = DATA / "week_cache.json"
    cache = json.loads(cache_f.read_text()) if cache_f.exists() else {}
    now = dt.datetime.now(dt.timezone.utc)
    out = {}
    UPCOMING.clear()
    # regular season (ESPN season type 2) first, then the postseason (type 3). Before this the postseason was never scanned,
    # so bowl games and playoff games never showed up as upcoming or final.
    scans = [(w, SEASON_TYPE, w, str(w)) for w in WEEKS] + [(PROF["post_offset"] + pw, 3, pw, f"post{pw}") for pw in PROF["post_weeks"]]
    for w, stype, espn_week, ckey in scans:
        if ckey in cache:
            out.update({g: w for g in cache[ckey]}); continue
        js = get_json(f"{ESPN}/scoreboard", {"dates": SEASON_YEAR, "seasontype": stype, "week": espn_week, **PROF["sb_params"]})
        if not js: continue
        evs = [e for e in js.get("events", []) if is_tracked_event(e)
               and not any(c["team"].get("abbreviation") in (None, "", "TBD") for c in e["competitions"][0]["competitors"])]   # undecided playoff slots
        finals, all_done = [], bool(evs)
        for e in evs:
            st = e["status"]["type"]["name"]
            if st == "STATUS_FINAL": finals.append(e["id"])
            else:
                all_done = False
                kd = dt.datetime.fromisoformat(e["date"].replace("Z", "+00:00"))
                if -0.5 <= (kd - now).total_seconds() / 86400 <= 8: UPCOMING.append((w, e))
        out.update({g: w for g in finals})
        last = max((dt.datetime.fromisoformat(e["date"].replace("Z", "+00:00")) for e in evs), default=now)
        if all_done and (now - last).days >= 2:
            cache[ckey] = finals
        if not evs and w > 1:  # schedule not published beyond here
            pass
        time.sleep(0.2)
    cache_f.write_text(json.dumps(cache))
    return out

# ----------------------------------------------------------------------------- parse helpers

def to_int(x):
    try: return int(float(x))
    except Exception: return 0

def split_slash(s):
    try:
        a, b = str(s).replace("-", "/").split("/"); return int(a), int(b)
    except Exception: return 0, 0


def name_keys(display):
    """Possible play-by-play abbreviations for a display name, longest first."""
    parts = display.replace("  ", " ").strip().split(" ")
    if len(parts) < 2: return [display]
    first, rest = parts[0], parts[1:]
    stripped = [p for p in rest if p.rstrip('.').lower() not in ("jr", "sr", "ii", "iii", "iv", "v")]
    lasts = {' '.join(rest), rest[0]}
    if stripped: lasts.add(' '.join(stripped)); lasts.add(stripped[-1])
    keys = set()
    for ini in {first[0], first[:2], first[:3]}:                 # J.Love, Mi.Wilson, Jah.Williams (ESPN disambiguation)
        for l in lasts: keys.add(f"{ini}.{l}")
    return sorted(keys, key=len, reverse=True)


YDS_RE = re.compile(r" for (?:(-?\d+) yards?|(no gain)|a loss of (\d+) yards?)")
PREFIX_RE = re.compile(r"^\s*(?:\([^)]*\)\s*)?(?:[A-Z][\w.'\-]+(?: [A-Z][\w.'\-]+)? reported in as eligible\.\s*)*(?:\([^)]*\)\s*)?")


def text_yards(body, default):
    m = YDS_RE.search(body)
    if not m: return default
    if m.group(1) is not None: return int(m.group(1))
    if m.group(2): return 0
    return -int(m.group(3))


PASS_RE = re.compile(r"pass (?P<inc>incomplete )?(?:(?P<depth>short|deep) )?(?:(?P<dir>left|right|middle) )?(?:to|intended for) ")
RUSH_DIRS = ["left end", "left tackle", "left guard", "up the middle", "right guard", "right tackle", "right end"]


def match_key(text, pos, keys):
    for k in keys:
        if text.startswith(k, pos): return k
    return None


def parse_game(js, week):
    hdr = js["header"]; comp = hdr["competitions"][0]
    gid = hdr["id"]
    gdate = dt.datetime.fromisoformat(comp["date"].replace("Z", "+00:00")).astimezone(ZoneInfo("America/New_York"))
    teams = {}
    for c in comp["competitors"]:
        teams[c["homeAway"]] = dict(id=c["team"]["id"], abbr=c["team"]["abbreviation"], name=c["team"]["displayName"], score=to_int(c.get("score")))
    home, away = teams["home"], teams["away"]
    ot = 0
    for c in comp["competitors"]:
        ls = c.get("linescores") or []
        if ls: ot = max(ot, len(ls) - 4)
    gi = js.get("gameInfo", {}); venue = gi.get("venue", {}) or {}; weather = gi.get("weather") or {}
    team_stats = {}
    for t in js["boxscore"].get("teams", []):
        st = {s["name"]: s["displayValue"] for s in t.get("statistics", [])}
        team_stats[t["team"]["abbreviation"]] = dict(total_yds=to_int(st.get("totalYards")), pass_yds=to_int(st.get("netPassingYards")),
                                                   rush_yds=to_int(st.get("rushingYards")), plays=to_int(st.get("totalOffensivePlays")),
                                                   pass_att=split_slash(st.get("completionAttempts", "0/0"))[1], rush_att=to_int(st.get("rushingAttempts")),
                                                   turnovers=to_int(st.get("turnovers")), top=st.get("possessionTime", ""))
    game = dict(game_id=gid, week=week, date=gdate.date().isoformat(), kickoff_et=gdate.strftime("%a %H:%M"), home=home["abbr"], away=away["abbr"],
                home_name=home["name"], away_name=away["name"], home_score=home["score"], away_score=away["score"],
                total=home["score"] + away["score"], margin=home["score"] - away["score"], overtime=ot,
                winner=home["abbr"] if home["score"] > away["score"] else (away["abbr"] if away["score"] > home["score"] else "TIE"),
                venue=venue.get("fullName", ""), indoor=bool(venue.get("indoor", False)), neutral=bool(comp.get("neutralSite", False)),
                weather=f"{weather.get('displayValue', '')} {weather.get('temperature', '')}".strip(), team_stats=team_stats)

    # ---- box score rows (one per player-game, merged across categories)
    rows = {}
    roster = {}  # team abbr -> {display name: id}
    team_by_id = {home["id"]: (home, away, "Home"), away["id"]: (away, home, "Away")}
    for tp in js["boxscore"].get("players", []):
        me, opp, ha = team_by_id[tp["team"]["id"]]
        roster.setdefault(me["abbr"], {})
        for st in tp.get("statistics", []):
            cat = st["name"]
            if cat not in ("passing", "rushing", "receiving", "fumbles"): continue
            keys = st["keys"]
            for a in st.get("athletes", []):
                ath = a["athlete"]; sv = dict(zip(keys, a.get("stats") or []))
                roster[me["abbr"]][ath["displayName"]] = ath["id"]
                r = rows.setdefault(ath["id"], dict(game_id=gid, week=week, date=game["date"], player_id=ath["id"], player=ath["displayName"],
                                                    position=(ath.get("position") or {}).get("abbreviation", ""), team=me["abbr"], opponent=opp["abbr"],
                                                    home_away=ha, team_score=me["score"], opp_score=opp["score"], win=me["score"] > opp["score"],
                                                    margin=me["score"] - opp["score"], overtime=ot,
                                                    pass_cmp=0, pass_att=0, pass_yds=0, pass_td=0, pass_int=0, sacks=0, sack_yds=0, qbr=np.nan, rtg=np.nan,
                                                    rush_att=0, rush_yds=0, rush_td=0, rush_long=0,
                                                    rec=0, tgt=0, rec_yds=0, rec_td=0, rec_long=0, fum=0, fum_lost=0))
                if cat == "passing":
                    r["pass_cmp"], r["pass_att"] = split_slash(sv.get("completions/passingAttempts", "0/0"))
                    r["pass_yds"] = to_int(sv.get("passingYards")); r["pass_td"] = to_int(sv.get("passingTouchdowns")); r["pass_int"] = to_int(sv.get("interceptions"))
                    r["sacks"], r["sack_yds"] = split_slash(sv.get("sacks-sackYardsLost", "0-0"))
                    try: r["qbr"] = float(sv.get("adjQBR")); r["rtg"] = float(sv.get("QBRating"))
                    except Exception: pass
                elif cat == "rushing":
                    r["rush_att"] = to_int(sv.get("rushingAttempts")); r["rush_yds"] = to_int(sv.get("rushingYards"))
                    r["rush_td"] = to_int(sv.get("rushingTouchdowns")); r["rush_long"] = to_int(sv.get("longRushing"))
                elif cat == "receiving":
                    r["rec"] = to_int(sv.get("receptions")); r["rec_yds"] = to_int(sv.get("receivingYards")); r["rec_td"] = to_int(sv.get("receivingTouchdowns"))
                    r["rec_long"] = to_int(sv.get("longReception")); r["tgt"] = to_int(sv.get("receivingTargets"))
                elif cat == "fumbles":
                    r["fum"] = to_int(sv.get("fumbles")); r["fum_lost"] = to_int(sv.get("fumblesLost"))
    players = list(rows.values())
    for r in players:
        r["scrimmage_yds"] = r["rush_yds"] + r["rec_yds"]
        r["touches"] = r["rush_att"] + r["rec"]

    # ---- play-by-play: QB->receiver targets and rush directions
    id_by_team = {home["id"]: home["abbr"], away["id"]: away["abbr"]}
    keymap = {}  # team -> list of (key, player_id, name)
    for tm, ros in roster.items():
        lst = []
        for nm, pid in ros.items():
            for k in name_keys(nm): lst.append((k, pid, nm))
        keymap[tm] = sorted(lst, key=lambda x: len(x[0]), reverse=True)
    targets, rushes = [], []
    for drive in (js.get("drives", {}) or {}).get("previous", []):
        for pl in drive.get("plays", []):
            txt = pl.get("text", "") or ""
            if LEAGUE == "cfb": txt = normalize_cfb_text(txt)
            ptype = (pl.get("type") or {}).get("text", "")
            if "No Play" in txt or ptype in ("Penalty", "Timeout", "Official Timeout", "Kickoff", "Punt", "End Period", "End of Half", "End of Game", "Two-minute warning"):
                continue
            off = id_by_team.get(((pl.get("start") or {}).get("team") or {}).get("id"))
            if not off: continue
            km = keymap.get(off, []); keys = [k for k, _, _ in km]; who = {k: (pid, nm) for k, pid, nm in km}
            body = PREFIX_RE.sub("", txt)  # strip "(Shotgun) " and "X reported in as eligible."
            yards = text_yards(body, to_int(pl.get("statYardage", 0)))
            m = PASS_RE.search(body)
            if m:
                qb_key = match_key(body, 0, keys)
                rc_key = match_key(body, m.end(), keys)
                if rc_key:
                    complete = not m.group("inc") and "INTERCEPTED" not in body
                    targets.append(dict(game_id=gid, week=week, team=off, qb_id=who[qb_key][0] if qb_key else "", qb=who[qb_key][1] if qb_key else "",
                                        rcv_id=who[rc_key][0], rcv=who[rc_key][1],
                                        complete=complete, yards=yards if complete else 0, td="TOUCHDOWN" in body and complete,
                                        intercepted="INTERCEPTED" in body, depth=m.group("depth") or "", direction=m.group("dir") or "",
                                        yac=to_int(pl.get("yardsAfterCatch", 0)) if complete else 0,
                                        quarter=(pl.get("period") or {}).get("number", 0), down=(pl.get("start") or {}).get("down", 0)))
                continue
            if " pass" in body or "sacked" in body or "kneels" in body or "spiked" in body:
                continue
            rk = match_key(body, 0, keys)
            if rk and ptype not in ("Kickoff", "Punt", "Field Goal Good", "Field Goal Missed", "Blocked Field Goal", "Blocked Punt"):
                rest = body[len(rk):]
                mdir = re.match(r"\s+(?:scrambles\s+)?(" + "|".join(RUSH_DIRS) + ")", rest)
                if mdir or ptype in ("Rush", "Rushing Touchdown"):
                    rushes.append(dict(game_id=gid, week=week, team=off, rusher_id=who[rk][0], rusher=who[rk][1], yards=yards,
                                       direction=mdir.group(1) if mdir else "unspecified", scramble="scrambles" in rest[:12],
                                       td="TOUCHDOWN" in body, quarter=(pl.get("period") or {}).get("number", 0)))
    return dict(game=game, players=players, targets=targets, rushes=rushes)


RAW = DATA / "raw"; RAW.mkdir(exist_ok=True)


def load_or_fetch_game(gid, week, reparse=False):
    f = PARSED / f"{gid}.json"
    if f.exists() and not reparse: return json.loads(f.read_text())
    import gzip
    rawf = RAW / f"{gid}.json.gz"
    js = None
    if rawf.exists():
        try: js = json.loads(gzip.decompress(rawf.read_bytes()))
        except Exception: js = None
    if js is None:
        js = get_json(f"{ESPN}/summary", {"event": gid})
        if js and "boxscore" in js:
            rawf.write_bytes(gzip.compress(json.dumps(js).encode()))
            time.sleep(0.4)
    if not js or "boxscore" not in js:
        print(f"  ! could not fetch {gid}", file=sys.stderr); return None
    try:
        parsed = parse_game(js, week)
    except Exception as ex:
        print(f"  ! parse error {gid}: {ex}", file=sys.stderr); return None
    if not parsed["players"]: return None
    f.write_text(json.dumps(parsed))
    return parsed

# ----------------------------------------------------------------------------- metrics

HIGHLIGHT_MIN = 80.0  # rows at or above this consistency score are highlighted on the Passing/Rushing/Receiving/Combo tabs
UPCOMING_MIN = 78.0   # Upcoming Players lists every (player, category) score at or above this; teams with none get a "No valid players" line
UPCOMING_PLAYER_HEADER = ["Game", "Team", "Player", "Pos", "Category", "GP", "Data Note", "Yds/G", "Att or Tgt/G", "Consistency Score", "Yds Std", "% Within ±25%", "P10", "P90",
                          "Realistic Floor", "Realistic Ceiling", "Factor Adj", "Floor (min)", "Ceiling (max)", "Last 3 Avg", "Boosts", "Risks", "Notes"]
UPCOMING_CATS = ("Passing", "Rushing", "Receiving", "Combo")

# ----------------------------------------------------------------------------- key-player data windows
# When a team loses a major starter for more than a one-off game, its team and player stats are rebuilt from only the games
# played WITHOUT him; when he returns, from only the games WITH him. Key players = leading passer, leading rusher and leading
# receiver (season totals). A multi-game absence = IR / suspension / PUP / traded or released, or Out/Doubtful now having
# already missed the last game (i.e. two straight), or any streak of ABSENCE_STREAK straight missed games.
ABSENCE_STREAK = 2
LONG_TERM = ("Injured Reserve", "Suspension", "Suspended", "Physically Unable", "Out for Season", "Out For Season", "Out Indefinitely")
LOW_SAMPLE_GAMES = 3          # fewer games than this in the window => LOW SAMPLE flag, no green highlight
WINDOWS = {}                  # team -> dict(game_ids, total, used, low_sample, fallback, note, absent, returned)
KEY_PLAYERS = {}              # team -> [(player_id, name, role)]


def key_players_for(pg):
    out = {}
    for team, g in pg.groupby("team"):
        tot = g.groupby("player_id")[["pass_att", "rush_att", "tgt"]].sum()
        names = g.drop_duplicates("player_id").set_index("player_id")["player"].to_dict()
        kp = []
        for col, role in (("pass_att", "QB"), ("rush_att", "RB"), ("tgt", "WR")):
            if len(tot) and tot[col].max() > 0:
                pid = tot[col].idxmax()
                if pid not in [k[0] for k in kp]: kp.append((pid, names.get(pid, pid), role))
        out[team] = kp
    return out


def compute_windows(games, pg, injuries):
    """Fill WINDOWS / KEY_PLAYERS. injuries: {team: [dict(id, name, status, pos, why)]} from the upcoming-slate summaries."""
    WINDOWS.clear(); KEY_PLAYERS.clear()
    if not len(games) or not len(pg): return
    gs = games.sort_values(["date", "game_id"])
    team_games = {}
    for r in gs.itertuples():
        team_games.setdefault(r.home, []).append(r.game_id); team_games.setdefault(r.away, []).append(r.game_id)
    played_by = pg.groupby(["team", "player_id"])["game_id"].agg(set).to_dict()
    last_team = pg.sort_values("date").groupby("player_id")["team"].last().to_dict()
    KEY_PLAYERS.update(key_players_for(pg))
    for team, kps in KEY_PLAYERS.items():
        gids = team_games.get(team, []); n = len(gids)
        if not n: continue
        inj = {i["id"]: i for i in injuries.get(team, [])}
        wins = []
        for pid, name, role in kps:
            pl = played_by.get((team, pid), set()); flags = [g in pl for g in gids]
            s = 0
            for f in reversed(flags):
                if f: break
                s += 1
            st = (inj.get(pid) or {}).get("status", ""); why = (inj.get(pid) or {}).get("why", "")
            departed = last_team.get(pid, team) != team
            long_term = departed or any(st.startswith(x) for x in LONG_TERM)
            out_now = any(st.startswith(x) for x in ABSENT)
            label = f"{role} {name}"
            if long_term or (out_now and s >= ABSENCE_STREAK - 1) or s >= ABSENCE_STREAK:
                reason = "no longer with team" if departed else (f"{st}" + (f" — {why}" if why else "") if st else f"missed last {s} game(s)")
                wins.append(dict(ids={g for g, f in zip(gids, flags) if not f}, kind="absent", text=f"without {label} ({reason})", name=name))
            else:
                drop, run = set(), []
                for g, f in zip(gids, flags):
                    if not f: run.append(g)
                    else:
                        if len(run) >= ABSENCE_STREAK: drop |= set(run)
                        run = []
                if drop:
                    wins.append(dict(ids=set(gids) - drop, kind="returned", text=f"with {label} back (dropping the {len(drop)} game(s) he missed)", name=name))
        if not wins: continue
        inter = set(gids)
        for w in wins: inter &= w["ids"]
        if not inter:
            ab = [w for w in wins if w["kind"] == "absent"]
            if ab:
                inter = set(gids)
                for w in ab: inter &= w["ids"]
        fallback = not inter
        used = n if fallback else len(inter)
        desc = "; ".join(w["text"] for w in wins)
        if fallback:
            note = f"{team}: {desc} — 0 games in that state yet; showing full-season data ({n} games) until the first one"
        else:
            note = f"{team}: STATS RESET — using {used} of {n} games ({desc})" + ("; LOW SAMPLE" if used < LOW_SAMPLE_GAMES else "")
        WINDOWS[team] = dict(game_ids=set(gids) if fallback else inter, total=n, used=used, low_sample=(not fallback) and used < LOW_SAMPLE_GAMES, fallback=fallback,
                             note=note, absent=[w["name"] for w in wins if w["kind"] == "absent"], returned=[w["name"] for w in wins if w["kind"] == "returned"])
        print(f"  key-player window: {note}")


def in_window(df):
    """Keep only rows inside each team's active data window (teams without a reset keep every game)."""
    if not WINDOWS or not len(df) or "team" not in df or "game_id" not in df: return df
    keep = [(t not in WINDOWS) or (g in WINDOWS[t]["game_ids"]) for t, g in zip(df.team, df.game_id)]
    return df[keep]


def team_note(team): return WINDOWS[team]["note"] if team in WINDOWS else ""
def team_games_used(team, default): return WINDOWS[team]["used"] if team in WINDOWS else default


def cblock(s):
    s = pd.Series(s).dropna().astype(float); n = len(s)
    mean = s.mean() if n else np.nan; sd = s.std(ddof=1) if n > 1 else 0.0
    cv = sd / mean if n and mean > 0 else np.nan   # negative/zero averages (e.g. QB rush yards) have no meaningful consistency
    within = ((s - mean).abs() <= 0.25 * mean).mean() * 100 if n and mean > 0 else np.nan
    return dict(mean=round(mean, 1) if n else np.nan, median=s.median() if n else np.nan, std=round(sd, 1), cv=round(cv, 3) if cv == cv else np.nan,
                score=round(max(0, 100 - 100 * cv), 1) if cv == cv else np.nan, min=s.min() if n else np.nan, max=s.max() if n else np.nan,
                p25=round(np.percentile(s, 25), 1) if n else np.nan, p75=round(np.percentile(s, 75), 1) if n else np.nan,
                p10=round(np.percentile(s, 10), 1) if n else np.nan, p90=round(np.percentile(s, 90), 1) if n else np.nan,
                within=round(within, 0) if within == within else np.nan)


def r1(x): return round(x, 1) if x == x else np.nan


def build_tables(games, pg, tg_, rs):
    games = games.sort_values(["date", "game_id"]).reset_index(drop=True)
    name_of = pg.drop_duplicates("player_id").set_index("player_id")["player"].to_dict()
    team_of = pg.sort_values("date").groupby("player_id")["team"].last().to_dict()
    pos_of = pg.sort_values("date").groupby("player_id")["position"].last().to_dict()
    # ESPN NFL box scores omit positions; infer a role from usage when blank
    use = pg.groupby("player_id").agg(pa=("pass_att", "sum"), ra=("rush_att", "sum"), tg=("tgt", "sum"))
    for pid, u in use.iterrows():
        if not pos_of.get(pid):
            pos_of[pid] = "QB" if u.pa >= 5 else ("RB" if u.ra > u.tg else ("WR/TE" if u.tg > 0 else "RB" if u.ra > 0 else ""))
    pg["position"] = pg.player_id.map(pos_of)
    # combo stat: passing + rushing yards for QBs, rushing + receiving yards for everyone else
    # (QB = inferred QB who throws more passes than he is targeted, so a trick-play passer stays Rush+Rec)
    combo_qb = {pid: bool(pos_of.get(pid) == "QB" and u.pa > u.tg) for pid, u in use.iterrows()}
    isqb = pg.player_id.map(combo_qb).fillna(False).astype(bool)
    pg["combo_type"] = np.where(isqb, "Pass+Rush", "Rush+Rec")
    pg["combo_yds"] = np.where(isqb, pg.pass_yds + pg.rush_yds, pg.rush_yds + pg.rec_yds)
    pg["combo_use"] = np.where(isqb, pg.pass_att + pg.rush_att, pg.rush_att + pg.tgt)

    # team-game context: rest days, short week
    tg = pd.concat([games[["game_id", "week", "date", "home"]].rename(columns={"home": "team"}),
                    games[["game_id", "week", "date", "away"]].rename(columns={"away": "team"})])
    tg["date_dt"] = pd.to_datetime(tg["date"]); tg = tg.sort_values(["team", "date_dt"])
    tg["rest_days"] = tg.groupby("team")["date_dt"].diff().dt.days.fillna(7).astype(int)
    tg["rest_bucket"] = np.where(tg.rest_days <= 5, "Short week (≤5 days)", np.where(tg.rest_days >= 9, "Long rest (9+ / bye)", "Normal (6-8 days)"))
    tg["team_game_no"] = tg.groupby("team").cumcount() + 1
    pg = pg.merge(tg[["game_id", "team", "rest_days", "rest_bucket", "team_game_no"]], on=["game_id", "team"], how="left")
    gmeta = games.set_index("game_id")
    pg["indoor"] = pg.game_id.map(gmeta["indoor"]); pg["weather"] = pg.game_id.map(gmeta["weather"])
    pg["game_script"] = np.where(pg.margin.abs() <= 7, "One score (≤7)", np.where(pg.margin.abs() >= 17, "Blowout (17+)", "Two score (8-16)"))
    # team pass attempts for target share
    tpa = pg.groupby(["game_id", "team"])["pass_att"].sum().rename("team_pass_att").reset_index()
    tra = pg.groupby(["game_id", "team"])["rush_att"].sum().rename("team_rush_att").reset_index()
    pg = pg.merge(tpa, on=["game_id", "team"]).merge(tra, on=["game_id", "team"])
    pg["target_share"] = np.where(pg.team_pass_att > 0, pg.tgt / pg.team_pass_att * 100, np.nan).round(1)
    pg["carry_share"] = np.where(pg.team_rush_att > 0, pg.rush_att / pg.team_rush_att * 100, np.nan).round(1)
    pg["ypc"] = np.where(pg.rush_att > 0, pg.rush_yds / pg.rush_att, np.nan).round(1)
    pg["ypt"] = np.where(pg.tgt > 0, pg.rec_yds / pg.tgt, np.nan).round(1)
    pg["ypa"] = np.where(pg.pass_att > 0, pg.pass_yds / pg.pass_att, np.nan).round(1)
    pg["cmp_pct"] = np.where(pg.pass_att > 0, pg.pass_cmp / pg.pass_att * 100, np.nan).round(1)
    # primary QB per team-game (most attempts)
    qb = pg[pg.pass_att > 0].sort_values("pass_att", ascending=False).drop_duplicates(["game_id", "team"]).set_index(["game_id", "team"])["player"]
    pg["primary_qb"] = [qb.get((g, t), "") for g, t in zip(pg.game_id, pg.team)]
    qb_id = pg[pg.pass_att > 0].sort_values("pass_att", ascending=False).drop_duplicates(["game_id", "team"]).set_index(["game_id", "team"])["player_id"]
    if len(tg_):
        blank = tg_.qb_id.astype(str) == ""
        tg_.loc[blank, "qb_id"] = [qb_id.get((g, t), "") for g, t in zip(tg_.loc[blank, "game_id"], tg_.loc[blank, "team"])]
        tg_ = tg_[tg_.qb_id.astype(str) != ""]
    # key-player windows: player/team tabs use only each team's active window; the game log keeps every game
    pg_full = pg.copy()
    pg = in_window(pg); tg_ = in_window(tg_); rs = in_window(rs)
    def team_games_n(team): return team_games_used(team, int((tg.team == team).sum()))

    def common_ctx(g, ycol):
        by_opp = g.groupby("opponent")[ycol].mean()
        return {"Best Opp": f"{by_opp.idxmax()} ({by_opp.max():.0f})" if len(by_opp) else "", "Worst Opp": f"{by_opp.idxmin()} ({by_opp.min():.0f})" if len(by_opp) else "",
                "Home Avg": r1(g[g.home_away == "Home"][ycol].mean()), "Away Avg": r1(g[g.home_away == "Away"][ycol].mean()),
                "Win Avg": r1(g[g.win][ycol].mean()), "Loss Avg": r1(g[~g.win][ycol].mean()),
                "Short Week Avg": r1(g[g.rest_days <= 5][ycol].mean()), "Indoor Avg": r1(g[g.indoor][ycol].mean()), "Outdoor Avg": r1(g[~g.indoor][ycol].mean()),
                "Trend (yds/game slope)": round(np.polyfit(np.arange(len(g)), g[ycol].values, 1)[0], 1) if len(g) >= 3 else np.nan}

    def cons_cols(c, label):
        return {f"{label}/G": c["mean"], f"{label} Median": c["median"], f"{label} Std": c["std"], f"{label} CV": c["cv"], "Consistency Score (0-100)": c["score"],
                "% Games Within ±25% of Avg": c["within"], "Floor (min)": c["min"], "Ceiling (max)": c["max"], "P10": c["p10"], "P25": c["p25"], "P75": c["p75"], "P90": c["p90"]}

    # ---------------- Passing
    prow = []
    for pid, g in pg[pg.pass_att > 0].groupby("player_id"):
        g = g.sort_values(["date", "game_id"])
        if g.pass_att.sum() < 10: continue
        c = cblock(g.pass_yds); last3 = g.tail(3)
        tt = tg_[tg_.qb_id == pid]
        top = ""
        if len(tt):
            vc = tt.groupby("rcv_id").agg(t=("yards", "size"), y=("yards", "sum")).sort_values("y", ascending=False).head(3)
            top = "; ".join(f"{name_of.get(i, i)} ({int(r.t)} tgt, {int(r.y)} yds)" for i, r in vc.iterrows())
        d = {"Player": name_of[pid], "Team": team_of[pid], "GP": len(g), "Team Games": team_games_n(team_of[pid]), "Data Note": team_note(team_of[pid]),
             **cons_cols(c, "Pass Yds"), "Last 3 Avg": r1(last3.pass_yds.mean()), "Total Pass Yds": int(g.pass_yds.sum()),
             "Cmp": int(g.pass_cmp.sum()), "Att": int(g.pass_att.sum()), "Cmp%": r1(g.pass_cmp.sum() / g.pass_att.sum() * 100), "Att/G": r1(g.pass_att.mean()),
             "Y/A": r1(g.pass_yds.sum() / g.pass_att.sum()), "TD": int(g.pass_td.sum()), "INT": int(g.pass_int.sum()), "Sacks": int(g.sacks.sum()),
             "Avg Rating": r1(g.rtg.mean()), "Avg QBR": r1(g.qbr.mean()), "Rush Yds/G": r1(g.rush_yds.mean()),
             "Deep Ball Yds (PBP)": int(tt[tt.depth == "deep"].yards.sum()) if len(tt) else 0, "Deep Att (PBP)": int((tt.depth == "deep").sum()) if len(tt) else 0,
             "Top Targets": top, **common_ctx(g, "pass_yds"), "Game Yards (chronological)": ", ".join(f"W{w}:{int(y)}" for w, y in zip(g.week, g.pass_yds)), "player_id": pid}
        prow.append(d)
    passing = pd.DataFrame(prow).sort_values("Pass Yds/G", ascending=False).reset_index(drop=True) if prow else pd.DataFrame()

    # ---------------- Rushing
    rrow = []
    for pid, g in pg[pg.rush_att > 0].groupby("player_id"):
        g = g.sort_values(["date", "game_id"])
        if g.rush_att.sum() < 5: continue
        c = cblock(g.rush_yds); last3 = g.tail(3)
        rr = rs[rs.rusher_id == pid]
        dir_txt = ""
        if len(rr):
            dd = rr.groupby("direction").agg(n=("yards", "size"), y=("yards", "sum"))
            dd["ypc"] = dd.y / dd.n
            dir_txt = "; ".join(f"{i}: {int(r.n)} att, {r.ypc:.1f} ypc" for i, r in dd.sort_values("n", ascending=False).iterrows())
        d = {"Player": name_of[pid], "Team": team_of[pid], "Pos": pos_of[pid], "GP": len(g), "Team Games": team_games_n(team_of[pid]), "Data Note": team_note(team_of[pid]),
             **cons_cols(c, "Rush Yds"), "Last 3 Avg": r1(last3.rush_yds.mean()), "Total Rush Yds": int(g.rush_yds.sum()),
             "Att": int(g.rush_att.sum()), "Att/G": r1(g.rush_att.mean()), "YPC": r1(g.rush_yds.sum() / g.rush_att.sum()), "TD": int(g.rush_td.sum()),
             "Long": int(g.rush_long.max()), "Carry Share %": r1(g.carry_share.mean()), "Fumbles": int(g.fum.sum()),
             "Rec Yds/G": r1(g.rec_yds.mean()), "Scrimmage Yds/G": r1(g.scrimmage_yds.mean()), "Touches/G": r1(g.touches.mean()),
             "Explosive Runs 10+ (PBP)": int((rr.yards >= 10).sum()) if len(rr) else 0, "Stuffed ≤0 (PBP)": int((rr.yards <= 0).sum()) if len(rr) else 0,
             "Direction Profile (PBP)": dir_txt, **common_ctx(g, "rush_yds"), "Game Yards (chronological)": ", ".join(f"W{w}:{int(y)}" for w, y in zip(g.week, g.rush_yds)), "player_id": pid}
        rrow.append(d)
    rushing = pd.DataFrame(rrow).sort_values("Rush Yds/G", ascending=False).reset_index(drop=True) if rrow else pd.DataFrame()

    # ---------------- Receiving
    crow = []
    for pid, g in pg[pg.tgt > 0].groupby("player_id"):
        g = g.sort_values(["date", "game_id"])
        if g.tgt.sum() < 3: continue
        c = cblock(g.rec_yds); last3 = g.tail(3)
        tt = tg_[tg_.rcv_id == pid]
        qbs = ""
        if len(tt):
            vc = tt.groupby("qb_id").agg(t=("yards", "size"), cp=("complete", "sum"), y=("yards", "sum")).sort_values("y", ascending=False)
            qbs = "; ".join(f"{name_of.get(i, i)} ({int(r.cp)}/{int(r.t)}, {int(r.y)} yds)" for i, r in vc.head(3).iterrows())
        d = {"Player": name_of[pid], "Team": team_of[pid], "Pos": pos_of[pid], "GP": len(g), "Team Games": team_games_n(team_of[pid]), "Data Note": team_note(team_of[pid]),
             **cons_cols(c, "Rec Yds"), "Last 3 Avg": r1(last3.rec_yds.mean()), "Total Rec Yds": int(g.rec_yds.sum()),
             "Tgt": int(g.tgt.sum()), "Tgt/G": r1(g.tgt.mean()), "Rec": int(g.rec.sum()), "Rec/G": r1(g.rec.mean()), "Catch %": r1(g.rec.sum() / g.tgt.sum() * 100),
             "Yds/Tgt": r1(g.rec_yds.sum() / g.tgt.sum()), "Yds/Rec": r1(g.rec_yds.sum() / g.rec.sum()) if g.rec.sum() else np.nan, "TD": int(g.rec_td.sum()),
             "Long": int(g.rec_long.max()), "Target Share %": r1(g.target_share.mean()), "Games 5+ Tgt": int((g.tgt >= 5).sum()), "Games <30 Yds": int((g.rec_yds < 30).sum()),
             "Games 100+ Yds": int((g.rec_yds >= 100).sum()), "Rush Yds/G": r1(g.rush_yds.mean()), "Scrimmage Yds/G": r1(g.scrimmage_yds.mean()),
             "Deep Tgt (PBP)": int((tt.depth == "deep").sum()) if len(tt) else 0, "Deep Yds (PBP)": int(tt[tt.depth == "deep"].yards.sum()) if len(tt) else 0,
             "Avg YAC (PBP)": r1(tt[tt.complete].yac.mean()) if len(tt) and tt.complete.any() else np.nan,
             "QB Sources (PBP)": qbs, "Primary QB (latest)": g.primary_qb.iloc[-1], **common_ctx(g, "rec_yds"),
             "Game Yards (chronological)": ", ".join(f"W{w}:{int(y)}" for w, y in zip(g.week, g.rec_yds)),
             "Targets (chronological)": ", ".join(str(int(t)) for t in g.tgt), "player_id": pid}
        crow.append(d)
    receiving = pd.DataFrame(crow).sort_values("Rec Yds/G", ascending=False).reset_index(drop=True) if crow else pd.DataFrame()

    # ---------------- Combo (QBs: pass + rush yards; everyone else: rush + receiving yards)
    krow = []
    for pid, g in pg[pg.combo_use > 0].groupby("player_id"):
        g = g.sort_values(["date", "game_id"]); qbk = g.combo_type.iloc[0] == "Pass+Rush"
        if (g.pass_att.sum() < 10) if qbk else (g.combo_use.sum() < 5): continue
        c = cblock(g.combo_yds); last3 = g.tail(3); tot = g.combo_yds.sum()
        # a combo line that is game-for-game the same as one of the player's single stats (e.g. a receiver with no rushing yards) adds nothing new
        same = next((lab for lab, yc, uc in (("Passing", "pass_yds", "pass_att"), ("Rushing", "rush_yds", "rush_att"), ("Receiving", "rec_yds", "tgt"))
                     if (g.combo_yds == g[yc]).all() and (g[uc] > 0).all()), "")
        d = {"Player": name_of[pid], "Team": team_of[pid], "Pos": pos_of[pid], "Combo Type": g.combo_type.iloc[0], "Identical To": same, "GP": len(g), "Team Games": team_games_n(team_of[pid]),
             "Data Note": team_note(team_of[pid]), **cons_cols(c, "Combo Yds"), "Last 3 Avg": r1(last3.combo_yds.mean()), "Total Combo Yds": int(tot),
             "Opps/G": r1(g.combo_use.mean()), "Pass Yds/G": r1(g.pass_yds.mean()) if qbk else np.nan, "Rush Yds/G": r1(g.rush_yds.mean()),
             "Rec Yds/G": np.nan if qbk else r1(g.rec_yds.mean()), "Rush % of Combo": r1(g.rush_yds.sum() / tot * 100) if tot > 0 else np.nan,
             "Pass Att/G": r1(g.pass_att.mean()) if qbk else np.nan, "Rush Att/G": r1(g.rush_att.mean()), "Tgt/G": np.nan if qbk else r1(g.tgt.mean()),
             "Yds per Opp": r1(tot / g.combo_use.sum()), "TD": int((g.pass_td + g.rush_td).sum() if qbk else (g.rush_td + g.rec_td).sum()),
             **common_ctx(g, "combo_yds"), "Game Yards (chronological)": ", ".join(f"W{w}:{int(y)}" for w, y in zip(g.week, g.combo_yds)), "player_id": pid}
        krow.append(d)
    combo = pd.DataFrame(krow).sort_values("Combo Yds/G", ascending=False).reset_index(drop=True) if krow else pd.DataFrame()
    combo_dup = set(combo[combo["Identical To"] != ""].player_id) if len(combo) else set()   # skipped in the long tables below: their combo rows would repeat the single-stat rows

    # ---------------- Player vs Opponent (long)
    vo = []
    for cat, ycol, usecol in [("Passing", "pass_yds", "pass_att"), ("Rushing", "rush_yds", "rush_att"), ("Receiving", "rec_yds", "tgt"), ("Combo", "combo_yds", "combo_use")]:
        d = pg[pg[usecol] > 0]
        if cat == "Combo": d = d[~d.player_id.isin(combo_dup)]
        season = d.groupby("player_id")[ycol].mean()
        g = d.groupby(["player_id", "opponent"]).agg(GP=(ycol, "size"), Yds=(ycol, "mean"), Usage=(usecol, "mean"), Std=(ycol, "std")).reset_index()
        g["Category"] = cat; g["Season Avg"] = g.player_id.map(season).round(1); g["Diff vs Season"] = (g.Yds - g["Season Avg"]).round(1)
        vo.append(g)
    vo = pd.concat(vo); vo["Player"] = vo.player_id.map(name_of); vo["Team"] = vo.player_id.map(team_of)
    vo["Yds"] = vo.Yds.round(1); vo["Usage"] = vo.Usage.round(1); vo["Std"] = vo.Std.round(1)
    vs_opp = vo.rename(columns={"opponent": "Opponent", "Yds": "Yds/G", "Usage": "Att or Tgt /G", "Std": "Yds Std"})[
        ["Player", "Team", "Category", "Opponent", "GP", "Yds/G", "Season Avg", "Diff vs Season", "Att or Tgt /G", "Yds Std", "player_id"]]
    vs_opp = vs_opp[vs_opp["Season Avg"] >= 10].sort_values(["Category", "Player", "Diff vs Season"], ascending=[True, True, False]).reset_index(drop=True)

    # ---------------- QB -> Receiver connections
    if len(tg_):
        cx = tg_.groupby(["qb_id", "rcv_id"]).agg(Targets=("yards", "size"), Catches=("complete", "sum"), Yards=("yards", "sum"), TD=("td", "sum"),
                                                INT=("intercepted", "sum"), Deep_Tgt=("depth", lambda s: int((s == "deep").sum())),
                                                Games=("game_id", "nunique"), YAC=("yac", "sum")).reset_index()
        rcv_tot = tg_.groupby("rcv_id")["yards"].sum(); qb_tot = tg_.groupby("qb_id")["yards"].sum()
        cx["% of Receiver's Yds"] = (cx.Yards / cx.rcv_id.map(rcv_tot) * 100).round(0)
        cx["% of QB's Yds"] = (cx.Yards / cx.qb_id.map(qb_tot) * 100).round(0)
        cx["Catch %"] = (cx.Catches / cx.Targets * 100).round(0); cx["Yds/Tgt"] = (cx.Yards / cx.Targets).round(1)
        cx["Yds/Game Connected"] = (cx.Yards / cx.Games).round(1)
        cx["QB"] = cx.qb_id.map(name_of); cx["Receiver"] = cx.rcv_id.map(name_of); cx["Team"] = cx.rcv_id.map(team_of)
        connections = cx.rename(columns={"Deep_Tgt": "Deep Targets", "YAC": "YAC"})[
            ["QB", "Receiver", "Team", "Games", "Targets", "Catches", "Catch %", "Yards", "Yds/Tgt", "Yds/Game Connected", "TD", "INT", "Deep Targets", "YAC",
             "% of Receiver's Yds", "% of QB's Yds", "qb_id", "rcv_id"]].sort_values("Yards", ascending=False).reset_index(drop=True)
    else:
        connections = pd.DataFrame()

    # ---------------- With / Without teammate
    usage = pg.groupby("player_id").agg(tgt=("tgt", "mean"), ra=("rush_att", "mean"), pa=("pass_att", "mean"))
    key_mates = set(usage[(usage.tgt >= 4) | (usage.ra >= 7) | (usage.pa >= 10)].index)
    ww = []
    for team, tgrp in pg.groupby("team"):
        avail = tgrp.groupby(["player_id", "game_id"]).size().unstack(fill_value=0) > 0
        for cat, ycol, usecol, ucol_name in [("Passing", "pass_yds", "pass_att", "Att"), ("Rushing", "rush_yds", "rush_att", "Att"), ("Receiving", "rec_yds", "tgt", "Tgt"), ("Combo", "combo_yds", "combo_use", "Opps")]:
            for pid, prow_ in tgrp[tgrp[usecol] > 0].groupby("player_id"):
                prow_ = prow_.set_index("game_id")
                if cat == "Combo" and pid in combo_dup: continue
                if len(prow_) < 2 or prow_[ycol].mean() < 15: continue
                for mate in avail.index:
                    if mate == pid or mate not in key_mates: continue
                    wg = [g for g in prow_.index if avail.loc[mate].get(g, False)]; wog = [g for g in prow_.index if not avail.loc[mate].get(g, False)]
                    if not wg or not wog: continue
                    ww.append({"Player": name_of[pid], "Team": team, "Category": cat, "Teammate": name_of[mate], "Teammate Pos": pos_of.get(mate, ""),
                               "GP With": len(wg), "Yds/G With": r1(prow_.loc[wg, ycol].mean()), f"{ucol_name}/G With": r1(prow_.loc[wg, usecol].mean()),
                               "GP Without": len(wog), "Yds/G Without": r1(prow_.loc[wog, ycol].mean()), f"{ucol_name}/G Without": r1(prow_.loc[wog, usecol].mean()),
                               "Diff (Without − With)": r1(prow_.loc[wog, ycol].mean() - prow_.loc[wg, ycol].mean()), "player_id": pid, "teammate_id": mate})
    with_without = pd.DataFrame(ww)
    if len(with_without):
        cols = ["Player", "Team", "Category", "Teammate", "Teammate Pos", "GP With", "Yds/G With", "Att/G With", "Tgt/G With", "Opps/G With", "GP Without", "Yds/G Without",
                "Att/G Without", "Tgt/G Without", "Opps/G Without", "Diff (Without − With)", "player_id", "teammate_id"]
        for c_ in cols:
            if c_ not in with_without: with_without[c_] = np.nan
        with_without = with_without[cols].sort_values("Diff (Without − With)", key=lambda s: s.abs(), ascending=False).reset_index(drop=True)

    # ---------------- Splits (long)
    sp = []
    defs = [("Home/Away", lambda d: d.home_away), ("Result", lambda d: np.where(d.win, "Win", "Loss")), ("Rest", lambda d: d.rest_bucket),
            ("Game Script", lambda d: d.game_script), ("Venue", lambda d: np.where(d.indoor, "Indoor", "Outdoor")),
            ("Primary QB", lambda d: d.primary_qb)]
    for cat, ycol, usecol in [("Passing", "pass_yds", "pass_att"), ("Rushing", "rush_yds", "rush_att"), ("Receiving", "rec_yds", "tgt"), ("Combo", "combo_yds", "combo_use")]:
        d0 = pg[pg[usecol] > 0]
        if cat == "Combo": d0 = d0[~d0.player_id.isin(combo_dup)]
        season = d0.groupby("player_id")[ycol].mean()
        for label, fn in defs:
            if label == "Primary QB" and cat == "Passing": continue
            d = d0.copy(); d["bucket"] = fn(d)
            if label == "Primary QB" and cat == "Combo": d = d[d.combo_type != "Pass+Rush"]   # a QB's own split by QB is meaningless
            g = d.groupby(["player_id", "bucket"]).agg(GP=(ycol, "size"), Yds=(ycol, "mean"), Usage=(usecol, "mean"), Std=(ycol, "std")).reset_index()
            g["Split"] = label; g["Category"] = cat; g["Season Avg"] = g.player_id.map(season).round(1); sp.append(g)
    sp = pd.concat(sp); sp["Player"] = sp.player_id.map(name_of); sp["Team"] = sp.player_id.map(team_of)
    sp["Diff vs Season"] = (sp.Yds - sp["Season Avg"]).round(1); sp["Yds"] = sp.Yds.round(1); sp["Usage"] = sp.Usage.round(1); sp["Std"] = sp.Std.round(1)
    splits = sp[sp["Season Avg"] >= 10].rename(columns={"bucket": "Bucket", "Yds": "Yds/G", "Usage": "Att or Tgt /G", "Std": "Yds Std"})[
        ["Player", "Team", "Category", "Split", "Bucket", "GP", "Yds/G", "Season Avg", "Diff vs Season", "Att or Tgt /G", "Yds Std", "player_id"]]
    splits = splits.sort_values(["Category", "Player", "Split", "Bucket"]).reset_index(drop=True)

    # ---------------- Games
    def leader(gid, team, ycol, label):
        d = pg[(pg.game_id == gid) & (pg.team == team)].sort_values(ycol, ascending=False).head(1)
        return f"{d.player.iloc[0]} {int(d[ycol].iloc[0])}" if len(d) and d[ycol].iloc[0] > 0 else ""
    gm = games.copy()
    for side in ("away", "home"):
        gm[f"{side.title()} Pass Yds"] = [r.team_stats.get(getattr(r, side), {}).get("pass_yds", np.nan) for r in gm.itertuples()]
        gm[f"{side.title()} Rush Yds"] = [r.team_stats.get(getattr(r, side), {}).get("rush_yds", np.nan) for r in gm.itertuples()]
        gm[f"{side.title()} Total Yds"] = [r.team_stats.get(getattr(r, side), {}).get("total_yds", np.nan) for r in gm.itertuples()]
        gm[f"{side.title()} Top Passer"] = [leader(r.game_id, getattr(r, side), "pass_yds", "") for r in gm.itertuples()]
        gm[f"{side.title()} Top Rusher"] = [leader(r.game_id, getattr(r, side), "rush_yds", "") for r in gm.itertuples()]
        gm[f"{side.title()} Top Receiver"] = [leader(r.game_id, getattr(r, side), "rec_yds", "") for r in gm.itertuples()]
    rest = tg.set_index(["game_id", "team"])["rest_days"]
    gm["Away Rest Days"] = [rest.get((r.game_id, r.away), np.nan) for r in gm.itertuples()]
    gm["Home Rest Days"] = [rest.get((r.game_id, r.home), np.nan) for r in gm.itertuples()]
    mu, sd = gm.total.mean(), (gm.total.std(ddof=1) if len(gm) > 1 else 0)
    gm["Total z-score"] = ((gm.total - mu) / sd).round(2) if sd else 0
    gm["Combined Pass Yds"] = gm["Away Pass Yds"] + gm["Home Pass Yds"]; gm["Combined Rush Yds"] = gm["Away Rush Yds"] + gm["Home Rush Yds"]
    games_out = gm.rename(columns={"week": "Week", "date": "Date", "kickoff_et": "Kickoff (ET)", "away": "Away", "home": "Home", "away_score": "Away Score",
                                   "home_score": "Home Score", "total": "Combined Total", "margin": "Margin (Home − Away)", "overtime": "OT", "winner": "Winner",
                                   "venue": "Venue", "indoor": "Indoor", "weather": "Weather"})[
        ["Week", "Date", "Kickoff (ET)", "Away", "Home", "Away Score", "Home Score", "Combined Total", "Total z-score", "Margin (Home − Away)", "OT", "Winner",
         "Combined Pass Yds", "Combined Rush Yds", "Away Pass Yds", "Away Rush Yds", "Away Total Yds", "Home Pass Yds", "Home Rush Yds", "Home Total Yds",
         "Away Top Passer", "Away Top Rusher", "Away Top Receiver", "Home Top Passer", "Home Top Rusher", "Home Top Receiver",
         "Away Rest Days", "Home Rest Days", "Venue", "Indoor", "Weather", "game_id"]]

    # ---------------- Team offense / defense allowed
    trows = []
    for team in sorted(set(games.home) | set(games.away)):
        d = games[(games.home == team) | (games.away == team)].sort_values("date")
        oppn = [r.away if r.home == team else r.home for r in d.itertuples()]
        oth = [r.team_stats.get(o, {}) for r, o in zip(d.itertuples(), oppn)]
        dw = d[d.game_id.isin(WINDOWS[team]["game_ids"])] if team in WINDOWS else d   # own offense from the active window only
        own = np.array([r.team_stats.get(team, {}) for r in dw.itertuples()])
        ownpts = np.where(d.home == team, d.home_score, d.away_score); opppts = np.where(d.home == team, d.away_score, d.home_score)
        c = cblock(pd.Series(ownpts))      # the team's OWN points per game (not both teams combined)
        pf, pa = cblock([x.get("pass_yds", np.nan) for x in own]), cblock([x.get("pass_yds", np.nan) for x in oth])
        rf, ra = cblock([x.get("rush_yds", np.nan) for x in own]), cblock([x.get("rush_yds", np.nan) for x in oth])
        trows.append({"Team": team, "GP": len(d), "W": int((ownpts > opppts).sum()), "L": int((ownpts < opppts).sum()), "Offense Games Used": len(dw), "Data Note": team_note(team),
                      "Avg Team Total": c["mean"], "Total Std": c["std"], "Lowest Total": c["min"], "Highest Total": c["max"],
                      "Pts Allowed/G": r1(opppts.mean()),
                      "Pass Yds/G": pf["mean"], "Pass Yds Std": pf["std"], "Rush Yds/G": rf["mean"], "Rush Yds Std": rf["std"],
                      "Pass Yds Allowed/G": pa["mean"], "Pass Allowed Std": pa["std"], "Rush Yds Allowed/G": ra["mean"], "Rush Allowed Std": ra["std"],
                      "Home Avg Total": r1(d[d.home == team].home_score.mean()), "Away Avg Total": r1(d[d.away == team].away_score.mean()),
                      "Totals (chronological)": ", ".join(f"W{r.week} vs {o} {r.home_score if r.home == team else r.away_score}" for r, o in zip(d.itertuples(), oppn))})
    team_tbl = pd.DataFrame(trows)
    lg_pa, lg_ra = team_tbl["Pass Yds Allowed/G"].mean(), team_tbl["Rush Yds Allowed/G"].mean()
    team_tbl["Pass D vs League (yds)"] = (team_tbl["Pass Yds Allowed/G"] - lg_pa).round(1); team_tbl["Rush D vs League (yds)"] = (team_tbl["Rush Yds Allowed/G"] - lg_ra).round(1)
    team_tbl = team_tbl.sort_values("Avg Team Total", ascending=False).reset_index(drop=True)

    weekly = games.groupby("week").agg(Games=("game_id", "size"), Avg_Total=("total", "mean"), Lowest=("total", "min"), Highest=("total", "max"),
                                       Std=("total", "std"), OT=("overtime", lambda s: int((s > 0).sum()))).reset_index()
    weekly["Avg_Total"] = weekly.Avg_Total.round(1); weekly["Std"] = weekly.Std.round(1)
    weekly = weekly.rename(columns={"week": "Week", "Avg_Total": "Avg Combined Total", "Std": "Total Std", "OT": "OT Games"})

    lc = cblock(games.total)
    allp = pd.Series([v.get("pass_yds") for ts in games.team_stats for v in ts.values()]); allr = pd.Series([v.get("rush_yds") for ts in games.team_stats for v in ts.values()])
    league = pd.DataFrame([["Games played", len(games)], ["Avg combined total", lc["mean"]], ["Median combined total", lc["median"]], ["Std dev of totals", lc["std"]],
                           ["CV of totals", lc["cv"]], ["Lowest total", lc["min"]], ["Highest total", lc["max"]], ["25th / 75th percentile total", f"{lc['p25']} / {lc['p75']}"],
                           ["% totals within ±25% of avg", lc["within"]], ["Avg team pass yds / game", r1(allp.mean())], ["Avg team rush yds / game", r1(allr.mean())],
                           ["Avg home score", r1(games.home_score.mean())], ["Avg away score", r1(games.away_score.mean())],
                           ["Home win %", r1((games.margin > 0).mean() * 100)], ["Avg margin (abs)", r1(games.margin.abs().mean())], ["OT games", int((games.overtime > 0).sum())]],
                          columns=["Metric", "Value"])

    log = pg_full.rename(columns={"week": "Week", "date": "Date", "player": "Player", "team": "Team", "position": "Pos", "opponent": "Opp", "home_away": "H/A",
                             "pass_cmp": "Cmp", "pass_att": "Pass Att", "pass_yds": "Pass Yds", "cmp_pct": "Cmp%", "ypa": "Y/A", "pass_td": "Pass TD", "pass_int": "INT",
                             "sacks": "Sacked", "rtg": "Rating", "qbr": "QBR", "rush_att": "Rush Att", "rush_yds": "Rush Yds", "ypc": "YPC", "rush_td": "Rush TD", "rush_long": "Rush Long",
                             "carry_share": "Carry Share %", "tgt": "Tgt", "rec": "Rec", "rec_yds": "Rec Yds", "ypt": "Yds/Tgt", "rec_td": "Rec TD", "rec_long": "Rec Long",
                             "target_share": "Target Share %", "scrimmage_yds": "Scrimmage Yds", "combo_yds": "Combo Yds", "combo_type": "Combo Type", "touches": "Touches", "fum": "Fum", "fum_lost": "Fum Lost",
                             "primary_qb": "Primary QB", "team_score": "Team Score", "opp_score": "Opp Score", "margin": "Margin", "win": "Win", "rest_days": "Rest Days",
                             "rest_bucket": "Rest", "game_script": "Game Script", "indoor": "Indoor", "weather": "Weather"})[
        ["Week", "Date", "Player", "Team", "Pos", "Opp", "H/A", "Cmp", "Pass Att", "Pass Yds", "Cmp%", "Y/A", "Pass TD", "INT", "Sacked", "Rating", "QBR",
         "Rush Att", "Rush Yds", "YPC", "Rush TD", "Rush Long", "Carry Share %", "Tgt", "Rec", "Rec Yds", "Yds/Tgt", "Rec TD", "Rec Long", "Target Share %",
         "Scrimmage Yds", "Combo Yds", "Combo Type", "Touches", "Fum", "Fum Lost", "Primary QB", "Team Score", "Opp Score", "Margin", "Win", "Rest Days", "Rest", "Game Script", "Indoor", "Weather", "game_id", "player_id"]]
    log = log.sort_values(["Week", "Date", "game_id", "Team", "Scrimmage Yds"], ascending=[False, False, True, True, False]).reset_index(drop=True)

    return dict(passing=passing, rushing=rushing, receiving=receiving, combo=combo, vs_opp=vs_opp, connections=connections, with_without=with_without, splits=splits,
                games=games_out, teams=team_tbl, weekly=weekly, league=league, log=log, _pg=pg, _pg_full=pg_full)


# ----------------------------------------------------------------------------- upcoming slate

ABSENT = ("Out", "Doubtful", "Injured Reserve", "Suspension", "Suspended", "Physically Unable")
UNSURE = ("Questionable", "Day-To-Day", "Game Time Decision", "Probable")


def fetch_upcoming():
    out = []
    for w, e in sorted(UPCOMING, key=lambda x: x[1]["date"]):
        comp = e["competitions"][0]; t = {c["homeAway"]: c for c in comp["competitors"]}
        ko = dt.datetime.fromisoformat(e["date"].replace("Z", "+00:00")).astimezone(TZ)
        g = dict(game_id=e["id"], week=w, date=ko.date(), kick=ko.strftime("%a %m/%d %I:%M %p").replace(" 0", " "), status=e["status"]["type"]["shortDetail"],
                 home=t["home"]["team"]["abbreviation"], away=t["away"]["team"]["abbreviation"],
                 home_rec=next((r["summary"] for r in t["home"].get("records", []) if r.get("type") == "total"), ""),
                 away_rec=next((r["summary"] for r in t["away"].get("records", []) if r.get("type") == "total"), ""),
                 spread="", ou=np.nan, injuries={}, indoor=bool((comp.get("venue") or {}).get("indoor", False)), venue=(comp.get("venue") or {}).get("fullName", ""),
                 weather=f"{(e.get('weather') or {}).get('displayValue', '')} {(e.get('weather') or {}).get('temperature', '')}".strip())
        s = get_json(f"{ESPN}/summary", {"event": e["id"]}) or {}
        pc = (s.get("pickcenter") or [{}])[0]; g["spread"] = pc.get("details", ""); g["ou"] = pc.get("overUnder", np.nan)
        gi = s.get("gameInfo", {}) or {}
        if not g["weather"] and gi.get("weather"): g["weather"] = f"{gi['weather'].get('displayValue', '')} {gi['weather'].get('temperature', '')}".strip()
        if (gi.get("venue") or {}).get("indoor"): g["indoor"] = True
        for ti in s.get("injuries", []):
            g["injuries"][ti["team"]["abbreviation"]] = [dict(name=i["athlete"]["displayName"], id=i["athlete"]["id"], pos=(i["athlete"].get("position") or {}).get("abbreviation", ""),
                                                             status=i.get("status", ""), why=((i.get("details") or {}).get("type") or "")) for i in ti.get("injuries", [])]
        out.append(g); time.sleep(0.3)
    return out


def fetch_league_injuries():
    """League-wide injury report keyed by team abbreviation (more complete than the per-game lists, which omit IR stints)."""
    out = {}
    try:
        js = get_json(f"{ESPN}/injuries") or {}
        teams = js.get("injuries", [])
        if not teams: return out
        tm = get_json(f"{ESPN}/teams", {"limit": 1000, **({"groups": PROF["sb_params"]["groups"]} if "groups" in PROF["sb_params"] else {})}) or {}
        abbr = {}
        for lg in (tm.get("sports") or [{}])[0].get("leagues", []):
            for t in lg.get("teams", []): abbr[str(t["team"]["id"])] = t["team"]["abbreviation"]
        for t in teams:
            a = abbr.get(str(t.get("id")))
            if not a: continue
            lst = []
            for i in t.get("injuries", []):
                if not i.get("status") or i.get("status") == "Active": continue
                ath = i["athlete"]; aid = ath.get("id")
                if not aid:   # this feed carries the athlete id only inside the player-card link
                    m = next((re.search(r"/id/(\d+)", l.get("href", "")) for l in ath.get("links", []) if re.search(r"/id/(\d+)", l.get("href", ""))), None)
                    aid = m.group(1) if m else None
                if not aid: continue
                lst.append(dict(name=ath["displayName"], id=str(aid), pos=(ath.get("position") or {}).get("abbreviation", "") if isinstance(ath.get("position"), dict) else str(ath.get("position") or ""),
                                status=i.get("status", ""), why=((i.get("details") or {}).get("type") or "")))
            out[a] = lst
    except Exception as ex:
        print(f"  ! league injury feed failed (using per-game lists): {ex}")
    return out


def merge_injuries(up, league):
    """Union the league-wide report into each upcoming game's per-team lists (league feed wins on conflicts)."""
    for g in up:
        for t in (g["home"], g["away"]):
            cur = {i["id"]: i for i in g["injuries"].get(t, [])}
            for i in league.get(t, []): cur[i["id"]] = i
            if cur: g["injuries"][t] = list(cur.values())
    return up


def no_valid_row(day, game, team, dnote):
    """Placeholder line for a team with no player at or above UPCOMING_MIN consistency."""
    hdr = ["Day"] + UPCOMING_PLAYER_HEADER
    row = [day, game, team, "No valid players"] + ["N/A"] * (len(hdr) - 4)
    if dnote: row[hdr.index("Data Note")] = dnote
    return row


def pick_rows(cand, score_col, tie_cols, n=None):
    """(Player, category) rows ordered by consistency (all of them, or the top n). A player may be listed more than once.
    On an exact tie in consistency, a player not yet listed goes ahead of one who already is."""
    n = len(cand) if n is None else n
    cand = cand[cand[score_col].notna()].sort_values([score_col] + tie_cols, ascending=False).reset_index(drop=True)
    left, picked, seen = list(cand.index), [], set()
    while left and len(picked) < n:
        top = cand.loc[left[0], score_col]
        tied = [i for i in left if cand.loc[i, score_col] == top]
        i = next((i for i in tied if cand.loc[i, "player_id"] not in seen), tied[0])
        picked.append(i); seen.add(cand.loc[i, "player_id"]); left.remove(i)
    return cand.loc[picked]


def build_upcoming(up, tabs, games, pg):
    P, R, C, K = tabs["passing"], tabs["rushing"], tabs["receiving"], tabs.get("combo", pd.DataFrame())
    vs_opp, ww, teams = tabs["vs_opp"], tabs["with_without"], tabs["teams"].set_index("Team")
    lg_pa, lg_ra, lg_total = teams["Pass Yds Allowed/G"].mean(), teams["Rush Yds Allowed/G"].mean(), (games.home_score.mean() + games.away_score.mean()) / 2   # lg_total = league average points per TEAM per game
    lg_pts_allowed = teams["Pts Allowed/G"].mean()

    def defense_matchup(a, h, thr=3.0):
        if a not in teams.index or h not in teams.index: return "n/a (no games yet)"
        da = teams.loc[a, "Pts Allowed/G"] - lg_pts_allowed; dh = teams.loc[h, "Pts Allowed/G"] - lg_pts_allowed
        txt = f"{a} allows {da:+.1f}, {h} allows {dh:+.1f} pts/g vs league"
        if da >= thr and dh >= thr: return f"OVER LEAN — both defenses worse than average ({txt})"
        if da <= -thr and dh <= -thr: return f"UNDER LEAN — both defenses better than average ({txt})"
        if (da >= thr and dh <= -thr) or (da <= -thr and dh >= thr): return f"Mixed — one weak, one strong defense ({txt})"
        return f"Neutral ({txt})"
    last_date = {}
    for r in games.itertuples():
        for t in (r.home, r.away): last_date[t] = max(last_date.get(t, r.date), r.date)
    # usage per player for "key" detection and the candidate pool
    pool = []
    for df, cat, ycol, use in ((P, "Passing", "Pass Yds/G", "Att/G"), (R, "Rushing", "Rush Yds/G", "Att/G"), (C, "Receiving", "Rec Yds/G", "Tgt/G"), (K, "Combo", "Combo Yds/G", "Opps/G")):
        if not len(df): continue
        d = df.copy(); d["Category"] = cat; d["Yds/G"] = d[ycol]; d["Use/G"] = d[use]
        if "Pos" not in d: d["Pos"] = "QB"
        pool.append(d)
    pool = pd.concat(pool, ignore_index=True)
    if "Combo Type" not in pool: pool["Combo Type"] = np.nan
    if "Identical To" in pool: pool = pool[~((pool.Category == "Combo") & (pool["Identical To"].fillna("") != ""))].reset_index(drop=True)   # same numbers as the single-stat row
    key_ids = set(pool[(pool.Category == "Passing") | ((pool.Category == "Rushing") & (pool["Use/G"] >= 7)) | ((pool.Category == "Receiving") & (pool["Use/G"] >= 4))].player_id)
    usage_txt = {r.player_id: f"{r['Yds/G']:.0f} {r.Category[:4].lower()} yds/g" for _, r in pool[pool.Category != "Combo"].sort_values("Yds/G", ascending=False).drop_duplicates("player_id").iterrows()}
    primary_qb = pg.sort_values("date").groupby("team")["primary_qb"].last().to_dict()
    qb_id_by_name = pg[pg.pass_att > 0].drop_duplicates("player_id").set_index("player")["player_id"].to_dict()

    def rest_for(team, day):
        return (day - dt.date.fromisoformat(last_date[team])).days if team in last_date else None

    pg_full = tabs.get("_pg_full", pg)
    played_full = pg_full.groupby(["team", "player_id"])["game_id"].agg(set).to_dict()
    last_team = pg_full.sort_values("date").groupby("player_id")["team"].last().to_dict()

    def rematch_notes(g, team, opp):
        """Opponent key players who played in an earlier meeting this season but are out now (vs-opponent history is less reliable)."""
        prior = games[((games.home == team) & (games.away == opp)) | ((games.home == opp) & (games.away == team))]
        if not len(prior): return []
        out_ids = {i["id"] for i in g["injuries"].get(opp, []) if any(i["status"].startswith(a) for a in ABSENT)}
        notes = []
        for pid, name, role in KEY_PLAYERS.get(opp, []):
            met = played_full.get((opp, pid), set()) & set(prior.game_id)
            if not met: continue
            if pid in out_ids or last_team.get(pid, opp) != opp:
                wk = ", ".join(f"W{int(w)}" for w in prior[prior.game_id.isin(met)].week)
                notes.append(f"Rematch: {opp} {role} {name} played in the {wk} meeting but is out now")
        return notes

    def data_note(team, opp, g):
        parts = [team_note(team)] if team in WINDOWS else []
        parts += rematch_notes(g, team, opp)
        return " | ".join(parts)

    def absences(g, team):
        inj = g["injuries"].get(team, [])
        out = [i for i in inj if any(i["status"].startswith(a) for a in ABSENT)]
        q = [i for i in inj if any(i["status"].startswith(a) for a in UNSURE)]
        return [i for i in out if i["id"] in key_ids], [i for i in q if i["id"] in key_ids], out, q

    def team_factors(g, team, opp, is_home):
        f = []
        rd = rest_for(team, g["date"])
        if rd is not None: f.append("RISK: short week (%d days)" % rd if rd <= 5 else ("BOOST: coming off bye / long rest (%d days)" % rd if rd >= 10 else f"Rest: {rd} days"))
        ord_ = rest_for(opp, g["date"])
        if ord_ is not None and ord_ <= 5: f.append("BOOST: opponent on a short week")
        f.append("Home" if is_home else "Road")
        f.append("Indoor" if g["indoor"] else (f"Outdoor — {g['weather']}" if g["weather"] else "Outdoor"))
        wl = g["weather"].lower()
        if not g["indoor"] and any(k in wl for k in ("wind", "rain", "snow", "storm", "shower")): f.append("RISK (passing): weather " + g["weather"])
        if opp in teams.index:
            dp, dr = teams.loc[opp, "Pass D vs League (yds)"], teams.loc[opp, "Rush D vs League (yds)"]
            f.append(f"{'BOOST' if dp >= 20 else 'RISK' if dp <= -20 else 'Neutral'} (pass): {opp} allows {teams.loc[opp, 'Pass Yds Allowed/G']:.0f} pass yds/g ({dp:+.0f} vs league)")
            f.append(f"{'BOOST' if dr >= 15 else 'RISK' if dr <= -15 else 'Neutral'} (rush): {opp} allows {teams.loc[opp, 'Rush Yds Allowed/G']:.0f} rush yds/g ({dr:+.0f} vs league)")
        ko, kq, out_all, _ = absences(g, team)
        qb = primary_qb.get(team, "")
        if any(i["name"] == qb for i in out_all): f.append(f"MAJOR RISK: starting QB {qb} out — receivers' QB sources change")
        if ko: f.append("RISK/REDISTRIBUTION: out — " + ", ".join(f"{i['name']} ({i['pos']}, {usage_txt.get(i['id'], '')}, {i['why']})" for i in ko))
        if kq: f.append("WATCH: " + ", ".join(f"{i['name']} ({i['pos']}) {i['status']} ({i['why']})" for i in kq))
        oo, _, oout_all, _ = absences(g, opp)
        if any(i["name"] == primary_qb.get(opp, "") for i in oout_all): f.append(f"Note: opponent QB {primary_qb.get(opp)} out (game script may change)")
        odef = [i for i in oout_all if i["pos"] in ("CB", "S", "LB", "DE", "DT", "EDGE", "OLB", "ILB", "MLB", "NT", "DL", "DB", "FS", "SS")]
        if odef: f.append("BOOST: opponent defense missing " + ", ".join(f"{i['name']} ({i['pos']})" for i in odef[:6]))
        return " | ".join(f)

    GAME_HEADER = ["Day", "Week", "Kickoff (CT)", "Away", "Home", "Away Rec", "Home Rec", "Spread", "O/U", "Away Avg Pts", "Home Avg Pts", "League Avg Pts/Team", "Defense Matchup (both teams)", "Sum of Team Avgs vs O/U", "Data Notes (key-player resets / rematches)", "Venue", "Away Factors", "Home Factors"]
    day_of = lambda g: g["date"].strftime("%a %m/%d")
    def ou_compare(a, h, ou):
        """Sum of the two teams' own average points vs the posted over/under (blank when any piece is missing)."""
        try:
            a, h, ou = float(a), float(h), float(ou)
        except (TypeError, ValueError):
            return ""
        if a != a or h != h or ou != ou: return ""
        d = round(a + h - ou, 1)
        return f"{'OVER' if d > 0 else 'UNDER' if d < 0 else 'EVEN'} {d:+.1f} (sum {a + h:.1f} vs O/U {ou:g})"
    grows = []
    for g in up:
        at = teams.loc[g["away"], "Avg Team Total"] if g["away"] in teams.index else ""
        ht = teams.loc[g["home"], "Avg Team Total"] if g["home"] in teams.index else ""
        dn = " | ".join(x for x in (data_note(g["away"], g["home"], g), data_note(g["home"], g["away"], g)) if x)
        grows.append([day_of(g), g["week"], g["kick"], g["away"], g["home"], g["away_rec"], g["home_rec"], g["spread"], g["ou"], at, ht, round(lg_total, 1), defense_matchup(g["away"], g["home"]), ou_compare(at, ht, g["ou"]), dn, g["venue"],
                      team_factors(g, g["away"], g["home"], False), team_factors(g, g["home"], g["away"], True)])
    rows = []   # player rows
    thr = {"Passing": 150, "Rushing": 35, "Receiving": 35}
    def min_yds(r): return 150 if r["Combo Type"] == "Pass+Rush" else 35 if r.Category == "Combo" else thr[r.Category]   # combo: QBs 150 pass+rush, others 35 rush+rec
    std_lab = {"Passing": "Pass", "Rushing": "Rush", "Receiving": "Rec", "Combo": "Combo"}
    team_cat_avg = {"Passing": teams["Pass Yds/G"], "Receiving": teams["Pass Yds/G"], "Rushing": teams["Rush Yds/G"]}
    for g in up:
        for team, opp, is_home in ((g["away"], g["home"], False), (g["home"], g["away"], True)):
            if TRACKED and team not in TRACKED: continue
            ko, kq, out_all, q_all = absences(g, team)
            out_ids = {i["id"] for i in out_all}; q_by_id = {i["id"]: i for i in q_all}
            tgames = team_games_used(team, int(pg[pg.team == team].game_id.nunique()))
            min_gp = 1 if (team in WINDOWS and WINDOWS[team]["low_sample"]) else max(3, 0.5 * tgames)   # LOW SAMPLE teams: show whoever has played
            dnote = data_note(team, opp, g)
            cand = pool[(pool.Team == team) & (pool.GP >= min_gp) & (~pool.player_id.isin(out_ids))]
            cand = cand[[r["Yds/G"] >= min_yds(r) for _, r in cand.iterrows()]] if len(cand) else cand
            cand = cand[cand["Consistency Score (0-100)"] >= UPCOMING_MIN] if len(cand) else cand
            if not len(cand):
                rows.append(no_valid_row(day_of(g), f"{g['away']} @ {g['home']}", team, dnote)); continue
            cand = pick_rows(cand, "Consistency Score (0-100)", ["Yds/G"])   # a player can have more than one row (e.g. a QB's passing and rushing)
            rd = rest_for(team, g["date"]); qb = primary_qb.get(team, ""); qb_out = any(i["name"] == qb for i in out_all)
            for _, p in cand.iterrows():
                boosts, risks, notes, deltas = [], [], [], []
                is_combo = p.Category == "Combo"; combo_qb = is_combo and p["Combo Type"] == "Pass+Rush"
                air = gnd = 0.0   # combo only: yards per game through the air (pass or receiving) and on the ground
                if is_combo:
                    a_ = p["Pass Yds/G"] if combo_qb else p["Rec Yds/G"]
                    air = max(float(a_), 0.0) if a_ == a_ else 0.0; gnd = max(float(p["Rush Yds/G"]), 0.0) if p["Rush Yds/G"] == p["Rush Yds/G"] else 0.0
                air_heavy = p.Category in ("Passing", "Receiving") or (is_combo and air >= gnd)
                h = vs_opp[(vs_opp.player_id == p.player_id) & (vs_opp.Opponent == opp) & (vs_opp.Category == p.Category)]
                if len(h):
                    d = h["Diff vs Season"].iloc[0]; deltas.append(d)
                    (boosts if d >= 0.2 * p["Yds/G"] else risks if d <= -0.2 * p["Yds/G"] else notes).append(f"vs {opp}: {h['Yds/G'].iloc[0]:.0f} yds in {int(h.GP.iloc[0])} g ({d:+.0f})")
                if opp in teams.index and is_combo:   # both defenses matter: each side scaled to the share of team yards this player produces that way
                    dp, dr = teams.loc[opp, "Pass D vs League (yds)"], teams.loc[opp, "Rush D vs League (yds)"]
                    for dd_, lim, part, kind in ((dp, 20, air, "pass"), (dr, 15, gnd, "rush")):
                        if air + gnd > 0 and part / (air + gnd) >= 0.25 and abs(dd_) >= lim:
                            (boosts if dd_ > 0 else risks).append(f"{opp} allows {dd_:+.0f} {kind} yds/g vs league")
                    tp, tr = teams["Pass Yds/G"].get(team, np.nan), teams["Rush Yds/G"].get(team, np.nan)
                    d = (dp * air / tp if tp == tp and tp > 0 else 0.0) + (dr * gnd / tr if tr == tr and tr > 0 else 0.0)
                    if (tp == tp and tp > 0) or (tr == tr and tr > 0): deltas.append(d)
                elif opp in teams.index:
                    d = teams.loc[opp, "Pass D vs League (yds)"] if p.Category in ("Passing", "Receiving") else teams.loc[opp, "Rush D vs League (yds)"]
                    lim = 20 if p.Category in ("Passing", "Receiving") else 15
                    if d >= lim: boosts.append(f"{opp} allows {d:+.0f} {'pass' if p.Category != 'Rushing' else 'rush'} yds/g vs league")
                    elif d <= -lim: risks.append(f"{opp} allows {d:+.0f} {'pass' if p.Category != 'Rushing' else 'rush'} yds/g vs league")
                    tavg = team_cat_avg[p.Category].get(team, np.nan)
                    if tavg == tavg and tavg > 0: deltas.append(d * p["Yds/G"] / tavg)   # team-level delta scaled to this player's share
                v = p["Home Avg" if is_home else "Away Avg"]
                if v == v:
                    d = v - p["Yds/G"]; deltas.append(d)
                    (boosts if d >= 0.15 * p["Yds/G"] else risks if d <= -0.15 * p["Yds/G"] else notes).append(f"{'Home' if is_home else 'Away'} avg {v:.0f} ({d:+.0f})")
                if rd is not None and rd <= 5:
                    sw = p["Short Week Avg"]
                    if sw == sw:
                        deltas.append(sw - p["Yds/G"])
                        (boosts if sw - p["Yds/G"] >= 0.15 * p["Yds/G"] else risks if sw - p["Yds/G"] <= -0.15 * p["Yds/G"] else notes).append(f"Short-week avg {sw:.0f} ({sw - p['Yds/G']:+.0f})")
                    else: risks.append("First short week of season")
                vv = p["Indoor Avg" if g["indoor"] else "Outdoor Avg"]
                if vv == vv:
                    deltas.append(vv - p["Yds/G"])
                    if abs(vv - p["Yds/G"]) >= 0.15 * p["Yds/G"]: (boosts if vv > p["Yds/G"] else risks).append(f"{'Indoor' if g['indoor'] else 'Outdoor'} avg {vv:.0f} ({vv - p['Yds/G']:+.0f})")
                l3 = p["Last 3 Avg"]; d = l3 - p["Yds/G"]
                if p.GP >= 4: deltas.append(d)
                if p.GP >= 4 and abs(d) >= 0.2 * p["Yds/G"]: (boosts if d > 0 else risks).append(f"{'Hot' if d > 0 else 'Cold'}: last 3 = {l3:.0f} ({d:+.0f})")
                if qb_out and (p.Category == "Receiving" or (is_combo and not combo_qb and air >= gnd)): risks.append(f"Starting QB {qb} out")
                for i in ko:
                    if i["id"] == p.player_id: continue
                    w = ww[(ww.player_id == p.player_id) & (ww.teammate_id == i["id"]) & (ww.Category == p.Category)] if len(ww) else ww
                    if len(w):
                        r = w.iloc[0]; d = r["Diff (Without − With)"]; deltas.append(d)
                        (boosts if d >= 0.15 * p["Yds/G"] else risks if d <= -0.15 * p["Yds/G"] else notes).append(f"Without {i['name']}: {r['Yds/G Without']:.0f} yds in {int(r['GP Without'])} g vs {r['Yds/G With']:.0f} with")
                    else:
                        notes.append(f"{i['name']} ({i['pos']}) out — no prior sample; usage may shift")
                if p.player_id in q_by_id: risks.append(f"Listed {q_by_id[p.player_id]['status']} ({q_by_id[p.player_id]['why']})")
                wl = g["weather"].lower()
                if not g["indoor"] and air_heavy and any(k in wl for k in ("wind", "rain", "snow", "storm", "shower")): risks.append(f"Weather: {g['weather']}")
                cap = 0.25 * p["Yds/G"]
                adj = round(float(np.mean([max(-cap, min(cap, x)) for x in deltas])), 1) if deltas else 0.0
                rows.append([day_of(g), f"{g['away']} @ {g['home']}", team, p.Player, p.get("Pos", ""), f"Combo ({p['Combo Type']})" if is_combo else p.Category, int(p.GP), dnote, p["Yds/G"], p["Use/G"], p["Consistency Score (0-100)"],
                             p[f"{std_lab[p.Category]} Yds Std"], p["% Games Within ±25% of Avg"], p["P10"], p["P90"],
                             round(max(0, p["P10"] + adj), 1), round(p["P90"] + adj, 1), adj, p["Floor (min)"], p["Ceiling (max)"], l3,
                             "; ".join(boosts), "; ".join(risks), "; ".join(notes)])
    games_df = pd.DataFrame(grows, columns=GAME_HEADER)
    players_df = pd.DataFrame(rows, columns=["Day"] + UPCOMING_PLAYER_HEADER)
    note = (f"Next 8 days — {len(up)} game(s), {len(players_df)} player rows (times Central). Built {dt.datetime.now(TZ).strftime('%Y-%m-%d %H:%M %Z')}. "
            f"Players: every player-category Consistency Score of {UPCOMING_MIN:g} or higher on each team across passing (≥150 yds/g), rushing (≥35 yds/g), receiving (≥35 yds/g) and combo (QBs: pass+rush ≥150 yds/g; everyone else: rush+rec ≥35 yds/g) — a player is listed once per category that qualifies (a combo line identical to the player's single-stat line, e.g. a receiver with no rushing yards, is not repeated); a team with none shows one 'No valid players' line; min 3 GP and ≥50% of team games; Out/Doubtful/IR excluded.")
    if WINDOWS:
        note += " Key-player resets in effect: " + "; ".join(w["note"] for w in WINDOWS.values()) + "."
    return games_df, players_df, note

# ----------------------------------------------------------------------------- outputs

README = [
    [SHEET_TITLE, ""], ["Last updated", ""], ["Games tracked", ""], ["Players tracked", ""], ["Latest week / date", ""], ["", ""],
    ["Tab", "What it contains"],
    ["Upcoming slate", ""],
    ["Upcoming Games", "Games in the next 8 days: kickoff, records, spread and over/under, each team's own average points per game (and the league average per team), venue/weather, team-level factors (rest / short week / bye, home-road, opponent pass & rush defense vs league, starting-QB status, injuries), then every player with a consistency score of 78 or higher per team across passing, rushing, receiving and combo with BOOST / RISK / Notes flags (history vs opponent, opponent defense in that category, home-road, short-week, indoor-outdoor, hot/cold trend, QB out, with-without absent teammates, injury status, weather). Includes a Defense Matchup column flagging games where both defenses are weak (over lean) or strong (under lean)."],
    ["Upcoming Players", "Every player on each team (for the games on the Upcoming Games tab) with a consistency score of 78 or higher in passing, rushing, receiving or combo (QBs: passing + rushing yards; everyone else: rushing + receiving yards), one row per player-category, highest score first (a QB can have a passing row, a rushing row and a combo row; on an exact tie the player not already listed goes first). A team with no score of 78+ gets a single line reading 'No valid players' with N/A in the data columns. Rows are color-banded by game day (Day column); there is no green highlight on this tab because every listed row already clears the bar. "
                         "How to read: % Within = share of games with yards within ±25% of the player's average. P10 / P90 = 10th / 90th percentile game (80% of games fall between them). "
                         "Realistic Floor / Ceiling = P10 / P90 shifted by Factor Adj, the average of the signed factor effects (vs opponent, opponent defense scaled to the player's share, home/away, short week, indoor/outdoor, last-3 form, missing teammates), each capped at ±25% of the player's average. "
                         "BOOST = factor historically associated with better output for this player/team; RISK = the opposite; Notes = context without a clear direction. Injury designations change through the week — the Friday run carries the final report for Sunday."],
    ["Passing", "One row per QB (10+ attempts): yards per game, median, std dev, CV, consistency score, floor/ceiling, last 3, trend, Cmp%, Y/A, TD/INT, sacks, rating, deep-ball volume, top targets, best/worst opponent, home/away, win/loss, short-week, indoor/outdoor averages, and every game's yards."],
    ["Rushing", "One row per rusher (5+ carries): same consistency block on rushing yards, plus YPC, carry share, long, explosive/stuffed runs, run-direction profile, receiving and scrimmage yards."],
    ["Receiving", "One row per receiver (3+ targets): same consistency block on receiving yards, plus targets, catch %, yards/target, target share, deep targets, YAC, which QBs threw to them (from play-by-play) and the primary QB."],
    ["Combo", "One row per player on the combined stat: passing + rushing yards for QBs (10+ pass attempts), rushing + receiving yards for everyone else (5+ carries plus targets). Same consistency block on the combined yards, plus Opps/G (QB: pass attempts + carries; others: carries + targets), the component yards per game, rush share of the combo, and every game's combined yards. 'Identical To' names the single stat the combo duplicates game for game (e.g. a receiver with no rushing yards); those lines are not repeated on Upcoming Players."],
    ["Player Game Log", "Every player-game line with passing, rushing and receiving columns, shares, primary QB, result, rest days, game script, venue/weather."],
    ["Player vs Opponent", "Per player and category (passing, rushing, receiving, combo): yards per game against each opponent vs. the player's season average. Here and on With-Without Teammate and Splits, combo rows are left out for players whose combo is identical to a single stat."],
    ["QB-Receiver Connections", "From play-by-play text: targets, catches, yards, TD, INT, deep targets and YAC for every QB → receiver pairing, with each side's share."],
    ["With-Without Teammate", "Yards and usage in games a key teammate (QB 10+ att, 7+ carries or 4+ targets per game) played vs. missed. Only pairs with at least one game in each state appear."],
    ["Splits", "Home/Away, Win/Loss, Rest (short week / normal / long), Game Script, Indoor/Outdoor and Primary-QB splits per player and category."],
    ["Games", "Every game: week, teams, scores, combined total and z-score, OT, team pass/rush/total yards, top passer/rusher/receiver each side, rest days, venue, weather."],
    ["Teams", "Per team: the team's OWN points per game (average/std/high/low, home and away averages, every game's score), points against, pass & rush yards per game (and std), pass & rush yards ALLOWED per game vs. league average (use to read matchups)."],
    ["Weekly Totals", "Per week: games, average/lowest/highest combined total, std dev."], ["League Totals", "League-wide combined-total distribution and consistency."], ["", ""],
    ["Definitions", ""],
    ["Std / CV", "Sample standard deviation of game yards; CV = Std / Mean (comparable across volume levels)."],
    ["Consistency Score", "100 − 100×CV, floored at 0. Higher = steadier week to week. NFL yardage is noisier than NBA scoring: 60+ is very steady for a receiver."],
    ["Sum of Team Avgs vs O/U", "Upcoming: the two teams' own average points per game added together, compared with the posted over/under. OVER +x means the sum is x above the line, UNDER -x means x below. An alternate read to Defense Matchup; blank when no line is posted."],
    ["Defense Matchup", "Upcoming: OVER LEAN when both teams allow ≥3 pts/g more than league average (two weak defenses); UNDER LEAN when both allow ≥3 pts/g fewer (two strong defenses); Mixed/Neutral otherwise."],
    ["Combo", "Combined yardage stat: passing + rushing yards for QBs, rushing + receiving yards for all other players. Shown as 'Combo (Pass+Rush)' or 'Combo (Rush+Rec)' on Upcoming Players. For the opponent-defense factor, the pass defense and rush defense are each weighted by how much of the player's combo comes that way."],
    ["% Within ±25%", "Share of games with yards within 25% of the player's own average."],
    ["Trend", "Slope of a straight line through the player's yards by game number (positive = rising)."],
    ["Total z-score", "(Game total − league average) / league std dev. |z| > 1.5 flags an unusually high/low scoring game."],
    ["(PBP) columns", "Derived from ESPN play-by-play text (name-abbreviation matched to the box score); may differ slightly from official box totals when penalties or laterals are involved. Box-score columns are authoritative."],
    ["Key-player reset", "When a team's leading passer, rusher or receiver is out for more than one game (IR / suspension / traded, Out two straight games), that team's offense and player rows are rebuilt from only the games WITHOUT him; when he returns, from only the games WITH him. "
                         "Data Note columns (Upcoming Games, Upcoming Players, Passing/Rushing/Receiving/Combo, Teams) say how many games are in use; LOW SAMPLE = fewer than 3 games (no green highlight). "
                         "Rematch notes flag an opponent key player who played in the earlier meeting but is out now. The Player Game Log and Games tabs always keep every game."],
    ["Source", "ESPN public box scores and play-by-play (site.api.espn.com). Regular-season games with FINAL status only."],
]


def write_outputs(tabs, meta):
    readme = [list(r) for r in README]
    readme[1][1] = meta["updated"]; readme[2][1] = meta["games"]; readme[3][1] = meta["players"]; readme[4][1] = meta["latest"]
    for r in readme:
        if r[0] == "Upcoming slate": r[1] = meta.get("upcoming_note", "No upcoming games found in the next 8 days.")
    empty = lambda: pd.DataFrame({"Day": ["No upcoming games found in the next 8 days."]})
    order = [("Dashboard", pd.DataFrame(readme)), ("Upcoming Games", tabs.get("upcoming_games", empty())), ("Upcoming Players", tabs.get("upcoming_players", empty())),
             ("Passing", tabs["passing"]), ("Rushing", tabs["rushing"]), ("Receiving", tabs["receiving"]), ("Combo", tabs.get("combo", pd.DataFrame())),
             ("Player Game Log", tabs["log"]), ("Player vs Opponent", tabs["vs_opp"]), ("QB-Receiver Connections", tabs["connections"]),
             ("With-Without Teammate", tabs["with_without"]), ("Splits", tabs["splits"]), ("Games", tabs["games"]), ("Teams", tabs["teams"]),
             ("Weekly Totals", tabs["weekly"]), ("League Totals", tabs["league"])]
    from openpyxl.styles import Font, PatternFill
    with pd.ExcelWriter(OUT / XLSX, engine="openpyxl") as xw:
        for name, df in order:
            hdr = name != "Dashboard"
            df.to_excel(xw, sheet_name=name, index=False, header=hdr)
            ws = xw.sheets[name]
            if hdr:
                ws.freeze_panes = "A2"
                for c in ws[1]: c.font = Font(bold=True, color="FFFFFF"); c.fill = PatternFill("solid", fgColor="013369")
            if name.startswith("Upcoming") and "Day" in df.columns:   # colour-band rows by game day
                for i, (_, hexcol) in enumerate(day_bands(df)):
                    for c in ws[i + 2]: c.fill = PatternFill("solid", fgColor=hexcol)
                for a, b in no_valid_runs(df):
                    for i in range(a, b):
                        for c in ws[i + 2]: c.fill = PatternFill("solid", fgColor=GREY_FILL); c.font = Font(name=c.font.name, sz=c.font.sz, color=GREY_TEXT)
            for col in ws.columns:
                w = max((len(str(c.value)) if c.value is not None else 0) for c in col[:200])
                ws.column_dimensions[col[0].column_letter].width = min(max(8, w + 2), 60)
    for name, df in order:
        df.to_csv(OUT / f"{name.lower().replace(' ', '_').replace('-', '_')}.csv", index=False, header=name != "Dashboard")
    return order


# soft, distinct backgrounds for consecutive game days on the Upcoming tabs (green is reserved for the consistency highlight)
DAY_COLORS = ["DCE9F7", "FDE8CC", "E8DFF5", "FFF5CC", "CDEFEC", "FADCE4", "EBEBEB", "EEF5CC"]


def day_bands(df):
    """[(day label, hex colour)] per data row, colour chosen by the order in which distinct days appear."""
    seen = {}; out = []
    for d in df["Day"].astype(str):
        if d not in seen: seen[d] = DAY_COLORS[len(seen) % len(DAY_COLORS)]
        out.append((d, seen[d]))
    return out


GREY_FILL, GREY_TEXT = "F0F0F0", "8C8C8C"   # "No valid players" lines on Upcoming Players are greyed out


def no_valid_runs(df):
    """[(start, end)] 0-based data-row runs whose Player cell is the 'No valid players' placeholder."""
    if "Player" not in df.columns: return []
    flags = (df["Player"].astype(str) == "No valid players").tolist(); runs = []; i = 0
    while i < len(flags):
        if not flags[i]: i += 1; continue
        j = i
        while j < len(flags) and flags[j]: j += 1
        runs.append((i, j)); i = j
    return runs


def hex_rgb(h): return {"red": int(h[0:2], 16) / 255, "green": int(h[2:4], 16) / 255, "blue": int(h[4:6], 16) / 255}


def day_band_requests(sheet_id, df, ncols, row_count):
    """Reset backgrounds on the tab, then paint one block per game day (rows below the frozen header)."""
    reqs = [{"repeatCell": {"range": {"sheetId": sheet_id, "startRowIndex": 1, "endRowIndex": row_count, "startColumnIndex": 0, "endColumnIndex": ncols},
                            "cell": {"userEnteredFormat": {"backgroundColor": {"red": 1, "green": 1, "blue": 1}}}, "fields": "userEnteredFormat.backgroundColor"}}]
    bands = day_bands(df); i = 0
    while i < len(bands):
        j = i
        while j < len(bands) and bands[j][1] == bands[i][1]: j += 1
        reqs.append({"repeatCell": {"range": {"sheetId": sheet_id, "startRowIndex": i + 1, "endRowIndex": j + 1, "startColumnIndex": 0, "endColumnIndex": ncols},
                                    "cell": {"userEnteredFormat": {"backgroundColor": hex_rgb(bands[i][1])}}, "fields": "userEnteredFormat.backgroundColor"}})
        i = j
    # "No valid players" lines: same text, greyed out (text colour is reset first because rows move between pushes)
    reqs.append({"repeatCell": {"range": {"sheetId": sheet_id, "startRowIndex": 1, "endRowIndex": row_count, "startColumnIndex": 0, "endColumnIndex": ncols},
                                "cell": {"userEnteredFormat": {"textFormat": {"foregroundColor": {"red": 0, "green": 0, "blue": 0}, "italic": False}}},
                                "fields": "userEnteredFormat.textFormat.foregroundColor,userEnteredFormat.textFormat.italic"}})
    for a, b in no_valid_runs(df):
        reqs.append({"repeatCell": {"range": {"sheetId": sheet_id, "startRowIndex": a + 1, "endRowIndex": b + 1, "startColumnIndex": 0, "endColumnIndex": ncols},
                                    "cell": {"userEnteredFormat": {"backgroundColor": hex_rgb(GREY_FILL), "textFormat": {"foregroundColor": hex_rgb(GREY_TEXT)}}},
                                    "fields": "userEnteredFormat.backgroundColor,userEnteredFormat.textFormat.foregroundColor,userEnteredFormat.textFormat.italic"}})
    return reqs

# ----------------------------------------------------------------------------- google sheets via gws

def gws(args, body=None, params=None):
    cmd = ["gws"] + args
    if params is not None: cmd += ["--params", json.dumps(params)]
    if body is not None: cmd += ["--json", json.dumps(body)]
    for attempt in range(6):
        r = subprocess.run(cmd, capture_output=True, text=True)
        out = r.stdout.strip()
        try:
            js = json.loads(out.split("\n}\n")[0] + "\n}") if out.startswith("{") and not out.endswith("}") else json.loads(out)
        except Exception:
            js = {"raw": out, "stderr": r.stderr}
        if isinstance(js, dict) and js.get("error"):
            msg = js["error"].get("message", str(js["error"]))
            code = js["error"].get("code", 0)
            if (code in (429, 500, 503) or "Quota exceeded" in msg or "RESOURCE_EXHAUSTED" in msg) and attempt < 5:
                time.sleep(30 * (attempt + 1)); continue  # Sheets write quota is per minute; back off and retry
            raise RuntimeError(msg)
        return js


def cell(v):
    if v is None: return ""
    if isinstance(v, (np.bool_, bool)): return "Yes" if v else "No"
    if isinstance(v, (np.integer, int)): return int(v)
    if isinstance(v, (np.floating, float)):
        return "" if np.isnan(v) else (int(v) if float(v).is_integer() else float(v))
    if isinstance(v, (np.integer,)): return int(v)
    if isinstance(v, (np.bool_, bool)): return "Yes" if v else "No"
    return str(v)


def col_letter(i):
    out = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26); out = chr(65 + r) + out
    return out


def highlight_requests(sid, existing, order, specs):
    """Replace all conditional-format rules on the listed tabs with one 'consistency >= HIGHLIGHT_MIN' rule each."""
    meta = gws(["sheets", "spreadsheets", "get"], params={"spreadsheetId": sid, "fields": "sheets(properties.sheetId,conditionalFormats)"})
    reqs = []
    for sh in meta.get("sheets", []):
        n = len(sh.get("conditionalFormats", []))
        reqs += [{"deleteConditionalFormatRule": {"sheetId": sh["properties"]["sheetId"], "index": 0}} for _ in range(n)]
    sizes = {name: (len(df) + 1, len(df.columns)) for name, df in order}
    for name, formula in specs.items():
        if name not in existing or name not in sizes: continue
        nrows, ncols = sizes[name]
        first_col = 1 if name == "Upcoming Players" else 0   # keep the Day colour visible in column A
        # The range starts at row 2 (below the frozen header); Sheets evaluates a custom formula relative to the range's top-left cell,
        # so the formula must reference row 2 as well — otherwise every highlight lands one row too low.
        formula2 = re.sub(r"\$([A-Z]+)1\b", r"$\g<1>2", formula)
        reqs.append({"addConditionalFormatRule": {"index": 0, "rule": {
            "ranges": [{"sheetId": existing[name], "startRowIndex": 1, "endRowIndex": nrows + 2, "startColumnIndex": first_col, "endColumnIndex": ncols}],
            "booleanRule": {"condition": {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": formula2}]},
                            "format": {"backgroundColor": {"red": 0.80, "green": 0.93, "blue": 0.80}, "textFormat": {"bold": True}}}}}})
    return reqs


def highlight_specs(order):
    specs = {}
    for name, df in order:
        cols = list(map(str, df.columns))
        if name in ("Passing", "Rushing", "Receiving", "Combo") and "Consistency Score (0-100)" in cols:
            c = col_letter(cols.index("Consistency Score (0-100)"))
            low = f',ISERROR(SEARCH("LOW SAMPLE",${col_letter(cols.index("Data Note"))}1))' if "Data Note" in cols else ""
            specs[name] = f"=AND(ROW()>1,ISNUMBER(${c}1),${c}1>={HIGHLIGHT_MIN:g}{low})"
        # Upcoming Players: no highlight rule — every listed row is already >= UPCOMING_MIN (any old rule on that tab is removed on push)
    return specs



# ==== PROP TOOLS BEGIN ==== (identical block in the basketball and football tracker scripts)
# Adds four tabs to the Google Sheet on each push:
#   Prop Data    - script-written: one row per player with status, a context note and every game value per category (most recent first)
#   Lines        - every player listed; the user types lines and ticks "Over Only" (entries are preserved across pushes, re-mapped by player id;
#                  ticking the box in A1 erases the line numbers at the next push)
#   Sets         - formula-driven: two sets ranked by safety plus backups, built only from players whose lines are filled in
#   Slip Checker - formula-driven: pick player/category from dropdowns, type a line, see how often it hit
# 'Sets Calc' is a hidden working tab. Slip Checker / Sets / Sets Calc are created once (PT_VERSION bump rebuilds them).
PT_VERSION = "v2"
PT_CFG = {
    "nba": dict(sport="bb", cats=[("Points", "pts", "PTS"), ("Rebounds", "reb", "REB"), ("Assists", "ast", "AST"), ("PRA", "pra", "PRA"),
                                  ("Pts+Reb", "pr", "P+R"), ("Pts+Ast", "pa", "P+A"), ("Ast+Reb", "ra", "A+R"), ("3PM", "tpm", "3PM")],
                picks=8, legs=10, wmax=82, blowout=10.0, recent=5, gap=3),
    "nfl": dict(sport="fb", cats=[("Receiving", "rec_yds", "REC"), ("Passing", "pass_yds", "PASS"), ("Rushing", "rush_yds", "RUSH"),
                                  ("Rush+Rec", "scrimmage_yds", "RUSH+REC"), ("Pass+Rush", "pass_rush_yds", "PASS+RUSH")],
                picks=8, legs=10, wmax=20, blowout=9.5, recent=3, gap=2),
    "cfb": dict(sport="fb", cats=[("Receiving", "rec_yds", "REC"), ("Passing", "pass_yds", "PASS"), ("Rushing", "rush_yds", "RUSH"),
                                  ("Rush+Rec", "scrimmage_yds", "RUSH+REC"), ("Pass+Rush", "pass_rush_yds", "PASS+RUSH")],
                picks=6, legs=6, wmax=16, blowout=17.0, recent=3, gap=2),
}
PT = PT_CFG.get(LEAGUE)
PT_FIXED = 9          # Prop Data columns before the game-value blocks: ID, Label, Player, Team, Status, Avail, Context Note, GP, Next Game
PT_CAP = 300          # max players with lines the Sets tab will weigh at once
PT_BACKUPS = 4
PT_L0 = 3             # first roster row on the Lines tab (row 1 = "clear all lines" tick box, row 2 = column headers)
PT_CLEAR_TXT = ("Tick the box in A1 to erase every line number below (the Over Only boxes are kept). "
                "It clears at the next sheet update, or right away if the optional helper script is installed.")
PT_DATA = None        # filled by main() -> pt_build(); pushed by push_to_sheets() -> pt_push()
PT_STATUS = {}
PT_OUT_WORDS = ("out", "doubtful", "injured reserve", "suspen", "physically unable")
PT_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def pt_col(i):
    """0-based column index -> A1 letter(s)."""
    s = ""; i += 1
    while i:
        i, r = divmod(i - 1, 26); s = chr(65 + r) + s
    return s


def pt_avail(inj, day):
    """(status text, availability code) for one injury-report entry. Code: 'OUT' (never picked), 'Q' (allowed, flagged), '' (fine)."""
    st = str(inj.get("status") or "").strip(); why = str(inj.get("why") or "").strip(); note = str(inj.get("note") or "")
    low = st.lower(); label, code = st, ""
    if any(w in low for w in PT_OUT_WORDS): code = "OUT"
    elif "probable" in low: code = ""
    elif low: code = "Q"
    if low == "day-to-day" and note:
        # NBA feed: the designation lives in the comment ("is questionable for Thursday's game ..."); trust it only when it names the slate day
        m = re.search(r"\b(" + "|".join(PT_DAYS) + r")'s\b", note)
        same = bool(m and day is not None and m.group(1) == day.strftime("%A")) or bool(re.search(r"\btonight's\b", note, re.I))
        c = note.lower()
        if same:
            if "questionable" in c: label, code = "Questionable", "Q"
            elif "doubtful" in c: label, code = "Doubtful", "OUT"
            elif "probable" in c: label, code = "Probable", ""
            elif re.search(r"\b(ruled out|is out|won't play|will not play|out for)\b", c): label, code = "Out", "OUT"
            elif re.search(r"\b(available|will play|is good to go|cleared to play)\b", c): label, code = "Available", ""
    return (f"{label} - {why}" if why and label else label), code


def pt_spread(g):
    m = re.search(r"(-?\d+(?:\.\d+)?)\s*$", str(g.get("spread") or ""))
    return abs(float(m.group(1))) if m else None


def pt_build(games, pg, injuries, up, day=None):
    """Assemble the Prop Data rows (pure computation, no network)."""
    cfg = PT; bb = cfg["sport"] == "bb"; cats = cfg["cats"]; R = cfg["recent"]
    pg = pg.copy(); games = games.copy()
    pg["player_id"] = pg.player_id.astype(str); pg["game_id"] = pg.game_id.astype(str); games["game_id"] = games.game_id.astype(str)
    pg["date"] = pg.date.astype(str); games["date"] = games.date.astype(str)
    if bb:
        pg = pg[pg.played == True].copy(); pg["pra"] = pg.pts + pg.reb + pg.ast
        pg["pr"] = pg.pts + pg.reb; pg["pa"] = pg.pts + pg.ast; pg["ra"] = pg.ast + pg.reb
    else:
        pg["pass_rush_yds"] = pg.pass_yds + pg.rush_yds; pg["chances"] = pg.pass_att + pg.rush_att + pg.tgt
    pg = pg.sort_values(["date", "game_id"]).reset_index(drop=True)
    games = games.sort_values(["date", "game_id"])
    team_games = {}
    for g in games.itertuples(index=False):
        for t in (g.home, g.away): team_games.setdefault(t, []).append((g.game_id, g.date))
    # upcoming game per team (first one listed) and the slate date
    nxt = {}
    for g in up or []:
        gd = g.get("date") or day
        for t, o, ha in ((g["home"], g["away"], "vs"), (g["away"], g["home"], "@")):
            if t not in nxt: nxt[t] = dict(opp=o, ha=ha, date=gd, spread=pt_spread(g), fav=str(g.get("spread") or "").split(" ")[0])
    # injury status per player id
    status = {}
    for t, lst in (injuries or {}).items():
        d = nxt.get(t, {}).get("date") or day
        for i in lst:
            txt, code = pt_avail(i, d)
            if txt: status[str(i.get("id"))] = (txt, code, i.get("name", ""))
    by_player = {pid: g for pid, g in pg.groupby("player_id", sort=False)}
    played = {pid: set(g.game_id) for pid, g in by_player.items()}
    cur_team = pg.groupby("player_id").team.last().to_dict()
    names = pg.groupby("player_id").player.last().to_dict()
    # "major" teammates per team, in order of importance
    majors = {}
    if bb:
        for t, g in pg.groupby("team"):
            n = len(team_games.get(t, []))
            agg = g.groupby("player_id")["min"].agg(["size", "mean"])
            q = agg[(agg["size"] >= max(3, 0.25 * n)) & (agg["mean"] >= 24)].sort_values("mean", ascending=False)
            ids = [p for p in q.index if cur_team.get(p) == t][:5]
            for kp in KEY_PLAYERS.get(t, []):
                if str(kp[0]) not in ids and cur_team.get(str(kp[0])) == t: ids.append(str(kp[0]))
            majors[t] = [(p, "") for p in ids]
    else:
        for t, kps in KEY_PLAYERS.items(): majors[t] = [(str(k[0]), k[2] + " ") for k in kps if cur_team.get(str(k[0])) == t]
    avgcols = [c[1] for c in (cats[:4] if bb else cats[:3])]      # with/without averages: PTS/REB/AST/PRA or REC/PASS/RUSH
    avglabs = [c[2] for c in (cats[:4] if bb else cats[:3])]
    rows = []; maxgp = 0
    ids = [p for p in by_player if (not TRACKED or cur_team.get(p) in TRACKED) and str(names.get(p, "")).strip().lower() not in ("", "team")]   # skip ESPN's team-total pseudo rows
    for pid in ids:
        g = by_player[pid]; team = cur_team[pid]; name = names[pid]
        gt = g[g.team == team]                                   # his games with the current team
        notes = []
        # --- own recent availability (relative to the team's schedule since he joined)
        tg = team_games.get(team, [])
        if len(gt):
            first = gt.game_id.iloc[0]; idx = next((k for k, x in enumerate(tg) if x[0] == first), 0)
            seq = [x[0] in played[pid] for x in tg[idx:]]
            out_run = 0
            for v in reversed(seq):
                if v: break
                out_run += 1
            verb = "Did not play in" if bb else "No stats recorded in"
            if out_run: notes.append(f"{verb} team's last {out_run} game{'s' if out_run > 1 else ''}")
            else:
                run = 0
                for v in reversed(seq):
                    if not v: break
                    run += 1
                gap = 0
                for v in reversed(seq[:len(seq) - run]):
                    if v: break
                    gap += 1
                missed = sum(1 for v in seq[-R:] if not v)
                if gap >= cfg["gap"] and run <= 2: notes.append(f"Just back: {run} game{'s' if run > 1 else ''} since missing {gap} straight")
                elif missed >= 2: notes.append(f"Missed {missed} of team's last {min(R, len(seq))}")
        # --- key teammates out or questionable, with his averages without them
        flagged = [(m, role, status[m]) for m, role in majors.get(team, []) if m != pid and m in status and status[m][1] in ("OUT", "Q")]
        flagged.sort(key=lambda x: 0 if x[2][1] == "OUT" else 1)
        for m, role, (txt, code, _) in flagged[:2]:
            mname = f"{role}{names.get(m, m)}"; tag = "OUT" if code == "OUT" else "questionable"
            wo = gt[~gt.game_id.isin(played.get(m, set()))]; wi = gt[gt.game_id.isin(played.get(m, set()))]
            if len(wi) < 2: notes.append(f"{mname} {tag} (has missed most of the season; already in the numbers)")
            elif len(wo) < 2: notes.append(f"{mname} {tag} (under 2 games without him to compare)")
            else:
                keep = [k for k, c in enumerate(avgcols) if bb or max(wo[c].mean(), wi[c].mean()) >= 5]
                if keep:
                    a = ", ".join(f"{wo[avgcols[k]].mean():.1f} {avglabs[k]}" for k in keep); b = "/".join(f"{wi[avgcols[k]].mean():.1f}" for k in keep)
                    notes.append(f"{mname} {tag}: without him ({len(wo)} g) {a} (with: {b})")
        # --- role change
        if bb:
            if len(g) >= 8:
                l5, sea = g["min"].tail(5).mean(), g["min"].mean()
                if abs(l5 - sea) >= 5: notes.append(f"Minutes {'up' if l5 > sea else 'down'}: {l5:.1f} last 5 vs {sea:.1f} season")
                st = g.starter.astype(bool); last3, prior = st.tail(3), st.iloc[:-3]
                if len(prior) >= 5:
                    if last3.all() and prior.mean() < 0.4: notes.append("Starting last 3 (mostly bench before)")
                    elif not last3.any() and prior.mean() > 0.6: notes.append("Off the bench last 3 (mostly starting before)")
        elif len(g) >= 5:
            l3, sea = g.chances.tail(3).mean(), g.chances.mean()
            if abs(l3 - sea) >= max(3.0, 0.35 * sea): notes.append(f"Usage {'up' if l3 > sea else 'down'}: {l3:.1f} chances last 3 vs {sea:.1f} season (attempts+carries+targets)")
        # --- schedule spot and spread
        nx = nxt.get(team); nxtxt = ""
        if nx:
            nd = nx["date"]; nxtxt = f"{nx['ha']} {nx['opp']}" + (f" {nd.strftime('%m/%d')}" if nd else "")
            if nd and tg:
                rest = (nd - dt.date.fromisoformat(tg[-1][1][:10])).days
                if bb and rest == 1: notes.append("2nd night of a back-to-back")
                elif not bb and 0 < rest <= 5: notes.append(f"Short week ({rest} days rest)")
            if nx["spread"] is not None and nx["spread"] >= cfg["blowout"]:
                notes.append(f"Spread {nx['spread']:g} ({nx['fav']} favored): blowout risk")
        stxt, code, _ = status.get(pid, ("", "", ""))
        gd = g.iloc[::-1]                                        # most recent first
        blocks = []
        for _, col, _ in cats:
            vals = [int(v) if float(v).is_integer() else round(float(v), 1) for v in gd[col].tolist()[:cfg["wmax"]]]
            if not bb and not any(vals): vals = []               # a category he has never produced in stays blank (no line would exist)
            blocks.append(vals)
        maxgp = max(maxgp, min(len(g), cfg["wmax"]))
        rows.append(dict(id="p" + pid, player=name, team=team, status=stxt, avail=code, note=" | ".join(notes), gp=int(len(g)), next=nxtxt, blocks=blocks))
    rows.sort(key=lambda r: (r["team"], r["player"]))
    seen = {}
    for r in rows:                                               # dropdown labels must be unique
        lab = f"{r['player']} ({r['team']})"; seen[lab] = seen.get(lab, 0) + 1
        r["label"] = lab if seen[lab] == 1 else f"{lab} #{seen[lab]}"
    return dict(rows=rows, W=max(10, maxgp), stamp=dt.datetime.now(TZ).strftime("%Y-%m-%d %I:%M %p %Z"), league=LEAGUE)


def pt_prop_values(prop):
    cats = PT["cats"]; W = prop["W"]
    head = ["ID", "Label", "Player", "Team", "Status", "Avail", "Context Note", "GP", "Next Game"]
    for c in cats: head += [f"{c[2]} g{k}" for k in range(1, W + 1)]
    out = [["W", W, "Updated", prop["stamp"], "Categories", len(cats), f"tools {PT_VERSION}-{prop['league']}", "", "g1 = most recent game"], head]
    for r in prop["rows"]:
        row = [r["id"], r["label"], r["player"], r["team"], r["status"], r["avail"], r["note"], r["gp"], r["next"]]
        for b in r["blocks"]: row += b + [""] * (W - len(b))
        while row and row[-1] == "": row.pop()
        out.append(row)
    return out


def pt_write(sid, rng, rows, mode="RAW"):
    start = 0; m = re.match(r"(.*!)([A-Z]+)(\d+)$", rng); pre, colA, r0 = m.group(1), m.group(2), int(m.group(3))
    while start < len(rows):
        chunk = rows[start:start + 500]
        while len(json.dumps(chunk)) > 90000 and len(chunk) > 1: chunk = chunk[: max(1, len(chunk) // 2)]
        gws(["sheets", "spreadsheets", "values", "update"], params={"spreadsheetId": sid, "range": f"{pre}{colA}{r0 + start}", "valueInputOption": mode}, body={"values": chunk})
        start += len(chunk)


def pt_lines_values(prop, old):
    """Lines tab values: row 1 = clear-all tick box, row 2 = headers, then the full roster with any lines / over-only ticks the user
    already entered carried over by player id. If the tick box in A1 is set, the line numbers are dropped (over-only ticks stay)."""
    cats = [c[0] for c in PT["cats"]]; K = len(cats)
    head = ["Team", "Player", "Status", "Next Game"]
    for c in cats: head += [f"{c} Line", f"{c} Over Only"]
    head.append("ID")
    kept = {}; clear = False
    hi = next((i for i, r in enumerate((old or [])[:2]) if "ID" in [str(x) for x in r]), None)   # header row: 2nd row (current layout) or 1st (v1 layout)
    if hi is not None:
        clear = hi == 1 and bool(old[0]) and (old[0][0] is True or str(old[0][0]).upper() == "TRUE")
        oh = [str(x) for x in old[hi]]; ic = oh.index("ID")
        cmap = [(oh.index(f"{c} Line") if f"{c} Line" in oh else None, oh.index(f"{c} Over Only") if f"{c} Over Only" in oh else None) for c in cats]
        for r in old[hi + 1:]:
            if len(r) <= ic or not r[ic]: continue
            ent = []
            for lc, oc in cmap:
                lv = r[lc] if lc is not None and lc < len(r) and not clear else ""; ov = r[oc] if oc is not None and oc < len(r) else False
                ent += [lv if lv not in (None, "") else "", ov is True or str(ov).upper() == "TRUE"]
            if any(e not in ("", False) for e in ent): kept[str(r[ic])] = ent
    rows = [[False, "Clear all lines", PT_CLEAR_TXT] + [""] * (len(head) - 3), head]; carried = 0
    for r in prop["rows"]:
        ent = kept.get(r["id"])
        if ent: carried += 1
        rows.append([r["team"], r["player"], r["status"], r["next"]] + (ent or ["", False] * K) + [r["id"]])
    pad = max(0, (len(old) if old else 0) - len(rows))            # blank out leftover rows from a longer previous list
    rows += [[""] * len(head) for _ in range(pad)]
    return rows, len(prop["rows"]), carried, clear


def pt_hdr(sh, r0, r1, c0, c1, bg="1F3864", fg="FFFFFF", bold=True, wrap=None):
    fmt = {"textFormat": {"bold": bold, "foregroundColor": hex_rgb(fg)}, "backgroundColor": hex_rgb(bg)}; fields = "userEnteredFormat(textFormat,backgroundColor"
    if wrap: fmt["wrapStrategy"] = wrap; fmt["verticalAlignment"] = "MIDDLE"; fields += ",wrapStrategy,verticalAlignment"
    return {"repeatCell": {"range": {"sheetId": sh, "startRowIndex": r0, "endRowIndex": r1, "startColumnIndex": c0, "endColumnIndex": c1},
                           "cell": {"userEnteredFormat": fmt}, "fields": fields + ")"}}


def pt_width(sh, c0, c1, px):
    return {"updateDimensionProperties": {"range": {"sheetId": sh, "dimension": "COLUMNS", "startIndex": c0, "endIndex": c1}, "properties": {"pixelSize": px}, "fields": "pixelSize"}}


def pt_hide(sh, c0, c1, hidden=True):
    return {"updateDimensionProperties": {"range": {"sheetId": sh, "dimension": "COLUMNS", "startIndex": c0, "endIndex": c1}, "properties": {"hiddenByUser": hidden}, "fields": "hiddenByUser"}}


def pt_grid(sh, rows, cols, frozen_rows=0, frozen_cols=0):
    return {"updateSheetProperties": {"properties": {"sheetId": sh, "gridProperties": {"rowCount": rows, "columnCount": cols, "frozenRowCount": frozen_rows, "frozenColumnCount": frozen_cols}},
                                      "fields": "gridProperties(rowCount,columnCount,frozenRowCount,frozenColumnCount)"}}


def pt_merge(sh, r, c0, c1):
    """Merge one row across columns c0..c1 and wrap its text (used for the instruction lines)."""
    return {"mergeCells": {"range": {"sheetId": sh, "startRowIndex": r, "endRowIndex": r + 1, "startColumnIndex": c0, "endColumnIndex": c1}, "mergeType": "MERGE_ALL"}}


def pt_rowh(sh, r0, r1, px):
    return {"updateDimensionProperties": {"range": {"sheetId": sh, "dimension": "ROWS", "startIndex": r0, "endIndex": r1}, "properties": {"pixelSize": px}, "fields": "pixelSize"}}


def pt_wrap(sh, r0, r1, c0, c1):
    return {"repeatCell": {"range": {"sheetId": sh, "startRowIndex": r0, "endRowIndex": r1, "startColumnIndex": c0, "endColumnIndex": c1},
                           "cell": {"userEnteredFormat": {"wrapStrategy": "WRAP", "verticalAlignment": "MIDDLE"}}, "fields": "userEnteredFormat(wrapStrategy,verticalAlignment)"}}


def pt_layout():
    """Column map of the hidden Sets Calc tab (0-based)."""
    K = len(PT["cats"]); L = dict(K=K)
    L["line"] = [4 + 2 * k for k in range(K)]; L["only"] = [5 + 2 * k for k in range(K)]
    L["id"] = 4 + 2 * K; L["r"] = L["id"] + 1; L["av"] = L["id"] + 2; base = L["id"] + 3
    for gi, nm in enumerate(("n", "ov", "un", "n10", "ov10", "un10", "sO", "sU", "S", "side")): L[nm] = [base + gi * K + k for k in range(K)]
    a = base + 10 * K
    L["s1"], L["c1"] = a, a + 1; L["Sx"] = [a + 2 + k for k in range(K)]
    for j, nm in enumerate(("s2", "c2", "key1", "in1", "v2", "cS2", "key2", "in2", "vB", "cB", "keyB", "useB")): L[nm] = a + 2 + K + j
    L["last"] = L["useB"]; L["R0"], L["R1"] = 3, 2 + PT_CAP
    return L


def pt_area():
    """A1 text of the game-value area on Prop Data, and the expression for the block width."""
    return f"'Prop Data'!${pt_col(PT_FIXED)}$3:${pt_col(PT_FIXED + len(PT['cats']) * PT['wmax'] - 1)}", "'Prop Data'!$B$1"


def pt_block(rref, kexpr, width=None):
    """Range expression for one player's game values in category kexpr (1-based); width=None -> full season, else first `width` (most recent) games."""
    area, W = pt_area()
    end = f"({kexpr})*{W}" if width is None else f"(({kexpr})-1)*{W}+{width}"
    return f"INDEX({area},{rref},(({kexpr})-1)*{W}+1):INDEX({area},{rref},{end})"


def pt_calc_values():
    L = pt_layout(); K = L["K"]; cats = [c[0] for c in PT["cats"]]; N = PT["picks"]; r = L["R0"]
    C = lambda i: pt_col(i); A = lambda i: f"${C(i)}{r}"                      # relative-row, fixed-column reference on the first formula row
    rng = lambda i: f"${C(i)}${L['R0']}:${C(i)}${L['R1']}"
    span = lambda cols: f"${C(cols[0])}{r}:${C(cols[-1])}{r}"
    lines_last = C(4 + 2 * K)
    cond = "+".join(f"(Lines!{C(4 + 2 * k)}{PT_L0}:{C(4 + 2 * k)}<>\"\")" for k in range(K))
    head = ["Team", "Player", "Status", "Next Game"] + [x for c in cats for x in (f"{c} Line", f"{c} Only")] + ["ID", "PD row", "Avail"]
    for nm in ("n", "over", "under", "n10", "over10", "under10", "scoreO", "scoreU", "score", "side"): head += [f"{nm} {c}" for c in cats]
    head += ["best", "best cat"] + [f"alt {c}" for c in cats] + ["2nd", "2nd cat", "key1", "in Set 1", "set2 score", "set2 cat", "key2", "in Set 2", "backup score", "backup cat", "keyB", "backup use"]
    row = [""] * (L["last"] + 1)
    row[0] = f"=IFERROR(FILTER(Lines!A{PT_L0}:{lines_last},{cond}),\"\")"
    row[L["r"]] = f"=IF({A(1)}=\"\",\"\",IFERROR(MATCH({A(L['id'])},'Prop Data'!$A$3:$A,0),\"\"))"
    row[L["av"]] = f"=IF({A(L['r'])}=\"\",\"\",INDEX('Prop Data'!$F$3:$F,{A(L['r'])}))"
    for k in range(K):
        blk, b10 = pt_block(A(L["r"]), k + 1), pt_block(A(L["r"]), k + 1, 10)
        n, ov, un, n10, ov10, un10, sO, sU, S = (A(L[x][k]) for x in ("n", "ov", "un", "n10", "ov10", "un10", "sO", "sU", "S"))
        ln, only, av = A(L["line"][k]), A(L["only"][k]), A(L["av"])
        row[L["n"][k]] = f"=IF(OR({A(L['r'])}=\"\",NOT(ISNUMBER({ln}))),\"\",COUNT({blk}))"
        row[L["ov"][k]] = f"=IF({n}=\"\",\"\",COUNTIF({blk},\">\"&{ln}))"
        row[L["un"][k]] = f"=IF({n}=\"\",\"\",COUNTIF({blk},\"<\"&{ln}))"
        row[L["n10"][k]] = f"=IF({n}=\"\",\"\",COUNT({b10}))"
        row[L["ov10"][k]] = f"=IF({n}=\"\",\"\",COUNTIF({b10},\">\"&{ln}))"
        row[L["un10"][k]] = f"=IF({n}=\"\",\"\",COUNTIF({b10},\"<\"&{ln}))"
        pen = f"IF({av}=\"Q\",0.05,0)"
        row[L["sO"][k]] = f"=IF({n}=\"\",\"\",IF(OR({n}<3,{av}=\"OUT\"),-1,0.55*({ov}+1)/({n}+2)+0.45*{ov10}/{n10}-{pen}))"
        row[L["sU"][k]] = f"=IF({n}=\"\",\"\",IF(OR({n}<3,{av}=\"OUT\",{only}=TRUE),-1,0.55*({un}+1)/({n}+2)+0.45*{un10}/{n10}-{pen}))"
        row[L["S"][k]] = f"=IF({n}=\"\",-1,MAX({sO},{sU}))"
        row[L["side"][k]] = f"=IF({S}<=0,\"\",IF({sO}>={sU},\"Over\",\"Under\"))"
        row[L["Sx"][k]] = f"=IF({A(L['c1'])}={k + 1},-1,{S})"
    S_, Sx_ = span(L["S"]), span(L["Sx"])
    row[L["s1"]] = f"=IF(MAX({S_})>0,MAX({S_}),\"\")"
    row[L["c1"]] = f"=IF({A(L['s1'])}=\"\",\"\",MATCH({A(L['s1'])},{S_},0))"
    row[L["s2"]] = f"=IF(MAX({Sx_})>0,MAX({Sx_}),\"\")"
    row[L["c2"]] = f"=IF({A(L['s2'])}=\"\",\"\",MATCH({A(L['s2'])},{Sx_},0))"
    eps = "ROW()*0.0000001"
    row[L["key1"]] = f"=IF({A(L['s1'])}=\"\",\"\",{A(L['s1'])}-{eps})"
    row[L["in1"]] = f"=IF({A(L['key1'])}=\"\",FALSE,RANK({A(L['key1'])},{rng(L['key1'])})<={N})"
    row[L["v2"]] = f"=IF({A(L['in1'])},{A(L['s2'])},{A(L['s1'])})"
    row[L["cS2"]] = f"=IF({A(L['in1'])},{A(L['c2'])},{A(L['c1'])})"
    row[L["key2"]] = f"=IF({A(L['v2'])}=\"\",\"\",{A(L['v2'])}-{eps})"
    row[L["in2"]] = f"=IF({A(L['key2'])}=\"\",FALSE,RANK({A(L['key2'])},{rng(L['key2'])})<={N})"
    row[L["vB"]] = f"=IF(AND({A(L['in1'])},{A(L['in2'])}),\"\",IF(OR({A(L['in1'])},{A(L['in2'])}),{A(L['s2'])},{A(L['s1'])}))"
    row[L["cB"]] = f"=IF(OR({A(L['in1'])},{A(L['in2'])}),{A(L['c2'])},{A(L['c1'])})"
    row[L["keyB"]] = f"=IF({A(L['vB'])}=\"\",\"\",{A(L['vB'])}-{eps})"
    row[L["useB"]] = f"=IF({A(L['in1'])},\"Set 2 only\",IF({A(L['in2'])},\"Set 1 only\",\"Either set\"))"
    return [[f"{PT_VERSION}-{LEAGUE}", "Working tab for the Sets tab. Do not edit."], head, row], L


PT_SETS_HEAD = ["#", "Player", "Team", "Category", "Pick", "Line", "Season hits", "Last 10", "Last 5", "Last 10 results (newest first)", "Safety (0-100)", "Status", "Flags", "Context note", "Use in"]
PT_HC = 16   # first helper column (Q) on the Sets and Slip Checker tabs


def pt_flag_expr(note, hits, n, h10, n10, near, m, av, extra=""):
    return (f"TEXTJOIN(\"; \",TRUE,IF({av}=\"OUT\",\"LISTED OUT\",\"\"),IF({av}=\"Q\",\"Questionable (voids if he sits)\",\"\"),"
            f"IF(REGEXMATCH({note}&\"\",\"^(Did not play|No stats recorded|Just back|Missed)\"),\"Recent absence (see note)\",\"\"),"
            f"IF({n}<3,\"Under 3 games\",IF(OR({hits}/{n}<0.6,{h10}/{n10}<0.7),\"Below usual bar\",\"\")),IF(AND({n}>=3,{n}<8),\"Small sample\",\"\"),"
            f"IF({near}>=3,{near}&\" of last 10 within \"&{m}&\" of the line\",\"\"){extra})")


def pt_sets_values():
    L = pt_layout(); K = L["K"]; cats = [c[0] for c in PT["cats"]]; N = PT["picks"]
    SC = "'Sets Calc'!"; C = pt_col
    rng = lambda i: f"{SC}${C(i)}${L['R0']}:${C(i)}${L['R1']}"
    blockrng = lambda cols: f"{SC}${C(cols[0])}${L['R0']}:${C(cols[-1])}${L['R1']}"
    H = [C(PT_HC + j) for j in range(10)]     # Q cr, R ck, S pr, T hits, U n, V hits10, W n10, X near, Y margin, Z avail
    choose = ",".join(f"\"{c}\"" for c in cats)

    def pick(x, j, keycol, catcol, use=False):
        q, rk, pr, th, un, v10, w10, nr, mg, av = (f"${h}{x}" for h in H)
        b10, b5 = pt_block(pr, rk, 10), pt_block(pr, rk, 5)
        row = [""] * (PT_HC + 10)
        row[PT_HC] = f"=IFERROR(MATCH(LARGE({rng(keycol)},{j}),{rng(keycol)},0),\"\")"
        row[PT_HC + 1] = f"=IF({q}=\"\",\"\",INDEX({rng(catcol)},{q}))"
        row[PT_HC + 2] = f"=IF({q}=\"\",\"\",INDEX({rng(L['r'])},{q}))"
        row[PT_HC + 3] = f"=IF({q}=\"\",\"\",IF($E{x}=\"Over\",INDEX({blockrng(L['ov'])},{q},{rk}),INDEX({blockrng(L['un'])},{q},{rk})))"
        row[PT_HC + 4] = f"=IF({q}=\"\",\"\",INDEX({blockrng(L['n'])},{q},{rk}))"
        row[PT_HC + 5] = f"=IF({q}=\"\",\"\",IF($E{x}=\"Over\",INDEX({blockrng(L['ov10'])},{q},{rk}),INDEX({blockrng(L['un10'])},{q},{rk})))"
        row[PT_HC + 6] = f"=IF({q}=\"\",\"\",INDEX({blockrng(L['n10'])},{q},{rk}))"
        row[PT_HC + 8] = f"=IF({q}=\"\",\"\",MAX(0.6,ROUND(0.075*$F{x},1)))"
        row[PT_HC + 7] = f"=IF({q}=\"\",\"\",COUNTIFS({b10},\">=\"&($F{x}-{mg}),{b10},\"<=\"&($F{x}+{mg})))"
        row[PT_HC + 9] = f"=IF({q}=\"\",\"\",INDEX({rng(L['av'])},{q}))"
        row[0] = j
        row[1] = f"=IF({q}=\"\",\"\",INDEX({rng(1)},{q}))"
        row[2] = f"=IF({q}=\"\",\"\",INDEX({rng(0)},{q}))"
        row[3] = f"=IF({q}=\"\",\"\",CHOOSE({rk},{choose}))"
        row[4] = f"=IF({q}=\"\",\"\",INDEX({blockrng(L['side'])},{q},{rk}))"
        row[5] = f"=IF({q}=\"\",\"\",INDEX({SC}$A${L['R0']}:${C(L['id'])}${L['R1']},{q},3+2*{rk}))"
        row[6] = f"=IF({q}=\"\",\"\",{th}&\" of \"&{un})"
        row[7] = f"=IF({q}=\"\",\"\",{v10}&\" of \"&{w10})"
        row[8] = f"=IF({q}=\"\",\"\",COUNTIF({b5},IF($E{x}=\"Over\",\">\",\"<\")&$F{x})&\" of \"&COUNT({b5}))"
        row[9] = f"=IF({q}=\"\",\"\",TEXTJOIN(\", \",TRUE,{b10}))"
        row[10] = f"=IF({q}=\"\",\"\",ROUND(100*INDEX({blockrng(L['S'])},{q},{rk}),0))"
        row[11] = f"=IF({q}=\"\",\"\",INDEX('Prop Data'!$E$3:$E,{pr}))"
        row[12] = f"=IF({q}=\"\",\"\",{pt_flag_expr(f'$N{x}', th, un, v10, w10, nr, mg, av)})"
        row[13] = f"=IF({q}=\"\",\"\",INDEX('Prop Data'!$G$3:$G,{pr}))"
        if use: row[14] = f"=IF({q}=\"\",\"\",INDEX({rng(L['useB'])},{q}))"
        return row

    cond = "+".join(f"(Lines!{C(4 + 2 * k)}{PT_L0}:{C(4 + 2 * k)}<>\"\")" for k in range(K))
    cnt = f"SUMPRODUCT(--(({cond})>0))"
    lab = PT_CFG[LEAGUE]["cats"]
    rows = [[f"SETS - built from the lines you enter on the Lines tab ({N} picks per set)"],
            [f"=\"Data and notes as of \"&'Prop Data'!$D$1&\"   |   Players with lines entered: \"&{cnt}&IF({cnt}>{PT_CAP},\"  (only the first {PT_CAP} are weighed)\",\"\")"],
            [f"=IFERROR(\"Left out, listed Out/Doubtful: \"&TEXTJOIN(\", \",TRUE,FILTER({rng(1)},{rng(L['av'])}=\"OUT\")),\"Left out, listed Out/Doubtful: none\")"],
            [f"=IFERROR(\"Left out, under 3 games of data or line not a number: \"&TEXTJOIN(\", \",TRUE,FILTER({rng(1)},{rng(1)}<>\"\",{rng(L['s1'])}=\"\",{rng(L['av'])}<>\"OUT\")),\"Left out, under 3 games of data: none\")"],
            ["Rules: no player twice in a set; a player can be in both sets but never in the same category; no Unders on Over Only lines; a player with blank lines is ignored. "
             "Safety blends season hit rate (55%) and last-10 hit rate (45%); it is a ranking score, not a probability. Questionable players take a 5-point penalty."],
            [""], ["SET 1 (safer)"], PT_SETS_HEAD[:14]]
    x = len(rows) + 1
    for j in range(1, N + 1): rows.append(pick(x, j, L["key1"], L["c1"])); x += 1
    rows += [[""], ["SET 2"], PT_SETS_HEAD[:14]]; x += 3
    for j in range(1, N + 1): rows.append(pick(x, j, L["key2"], L["cS2"])); x += 1
    rows += [[""], ["BACKUPS (already checked against the no-repeat rules; 'Use in' says which set each can go into)"], PT_SETS_HEAD]; x += 3
    for j in range(1, PT_BACKUPS + 1): rows.append(pick(x, j, L["keyB"], L["cB"], use=True)); x += 1
    return rows


PT_SLIP_HEAD = ["Leg", "Player", "Category", "Line", "Type", "Season Over", "Season Under", "Last 10 Over", "Last 10 Under", "Last 5 Over", "Last 5 Under",
                "Better side", "Last 10 results (newest first)", "Status", "Flags", "Context note"]


def pt_slip_values():
    cats = [c[0] for c in PT["cats"]]; legs = PT["legs"]; C = pt_col
    H = [C(PT_HC + 1 + j) for j in range(12)]   # R pr, S ck, T n, U ov, V un, W n10, X ov10, Y un10, Z margin, AA near, AB avail, AC over-only flag
    first = 5; last = first + legs - 1
    rows = [[f"SLIP CHECKER - up to {legs} legs" + (" (college slips cap at 6)" if LEAGUE == "cfb" else "")],
            ["Pick a player (type to search the dropdown) and a category, type the line, and set Type to 'Over only' if there is no Under. Counts are games over/under the line; a game landing exactly on the line counts for neither. Delete a row's entries to clear it."],
            [f"=\"Data and notes as of \"&'Prop Data'!$D$1"], PT_SLIP_HEAD]
    cat_list = "{" + ",".join(f"\"{c}\"" for c in cats) + "}"
    for i in range(legs):
        x = first + i
        pr, ck, n, ov, un, n10, ov10, un10, mg, nr, av, oo = (f"${h}{x}" for h in H)
        blk, b10, b5 = pt_block(pr, ck), pt_block(pr, ck, 10), pt_block(pr, ck, 5)
        ok = f"OR({pr}=\"\",{ck}=\"\",NOT(ISNUMBER($D{x})))"
        pct = lambda a, b: f"IF({b}=0,\"no games\",{a}&\" of \"&{b}&\" (\"&ROUND(100*{a}/{b},0)&\"%)\")"
        row = [""] * (PT_HC + 13)
        row[0] = i + 1
        row[PT_HC + 1] = f"=IF($B{x}=\"\",\"\",IFERROR(MATCH($B{x},'Prop Data'!$B$3:$B,0),\"\"))"
        row[PT_HC + 2] = f"=IF($C{x}=\"\",\"\",IFERROR(MATCH($C{x},{cat_list},0),\"\"))"
        row[PT_HC + 3] = f"=IF({ok},\"\",COUNT({blk}))"
        row[PT_HC + 4] = f"=IF({n}=\"\",\"\",COUNTIF({blk},\">\"&$D{x}))"
        row[PT_HC + 5] = f"=IF({n}=\"\",\"\",COUNTIF({blk},\"<\"&$D{x}))"
        row[PT_HC + 6] = f"=IF({n}=\"\",\"\",COUNT({b10}))"
        row[PT_HC + 7] = f"=IF({n}=\"\",\"\",COUNTIF({b10},\">\"&$D{x}))"
        row[PT_HC + 8] = f"=IF({n}=\"\",\"\",COUNTIF({b10},\"<\"&$D{x}))"
        row[PT_HC + 9] = f"=IF({n}=\"\",\"\",MAX(0.6,ROUND(0.075*$D{x},1)))"
        row[PT_HC + 10] = f"=IF({n}=\"\",\"\",COUNTIFS({b10},\">=\"&($D{x}-{mg}),{b10},\"<=\"&($D{x}+{mg})))"
        row[PT_HC + 11] = f"=IF({pr}=\"\",\"\",INDEX('Prop Data'!$F$3:$F,{pr}))"
        row[PT_HC + 12] = f"=IF($E{x}=\"Over only\",TRUE,FALSE)"
        row[5] = f"=IF({n}=\"\",\"\",{pct(ov, n)})"
        row[6] = f"=IF({n}=\"\",\"\",IF({oo},\"n/a\",{pct(un, n)}))"
        row[7] = f"=IF({n}=\"\",\"\",{pct(ov10, n10)})"
        row[8] = f"=IF({n}=\"\",\"\",IF({oo},\"n/a\",{pct(un10, n10)}))"
        row[9] = f"=IF({n}=\"\",\"\",COUNTIF({b5},\">\"&$D{x})&\" of \"&COUNT({b5}))"
        row[10] = f"=IF({n}=\"\",\"\",IF({oo},\"n/a\",COUNTIF({b5},\"<\"&$D{x})&\" of \"&COUNT({b5})))"
        row[11] = f"=IF({n}=\"\",\"\",IF({n}=0,\"\",IF(OR({oo},0.55*({ov}+1)/({n}+2)+0.45*{ov10}/{n10}>=0.55*({un}+1)/({n}+2)+0.45*{un10}/{n10}),\"Over\",\"Under\")))"
        row[12] = f"=IF({n}=\"\",\"\",TEXTJOIN(\", \",TRUE,{b10}))"
        row[13] = f"=IF({pr}=\"\",\"\",INDEX('Prop Data'!$E$3:$E,{pr}))"
        bh, b10h = f"IF($L{x}=\"Under\",{un},{ov})", f"IF($L{x}=\"Under\",{un10},{ov10})"
        row[14] = f"=IF({n}=\"\",\"\",IF({n}=0,\"No games in this category\",{pt_flag_expr(f'$P{x}', bh, n, b10h, n10, nr, mg, av)}))"
        row[15] = f"=IF({pr}=\"\",\"\",INDEX('Prop Data'!$G$3:$G,{pr}))"
        rows.append(row)
    # helper columns for the summary: better-side season rate and last-10 rate per leg
    AD, AE = C(PT_HC + 13), C(PT_HC + 14)
    for i in range(legs):
        x = first + i; n, ov, un, n10, ov10, un10 = (f"${H[j]}{x}" for j in (2, 3, 4, 5, 6, 7))
        rows[4 + i] += [f"=IF(OR({n}=\"\",{n}=0),\"\",IF($L{x}=\"Under\",{un},{ov})/{n})", f"=IF(OR({n}=\"\",{n}=0),\"\",IF($L{x}=\"Under\",{un10},{ov10})/{n10})"]
    ad, ae = f"${AD}${first}:${AD}${last}", f"${AE}${first}:${AE}${last}"
    leg_txt = lambda m: (f"INDEX($B${first}:$B${last},{m})&\" \"&INDEX($C${first}:$C${last},{m})&\" \"&INDEX($L${first}:$L${last},{m})&\" \"&INDEX($D${first}:$D${last},{m})")
    rows += [[""],
             ["Slip summary"],
             ["Legs entered", f"=COUNT({ad})"],
             ["Weakest leg (season)", f"=IF(COUNT({ad})=0,\"\",{leg_txt(f'MATCH(MIN({ad}),{ad},0)')}&\": \"&ROUND(100*MIN({ad}),0)&\"% of games\")"],
             ["Weakest leg (last 10)", f"=IF(COUNT({ae})=0,\"\",{leg_txt(f'MATCH(MIN({ae}),{ae},0)')}&\": \"&ROUND(100*MIN({ae}),0)&\"% of last 10\")"],
             ["Legs below usual bar", f"=IF(COUNT({ad})=0,\"\",SUMPRODUCT(--ISNUMBER(SEARCH(\"Below usual bar\",$O${first}:$O${last})))&\" of \"&COUNT({ad})&\"  (bar: 60% season and 7 of last 10)\")"],
             ["Out or questionable", f"=IF(COUNT({ad})=0,\"\",IFERROR(TEXTJOIN(\", \",TRUE,FILTER($B${first}:$B${last},(${H[10]}${first}:${H[10]}${last}=\"OUT\")+(${H[10]}${first}:${H[10]}${last}=\"Q\"))),\"none\"))"]]
    return rows, first, last


def pt_push(sid, existing, prop):
    """Write/refresh the tool tabs. `existing` = {tab title: sheetId}. Never clears anything the user typed."""
    cfg = PT; cats = [c[0] for c in cfg["cats"]]; K = len(cats)
    sv = ["sheets", "spreadsheets"]
    colors = {"Slip Checker": "F4B183", "Lines": "FFD966", "Sets": "A9D18E", "Prop Data": "BFBFBF", "Sets Calc": "BFBFBF"}
    had = {t: (t in existing) for t in colors}
    add = []
    for idx, t in ((1, "Slip Checker"), (2, "Lines"), (3, "Sets")):
        if t not in existing: add.append({"addSheet": {"properties": {"title": t, "index": idx, "tabColor": hex_rgb(colors[t])}}})
    for t in ("Prop Data", "Sets Calc"):
        if t not in existing: add.append({"addSheet": {"properties": {"title": t, "tabColor": hex_rgb(colors[t]), "hidden": t == "Sets Calc"}}})
    if add:
        gws(sv + ["batchUpdate"], params={"spreadsheetId": sid}, body={"requests": add})
        meta = gws(sv + ["get"], params={"spreadsheetId": sid, "fields": "sheets.properties"})
        existing = {s["properties"]["title"]: s["properties"]["sheetId"] for s in meta["sheets"]}
    # 1) read what the user has on the Lines tab (must succeed before anything on that tab is rewritten) and the tools version marker
    old, marker = [], ""
    want = [r for t, r in (("Lines", "'Lines'!A1:" + pt_col(4 + 2 * K + 4)), ("Sets Calc", "'Sets Calc'!A1")) if had[t]]
    if want:
        got = gws(sv + ["values", "batchGet"], params={"spreadsheetId": sid, "ranges": want, "valueRenderOption": "UNFORMATTED_VALUE"})
        vr = got.get("valueRanges") if isinstance(got, dict) else None
        if vr is None or len(vr) != len(want): raise RuntimeError(f"could not read the Lines tab: {str(got)[:200]}")
        res = dict(zip([t for t in ("Lines", "Sets Calc") if had[t]], vr))
        if had["Lines"]: old = res["Lines"].get("values", [])
        if had["Sets Calc"]: marker = ((res["Sets Calc"].get("values") or [[""]])[0] or [""])[0]
    rebuild = marker != f"{PT_VERSION}-{LEAGUE}" or not all(had[t] for t in ("Slip Checker", "Sets", "Sets Calc"))
    # 2) Prop Data (script-owned: clear + rewrite)
    pv = pt_prop_values(prop); pd_cols = PT_FIXED + K * cfg["wmax"] + 1; sh = existing["Prop Data"]
    gws(sv + ["batchUpdate"], params={"spreadsheetId": sid}, body={"requests": [pt_grid(sh, len(pv) + 10, pd_cols, 2, 3)]})
    gws(sv + ["values", "batchClear"], params={"spreadsheetId": sid}, body={"ranges": ["'Prop Data'"]})
    pt_write(sid, "'Prop Data'!A1", pv)
    # 3) Lines (user-owned: rewrite in place with entries carried over; no clear)
    lv, nplayers, carried, cleared = pt_lines_values(prop, old); ncol = 4 + 2 * K + 1; sh_l = existing["Lines"]; r0 = PT_L0 - 1
    reqs = [pt_grid(sh_l, max(len(lv) + 5, 50), ncol, 2, 2)]
    gws(sv + ["batchUpdate"], params={"spreadsheetId": sid}, body={"requests": reqs})
    pt_write(sid, "'Lines'!A1", lv)
    reqs = [pt_hdr(sh_l, 0, 1, 0, ncol, bg="FCE4D6", fg="000000", wrap="OVERFLOW_CELL"), pt_hdr(sh_l, 1, 2, 0, ncol, wrap="WRAP"), pt_hdr(sh, 0, 2, 0, PT_FIXED), pt_width(sh_l, 0, 1, 60), pt_width(sh_l, 1, 2, 190), pt_width(sh_l, 2, 3, 170), pt_width(sh_l, 3, 4, 95),
            pt_width(sh_l, 4, 4 + 2 * K, 82), pt_hide(sh_l, 0, ncol, False), pt_hide(sh_l, ncol - 1, ncol),
            {"setDataValidation": {"range": {"sheetId": sh_l, "startRowIndex": 0, "startColumnIndex": 0, "endColumnIndex": ncol}}},   # reset, then re-apply the tick boxes
            {"setDataValidation": {"range": {"sheetId": sh_l, "startRowIndex": 0, "endRowIndex": 1, "startColumnIndex": 0, "endColumnIndex": 1}, "rule": {"condition": {"type": "BOOLEAN"}, "strict": True}}},
            {"repeatCell": {"range": {"sheetId": sh_l, "startRowIndex": 0, "endRowIndex": 1, "startColumnIndex": 0, "endColumnIndex": 1},
                            "cell": {"userEnteredFormat": {"horizontalAlignment": "CENTER"}}, "fields": "userEnteredFormat(horizontalAlignment)"}},
            {"repeatCell": {"range": {"sheetId": sh_l, "startRowIndex": 0, "endRowIndex": 1, "startColumnIndex": 1, "endColumnIndex": ncol},
                            "cell": {"userEnteredFormat": {"horizontalAlignment": "LEFT"}}, "fields": "userEnteredFormat(horizontalAlignment)"}}]
    for k in range(K):
        reqs.append({"setDataValidation": {"range": {"sheetId": sh_l, "startRowIndex": r0, "endRowIndex": r0 + nplayers, "startColumnIndex": 5 + 2 * k, "endColumnIndex": 6 + 2 * k},
                                           "rule": {"condition": {"type": "BOOLEAN"}, "strict": True}}})
        reqs.append({"repeatCell": {"range": {"sheetId": sh_l, "startRowIndex": r0, "endRowIndex": r0 + nplayers, "startColumnIndex": 4 + 2 * k, "endColumnIndex": 5 + 2 * k},
                                    "cell": {"userEnteredFormat": {"backgroundColor": hex_rgb("FFF8DC"), "horizontalAlignment": "CENTER"}}, "fields": "userEnteredFormat(backgroundColor,horizontalAlignment)"}})
    reqs += [pt_width(sh, 1, 2, 200), pt_width(sh, 6, 7, 420)]
    gws(sv + ["batchUpdate"], params={"spreadsheetId": sid}, body={"requests": reqs})
    # 4) formula tabs (first run or version change only)
    if rebuild:
        L = pt_layout(); calc, _ = pt_calc_values(); sets = pt_sets_values(); slip, f0, f1 = pt_slip_values()
        sc, ss, sl = existing["Sets Calc"], existing["Sets"], existing["Slip Checker"]
        ncs = PT_HC + 10; ncl = PT_HC + 15
        gws(sv + ["batchUpdate"], params={"spreadsheetId": sid}, body={"requests": [
            pt_grid(sc, L["R1"] + 3, L["last"] + 2, 2, 2), pt_grid(ss, len(sets) + 6, ncs, 0, 0), pt_grid(sl, len(slip) + 6, ncl, 4, 0)]})
        wipe = []
        for sh_ in (sc, ss, sl):   # start from a clean slate so a rebuilt layout never inherits old merges, fills, dropdowns or hidden columns
            wipe += [{"unmergeCells": {"range": {"sheetId": sh_}}}, {"repeatCell": {"range": {"sheetId": sh_}, "cell": {}, "fields": "userEnteredFormat,dataValidation"}},
                     {"updateDimensionProperties": {"range": {"sheetId": sh_, "dimension": "COLUMNS"}, "properties": {"hiddenByUser": False}, "fields": "hiddenByUser"}}]
        gws(sv + ["batchUpdate"], params={"spreadsheetId": sid}, body={"requests": wipe})
        gws(sv + ["values", "batchClear"], params={"spreadsheetId": sid}, body={"ranges": ["'Sets Calc'", "'Sets'", "'Slip Checker'"]})
        pt_write(sid, "'Sets Calc'!A1", calc, "USER_ENTERED"); pt_write(sid, "'Sets'!A1", sets, "USER_ENTERED"); pt_write(sid, "'Slip Checker'!A1", slip, "USER_ENTERED")
        N = cfg["picks"]; t1 = 6; h1 = 7; t2 = h1 + N + 2; h2 = t2 + 1; t3 = h2 + N + 2; h3 = t3 + 1          # 0-based row indexes on Sets
        rq = [{"copyPaste": {"source": {"sheetId": sc, "startRowIndex": 2, "endRowIndex": 3, "startColumnIndex": L["r"], "endColumnIndex": L["last"] + 1},
                             "destination": {"sheetId": sc, "startRowIndex": 3, "endRowIndex": L["R1"], "startColumnIndex": L["r"], "endColumnIndex": L["last"] + 1},
                             "pasteType": "PASTE_FORMULA"}},
              pt_hdr(sc, 0, 2, 0, L["last"] + 1),
              {"updateSheetProperties": {"properties": {"sheetId": sc, "hidden": True}, "fields": "hidden"}},
              # Sets styling
              pt_hdr(ss, 0, 1, 0, 15, bg="FFFFFF", fg="1F3864"), pt_hdr(ss, t1, t1 + 1, 0, 15, bg="A9D18E", fg="000000"), pt_hdr(ss, t2, t2 + 1, 0, 15, bg="FFD966", fg="000000"),
              pt_hdr(ss, t3, t3 + 1, 0, 15, bg="D9D9D9", fg="000000"), pt_hdr(ss, h1, h1 + 1, 0, 14, wrap="WRAP"), pt_hdr(ss, h2, h2 + 1, 0, 14, wrap="WRAP"), pt_hdr(ss, h3, h3 + 1, 0, 15, wrap="WRAP"),
              *[pt_merge(ss, r_, 0, 14) for r_ in (1, 2, 3, 4)], pt_rowh(ss, 1, 4, 24), pt_rowh(ss, 4, 5, 40), pt_wrap(ss, 1, 5, 0, 14),
              {"repeatCell": {"range": {"sheetId": ss, "startRowIndex": h1, "endRowIndex": h3 + PT_BACKUPS + 1, "startColumnIndex": 9, "endColumnIndex": 14},
                              "cell": {"userEnteredFormat": {"wrapStrategy": "WRAP", "verticalAlignment": "TOP"}}, "fields": "userEnteredFormat(wrapStrategy,verticalAlignment)"}},
              *[{"repeatCell": {"range": {"sheetId": ss, "startRowIndex": a_ + 1, "endRowIndex": b_, "startColumnIndex": 0, "endColumnIndex": 9},
                                "cell": {"userEnteredFormat": {"verticalAlignment": "TOP", "horizontalAlignment": "LEFT"}}, "fields": "userEnteredFormat(verticalAlignment,horizontalAlignment)"}}
                for a_, b_ in ((h1, h1 + 1 + N), (h2, h2 + 1 + N), (h3, h3 + 1 + PT_BACKUPS))],
              *[{"repeatCell": {"range": {"sheetId": ss, "startRowIndex": a_ + 1, "endRowIndex": b_, "startColumnIndex": 10, "endColumnIndex": 11},
                                "cell": {"userEnteredFormat": {"verticalAlignment": "TOP", "horizontalAlignment": "CENTER"}}, "fields": "userEnteredFormat(verticalAlignment,horizontalAlignment)"}}
                for a_, b_ in ((h1, h1 + 1 + N), (h2, h2 + 1 + N), (h3, h3 + 1 + PT_BACKUPS))],
              pt_width(ss, 0, 1, 34), pt_width(ss, 1, 2, 180), pt_width(ss, 2, 3, 55), pt_width(ss, 3, 4, 95), pt_width(ss, 4, 5, 60), pt_width(ss, 5, 6, 55), pt_width(ss, 6, 9, 92),
              pt_width(ss, 9, 10, 230), pt_width(ss, 10, 11, 70), pt_width(ss, 11, 12, 160), pt_width(ss, 12, 13, 250), pt_width(ss, 13, 14, 430), pt_width(ss, 14, 15, 90),
              pt_hide(ss, PT_HC, ncs),
              # Slip Checker styling + dropdowns
              pt_hdr(sl, 0, 1, 0, 16, bg="FFFFFF", fg="1F3864"), pt_hdr(sl, 3, 4, 0, 16, wrap="WRAP"), pt_hdr(sl, f1 + 1, f1 + 2, 0, 2, bg="D9D9D9", fg="000000"),
              {"repeatCell": {"range": {"sheetId": sl, "startRowIndex": f0 - 1, "endRowIndex": f1, "startColumnIndex": 1, "endColumnIndex": 5},
                              "cell": {"userEnteredFormat": {"backgroundColor": hex_rgb("FFF8DC")}}, "fields": "userEnteredFormat(backgroundColor)"}},
              {"repeatCell": {"range": {"sheetId": sl, "startRowIndex": f0 - 1, "endRowIndex": f1, "startColumnIndex": 12, "endColumnIndex": 16},
                              "cell": {"userEnteredFormat": {"wrapStrategy": "WRAP", "verticalAlignment": "TOP"}}, "fields": "userEnteredFormat(wrapStrategy,verticalAlignment)"}},
              {"repeatCell": {"range": {"sheetId": sl, "startRowIndex": f0 - 1, "endRowIndex": f1, "startColumnIndex": 0, "endColumnIndex": 12},
                              "cell": {"userEnteredFormat": {"verticalAlignment": "TOP", "horizontalAlignment": "LEFT"}}, "fields": "userEnteredFormat(verticalAlignment,horizontalAlignment)"}},
              pt_merge(sl, 1, 0, 16), pt_merge(sl, 2, 0, 16), pt_rowh(sl, 1, 2, 40), pt_wrap(sl, 1, 3, 0, 16),
              {"setDataValidation": {"range": {"sheetId": sl, "startRowIndex": f0 - 1, "endRowIndex": f1, "startColumnIndex": 1, "endColumnIndex": 2},
                                     "rule": {"condition": {"type": "ONE_OF_RANGE", "values": [{"userEnteredValue": "='Prop Data'!$B$3:$B"}]}, "strict": False, "showCustomUi": True}}},
              {"setDataValidation": {"range": {"sheetId": sl, "startRowIndex": f0 - 1, "endRowIndex": f1, "startColumnIndex": 2, "endColumnIndex": 3},
                                     "rule": {"condition": {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": c} for c in cats]}, "strict": True, "showCustomUi": True}}},
              {"setDataValidation": {"range": {"sheetId": sl, "startRowIndex": f0 - 1, "endRowIndex": f1, "startColumnIndex": 4, "endColumnIndex": 5},
                                     "rule": {"condition": {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": "O/U"}, {"userEnteredValue": "Over only"}]}, "strict": True, "showCustomUi": True}}},
              pt_width(sl, 0, 1, 175), pt_width(sl, 1, 2, 220), pt_width(sl, 2, 3, 100), pt_width(sl, 3, 4, 60), pt_width(sl, 4, 5, 90), pt_width(sl, 5, 9, 118), pt_width(sl, 9, 11, 90), pt_width(sl, 11, 12, 70),
              pt_width(sl, 12, 13, 230), pt_width(sl, 13, 14, 160), pt_width(sl, 14, 15, 250), pt_width(sl, 15, 16, 430), pt_hide(sl, PT_HC, ncl)]
        gws(sv + ["batchUpdate"], params={"spreadsheetId": sid}, body={"requests": rq})
    return dict(players=nplayers, lines_carried=carried, lines_cleared=cleared, rebuilt=rebuild, W=prop["W"])
# ==== PROP TOOLS END ====


def push_to_sheets(order, sheet_id_override=None):
    cfg = json.loads(CONFIG.read_text()) if CONFIG.exists() else {}
    sid = sheet_id_override or cfg.get("spreadsheet_id")
    if not sid:
        try:
            q = f"name = '{SHEET_TITLE}' and mimeType = 'application/vnd.google-apps.spreadsheet' and trashed = false"
            found = gws(["drive", "files", "list"], params={"q": q, "fields": "files(id,name)", "pageSize": 5}).get("files", [])
            if found: sid = found[0]["id"]
        except Exception as ex:
            print(f"  ! drive lookup failed: {ex}")
    meta = None
    if sid:
        try:
            meta = gws(["sheets", "spreadsheets", "get"], params={"spreadsheetId": sid, "fields": "sheets.properties,spreadsheetUrl"})
        except RuntimeError as ex:
            print(f"  ! existing sheet unreachable ({ex}); creating new"); sid = None
    if not sid:
        meta = gws(["sheets", "spreadsheets", "create"], body={"properties": {"title": SHEET_TITLE}, "sheets": [{"properties": {"title": n}} for n, _ in order]})
        sid = meta["spreadsheetId"]
        meta = gws(["sheets", "spreadsheets", "get"], params={"spreadsheetId": sid, "fields": "sheets.properties,spreadsheetUrl"})
    cfg["spreadsheet_id"] = sid; cfg["url"] = meta.get("spreadsheetUrl", f"https://docs.google.com/spreadsheets/d/{sid}"); CONFIG.write_text(json.dumps(cfg, indent=1))
    existing = {s["properties"]["title"]: s["properties"]["sheetId"] for s in meta["sheets"]}
    reqs = [{"addSheet": {"properties": {"title": n}}} for n, _ in order if n not in existing]
    names = {n for n, _ in order}
    reqs += [{"deleteSheet": {"sheetId": existing[old]}} for old in ("Upcoming",) if old in existing and old not in names]   # legacy combined tab
    if reqs:
        gws(["sheets", "spreadsheets", "batchUpdate"], params={"spreadsheetId": sid}, body={"requests": reqs})
        meta = gws(["sheets", "spreadsheets", "get"], params={"spreadsheetId": sid, "fields": "sheets.properties,spreadsheetUrl"})
        existing = {s["properties"]["title"]: s["properties"]["sheetId"] for s in meta["sheets"]}
    gws(["sheets", "spreadsheets", "values", "batchClear"], params={"spreadsheetId": sid}, body={"ranges": [f"'{n}'" for n, _ in order]})
    payloads = {}
    for name, df in order:
        hdr = name != "Dashboard"
        rows = ([list(map(str, df.columns))] if hdr else []) + [[cell(v) for v in r] for r in df.itertuples(index=False)]
        payloads[name] = rows if rows else [["No data yet"]]
    fmt = [{"updateSheetProperties": {"properties": {"sheetId": existing[n], "gridProperties": {"rowCount": max(len(payloads[n]) + 5, 50),
            "columnCount": max(max(len(r) for r in payloads[n]) + 1, 10), "frozenRowCount": 1 if n != "Dashboard" else 0}},
            "fields": "gridProperties(rowCount,columnCount,frozenRowCount)"}} for n, _ in order]
    gws(["sheets", "spreadsheets", "batchUpdate"], params={"spreadsheetId": sid}, body={"requests": fmt})
    for name, _ in order:
        rows = payloads[name]; start = 0
        while start < len(rows):
            chunk = rows[start:start + 400]
            while len(json.dumps(chunk)) > 90000 and len(chunk) > 20: chunk = chunk[: len(chunk) // 2]
            gws(["sheets", "spreadsheets", "values", "update"], params={"spreadsheetId": sid, "range": f"'{name}'!A{start + 1}", "valueInputOption": "RAW"}, body={"values": chunk})
            start += len(chunk)
    style = []
    for name, df in order:
        sh = existing[name]
        if name.startswith("Upcoming") and "Day" in df.columns:
            style += day_band_requests(sh, df, len(df.columns), max(len(df) + 6, 50))
        if name != "Dashboard":
            style.append({"repeatCell": {"range": {"sheetId": sh, "startRowIndex": 0, "endRowIndex": 1},
                                         "cell": {"userEnteredFormat": {"textFormat": {"bold": True, "foregroundColor": {"red": 1, "green": 1, "blue": 1}},
                                                                        "backgroundColor": {"red": 0.0, "green": 0.2, "blue": 0.41}}},
                                         "fields": "userEnteredFormat(textFormat,backgroundColor)"}})
        style.append({"autoResizeDimensions": {"dimensions": {"sheetId": sh, "dimension": "COLUMNS", "startIndex": 0, "endIndex": min(max(len(df.columns), 2), 26)}}})
    gws(["sheets", "spreadsheets", "batchUpdate"], params={"spreadsheetId": sid}, body={"requests": style})
    try:
        hl = highlight_requests(sid, existing, order, highlight_specs(order))
        if hl: gws(["sheets", "spreadsheets", "batchUpdate"], params={"spreadsheetId": sid}, body={"requests": hl})
    except Exception as ex:
        print(f"  ! highlight rules failed (non-fatal): {ex}")
    if PT and PT_DATA:   # tool tabs are separate from the tabs above; a failure here never fails the main update
        try: PT_STATUS.update(pt_push(sid, existing, PT_DATA))
        except Exception as ex:
            PT_STATUS["error"] = str(ex); print(f"  ! prop tools update failed (non-fatal): {ex}")
    return cfg["url"]

# ----------------------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-sheets", action="store_true")
    ap.add_argument("--sheet-id", default=None)
    ap.add_argument("--reparse", action="store_true", help="re-parse all games from the raw cache (after parser changes)")
    ap.add_argument("--min-team-games", type=int, default=PROF["min_team_games"], help="skip the Google Sheet update until every team has played at least this many games (sample-size gate); 0 disables")
    ap.add_argument("--min-slate", type=int, default=2, help="skip the Google Sheet update when fewer than this many games kick off today (data is still fetched and logged); 0 disables")
    a = ap.parse_args()
    print("Discovering games ...")
    gmap = discover_games(); save_tracked()
    new = [g for g in gmap if not (PARSED / f"{g}.json").exists()]
    print(f"  {len(gmap)} final games, {len(new)} new to fetch")
    parsed = []
    for i, (g, w) in enumerate(sorted(gmap.items(), key=lambda kv: (kv[1], kv[0])), 1):
        p = load_or_fetch_game(g, w, a.reparse)
        if p: parsed.append(p)
        if g in new and i % 10 == 0: print(f"  fetched {i}/{len(gmap)}")
    if not parsed: print("No games yet."); return
    games = pd.DataFrame([p["game"] for p in parsed])
    pg = pd.DataFrame([r for p in parsed for r in p["players"]])
    tg_ = pd.DataFrame([r for p in parsed for r in p["targets"]])
    rs = pd.DataFrame([r for p in parsed for r in p["rushes"]])
    if tg_.empty: tg_ = pd.DataFrame(columns=["game_id", "week", "team", "qb_id", "qb", "rcv_id", "rcv", "complete", "yards", "td", "intercepted", "depth", "direction", "yac"])
    if rs.empty: rs = pd.DataFrame(columns=["game_id", "week", "team", "rusher_id", "rusher", "yards", "direction", "scramble", "td"])
    # College box scores carry no target counts: fill targets from play-by-play (never below receptions) wherever the box says 0.
    if len(tg_) and (pg.tgt == 0).any():
        pbp_tgt = tg_.groupby(["game_id", "rcv_id"]).size()
        key = list(zip(pg.game_id.astype(str), pg.player_id.astype(str)))
        pbp_tgt.index = [(str(g), str(r)) for g, r in pbp_tgt.index]
        filled = pd.Series(key).map(pbp_tgt).fillna(0).astype(int).values
        pg["tgt"] = np.where(pg.tgt == 0, np.maximum(pg.rec, filled), pg.tgt)
    print("Fetching upcoming slate ...")
    today_games = None; upcoming_note = None; up = []
    try:
        up = fetch_upcoming()
        today_games = sum(1 for g in up if g["date"] == dt.datetime.now(TZ).date())
    except Exception as ex:
        import traceback; traceback.print_exc()
        print(f"  ! upcoming slate failed: {ex}", file=sys.stderr)
    injuries = fetch_league_injuries()
    up = merge_injuries(up, injuries)
    for g in up:
        for t, lst in g["injuries"].items(): injuries.setdefault(t, lst)
    compute_windows(games, pg, injuries)   # key-player resets (fills WINDOWS before the tables are built)
    global PT_DATA
    if PT:   # player prop tools (Lines / Sets / Slip Checker tabs)
        try: PT_DATA = pt_build(games, pg, injuries, up)
        except Exception as ex:
            import traceback; traceback.print_exc(); PT_STATUS["error"] = f"build: {ex}"
    print("Computing tables ...")
    tabs = build_tables(games, pg, tg_, rs)
    if TRACKED:   # college: keep player-level tabs to FBS teams (FCS opponents still count in game/team totals)
        for k, df in list(tabs.items()):
            if isinstance(df, pd.DataFrame) and "Team" in df.columns and k not in ("games", "weekly", "league"):
                tabs[k] = df[df["Team"].isin(TRACKED)].reset_index(drop=True)
    if up:
        try:
            tabs["upcoming_games"], tabs["upcoming_players"], upcoming_note = build_upcoming(up, tabs, games, tabs["_pg"]); print(f"  {len(up)} upcoming games")
        except Exception as ex:
            import traceback; traceback.print_exc()
            print(f"  ! upcoming slate failed: {ex}", file=sys.stderr)
    meta = dict(updated=dt.datetime.now(TZ).strftime("%Y-%m-%d %H:%M %Z"), games=len(games), players=int(pg.player_id.nunique()),
                latest=f"Week {int(games.week.max())} / {games.date.max()}")
    if upcoming_note: meta["upcoming_note"] = upcoming_note
    order = write_outputs(tabs, meta)
    print(f"Wrote {OUT / XLSX} ({meta})")
    summary = dict(meta=meta, new_games=len(new), xlsx=str(OUT / XLSX),
                   pbp_targets=int(len(tg_)), box_receptions=int(pg.rec.sum()), pbp_rushes=int(len(rs)), box_rushes=int(pg.rush_att.sum()), games_today=today_games)
    team_gp = pd.concat([games["home"], games["away"]]).value_counts() if len(games) else pd.Series(dtype=int)
    if TRACKED: team_gp = team_gp[team_gp.index.isin(TRACKED)]
    min_team_gp = int(team_gp.min()) if len(team_gp) else 0
    summary["min_team_games"] = min_team_gp; summary["league"] = LEAGUE
    if a.min_team_games and min_team_gp < a.min_team_games:
        summary["status"] = "sheet_skipped"; summary["reason"] = f"sample-size gate: every team must have {a.min_team_games}+ games (currently min {min_team_gp}); {len(new)} new game(s) logged locally, Google Sheet not updated"
        print(f"  Sheet update skipped: {summary['reason']}")
    elif a.min_slate and today_games is not None and today_games < a.min_slate:
        summary["status"] = "sheet_skipped"; summary["reason"] = f"only {today_games} game(s) kick off today (< {a.min_slate}); {len(new)} new game(s) logged locally, Google Sheet not updated"
        print(f"  Sheet update skipped: {summary['reason']}")
    elif not a.no_sheets:
        try:
            url = push_to_sheets(order, a.sheet_id); summary["sheet_url"] = url; print(f"Google Sheet updated: {url}")
        except Exception as ex:
            summary["sheet_error"] = str(ex); print(f"  ! Google Sheets push failed: {ex}")
    summary.setdefault("status", "sheet_updated" if "sheet_url" in summary else ("sheet_error" if "sheet_error" in summary else "local_only"))
    if PT_STATUS: summary["prop_tools"] = PT_STATUS
    if PT and PT_DATA: (OUT / "prop_data.json").write_text(json.dumps(PT_DATA, default=lambda o: o.item() if hasattr(o, "item") else str(o)))   # for the website export step
    (OUT / "last_run.json").write_text(json.dumps(summary, indent=1))
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
