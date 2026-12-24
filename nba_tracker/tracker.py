#!/usr/bin/env python3
"""
NBA 2026-27 Player & Game Tracker
---------------------------------
Pulls every completed regular-season game from ESPN's public API, parses box scores and
play-by-play, computes player / game / contextual metrics, and writes:
  * data/parsed/<game_id>.json      (per-game cache, so each run only fetches new games)
  * output/nba_tracker.xlsx         (full workbook)
  * output/*.csv                    (one CSV per table)
  * Google Sheet (if gws is authenticated; spreadsheet id stored in data/config.json)

Run:  python3 nba_tracker/tracker.py [--no-sheets] [--refetch-days N]
"""
import argparse, json, os, re, sys, time, subprocess, datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests

ROOT = Path(__file__).resolve().parent
# League profile: the same script serves the NBA (default) and men's college basketball (TRACKER_LEAGUE=cbb).
LEAGUE = os.environ.get("TRACKER_LEAGUE", "nba").lower()
PROFILES = {
    "nba": dict(label="NBA", espn="https://site.api.espn.com/apis/site/v2/sports/basketball/nba", season_start=dt.date(2026, 10, 20), season_year=2027,
                title="NBA 2026-27 Player & Game Tracker", sb_params={"limit": 100}, tracked_conf=None, subdir="", min_team_games=15),
    # College: Division I scoreboard (groups=50); only games involving a team from a tracked conference are logged.
    # Conference ids: 2 ACC, 3 A-10, 4 Big East, 7 Big Ten, 8 Big 12, 21 Pac-12, 23 SEC, 29 WCC, 44 Mountain West, 62 AAC.
    "cbb": dict(label="College Basketball", espn="https://site.api.espn.com/apis/site/v2/sports/basketball/mens-college-basketball", season_start=dt.date(2026, 11, 1),
                season_year=2027, title="College Basketball 2026-27 Player & Game Tracker", sb_params={"groups": "50", "limit": 400},
                tracked_conf={"2", "3", "4", "7", "8", "21", "23", "29", "44", "62"}, subdir="cbb", min_team_games=0),     # owner removed the sample-size gate for college basketball on 2026-12-21
}
PROF = PROFILES[LEAGUE]
DATA = ROOT / PROF["subdir"] / "data" if PROF["subdir"] else ROOT / "data"
OUT = ROOT / PROF["subdir"] / "output" if PROF["subdir"] else ROOT / "output"
PARSED = DATA / "parsed"
for p in (DATA, PARSED, OUT): p.mkdir(parents=True, exist_ok=True)
CONFIG = DATA / "config.json"
TRACKED_F = DATA / "tracked_teams.json"
TRACKED = set(json.loads(TRACKED_F.read_text())) if TRACKED_F.exists() else set()   # abbreviations of tracked-conference teams (college only)

SEASON_START = PROF["season_start"]
SEASON_YEAR = PROF["season_year"]   # ESPN season.year for 2026-27
SEASON_TYPE = 2              # regular season
TZ = ZoneInfo("America/Chicago")
ESPN = PROF["espn"]
HDRS = {"User-Agent": "Mozilla/5.0 (compatible; hoops-tracker/1.0)"}
SHEET_TITLE = PROF["title"]
XLSX = f"{LEAGUE}_tracker.xlsx"


def is_tracked_event(e):
    """College: keep games where at least one team is in a tracked conference (and remember those teams)."""
    if not PROF["tracked_conf"]: return True
    hit = False
    for c in e["competitions"][0]["competitors"]:
        if str(c["team"].get("conferenceId")) in PROF["tracked_conf"]:
            hit = True; TRACKED.add(c["team"]["abbreviation"])
    return hit


def save_tracked():
    if PROF["tracked_conf"]: TRACKED_F.write_text(json.dumps(sorted(TRACKED)))

# ----------------------------------------------------------------------------- fetch

def get_json(url, params=None, tries=3):
    for i in range(tries):
        try:
            r = requests.get(url, params=params, headers=HDRS, timeout=30)
            if r.status_code == 200:
                return r.json()
        except requests.RequestException:
            pass
        time.sleep(1.5 * (i + 1))
    return None


def final_events_for_date(d: dt.date):
    js = get_json(f"{ESPN}/scoreboard", {"dates": d.strftime("%Y%m%d"), **PROF["sb_params"]})
    if not js: return [], False
    evs, all_final = [], True
    for e in js.get("events", []):
        s = e.get("season", {})
        if s.get("type") != SEASON_TYPE or s.get("year") != SEASON_YEAR:
            continue
        if not is_tracked_event(e): continue
        st = e["status"]["type"]["name"]
        if st == "STATUS_FINAL":
            evs.append(e["id"])
        else:
            all_final = False
    return evs, all_final


def discover_games(refetch_days=3):
    """Return list of final game ids. Scoreboard results for old, fully-final dates are cached."""
    sb_cache_f = DATA / "scoreboard_cache.json"
    sb_cache = json.loads(sb_cache_f.read_text()) if sb_cache_f.exists() else {}
    today = dt.datetime.now(TZ).date()
    ids = []
    d = SEASON_START
    while d <= today:
        key = d.isoformat()
        if key in sb_cache and (today - d).days > refetch_days:
            ids += sb_cache[key]
        else:
            evs, all_final = final_events_for_date(d)
            ids += evs
            if all_final and d < today:
                sb_cache[key] = evs
            time.sleep(0.2)
        d += dt.timedelta(days=1)
    sb_cache_f.write_text(json.dumps(sb_cache)); save_tracked()
    return sorted(set(ids))

# ----------------------------------------------------------------------------- parse

def to_int(x):
    try: return int(x)
    except Exception: return 0


def split_made_att(s):
    try:
        m, a = s.split("-"); return int(m), int(a)
    except Exception: return 0, 0


def parse_game(js):
    hdr = js["header"]; comp = hdr["competitions"][0]
    gid = hdr["id"]
    gdate_utc = dt.datetime.fromisoformat(comp["date"].replace("Z", "+00:00"))
    gdate = gdate_utc.astimezone(ZoneInfo("America/New_York")).date()
    teams = {}
    for c in comp["competitors"]:
        teams[c["homeAway"]] = dict(id=c["team"]["id"], abbr=c["team"]["abbreviation"],
                                    name=c["team"]["displayName"], score=to_int(c.get("score")),
                                    winner=bool(c.get("winner", False)))
    home, away = teams["home"], teams["away"]
    periods = max((to_int(p.get("period", {}).get("number", 4)) for p in js.get("plays", [{}])), default=4)
    ot = max(0, periods - 4)
    # Last period from linescores for robustness
    for c in comp["competitors"]:
        ls = c.get("linescores") or []
        if ls: ot = max(ot, len(ls) - 4)

    game = dict(game_id=gid, date=gdate.isoformat(), home=home["abbr"], away=away["abbr"],
                home_name=home["name"], away_name=away["name"],
                home_score=home["score"], away_score=away["score"],
                total=home["score"] + away["score"], margin=home["score"] - away["score"],
                overtime=ot, winner=home["abbr"] if home["score"] > away["score"] else away["abbr"],
                venue=(js.get("gameInfo", {}).get("venue", {}) or {}).get("fullName", ""),
                attendance=js.get("gameInfo", {}).get("attendance", ""))

    players = []
    team_by_id = {home["id"]: ("home", home, away), away["id"]: ("away", away, home)}
    for tp in js["boxscore"]["players"]:
        side, me, opp = team_by_id[tp["team"]["id"]]
        for stat in tp.get("statistics", []):
            keys = stat["keys"]
            for a in stat.get("athletes", []):
                ath = a["athlete"]; vals = a.get("stats") or []
                row = dict(game_id=gid, date=game["date"], player_id=ath["id"], player=ath["displayName"],
                           position=(ath.get("position") or {}).get("abbreviation", ""),
                           team=me["abbr"], opponent=opp["abbr"], home_away="Home" if side == "home" else "Away",
                           starter=bool(a.get("starter")), dnp=bool(a.get("didNotPlay")),
                           dnp_reason=a.get("reason", "") if a.get("didNotPlay") else "",
                           team_score=me["score"], opp_score=opp["score"], win=me["score"] > opp["score"],
                           margin=me["score"] - opp["score"], overtime=ot)
                sv = dict(zip(keys, vals)) if vals else {}
                row["min"] = to_int(sv.get("minutes", 0))
                row["pts"] = to_int(sv.get("points", 0))
                row["fgm"], row["fga"] = split_made_att(sv.get("fieldGoalsMade-fieldGoalsAttempted", "0-0"))
                row["tpm"], row["tpa"] = split_made_att(sv.get("threePointFieldGoalsMade-threePointFieldGoalsAttempted", "0-0"))
                row["ftm"], row["fta"] = split_made_att(sv.get("freeThrowsMade-freeThrowsAttempted", "0-0"))
                for k_out, k_in in [("reb", "rebounds"), ("ast", "assists"), ("tov", "turnovers"), ("stl", "steals"),
                                    ("blk", "blocks"), ("oreb", "offensiveRebounds"), ("dreb", "defensiveRebounds"), ("pf", "fouls")]:
                    row[k_out] = to_int(sv.get(k_in, 0))
                pm = str(sv.get("plusMinus", "0")).replace("+", "")
                row["plus_minus"] = to_int(pm)
                row["played"] = (not row["dnp"]) and row["min"] > 0
                players.append(row)

    # play-by-play: assisted baskets
    assists, unassisted = [], []
    for pl in js.get("plays", []):
        if not pl.get("scoringPlay"): continue
        parts = [p["athlete"]["id"] for p in pl.get("participants", []) if "athlete" in p]
        txt = pl.get("text", "")
        pts = to_int(pl.get("scoreValue", 0))
        if pts == 1:  # free throws
            continue
        if "assists" in txt and len(parts) >= 2:
            assists.append(dict(game_id=gid, date=game["date"], scorer_id=parts[0], assister_id=parts[1],
                                points=pts, three=pts == 3, period=pl["period"]["number"],
                                clock=pl["clock"]["displayValue"], team_id=(pl.get("team") or {}).get("id", "")))
        elif parts:
            unassisted.append(dict(game_id=gid, scorer_id=parts[0], points=pts))
    return dict(game=game, players=players, assists=assists, unassisted=unassisted)


def load_or_fetch_game(gid):
    f = PARSED / f"{gid}.json"
    if f.exists():
        return json.loads(f.read_text())
    js = get_json(f"{ESPN}/summary", {"event": gid})
    if not js or "boxscore" not in js:
        print(f"  ! could not fetch {gid}", file=sys.stderr); return None
    try:
        parsed = parse_game(js)
    except Exception as ex:
        print(f"  ! parse error {gid}: {ex}", file=sys.stderr); return None
    if not parsed["players"]:
        return None
    f.write_text(json.dumps(parsed))
    time.sleep(0.4)
    return parsed

# ----------------------------------------------------------------------------- metrics

def consistency_block(s: pd.Series):
    s = s.dropna().astype(float)
    n = len(s)
    mean = s.mean() if n else np.nan
    sd = s.std(ddof=1) if n > 1 else 0.0
    cv = sd / mean if n and mean > 0 else np.nan   # negative/zero averages (e.g. QB rush yards) have no meaningful consistency
    within = ((s - mean).abs() <= 0.2 * mean).mean() * 100 if n and mean > 0 else np.nan
    return dict(mean=round(mean, 1) if n else np.nan, median=s.median() if n else np.nan, std=round(sd, 2),
                cv=round(cv, 3) if cv == cv else np.nan,
                consistency_score=round(max(0, 100 - 100 * cv), 1) if cv == cv else np.nan,
                min=s.min() if n else np.nan, max=s.max() if n else np.nan,
                p10=round(np.percentile(s, 10), 1) if n else np.nan, p90=round(np.percentile(s, 90), 1) if n else np.nan,
                pct_within_20=round(within, 0) if within == within else np.nan)


# Stat categories tracked for consistency: label -> (game-log column, minimum per-game average to qualify, display label for the average)
CATS = {"PTS": ("pts", 8.0, "PPG"), "AST": ("ast", 3.0, "APG"), "3PM": ("tpm", 1.5, "3PM/G"), "REB": ("reb", 4.0, "RPG")}
if LEAGUE == "nba":
    CATS["PRA"] = ("pra", 15.0, "PRA/G")   # points + rebounds + assists combined (NBA only)
    CATS["PTS+REB"] = ("pr", 12.0, "PTS+REB/G"); CATS["PTS+AST"] = ("pa", 11.0, "PTS+AST/G"); CATS["AST+REB"] = ("ra", 7.0, "AST+REB/G")   # two-stat combos (NBA only)
CAT_TXT = "/".join(CATS)
CONS_MIN = 80.0  # a category stays in play only if at least one qualified player reaches this consistency score
HIGHLIGHT_MIN = 80.0  # rows at or above this consistency are highlighted on the Players tab
UPCOMING_MIN = 78.0   # Upcoming Players lists every (player, category) score at or above this; teams with none get a "No valid players" line
UPCOMING_PLAYER_HEADER = ["Game", "Team", "Player", "Pos", "GP", "Data Note", "MPG", "Category", "Avg/G", "Consistency", "Std", "% Within ±20%", "P10", "P90",
                          "Realistic Floor", "Realistic Ceiling", "Factor Adj", "Floor (min)", "Ceiling (max)", "Last 5 Avg", "All Category Scores", "Boosts", "Risks", "Notes"]


# ----------------------------------------------------------------------------- key-player data windows
# When a team loses a major starter for more than a one-off game, its team and player stats are rebuilt from only the games
# played WITHOUT him; when he returns, from only the games WITH him. Key players = the team's top 3 in minutes per game.
# A multi-game absence = out for season / suspension / traded or released, or Out/Doubtful now having already missed the last
# two games (i.e. three straight), or any streak of ABSENCE_STREAK straight missed games.
ABSENCE_STREAK = 3
LONG_TERM = ("Out for Season", "Out For Season", "Out Indefinitely", "Suspension", "Suspended", "Injured Reserve")
LOW_SAMPLE_GAMES = 3          # fewer games than this in the window => LOW SAMPLE flag, no green highlight
WINDOWS = {}                  # team -> dict(game_ids, total, used, low_sample, fallback, note, absent, returned)
KEY_PLAYERS = {}              # team -> [(player_id, name, role)]


def key_players_for(pg, team_games):
    out = {}
    pl = pg[pg.played]
    for team, g in pl.groupby("team"):
        n = len(team_games.get(team, []))
        agg = g.groupby("player_id").agg(gp=("min", "size"), mpg=("min", "mean"), tot=("min", "sum"))
        names = g.drop_duplicates("player_id").set_index("player_id")["player"].to_dict()
        q = agg[agg.gp >= max(3, 0.25 * n)].sort_values("mpg", ascending=False)
        top = list(q.index[:3])
        if len(top) < 3:
            for pid in agg.sort_values("tot", ascending=False).index:
                if pid not in top: top.append(pid)
                if len(top) == 3: break
        out[team] = [(pid, names.get(pid, pid), f"{agg.loc[pid, 'mpg']:.0f} mpg") for pid in top]
    return out


def compute_windows(games, pg, injuries):
    """Fill WINDOWS / KEY_PLAYERS. injuries: {team: [dict(id, name, status, why)]} (league-wide feed + per-game lists)."""
    WINDOWS.clear(); KEY_PLAYERS.clear()
    if not len(games) or not len(pg): return
    gs = games.sort_values(["date", "game_id"])
    team_games = {}
    for r in gs.itertuples():
        team_games.setdefault(r.home, []).append(r.game_id); team_games.setdefault(r.away, []).append(r.game_id)
    pl = pg[pg.played]
    played_by = pl.groupby(["team", "player_id"])["game_id"].agg(set).to_dict()
    last_team = pl.sort_values("date").groupby("player_id")["team"].last().to_dict()
    KEY_PLAYERS.update(key_players_for(pg, team_games))
    for team, kps in KEY_PLAYERS.items():
        gids = team_games.get(team, []); n = len(gids)
        if not n: continue
        inj = {i["id"]: i for i in injuries.get(team, [])}
        wins = []
        for pid, name, role in kps:
            have = played_by.get((team, pid), set()); flags = [g in have for g in gids]
            s = 0
            for f in reversed(flags):
                if f: break
                s += 1
            st = (inj.get(pid) or {}).get("status", ""); why = (inj.get(pid) or {}).get("why", "")
            departed = last_team.get(pid, team) != team
            long_term = departed or any(st.startswith(x) for x in LONG_TERM)
            out_now = any(st.startswith(x) for x in ABSENT)
            label = f"{name} ({role})"
            if long_term or (out_now and s >= ABSENCE_STREAK - 1) or s >= ABSENCE_STREAK:
                reason = "no longer with team" if departed else (f"{st}" + (f" — {why}" if why else "") if st else f"missed last {s} game(s)")
                wins.append(dict(ids={g for g, f in zip(gids, flags) if not f}, kind="absent", text=f"without {label}: {reason}", name=name))
            else:
                drop, run = set(), []
                for g, f in zip(gids, flags):
                    if not f: run.append(g)
                    else:
                        if len(run) >= ABSENCE_STREAK: drop |= set(run)
                        run = []
                if drop:
                    wins.append(dict(ids=set(gids) - drop, kind="returned", text=f"with {label} back, dropping the {len(drop)} game(s) he missed", name=name))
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


def fetch_league_injuries():
    """League-wide injury report keyed by team abbreviation (more complete than per-game lists; empty for college)."""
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
                lst.append(dict(name=ath["displayName"], id=str(aid), status=i.get("status", ""), why=((i.get("details") or {}).get("type") or ""), note=i.get("shortComment", "") or ""))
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


def load_config():
    try: return json.loads(CONFIG.read_text())
    except Exception: return {}


def save_config(cfg):
    CONFIG.write_text(json.dumps(cfg, indent=1))


def cat_score_col(lab): return f"{lab} Consistency (0-100)"
def cat_avg_col(lab): return CATS[lab][2]


def qualified_pool(players, allow_low=False):
    """Players with a meaningful sample: played >=50% of team games (min 2) and >=15 MPG.
    allow_low: teams in a LOW SAMPLE key-player window only need 1 game (Upcoming tab)."""
    need = np.maximum(2, 0.5 * players["Team Games"])
    if allow_low and WINDOWS:
        need = np.where(players["Team"].map(lambda t: t in WINDOWS and WINDOWS[t]["low_sample"]), 1, need)
    return players[(players.GP >= need) & (players.MPG >= 15)]


def add_best_category(players, active):
    """Best Category / Best Consistency: the player's highest consistency score among active categories where they meet the volume minimum."""
    best_lab, best_val = [], []
    for d in players.to_dict("records"):
        opts = [(d[cat_score_col(l)], d[cat_avg_col(l)], l) for l in active
                if d.get(cat_avg_col(l)) == d.get(cat_avg_col(l)) and d.get(cat_avg_col(l), 0) >= CATS[l][1] and d.get(cat_score_col(l)) == d.get(cat_score_col(l))]
        if opts:
            v, _, l = max(opts); best_lab.append(l); best_val.append(v)
        else: best_lab.append(""); best_val.append(np.nan)
    players = players.copy(); players["Best Category"] = best_lab; players["Best Consistency (0-100)"] = best_val
    return players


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


def evaluate_categories(players, cfg):
    """Owner decision (2026-12-11): the sticky drop rule is retired. Every category stays in play all season, including 3PM and AST."""
    cfg["dropped_categories"] = {}
    return list(CATS), {}


def build_tables(games, pg, ast, unast):
    games = games.sort_values(["date", "game_id"]).reset_index(drop=True)
    pg = pg.sort_values(["date", "game_id", "team", "player"]).reset_index(drop=True)
    name_of = pg.drop_duplicates("player_id").set_index("player_id")["player"].to_dict()
    team_of = pg[pg.played].sort_values("date").groupby("player_id")["team"].last().to_dict()

    # rest days / back-to-back per team-game
    tg = pd.concat([games[["game_id", "date", "home"]].rename(columns={"home": "team"}),
                    games[["game_id", "date", "away"]].rename(columns={"away": "team"})])
    tg["date_dt"] = pd.to_datetime(tg["date"])
    tg = tg.sort_values(["team", "date_dt"])
    tg["rest_days"] = tg.groupby("team")["date_dt"].diff().dt.days - 1
    tg["rest_days"] = tg["rest_days"].fillna(3).clip(upper=7).astype(int)
    tg["b2b"] = tg["rest_days"] == 0
    tg["team_game_no"] = tg.groupby("team").cumcount() + 1
    pg = pg.merge(tg[["game_id", "team", "rest_days", "b2b", "team_game_no"]], on=["game_id", "team"], how="left")
    pg["pra"] = pg[["pts", "reb", "ast"]].fillna(0).sum(axis=1)
    pg["pr"] = pg[["pts", "reb"]].fillna(0).sum(axis=1); pg["pa"] = pg[["pts", "ast"]].fillna(0).sum(axis=1); pg["ra"] = pg[["ast", "reb"]].fillna(0).sum(axis=1)
    pg["pts_per36"] = np.where(pg["min"] > 0, pg["pts"] / pg["min"] * 36, np.nan).round(1)
    pg["ts_pct"] = np.where((pg["fga"] + 0.44 * pg["fta"]) > 0, pg["pts"] / (2 * (pg["fga"] + 0.44 * pg["fta"])) * 100, np.nan).round(1)
    pg["game_type"] = np.where(pg["margin"].abs() <= 5, "Clutch (≤5)", np.where(pg["margin"].abs() >= 20, "Blowout (20+)", "Normal"))

    # key-player windows: player/team tabs use only each team's active window; the game log and Games tab keep every game
    pg_full = pg.copy(); pg = in_window(pg)
    played_full = pg_full[pg_full.played].copy()
    if WINDOWS and len(ast):
        keep = set(zip(pg.game_id.astype(str), pg.player_id.astype(str)))
        ast = ast[[(str(g), str(p)) in keep for g, p in zip(ast.game_id, ast.scorer_id)]]
        unast = unast[[(str(g), str(p)) in keep for g, p in zip(unast.game_id, unast.scorer_id)]]
    def team_games_n(team): return team_games_used(team, int(tg[tg.team == team].shape[0]))

    played = pg[pg.played].copy()

    # ---------------- Players summary
    rows = []
    for pid, g in played.groupby("player_id"):
        g = g.sort_values(["date", "game_id"])
        pts_c = consistency_block(g["pts"]); min_c = consistency_block(g["min"])
        last5 = g.tail(5)
        tot_pid = pg[pg.player_id == pid]
        fga, fgm, tpa, tpm, fta, ftm = g["fga"].sum(), g["fgm"].sum(), g["tpa"].sum(), g["tpm"].sum(), g["fta"].sum(), g["ftm"].sum()
        a_pid = ast[ast.scorer_id == pid]; u_pid = unast[unast.scorer_id == pid]
        made_fg = len(a_pid) + len(u_pid)
        top_src = ""
        if len(a_pid):
            vc = a_pid.groupby("assister_id")["points"].agg(["count", "sum"]).sort_values("count", ascending=False)
            top_src = "; ".join(f"{name_of.get(i, i)} ({int(r['count'])} FG, {int(r['sum'])} pts)" for i, r in vc.head(3).iterrows())
        # best / worst opponent
        by_opp = g.groupby("opponent")["pts"].mean()
        best_opp = f"{by_opp.idxmax()} ({by_opp.max():.1f})" if len(by_opp) else ""
        worst_opp = f"{by_opp.idxmin()} ({by_opp.min():.1f})" if len(by_opp) else ""
        slope = np.polyfit(np.arange(len(g)), g["pts"].values, 1)[0] if len(g) >= 3 else np.nan
        cat_cols = {}
        for lab, (col, mn, avg_lab) in CATS.items():
            if lab == "PTS": continue
            cb = consistency_block(g[col])
            cat_cols.update({avg_lab: cb["mean"], f"{lab} Std": cb["std"], f"{lab} Consistency (0-100)": cb["consistency_score"],
                             f"{lab} % Within ±20%": cb["pct_within_20"], f"{lab} P10": cb["p10"], f"{lab} P90": cb["p90"],
                             f"{lab} Floor": cb["min"], f"{lab} Ceiling": cb["max"], f"Last 5 {lab}": round(last5[col].mean(), 1)})
        rows.append({
            "Player": name_of[pid], "Team": team_of.get(pid, g["team"].iloc[-1]), "Pos": g["position"].iloc[-1],
            "GP": len(g), "GS": int(g["starter"].sum()), "DNP": int((tot_pid.dnp | ~tot_pid.played).sum()),
            "Team Games": team_games_n(team_of.get(pid, g["team"].iloc[-1])), "Data Note": team_note(team_of.get(pid, g["team"].iloc[-1])),
            "MPG": min_c["mean"], "Min Std": min_c["std"], "Min Low": min_c["min"], "Min High": min_c["max"],
            "PPG": pts_c["mean"], "Pts Median": pts_c["median"], "Pts Std": pts_c["std"], "Pts CV": pts_c["cv"],
            "PTS Consistency (0-100)": pts_c["consistency_score"], "% Games Within ±20% of Avg": pts_c["pct_within_20"],
            "Floor (min)": pts_c["min"], "Ceiling (max)": pts_c["max"], "P10": pts_c["p10"], "P90": pts_c["p90"],
            "Last 5 PPG": round(last5["pts"].mean(), 1), "Last 5 MPG": round(last5["min"].mean(), 1),
            **cat_cols,
            "Trend (pts/game slope)": round(slope, 2) if slope == slope else np.nan,
            "Pts/36": round(g["pts"].sum() / g["min"].sum() * 36, 1) if g["min"].sum() else np.nan,
            "FG%": round(fgm / fga * 100, 1) if fga else np.nan, "3P%": round(tpm / tpa * 100, 1) if tpa else np.nan,
            "FT%": round(ftm / fta * 100, 1) if fta else np.nan, "TS%": round(g["pts"].sum() / (2 * (fga + 0.44 * fta)) * 100, 1) if fga + fta else np.nan,
            "FGA/G": round(fga / len(g), 1), "3PA/G": round(tpa / len(g), 1), "FTA/G": round(fta / len(g), 1),
            "TOV/G": round(g["tov"].mean(), 1),
            "SPG": round(g["stl"].mean(), 1), "BPG": round(g["blk"].mean(), 1), "Avg +/-": round(g["plus_minus"].mean(), 1),
            "% FG Assisted": round(len(a_pid) / made_fg * 100, 0) if made_fg else np.nan,
            "Top Assist Sources": top_src, "Best Opp (PPG)": best_opp, "Worst Opp (PPG)": worst_opp,
            "Home PPG": round(g[g.home_away == "Home"]["pts"].mean(), 1) if (g.home_away == "Home").any() else np.nan,
            "Away PPG": round(g[g.home_away == "Away"]["pts"].mean(), 1) if (g.home_away == "Away").any() else np.nan,
            "B2B PPG": round(g[g.b2b]["pts"].mean(), 1) if g.b2b.any() else np.nan,
            "Win PPG": round(g[g.win]["pts"].mean(), 1) if g.win.any() else np.nan,
            "Loss PPG": round(g[~g.win]["pts"].mean(), 1) if (~g.win).any() else np.nan,
            "Game Scores (chronological)": ", ".join(str(int(x)) for x in g["pts"]),
            "Minutes (chronological)": ", ".join(str(int(x)) for x in g["min"]),
            "player_id": pid,
        })
    players = pd.DataFrame(rows).sort_values(["PPG", "GP"], ascending=[False, False]).reset_index(drop=True)
    players = add_best_category(players, list(CATS))

    # ---------------- Player vs Opponent
    vo = played.groupby(["player_id", "opponent"]).agg(GP=("pts", "size"), PPG=("pts", "mean"), MPG=("min", "mean"),
                                                        Pts_Std=("pts", "std"), FGpct=("fgm", "sum"), FGA=("fga", "sum"),
                                                        Avg_PM=("plus_minus", "mean")).reset_index()
    vo["FG%"] = (vo["FGpct"] / vo["FGA"].replace(0, np.nan) * 100).round(1)
    season_ppg = played.groupby("player_id")["pts"].mean()
    vo["Season PPG"] = vo["player_id"].map(season_ppg).round(1)
    vo["Diff vs Season"] = (vo["PPG"] - vo["Season PPG"]).round(1)
    vo["Player"] = vo["player_id"].map(name_of); vo["Team"] = vo["player_id"].map(team_of)
    vo = vo.rename(columns={"opponent": "Opponent", "Pts_Std": "Pts Std", "Avg_PM": "Avg +/-"})
    vo["PPG"] = vo["PPG"].round(1); vo["MPG"] = vo["MPG"].round(1); vo["Pts Std"] = vo["Pts Std"].round(2)
    vs_opp = vo[["Player", "Team", "Opponent", "GP", "PPG", "Season PPG", "Diff vs Season", "MPG", "Pts Std", "FG%", "Avg +/-", "player_id"]]
    vs_opp = vs_opp.sort_values(["Player", "Diff vs Season"], ascending=[True, False]).reset_index(drop=True)

    # ---------------- Assist sources (who sets up whom)
    if len(ast):
        a = ast.groupby(["scorer_id", "assister_id"]).agg(Assisted_FG=("points", "size"), Points_From=("points", "sum"),
                                                        Threes=("three", "sum"), Games=("game_id", "nunique")).reset_index()
        tot_assisted = ast.groupby("scorer_id").size()
        a["% of Scorer's Assisted FG"] = (a["Assisted_FG"] / a["scorer_id"].map(tot_assisted) * 100).round(0)
        a["Scorer"] = a["scorer_id"].map(name_of); a["Assister"] = a["assister_id"].map(name_of)
        a["Team"] = a["scorer_id"].map(team_of)
        # scorer PPG in games where this pair connected vs other games played by scorer
        ppg_all = played.groupby("player_id")["pts"].mean()
        a["Scorer Season PPG"] = a["scorer_id"].map(ppg_all).round(1)
        a["Pts/Game From Assister"] = (a["Points_From"] / a["scorer_id"].map(played.groupby("player_id").size())).round(1)
        assist_src = a.rename(columns={"Assisted_FG": "Assisted FG", "Points_From": "Points Created", "Threes": "3PM Assisted",
                                       "Games": "Games Connected"})
        assist_src = assist_src[["Scorer", "Assister", "Team", "Assisted FG", "Points Created", "3PM Assisted", "Games Connected",
                                 "% of Scorer's Assisted FG", "Pts/Game From Assister", "Scorer Season PPG", "scorer_id", "assister_id"]]
        assist_src = assist_src.sort_values(["Points Created"], ascending=False).reset_index(drop=True)
    else:
        assist_src = pd.DataFrame()

    # ---------------- With / Without teammate (teammate availability splits)
    ww_rows = []
    for team, tgrp in played.groupby("team"):
        gids = sorted(tgrp["game_id"].unique())
        if len(gids) < 2: continue
        avail = tgrp.groupby(["player_id", "game_id"]).size().unstack(fill_value=0) > 0  # player x game
        regulars = tgrp.groupby("player_id")["min"].mean()
        for pid in avail.index:
            prow = tgrp[tgrp.player_id == pid].set_index("game_id")
            if len(prow) < 2: continue
            for mate in avail.index:
                if mate == pid or regulars.get(mate, 0) < 15: continue  # only meaningful teammates (15+ mpg)
                with_g = [g for g in prow.index if avail.loc[mate].get(g, False)]
                without_g = [g for g in prow.index if not avail.loc[mate].get(g, False)]
                if not with_g or not without_g: continue
                ppg_w, ppg_wo = prow.loc[with_g, "pts"].mean(), prow.loc[without_g, "pts"].mean()
                ww_rows.append({"Player": name_of[pid], "Team": team, "Teammate": name_of[mate],
                                "GP With": len(with_g), "PPG With": round(ppg_w, 1), "MPG With": round(prow.loc[with_g, "min"].mean(), 1),
                                "FGA/G With": round(prow.loc[with_g, "fga"].mean(), 1),
                                "GP Without": len(without_g), "PPG Without": round(ppg_wo, 1), "MPG Without": round(prow.loc[without_g, "min"].mean(), 1),
                                "FGA/G Without": round(prow.loc[without_g, "fga"].mean(), 1),
                                "PPG Diff (Without − With)": round(ppg_wo - ppg_w, 1), "player_id": pid, "teammate_id": mate})
    with_without = pd.DataFrame(ww_rows)
    if len(with_without):
        with_without = with_without.sort_values("PPG Diff (Without − With)", key=lambda s: s.abs(), ascending=False).reset_index(drop=True)

    # ---------------- Situational splits (long format)
    split_defs = [("Home/Away", "home_away"), ("Starter/Bench", lambda d: np.where(d.starter, "Starter", "Bench")),
                  ("Rest", lambda d: np.where(d.b2b, "Back-to-back", np.where(d.rest_days == 1, "1 day rest", "2+ days rest"))),
                  ("Result", lambda d: np.where(d.win, "Win", "Loss")), ("Game Script", "game_type")]
    sp = []
    for label, col in split_defs:
        d = played.copy()
        d["bucket"] = d[col] if isinstance(col, str) else col(d)
        g = d.groupby(["player_id", "bucket"]).agg(GP=("pts", "size"), PPG=("pts", "mean"), MPG=("min", "mean"),
                                                   Pts_Std=("pts", "std"), FGA=("fga", "mean"), PM=("plus_minus", "mean")).reset_index()
        g["Split"] = label; sp.append(g)
    sp = pd.concat(sp)
    sp["Player"] = sp["player_id"].map(name_of); sp["Team"] = sp["player_id"].map(team_of)
    sp["Season PPG"] = sp["player_id"].map(season_ppg).round(1)
    sp["Diff vs Season"] = (sp["PPG"] - sp["Season PPG"]).round(1)
    for c in ("PPG", "MPG", "FGA", "PM"): sp[c] = sp[c].round(1)
    sp["Pts_Std"] = sp["Pts_Std"].round(2)
    splits = sp.rename(columns={"bucket": "Bucket", "Pts_Std": "Pts Std", "FGA": "FGA/G", "PM": "Avg +/-"})[
        ["Player", "Team", "Split", "Bucket", "GP", "PPG", "Season PPG", "Diff vs Season", "MPG", "Pts Std", "FGA/G", "Avg +/-", "player_id"]]
    splits = splits.sort_values(["Player", "Split", "Bucket"]).reset_index(drop=True)

    # ---------------- Games table
    def top_scorers(gid, team, n=3):
        d = played_full[(played_full.game_id == gid) & (played_full.team == team)].sort_values("pts", ascending=False).head(n)
        return ", ".join(f"{r.player} {int(r.pts)}" for r in d.itertuples())
    def missing(gid, team):
        d = pg_full[(pg_full.game_id == gid) & (pg_full.team == team) & (~pg_full.played)]
        return ", ".join(f"{r.player}" + (f" ({r.dnp_reason})" if r.dnp_reason else "") for r in d.itertuples())
    def starters(gid, team):
        d = pg_full[(pg_full.game_id == gid) & (pg_full.team == team) & (pg_full.starter)]
        return ", ".join(d["player"])
    gm = games.copy()
    gm["Away Top Scorers"] = [top_scorers(r.game_id, r.away) for r in gm.itertuples()]
    gm["Home Top Scorers"] = [top_scorers(r.game_id, r.home) for r in gm.itertuples()]
    gm["Away Starters"] = [starters(r.game_id, r.away) for r in gm.itertuples()]
    gm["Home Starters"] = [starters(r.game_id, r.home) for r in gm.itertuples()]
    gm["Away Out/DNP"] = [missing(r.game_id, r.away) for r in gm.itertuples()]
    gm["Home Out/DNP"] = [missing(r.game_id, r.home) for r in gm.itertuples()]
    rest = tg.set_index(["game_id", "team"])["rest_days"]
    gm["Away Rest Days"] = [rest.get((r.game_id, r.away), np.nan) for r in gm.itertuples()]
    gm["Home Rest Days"] = [rest.get((r.game_id, r.home), np.nan) for r in gm.itertuples()]
    league_mean = gm["total"].mean(); league_sd = gm["total"].std(ddof=1) if len(gm) > 1 else 0
    gm["Total z-score"] = ((gm["total"] - league_mean) / league_sd).round(2) if league_sd else 0
    games_out = gm.rename(columns={"date": "Date", "away": "Away", "home": "Home", "away_score": "Away Score", "home_score": "Home Score",
                                   "total": "Combined Total", "margin": "Margin (Home − Away)", "overtime": "OT Periods",
                                   "winner": "Winner", "venue": "Venue", "attendance": "Attendance", "game_id": "game_id"})[
        ["Date", "Away", "Home", "Away Score", "Home Score", "Combined Total", "Total z-score", "Margin (Home − Away)", "OT Periods", "Winner",
         "Away Top Scorers", "Home Top Scorers", "Away Starters", "Home Starters", "Away Out/DNP", "Home Out/DNP",
         "Away Rest Days", "Home Rest Days", "Venue", "Attendance", "game_id"]]

    # ---------------- Team totals consistency
    tt_rows = []
    for team in sorted(set(games.home) | set(games.away)):
        d = games[(games.home == team) | (games.away == team)].sort_values("date")
        own = np.where(d.home == team, d.home_score, d.away_score); opp = np.where(d.home == team, d.away_score, d.home_score)
        c = consistency_block(pd.Series(own)); a_ = consistency_block(pd.Series(opp))      # c = the team's OWN points per game (not both teams combined)
        tt_rows.append({"Team": team, "GP": len(d), "W": int((own > opp).sum()), "L": int((own < opp).sum()),
                        "Avg Team Total": c["mean"], "Median Total": c["median"], "Total Std": c["std"], "Total CV": c["cv"],
                        "Total Consistency (0-100)": c["consistency_score"], "Lowest Total": c["min"], "Highest Total": c["max"],
                        "Avg Pts Allowed": a_["mean"], "Pts Allowed Std": a_["std"],
                        "Home Avg Total": round(d[d.home == team]["home_score"].mean(), 1) if (d.home == team).any() else np.nan,
                        "Away Avg Total": round(d[d.away == team]["away_score"].mean(), 1) if (d.away == team).any() else np.nan,
                        "OT Games": int((d.overtime > 0).sum()),
                        "Totals (chronological)": ", ".join(f"{r.date[5:]} vs {r.away if r.home == team else r.home} {r.home_score if r.home == team else r.away_score}" for r in d.itertuples())})
    team_totals = pd.DataFrame(tt_rows).sort_values("Avg Team Total", ascending=False).reset_index(drop=True)

    # ---------------- League / daily summary
    daily = games.groupby("date").agg(Games=("game_id", "size"), Avg_Total=("total", "mean"), Min_Total=("total", "min"),
                                      Max_Total=("total", "max"), OT_Games=("overtime", lambda s: int((s > 0).sum()))).reset_index()
    daily["Avg_Total"] = daily["Avg_Total"].round(1)
    daily = daily.rename(columns={"date": "Date", "Avg_Total": "Avg Combined Total", "Min_Total": "Lowest", "Max_Total": "Highest", "OT_Games": "OT Games"})

    lc = consistency_block(games["total"])
    league = pd.DataFrame([
        ["Games played", len(games)], ["Avg combined total", lc["mean"]], ["Median combined total", lc["median"]],
        ["Std dev of totals", lc["std"]], ["CV of totals", lc["cv"]], ["Lowest total", lc["min"]], ["Highest total", lc["max"]],
        ["10th / 90th percentile total", f"{lc['p10']} / {lc['p90']}"], ["% totals within ±20% of avg", lc["pct_within_20"]],
        ["Avg home score", round(games.home_score.mean(), 1)], ["Avg away score", round(games.away_score.mean(), 1)],
        ["Home win %", round((games.margin > 0).mean() * 100, 1)], ["Avg margin (abs)", round(games.margin.abs().mean(), 1)],
        ["OT games", int((games.overtime > 0).sum())],
    ], columns=["Metric", "Value"])

    # ---------------- Player game log (clean columns)
    LOG_COLS = ["Date", "Player", "Team", "Pos", "Opp", "H/A", "Started", "Played", "DNP Reason", "MIN", "PTS", "FGM", "FGA", "3PM", "3PA", "FTM", "FTA",
                "REB", "OREB", "DREB", "AST", "PRA", "PTS+REB", "PTS+AST", "AST+REB", "TOV", "STL", "BLK", "PF", "+/-", "Pts/36", "TS%", "Team Score", "Opp Score", "Margin", "Win", "Rest Days",
                "B2B", "Team Game #", "Game Script", "game_id", "player_id"]
    LOG_REN = {"date": "Date", "player": "Player", "team": "Team", "opponent": "Opp", "home_away": "H/A", "starter": "Started",
               "played": "Played", "dnp_reason": "DNP Reason", "min": "MIN", "pts": "PTS", "fgm": "FGM", "fga": "FGA", "tpm": "3PM",
               "tpa": "3PA", "ftm": "FTM", "fta": "FTA", "reb": "REB", "oreb": "OREB", "dreb": "DREB", "ast": "AST", "pra": "PRA", "pr": "PTS+REB", "pa": "PTS+AST", "ra": "AST+REB", "tov": "TOV",
               "stl": "STL", "blk": "BLK", "pf": "PF", "plus_minus": "+/-", "pts_per36": "Pts/36", "ts_pct": "TS%",
               "team_score": "Team Score", "opp_score": "Opp Score", "margin": "Margin", "win": "Win", "rest_days": "Rest Days",
               "b2b": "B2B", "team_game_no": "Team Game #", "game_type": "Game Script", "position": "Pos"}
    log_win = pg.rename(columns=LOG_REN)[LOG_COLS]
    pg = pg_full
    log = pg.rename(columns={"date": "Date", "player": "Player", "team": "Team", "opponent": "Opp", "home_away": "H/A", "starter": "Started",
                             "played": "Played", "dnp_reason": "DNP Reason", "min": "MIN", "pts": "PTS", "fgm": "FGM", "fga": "FGA", "tpm": "3PM",
                             "tpa": "3PA", "ftm": "FTM", "fta": "FTA", "reb": "REB", "oreb": "OREB", "dreb": "DREB", "ast": "AST", "pra": "PRA", "pr": "PTS+REB", "pa": "PTS+AST", "ra": "AST+REB", "tov": "TOV",
                             "stl": "STL", "blk": "BLK", "pf": "PF", "plus_minus": "+/-", "pts_per36": "Pts/36", "ts_pct": "TS%",
                             "team_score": "Team Score", "opp_score": "Opp Score", "margin": "Margin", "win": "Win", "rest_days": "Rest Days",
                             "b2b": "B2B", "team_game_no": "Team Game #", "game_type": "Game Script", "position": "Pos"})[
        ["Date", "Player", "Team", "Pos", "Opp", "H/A", "Started", "Played", "DNP Reason", "MIN", "PTS", "FGM", "FGA", "3PM", "3PA", "FTM", "FTA",
         "REB", "OREB", "DREB", "AST", "PRA", "PTS+REB", "PTS+AST", "AST+REB", "TOV", "STL", "BLK", "PF", "+/-", "Pts/36", "TS%", "Team Score", "Opp Score", "Margin", "Win", "Rest Days",
         "B2B", "Team Game #", "Game Script", "game_id", "player_id"]]
    log = log.sort_values(["Date", "game_id", "Team", "PTS"], ascending=[False, True, True, False]).reset_index(drop=True)

    return dict(players=players, vs_opp=vs_opp, assist_src=assist_src, with_without=with_without, splits=splits,
                games=games_out, team_totals=team_totals, daily=daily, league=league, log=log, _log_win=log_win)


# ----------------------------------------------------------------------------- upcoming slate

ABSENT = ("Out", "Doubtful", "Injured Reserve", "Suspension", "Suspended")
UNSURE = ("Questionable", "Day-To-Day", "Game Time Decision", "Probable")


def fetch_upcoming():
    """Return (date, [game dicts]) for the next day with non-final regular-season games (today first)."""
    today = dt.datetime.now(TZ).date()
    for i in range(0, 8):
        day = today + dt.timedelta(days=i)
        js = get_json(f"{ESPN}/scoreboard", {"dates": day.strftime("%Y%m%d"), **PROF["sb_params"]})
        evs = [e for e in (js or {}).get("events", []) if e.get("season", {}).get("type") == SEASON_TYPE and e["status"]["type"]["name"] != "STATUS_FINAL" and is_tracked_event(e)]
        if not evs: continue
        out = []
        for e in evs:
            comp = e["competitions"][0]
            t = {c["homeAway"]: c for c in comp["competitors"]}
            tip = dt.datetime.fromisoformat(e["date"].replace("Z", "+00:00")).astimezone(TZ)
            g = dict(game_id=e["id"], tip=tip.strftime("%I:%M %p").lstrip("0"), status=e["status"]["type"]["shortDetail"],
                     home=t["home"]["team"]["abbreviation"], away=t["away"]["team"]["abbreviation"],
                     home_rec=next((r["summary"] for r in t["home"].get("records", []) if r.get("type") == "total"), ""),
                     away_rec=next((r["summary"] for r in t["away"].get("records", []) if r.get("type") == "total"), ""),
                     spread="", ou=np.nan, injuries={})
            s = get_json(f"{ESPN}/summary", {"event": e["id"]}) or {}
            pc = (s.get("pickcenter") or [{}])[0]
            g["spread"] = pc.get("details", ""); g["ou"] = pc.get("overUnder", np.nan)
            for ti in s.get("injuries", []):
                g["injuries"][ti["team"]["abbreviation"]] = [dict(name=i["athlete"]["displayName"], id=i["athlete"]["id"], status=i.get("status", ""),
                                                                 why=((i.get("details") or {}).get("type") or "")) for i in ti.get("injuries", [])]
            out.append(g); time.sleep(0.3)
        return day, out
    return None, []


def build_upcoming(day, up, tabs, games, active=None):
    active = active or list(CATS)
    players, tt, log = tabs["players"], tabs["team_totals"].set_index("Team"), tabs.get("_log_full", tabs["log"])
    lg_allowed = tt["Avg Pts Allowed"].mean(); lg_total = (games.home_score.mean() + games.away_score.mean()) / 2 if len(games) else np.nan      # league average points per TEAM per game
    played_full = log[log.Played == True]
    log_win = tabs.get("_log_win", log)
    played = log_win[log_win.Played == True]          # player history inside each team's key-player window
    key_played = played_full.groupby(["Team", "player_id"])["game_id"].agg(set).to_dict()
    last_team_of = played_full.sort_values("Date").groupby("player_id")["Team"].last().to_dict()

    def rematch_notes(g, team, opp):
        """Opponent key players who played in an earlier meeting this season but are out now (vs-opponent history is less reliable)."""
        prior = games[((games.home == team) & (games.away == opp)) | ((games.home == opp) & (games.away == team))]
        if not len(prior): return []
        out_ids = {i["id"] for i in g["injuries"].get(opp, []) if any(i["status"].startswith(a) for a in ABSENT)}
        notes = []
        for pid, name, role in KEY_PLAYERS.get(opp, []):
            met = key_played.get((opp, pid), set()) & set(prior.game_id)
            if not met: continue
            if pid in out_ids or last_team_of.get(pid, opp) != opp:
                dates = ", ".join(d[5:] for d in prior[prior.game_id.isin(met)].date)
                notes.append(f"Rematch: {opp}'s {name} ({role}) played in the {dates} meeting but is out now")
        return notes

    def data_note(team, opp, g):
        parts = [team_note(team)] if team in WINDOWS else []
        parts += rematch_notes(g, team, opp)
        return " | ".join(parts)
    last_date = {}
    for r in games.itertuples():
        for t in (r.home, r.away): last_date[t] = max(last_date.get(t, r.date), r.date)
    mpg = players.set_index("player_id")["MPG"].to_dict()
    # what each team ALLOWS per game in every category (from opponents' box scores)
    team_game = played_full.groupby(["game_id", "Team", "Opp"])[[c for c in CATS]].sum().reset_index()
    allowed = team_game.groupby("Opp")[[c for c in CATS]].mean()   # row = defending team (every game, defense is not reset)
    lg_allowed_cat = allowed.mean()
    games_played_by = {pid: set(d.game_id) for pid, d in played_full.groupby("player_id")}

    def rest_for(team):
        if team not in last_date: return None
        return (day - dt.date.fromisoformat(last_date[team])).days - 1

    def absences(g, team):
        inj = g["injuries"].get(team, [])
        out = [i for i in inj if any(i["status"].startswith(a) for a in ABSENT)]
        q = [i for i in inj if any(i["status"].startswith(a) for a in UNSURE)]
        key = lambda lst: [i for i in lst if mpg.get(i["id"], 0) >= 15]
        return key(out), key(q), out, q

    def team_factors(g, team, opp, is_home):
        f = []
        rd = rest_for(team)
        if rd is not None:
            f.append("RISK: back-to-back (played yesterday)" if rd == 0 else (f"Rest: {rd} day{'s' if rd != 1 else ''}" + (" (well rested)" if rd >= 2 else "")))
        ord_ = rest_for(opp)
        if ord_ == 0: f.append("BOOST: opponent on a back-to-back")
        f.append("Home court" if is_home else "On the road")
        if opp in tt.index:
            pa = tt.loc[opp, "Avg Pts Allowed"]; d = pa - lg_allowed
            tag = "BOOST" if d >= 4 else ("RISK" if d <= -4 else "Neutral")
            f.append(f"{tag}: {opp} allows {pa:.1f} ppg ({d:+.1f} vs league); {opp} scores {tt.loc[opp, 'Avg Team Total']:.1f} ppg")
        ko, kq, _, _ = absences(g, team)
        if ko: f.append("RISK/REDISTRIBUTION: out — " + ", ".join(f"{i['name']} ({mpg.get(i['id'], 0):.0f} mpg, {i['why']})" for i in ko))
        if kq: f.append("WATCH: " + ", ".join(f"{i['name']} {i['status']} ({i['why']})" for i in kq))
        oo, oq, _, _ = absences(g, opp)
        if oo: f.append("BOOST: opponent missing " + ", ".join(f"{i['name']} ({mpg.get(i['id'], 0):.0f} mpg)" for i in oo))
        return " | ".join(f)

    def defense_matchup(a, h, thr=4.0):
        if a not in tt.index or h not in tt.index: return "n/a (no games yet)"
        da = tt.loc[a, "Avg Pts Allowed"] - lg_allowed; dh = tt.loc[h, "Avg Pts Allowed"] - lg_allowed
        txt = f"{a} allows {da:+.1f}, {h} allows {dh:+.1f} ppg vs league"
        if da >= thr and dh >= thr: return f"OVER LEAN — both defenses worse than average ({txt})"
        if da <= -thr and dh <= -thr: return f"UNDER LEAN — both defenses better than average ({txt})"
        if (da >= thr and dh <= -thr) or (da <= -thr and dh >= thr): return f"Mixed — one weak, one strong defense ({txt})"
        return f"Neutral ({txt})"

    day_lbl = day.strftime("%a %m/%d")
    GAME_HEADER = ["Day", "Tip (CT)", "Away", "Home", "Away Rec", "Home Rec", "Spread", "O/U", "Away Avg Pts", "Home Avg Pts", "League Avg Pts/Team", "Defense Matchup (both teams)", "Sum of Team Avgs vs O/U", "Data Notes (key-player resets / rematches)", "Away Factors", "Home Factors"]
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
        at = tt.loc[g["away"], "Avg Team Total"] if g["away"] in tt.index else ""
        ht = tt.loc[g["home"], "Avg Team Total"] if g["home"] in tt.index else ""
        dn = " | ".join(x for x in (data_note(g["away"], g["home"], g), data_note(g["home"], g["away"], g)) if x)
        grows.append([day_lbl, g["tip"], g["away"], g["home"], g["away_rec"], g["home_rec"], g["spread"], g["ou"], at, ht, round(lg_total, 1),
                      defense_matchup(g["away"], g["home"]), ou_compare(at, ht, g["ou"]), dn, team_factors(g, g["away"], g["home"], False), team_factors(g, g["home"], g["away"], True)])
    rows = []   # player rows: every (player, category) consistency score >= UPCOMING_MIN, or one "No valid players" line per team
    rel = lambda d, base, pct: (d >= pct * base, d <= -pct * base)
    team_avg_cat = played.groupby(["game_id", "Team"])[[c for c in CATS]].sum().reset_index().groupby("Team")[[c for c in CATS]].mean()   # team output per game (inside its window), for scaling team-level deltas to a player

    def tag(lst_b, lst_r, lst_n, d, base, pct, text, deltas=None):
        hi, lo = rel(d, base, pct)
        (lst_b if hi else lst_r if lo else lst_n).append(text)
        if deltas is not None: deltas.append(d)

    for g in up:
        for team, opp, is_home in ((g["away"], g["home"], False), (g["home"], g["away"], True)):
            if TRACKED and team not in TRACKED: continue
            ko, kq, out_all, q_all = absences(g, team)
            out_ids = {i["id"] for i in out_all}; q_by_id = {i["id"]: i for i in q_all}
            cand = qualified_pool(players, allow_low=True)
            cand = cand[(cand.Team == team) & (~cand.player_id.isin(out_ids))]
            dnote = data_note(team, opp, g)
            # one candidate row per (player, category) where the player meets the volume minimum; a player can take more than one of the 3 slots
            pairs = [dict(r, _cat=l, _score=r[cat_score_col(l)], _avg=r[cat_avg_col(l)]) for r in cand.to_dict("records") for l in active
                     if r.get(cat_avg_col(l)) == r.get(cat_avg_col(l)) and r.get(cat_avg_col(l), 0) >= CATS[l][1] and r.get(cat_score_col(l)) == r.get(cat_score_col(l))]
            pairs = [p for p in pairs if p["_score"] >= UPCOMING_MIN]
            if not pairs:
                rows.append(no_valid_row(day_lbl, f"{g['away']} @ {g['home']}", team, dnote)); continue
            cand = pick_rows(pd.DataFrame(pairs), "_score", ["MPG"])
            rd = rest_for(team)
            for prow in cand.to_dict("records"):
                lab = prow["_cat"]; avg = prow[cat_avg_col(lab)]; pid = prow["player_id"]
                boosts, risks, notes, deltas = [], [], [], []
                pl = played[played.player_id == pid]
                h = pl[pl.Opp == opp]
                if len(h):
                    v = h[lab].mean(); tag(boosts, risks, notes, v - avg, avg, 0.20, f"vs {opp}: {v:.1f} {lab}/g in {len(h)} g ({v - avg:+.1f})", deltas)
                vh = pl[pl["H/A"] == ("Home" if is_home else "Away")]
                if len(vh):
                    v = vh[lab].mean(); tag(boosts, risks, notes, v - avg, avg, 0.15, f"{'Home' if is_home else 'Away'} avg {v:.1f} ({v - avg:+.1f})", deltas)
                if rd == 0:
                    vb = pl[pl.B2B == True]
                    if len(vb):
                        v = vb[lab].mean(); tag(boosts, risks, notes, v - avg, avg, 0.15, f"B2B avg {v:.1f} ({v - avg:+.1f})", deltas)
                    else: risks.append("First back-to-back of season")
                l5 = prow[f"Last 5 {lab}" if lab != "PTS" else "Last 5 PPG"]; d = l5 - avg
                if prow["GP"] >= 5:
                    deltas.append(d)
                    if abs(d) >= 0.15 * avg: (boosts if d > 0 else risks).append(f"{'Hot' if d > 0 else 'Cold'}: last 5 = {l5:.1f} ({d:+.1f})")
                dm = prow["Last 5 MPG"] - prow["MPG"]
                if prow["GP"] >= 5 and abs(dm) >= 3: (boosts if dm > 0 else risks).append(f"Minutes {'rising' if dm > 0 else 'falling'}: last 5 = {prow['Last 5 MPG']:.1f} mpg ({dm:+.1f})")
                for i in ko:
                    tm_games = games_played_by.get(i["id"], set())
                    w_with = pl[pl.game_id.isin(tm_games)]; w_without = pl[~pl.game_id.isin(tm_games)]
                    if len(w_with) >= 2 and len(w_without) >= 2:
                        v = w_without[lab].mean(); vw = w_with[lab].mean()
                        tag(boosts, risks, notes, v - vw, avg, 0.15, f"Without {i['name']}: {v:.1f} {lab}/g in {len(w_without)} g vs {vw:.1f} with", deltas)
                    else:
                        notes.append(f"{i['name']} out ({mpg.get(i['id'], 0):.0f} mpg) — too little with/without history; usage may shift")
                if pid in q_by_id: risks.append(f"Listed {q_by_id[pid]['status']} ({q_by_id[pid]['why']})")
                if opp in allowed.index:
                    oa = allowed.loc[opp, lab]; d = oa - lg_allowed_cat[lab]
                    pct = 4 / max(lg_allowed_cat[lab], 1) if lab == "PTS" else (0.04 if lab in ("PRA", "PTS+REB", "PTS+AST") else 0.07 if lab == "AST+REB" else 0.10)
                    hi, lo = rel(d, lg_allowed_cat[lab], pct)
                    if hi: boosts.append(f"{opp} allows {oa:.1f} {lab}/g ({d:+.1f} vs league)")
                    elif lo: risks.append(f"{opp} allows {oa:.1f} {lab}/g ({d:+.1f} vs league)")
                    tavg = team_avg_cat.loc[team, lab] if team in team_avg_cat.index else np.nan
                    if tavg == tavg and tavg > 0: deltas.append(d * avg / tavg)   # team-level delta scaled to this player's share
                # realistic floor / ceiling: P10 / P90 shifted by the average of the factor deltas (each capped at ±25% of the player's average)
                cap = 0.25 * avg
                adj = round(float(np.mean([max(-cap, min(cap, x)) for x in deltas])), 1) if deltas else 0.0
                p10 = prow["P10" if lab == "PTS" else f"{lab} P10"]; p90 = prow["P90" if lab == "PTS" else f"{lab} P90"]
                within = prow["% Games Within ±20% of Avg" if lab == "PTS" else f"{lab} % Within ±20%"]
                all_scores = " | ".join(f"{l} {prow[cat_score_col(l)]:.0f}" for l in active if prow[cat_score_col(l)] == prow[cat_score_col(l)] and prow[cat_avg_col(l)] >= CATS[l][1])
                std = prow["Pts Std" if lab == "PTS" else f"{lab} Std"]
                floor = prow["Floor (min)" if lab == "PTS" else f"{lab} Floor"]; ceil = prow["Ceiling (max)" if lab == "PTS" else f"{lab} Ceiling"]
                rows.append([day_lbl, f"{g['away']} @ {g['home']}", team, prow["Player"], prow["Pos"], int(prow["GP"]), dnote, prow["MPG"], lab, avg, prow["_score"], std,
                             within, p10, p90, round(max(0, p10 + adj), 1), round(p90 + adj, 1), adj, floor, ceil, l5, all_scores, "; ".join(boosts), "; ".join(risks), "; ".join(notes)])
    games_df = pd.DataFrame(grows, columns=GAME_HEADER)
    players_df = pd.DataFrame(rows, columns=["Day"] + UPCOMING_PLAYER_HEADER)
    mins_txt = ", ".join(f"{l} ≥{CATS[l][1]:g}/g" for l in active)
    note = (f"{day.strftime('%A, %B %d, %Y')} — {len(up)} game(s), {len(players_df)} player rows (times Central). Built {dt.datetime.now(TZ).strftime('%Y-%m-%d %H:%M %Z')}. "
            f"Players: every player-category consistency score of {UPCOMING_MIN:g} or higher on each team — a player is listed once per category that qualifies; a team with none shows one 'No valid players' line (categories in play: {', '.join(active)}; volume minimums {mins_txt}; played ≥50% of team games and ≥15 MPG; Out/Doubtful excluded).")
    if WINDOWS:
        note += " Key-player resets in effect: " + "; ".join(w["note"] for w in WINDOWS.values()) + "."
    return games_df, players_df, note

# ----------------------------------------------------------------------------- outputs

README = [
    [SHEET_TITLE, ""],
    ["Last updated", ""], ["Games tracked", ""], ["Players tracked", ""], ["Latest game date", ""],
    ["Categories in play", ""], ["Categories dropped", ""],
    ["", ""],
    ["Tab", "What it contains"],
    ["Upcoming slate", ""],
    ["Upcoming Games", "That day's slate (or the next day with games): tip times, records, spread and over/under, each team's own average points per game (and the league average per team), team-level factors (rest / back-to-back, home-road, opponent defense and pace, injuries), then every player-category consistency score of 78 or higher on each team (" + CAT_TXT + ", categories still in play), with that category's average, floor/ceiling, all category scores and BOOST/RISK/Notes specific to the category (vs this opponent, home/away, back-to-back, hot/cold, minutes trend, missing teammates, opponent's defense in that category). Also a Defense Matchup column flagging games where both defenses are weak (over lean) or strong (under lean)."],
    ["Upcoming Players", "Every player on each team (for the games on the Upcoming Games tab) with a consistency score of 78 or higher in a category in play, one row per player-category, highest score first (a player with PTS 85 and REB 83 gets two rows; on an exact tie the player not already listed goes first). A team with no score of 78+ gets a single line reading 'No valid players' with N/A in the data columns. Rows are color-banded by game day (Day column); there is no green highlight on this tab because every listed row already clears the bar. "
                         "How to read: Consistency = 100 − 100×(std/mean) of the player's per-game totals in that category (100 = identical every night; threes count makes, not makes per attempt). "
                         "% Within = share of games within ±20% of the player's average. P10 / P90 = 10th / 90th percentile game (80% of games fall between them). "
                         "Realistic Floor / Ceiling = P10 / P90 shifted by Factor Adj, the average of the signed factor effects (vs opponent, home/away, back-to-back, last-5 form, missing teammates, opponent defense scaled to the player's share), each capped at ±25% of the player's average. "
                         "BOOST = factor historically associated with better output in the listed category for this player/team; RISK = the opposite; Notes = context without a clear direction. Early-season samples are small — weight accordingly."],
    ["Players", "One row per player: minutes, scoring, consistency in each category — " + CAT_TXT + " (std dev, 0-100 consistency score, floor/ceiling, last-5 average) plus Best Category / Best Consistency, points trend, shooting, who assists them most, best/worst opponent, home/away, B2B, win/loss splits, and every game's point total in order."],
    ["Player Game Log", "Every player-game line (including DNPs and the stated reason), with rest days, back-to-back flag, game script (clutch/normal/blowout) and team result."],
    ["Player vs Opponent", "Per player, per opponent: PPG, minutes, FG% and difference from the player's season average."],
    ["Assist Sources", "From play-by-play: who assisted each scorer's made baskets, points created by each pairing, share of the scorer's assisted field goals."],
    ["With-Without Teammate", "Player scoring/minutes in games a key teammate (15+ MPG) played vs. games that teammate missed. Only pairs with at least one game in each state appear."],
    ["Splits", "Home/Away, Starter/Bench, Rest (B2B / 1 day / 2+), Win/Loss and Game Script splits per player with difference vs. season average."],
    ["Games", "Every game: teams, scores, combined total, z-score of the total vs. league average, margin, OT, winner, top scorers, starters, who was out, rest days."],
    ["Team Totals", "Per team: average/median/std/CV of the team's OWN points per game, consistency score, highest/lowest, points allowed and its std dev, home vs away points, and the team's score in every game."],
    ["Daily Totals", "Per date: games, average/lowest/highest combined total."],
    ["League Totals", "League-wide combined-total distribution and consistency."],
    ["", ""],
    ["Definitions", ""],
    ["Pts Std", "Sample standard deviation of game point totals (lower = steadier)."],
    ["Pts CV", "Coefficient of variation = Std / Mean. Comparable across players with different scoring levels."],
    ["Consistency (0-100)", "100 − 100×CV, floored at 0, computed separately for each category (" + CAT_TXT + ") from per-game totals. PRA = points + rebounds + assists in the same game; PTS+REB, PTS+AST and AST+REB are the two-stat combos. 100 = identical every night; ~70 = typical starter; <50 = volatile. For threes it measures makes per game, not makes per attempt."],
    ["Best Category", "The category in which the player has their highest consistency score, among categories still in play where the player meets the volume minimum (" + ", ".join(f"{l} ≥{v[1]:g}" for l, v in CATS.items()) + " per game). The Upcoming Players tab lists every qualifying player-category score of 78+, so one player can have more than one row."],
    ["Category rule", "Every category stays in play all season (the earlier rule that dropped a category once no qualified player reached 80 consistency has been retired). Categories in play are listed on this Dashboard."],
    ["Sum of Team Avgs vs O/U", "Upcoming: the two teams' own average points per game added together, compared with the posted over/under. OVER +x means the sum is x above the line, UNDER -x means x below. An alternate read to Defense Matchup; blank when no line is posted."],
    ["Defense Matchup", "Upcoming: OVER LEAN when both teams allow ≥4 ppg more than league average (two weak defenses); UNDER LEAN when both allow ≥4 ppg fewer (two strong defenses)."],
    ["% Within ±20%", "Share of games where the player scored within 20% of their own average."],
    ["Trend", "Slope of a straight line through the player's points by game number (positive = scoring is rising)."],
    ["TS%", "True shooting % = PTS / (2 × (FGA + 0.44 × FTA))."],
    ["Total z-score", "(Game total − league average total) / league std dev. |z| > 1.5 flags an unusually high/low scoring game."],
    ["Key-player reset", "When one of a team's top-3 minutes players is out for more than a couple of games (out for season / suspension / traded, or Out having already missed the last two), that team's player rows are rebuilt from only the games WITHOUT him; when he returns, from only the games WITH him. "
                         "Data Note columns (Upcoming Games, Upcoming Players, Players) say how many games are in use; LOW SAMPLE = fewer than 3 games (no green highlight). "
                         "Rematch notes flag an opponent key player who played in the earlier meeting but is out now. The Player Game Log, Games and Team Totals tabs always keep every game."],
    ["Source", "ESPN public box scores and play-by-play (site.api.espn.com). Regular-season games with FINAL status only."],
]


def write_outputs(tabs, meta):
    readme = [list(r) for r in README]
    readme[1][1] = meta["updated"]; readme[2][1] = meta["games"]; readme[3][1] = meta["players"]; readme[4][1] = meta["latest"]
    readme[5][1] = ", ".join(meta.get("active_categories", list(CATS)))
    readme[6][1] = "; ".join(f"{k} (dropped {v['date']}: max score {v['max_score']})" for k, v in meta.get("dropped_categories", {}).items()) or "none"
    for r in readme:
        if r[0] == "Upcoming slate": r[1] = meta.get("upcoming_note", "No upcoming games found in the next 7 days.")
    empty = lambda: pd.DataFrame({"Day": ["No upcoming games found in the next 7 days."]})
    order = [("Dashboard", pd.DataFrame(readme)), ("Upcoming Games", tabs.get("upcoming_games", empty())), ("Upcoming Players", tabs.get("upcoming_players", empty())),
             ("Players", tabs["players"]), ("Player Game Log", tabs["log"]),
             ("Player vs Opponent", tabs["vs_opp"]), ("Assist Sources", tabs["assist_src"]), ("With-Without Teammate", tabs["with_without"]),
             ("Splits", tabs["splits"]), ("Games", tabs["games"]), ("Team Totals", tabs["team_totals"]), ("Daily Totals", tabs["daily"]),
             ("League Totals", tabs["league"])]
    with pd.ExcelWriter(OUT / XLSX, engine="openpyxl") as xw:
        for name, df in order:
            hdr = name != "Dashboard"
            df.to_excel(xw, sheet_name=name, index=False, header=hdr)
            ws = xw.sheets[name]
            if hdr: ws.freeze_panes = "A2"
            if name.startswith("Upcoming") and "Day" in df.columns:   # colour-band rows by game day
                from openpyxl.styles import PatternFill
                for i, (_, hexcol) in enumerate(day_bands(df)):
                    for c in ws[i + 2]: c.fill = PatternFill("solid", fgColor=hexcol)
                from openpyxl.styles import Font as _F
                for a, b in no_valid_runs(df):
                    for i in range(a, b):
                        for c in ws[i + 2]: c.fill = PatternFill("solid", fgColor=GREY_FILL); c.font = _F(name=c.font.name, sz=c.font.sz, color=GREY_TEXT)
            for col in ws.columns:
                w = max((len(str(c.value)) if c.value is not None else 0) for c in col[:200])
                ws.column_dimensions[col[0].column_letter].width = min(max(8, w + 2), 60)
            if hdr:
                from openpyxl.styles import Font, PatternFill
                for c in ws[1]:
                    c.font = Font(bold=True, color="FFFFFF"); c.fill = PatternFill("solid", fgColor="1F3864")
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
    if not sid:  # fall back to finding the sheet by title in Drive
        try:
            q = f"name = '{SHEET_TITLE}' and mimeType = 'application/vnd.google-apps.spreadsheet' and trashed = false"
            found = gws(["drive", "files", "list"], params={"q": q, "fields": "files(id,name)", "pageSize": 5}).get("files", [])
            if found: sid = found[0]["id"]
        except Exception as ex:
            print(f"  ! drive lookup failed: {ex}")
    if sid:
        cfg["spreadsheet_id"] = sid; CONFIG.write_text(json.dumps(cfg, indent=1))
        try:
            meta = gws(["sheets", "spreadsheets", "get"], params={"spreadsheetId": sid, "fields": "sheets.properties,spreadsheetUrl"})
        except RuntimeError as ex:
            print(f"  ! existing sheet unreachable ({ex}); creating new"); sid = None
    if not sid:
        meta = gws(["sheets", "spreadsheets", "create"], body={"properties": {"title": SHEET_TITLE},
                                                               "sheets": [{"properties": {"title": n}} for n, _ in order]})
        sid = meta["spreadsheetId"]; cfg["spreadsheet_id"] = sid; cfg["url"] = meta["spreadsheetUrl"]
        CONFIG.write_text(json.dumps(cfg, indent=1))
        meta = gws(["sheets", "spreadsheets", "get"], params={"spreadsheetId": sid, "fields": "sheets.properties,spreadsheetUrl"})
    existing = {s["properties"]["title"]: s["properties"]["sheetId"] for s in meta["sheets"]}
    reqs = [{"addSheet": {"properties": {"title": n}}} for n, _ in order if n not in existing]
    names = {n for n, _ in order}
    reqs += [{"deleteSheet": {"sheetId": existing[old]}} for old in ("Upcoming",) if old in existing and old not in names]   # legacy combined tab
    if reqs:
        gws(["sheets", "spreadsheets", "batchUpdate"], params={"spreadsheetId": sid}, body={"requests": reqs})
        meta = gws(["sheets", "spreadsheets", "get"], params={"spreadsheetId": sid, "fields": "sheets.properties,spreadsheetUrl"})
        existing = {s["properties"]["title"]: s["properties"]["sheetId"] for s in meta["sheets"]}
    # clear + write each tab in chunks (keeps each CLI call under arg-length limits)
    gws(["sheets", "spreadsheets", "values", "batchClear"], params={"spreadsheetId": sid}, body={"ranges": [f"'{n}'" for n, _ in order]})
    fmt_reqs = []
    for name, df in order:
        hdr = name != "Dashboard"
        rows = ([list(map(str, df.columns))] if hdr else []) + [[cell(v) for v in r] for r in df.itertuples(index=False)]
        if not rows: rows = [["No data yet"]]
        ncols = max(len(r) for r in rows)
        # resize grid first
        fmt_reqs.append({"updateSheetProperties": {"properties": {"sheetId": existing[name], "gridProperties": {
            "rowCount": max(len(rows) + 5, 50), "columnCount": max(ncols + 1, 10), "frozenRowCount": 1 if hdr else 0}},
            "fields": "gridProperties(rowCount,columnCount,frozenRowCount)"}})
    gws(["sheets", "spreadsheets", "batchUpdate"], params={"spreadsheetId": sid}, body={"requests": fmt_reqs})
    for name, df in order:
        hdr = name != "Dashboard"
        rows = ([list(map(str, df.columns))] if hdr else []) + [[cell(v) for v in r] for r in df.itertuples(index=False)]
        if not rows: rows = [["No data yet"]]
        start, CH = 0, 400
        while start < len(rows):
            chunk = rows[start:start + CH]
            # keep payload < ~90 KB
            while len(json.dumps(chunk)) > 90000 and len(chunk) > 20:
                chunk = chunk[: len(chunk) // 2]
            gws(["sheets", "spreadsheets", "values", "update"],
                params={"spreadsheetId": sid, "range": f"'{name}'!A{start + 1}", "valueInputOption": "RAW"},
                body={"values": chunk})
            start += len(chunk)
    # header styling + autosize
    style = []
    for name, df in order:
        sh = existing[name]
        if name.startswith("Upcoming") and "Day" in df.columns:
            style += day_band_requests(sh, df, len(df.columns), max(len(df) + 6, 50))
        if name != "Dashboard":
            style.append({"repeatCell": {"range": {"sheetId": sh, "startRowIndex": 0, "endRowIndex": 1},
                                         "cell": {"userEnteredFormat": {"textFormat": {"bold": True, "foregroundColor": {"red": 1, "green": 1, "blue": 1}},
                                                                        "backgroundColor": {"red": 0.12, "green": 0.22, "blue": 0.39}}},
                                         "fields": "userEnteredFormat(textFormat,backgroundColor)"}})
        style.append({"autoResizeDimensions": {"dimensions": {"sheetId": sh, "dimension": "COLUMNS", "startIndex": 0, "endIndex": min(len(df.columns), 26)}}})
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
    return f"https://docs.google.com/spreadsheets/d/{sid}/edit"


def col_letter(i):
    out = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26); out = chr(65 + r) + out
    return out


def highlight_requests(sid, existing, order, specs):
    """Replace all conditional-format rules on the listed tabs with one 'consistency >= HIGHLIGHT_MIN' rule each.
    specs: {tab name: formula (A1 refs relative to row 1)}"""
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
        if name == "Players" and "Best Consistency (0-100)" in cols:
            c = col_letter(cols.index("Best Consistency (0-100)"))
            low = f',ISERROR(SEARCH("LOW SAMPLE",${col_letter(cols.index("Data Note"))}1))' if "Data Note" in cols else ""
            specs[name] = f"=AND(ROW()>1,ISNUMBER(${c}1),${c}1>={HIGHLIGHT_MIN:g}{low})"
        # Upcoming Players: no highlight rule — every listed row is already >= UPCOMING_MIN (any old rule on that tab is removed on push)
    return specs

# ----------------------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-sheets", action="store_true")
    ap.add_argument("--refetch-days", type=int, default=3)
    ap.add_argument("--sheet-id", default=None, help="Google Sheet id to update (otherwise config / Drive lookup by title)")
    ap.add_argument("--min-team-games", type=int, default=PROF["min_team_games"], help="skip the Google Sheet update until every team has played at least this many games (sample-size gate); 0 disables")
    ap.add_argument("--min-slate", type=int, default=2, help="skip the Google Sheet update when fewer than this many games are scheduled today (data is still fetched and logged); 0 disables")
    a = ap.parse_args()

    print("Discovering games ...")
    gids = discover_games(a.refetch_days)
    new = [g for g in gids if not (PARSED / f"{g}.json").exists()]
    print(f"  {len(gids)} final games, {len(new)} new to fetch")
    parsed = []
    for i, g in enumerate(gids, 1):
        p = load_or_fetch_game(g)
        if p: parsed.append(p)
        if g in new and i % 10 == 0: print(f"  fetched {i}/{len(gids)}")
    if not parsed:
        print("No games yet."); return
    games = pd.DataFrame([p["game"] for p in parsed])
    pg = pd.DataFrame([r for p in parsed for r in p["players"]])
    ast = pd.DataFrame([r for p in parsed for r in p["assists"]])
    unast = pd.DataFrame([r for p in parsed for r in p["unassisted"]])
    if ast.empty: ast = pd.DataFrame(columns=["game_id", "date", "scorer_id", "assister_id", "points", "three"])
    if unast.empty: unast = pd.DataFrame(columns=["game_id", "scorer_id", "points"])

    print("Fetching upcoming slate ...")
    day, up = None, []
    try:
        day, up = fetch_upcoming()
    except Exception as ex:
        print(f"  ! upcoming slate failed: {ex}", file=sys.stderr)
    injuries = fetch_league_injuries()
    up = merge_injuries(up, injuries)
    for g in up:
        for t, lst in g["injuries"].items(): injuries.setdefault(t, lst)
    compute_windows(games, pg, injuries)   # key-player resets (fills WINDOWS before the tables are built)
    global PT_DATA
    if PT:   # player prop tools (Lines / Sets / Slip Checker tabs)
        try: PT_DATA = pt_build(games, pg, injuries, up, day)
        except Exception as ex:
            import traceback; traceback.print_exc(); PT_STATUS["error"] = f"build: {ex}"
    print("Computing tables ...")
    tabs = build_tables(games, pg, ast, unast)
    tabs["_log_full"] = tabs["log"]
    if TRACKED:   # college: keep player-level tabs to tracked-conference teams (opponents from untracked conferences still count in game/team totals)
        for k, df in tabs.items():
            if isinstance(df, pd.DataFrame) and "Team" in df.columns and k not in ("games", "daily", "league") and not k.startswith("_"):
                tabs[k] = df[df["Team"].isin(TRACKED)].reset_index(drop=True)
    cfg = load_config()
    active, dropped = evaluate_categories(tabs["players"], cfg)
    save_config(cfg)
    print(f"  categories in play: {active}; dropped: {list(dropped)}")
    tabs["players"] = add_best_category(tabs["players"], active)
    drop_cols = [c for l in dropped for c in (f"{l} Std", cat_score_col(l), f"{l} % Within ±20%", f"{l} P10", f"{l} P90", f"{l} Floor", f"{l} Ceiling", f"Last 5 {l}") if c in tabs["players"].columns]
    tabs["players"] = tabs["players"].drop(columns=drop_cols)
    today_games = None; upcoming_note = None
    try:
        if up:
            tabs["upcoming_games"], tabs["upcoming_players"], upcoming_note = build_upcoming(day, up, tabs, games, active); print(f"  {len(up)} games on {day}")
        today_games = len(up) if day == dt.datetime.now(TZ).date() else 0
    except Exception as ex:
        import traceback; traceback.print_exc()
        print(f"  ! upcoming slate failed: {ex}", file=sys.stderr)
    meta = dict(updated=dt.datetime.now(TZ).strftime("%Y-%m-%d %H:%M %Z"), games=len(games),
                players=int(pg[pg.played].player_id.nunique()), latest=games["date"].max(), active_categories=active, dropped_categories=dropped)
    if upcoming_note: meta["upcoming_note"] = upcoming_note
    order = write_outputs(tabs, meta)
    print(f"Wrote {OUT / XLSX} ({meta})")
    team_gp = pd.concat([games["home"], games["away"]]).value_counts() if len(games) else pd.Series(dtype=int)
    if TRACKED: team_gp = team_gp[team_gp.index.isin(TRACKED)]
    min_team_gp = int(team_gp.min()) if len(team_gp) else 0
    summary = dict(meta=meta, league=LEAGUE, new_games=len(new), xlsx=str(OUT / XLSX), games_today=today_games, min_team_games=min_team_gp)
    if a.min_team_games and min_team_gp < a.min_team_games:
        summary["status"] = "sheet_skipped"; summary["reason"] = f"sample-size gate: every team must have {a.min_team_games}+ games (currently min {min_team_gp}); {len(new)} new game(s) logged locally, Google Sheet not updated"
        print(f"  Sheet update skipped: {summary['reason']}")
    elif a.min_slate and today_games is not None and today_games < a.min_slate:
        summary["status"] = "sheet_skipped"; summary["reason"] = f"only {today_games} game(s) scheduled today (< {a.min_slate}); {len(new)} new game(s) logged locally, Google Sheet not updated"
        print(f"  Sheet update skipped: {summary['reason']}")
    elif not a.no_sheets:
        try:
            url = push_to_sheets(order, a.sheet_id); summary["sheet_url"] = url
            print(f"Google Sheet updated: {url}")
        except Exception as ex:
            summary["sheet_error"] = str(ex); print(f"  ! Google Sheets push failed: {ex}")
    summary.setdefault("status", "sheet_updated" if "sheet_url" in summary else ("sheet_error" if "sheet_error" in summary else "local_only"))
    if PT_STATUS: summary["prop_tools"] = PT_STATUS
    if PT and PT_DATA: (OUT / "prop_data.json").write_text(json.dumps(PT_DATA, default=lambda o: o.item() if hasattr(o, "item") else str(o)))   # for the website export step
    (OUT / "last_run.json").write_text(json.dumps(summary, indent=1))
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
