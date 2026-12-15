#!/usr/bin/env python3
"""Turn each league's output/ folder (CSVs + last_run.json + prop_data.json) into site/data/<league>/.

Per league the export writes:
  index.json       list of tables: name, title, file, rows, cols, large (load a large one only when its tab is opened)
  <table>.json     {"columns": [...], "rows": [[...], ...]}  (column names and order exactly as in the CSV)
  meta.json        copy of last_run.json
  prop_data.json   the Lines / Sets / Slip Checker data (when the script wrote one) plus "cats"

Nothing is exported when last_run.json says the run was skipped by a gate (slate or sample size),
unless --force is given. A skipped league leaves the previous site/data/<league>/ untouched.
"""
import argparse, csv, json, re, shutil, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LEAGUES = {                       # league -> folder holding the script's output/
    "nba": ROOT / "nba_tracker" / "output",
    "nfl": ROOT / "nfl_tracker" / "output",
    "cfb": ROOT / "nfl_tracker" / "cfb" / "output",
    "cbb": ROOT / "nba_tracker" / "cbb" / "output",     # tables only: the script builds no prop tools for it
}
# category (label, key, short) per league, same order as PT_CFG in the scripts
CATS = {
    "nba": [["Points", "pts", "PTS"], ["Rebounds", "reb", "REB"], ["Assists", "ast", "AST"], ["PRA", "pra", "PRA"],
            ["Pts+Reb", "pr", "P+R"], ["Pts+Ast", "pa", "P+A"], ["Ast+Reb", "ra", "A+R"], ["3PM", "tpm", "3PM"]],
    "nfl": [["Receiving", "rec_yds", "REC"], ["Passing", "pass_yds", "PASS"], ["Rushing", "rush_yds", "RUSH"],
            ["Rush+Rec", "scrimmage_yds", "RUSH+REC"], ["Pass+Rush", "pass_rush_yds", "PASS+RUSH"]],
}
CATS["cfb"] = CATS["nfl"]
LARGE_BYTES = 500_000             # CSVs bigger than this are flagged "large" (lazy-loaded by the site)
NUM = re.compile(r"^-?(0|[1-9]\d*)(\.\d+)?$")


def cell(v):
    """CSV text -> number when it is plainly one, else the text unchanged."""
    if NUM.match(v):
        return float(v) if "." in v else int(v)
    return v


def convert_csv(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        rdr = csv.reader(f)
        cols = next(rdr, [])
        rows = [[cell(v) for v in r] + [""] * (len(cols) - len(r)) for r in rdr if r]
    return cols, rows


def dump(obj, path):
    Path(path).write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


# ---- extra per-player facts for the Sets / Lines / Upcoming Players pages (added to prop_data.json rows) ----
# category -> (table, combo type, average column, P10 column, P90 column, category name used on Upcoming Players)
STAT_MAP = {
    "nba": {
        "Points": ("players", None, "PPG", "P10", "P90", "PTS"), "Rebounds": ("players", None, "RPG", "REB P10", "REB P90", "REB"),
        "Assists": ("players", None, "APG", "AST P10", "AST P90", "AST"), "PRA": ("players", None, "PRA/G", "PRA P10", "PRA P90", "PRA"),
        "Pts+Reb": ("players", None, "PTS+REB/G", "PTS+REB P10", "PTS+REB P90", "PTS+REB"),
        "Pts+Ast": ("players", None, "PTS+AST/G", "PTS+AST P10", "PTS+AST P90", "PTS+AST"),
        "Ast+Reb": ("players", None, "AST+REB/G", "AST+REB P10", "AST+REB P90", "AST+REB"), "3PM": ("players", None, "3PM/G", "3PM P10", "3PM P90", "3PM"),
    },
    "nfl": {
        "Receiving": ("receiving", None, "Rec Yds/G", "P10", "P90", "Receiving"), "Passing": ("passing", None, "Pass Yds/G", "P10", "P90", "Passing"),
        "Rushing": ("rushing", None, "Rush Yds/G", "P10", "P90", "Rushing"),
        "Rush+Rec": ("combo", "Rush+Rec", "Combo Yds/G", "P10", "P90", "Combo (Rush+Rec)"),
        "Pass+Rush": ("combo", "Pass+Rush", "Combo Yds/G", "P10", "P90", "Combo (Pass+Rush)"),
    },
}
STAT_MAP["cfb"] = STAT_MAP["nfl"]


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def enrich_prop(league, pdata, tables, depth=None):
    """Adds to every prop_data row:
       stats  one entry per category: avg (season average used by the site's tables), lo/hi and kind.
              kind "realistic" = Realistic Floor / Ceiling from Upcoming Players (shifted for the next game); "p10p90" = the table's
              P10 / P90 when the player has no Upcoming Players row for that category; "" = only an average taken from the games.
       start  NBA: {gp, gs, last5}, games played / started and whether he started each of his last 5 (newest first).
              NFL: {depth, starter} from ESPN's depth chart when it was fetched (depth is e.g. "WR1"; None = not on the chart).
       Nothing is added for a league whose tables are missing."""
    cats = [c[0] for c in pdata.get("cats", [])]
    by_name = {}
    for name, (cols, rows) in tables.items():
        by_name[name] = [dict(zip(cols, r)) for r in rows]
    base = {}
    for cat, (tbl, ctype, avg, lo, hi, _) in STAT_MAP.get(league, {}).items():
        for r in by_name.get(tbl, []):
            if ctype and r.get("Combo Type") != ctype: continue
            pid = str(r.get("player_id", "")).strip()
            if pid: base[(cat, pid)] = r
    realistic = {}
    for r in by_name.get("upcoming_players", []):
        if r.get("Player") in (None, "", "No valid players"): continue
        lo, hi = _num(r.get("Realistic Floor")), _num(r.get("Realistic Ceiling"))
        if lo is not None and hi is not None: realistic[(r["Player"], r["Team"], r.get("Category"))] = (lo, hi)
    starts = {}
    if league == "nba":
        played = {}
        for r in by_name.get("player_game_log", []):
            if str(r.get("Played")) != "True": continue
            played.setdefault(str(r.get("player_id")), []).append((str(r.get("Date")), str(r.get("game_id")), str(r.get("Started")) == "True"))
        for pid, g in played.items():
            g.sort()
            starts[pid] = {"gp": len(g), "gs": sum(x[2] for x in g), "last5": [int(x[2]) for x in reversed(g[-5:])]}
    dplayers = (depth or {}).get("players", {}); dteams = set((depth or {}).get("teams", []))
    for row in pdata.get("rows", []):
        pid = str(row["id"])[1:]; out = []
        for k, cat in enumerate(cats):
            spec = STAT_MAP.get(league, {}).get(cat); b = base.get((cat, pid)); vals = row["blocks"][k] if k < len(row["blocks"]) else []
            if not spec or b is None:
                out.append({"avg": round(sum(vals) / len(vals), 1) if vals else None, "lo": None, "hi": None, "kind": ""}); continue
            e = {"avg": _num(b.get(spec[2])), "lo": _num(b.get(spec[3])), "hi": _num(b.get(spec[4])), "kind": "p10p90"}
            rr = realistic.get((row["player"], row["team"], spec[5]))
            if rr: e.update(lo=rr[0], hi=rr[1], kind="realistic")
            if e["lo"] is None or e["hi"] is None: e.update(lo=None, hi=None, kind="")
            out.append(e)
        row["stats"] = out
        if league == "nba" and pid in starts: row["start"] = starts[pid]
        elif league == "nfl" and row["team"] in dteams:
            d = dplayers.get(pid); row["start"] = {"depth": d["pos"] if d else None, "starter": bool(d and d["starter"])}
    return pdata


def _norm(path):
    """File content with run timestamps removed, so a re-run that changed nothing compares equal."""
    if path.name == "meta.json":
        d = json.loads(path.read_text(encoding="utf-8")); m = d.get("meta", {})
        m.pop("updated", None)
        if "upcoming_note" in m: m["upcoming_note"] = re.sub(r"Built [^.]*?\d{2}:\d{2} \w+\.", "", m["upcoming_note"])
        d.pop("xlsx", None)
        return d
    if path.name == "prop_data.json":
        d = json.loads(path.read_text(encoding="utf-8")); d.pop("stamp", None); return d
    if path.name == "dashboard.json":       # holds "Last updated" and "Built ..." run times
        return re.sub(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2} [A-Z]{3,4}", "<time>", path.read_text(encoding="utf-8"))
    return path.read_bytes()


def same_data(a, b):
    a, b = Path(a), Path(b)
    fa = sorted(p.name for p in a.iterdir()); fb = sorted(p.name for p in b.iterdir())
    return fa == fb and all(_norm(a / n) == _norm(b / n) for n in fa)


def export_league(league, src=None, dest=None, force=False, log=print):
    """Returns True when exported, False when skipped."""
    src = Path(src or LEAGUES[league]); dest = Path(dest or ROOT / "site" / "data" / league)
    lr = src / "last_run.json"
    if not lr.exists():
        log(f"[{league}] no last_run.json in {src}; nothing exported"); return False
    meta = json.loads(lr.read_text(encoding="utf-8"))
    if meta.get("status") == "sheet_skipped" and not force:
        log(f"[{league}] skipped by gate, site keeps previous data: {meta.get('reason')}"); return False
    tmp = dest.with_name(dest.name + ".tmp")
    if tmp.exists(): shutil.rmtree(tmp)
    tmp.mkdir(parents=True)
    index = []; conv = {}
    for p in sorted(src.glob("*.csv")):
        cols, rows = convert_csv(p); conv[p.stem] = (cols, rows)
        dump({"columns": cols, "rows": rows}, tmp / f"{p.stem}.json")
        index.append({"name": p.stem, "title": p.stem.replace("_", " ").title(), "file": f"{p.stem}.json",
                      "rows": len(rows), "cols": len(cols), "large": p.stat().st_size > LARGE_BYTES})
    dump(index, tmp / "index.json")
    meta.pop("xlsx", None)             # a local file path: not for publishing
    dump(meta, tmp / "meta.json")
    pd_path = src / "prop_data.json"
    if pd_path.exists():
        pdata = json.loads(pd_path.read_text(encoding="utf-8"))
        pdata["cats"] = CATS[league]
        dpath = src / "depth_chart.json"
        depth = json.loads(dpath.read_text(encoding="utf-8")) if dpath.exists() else None
        try:
            enrich_prop(league, pdata, conv, depth)
        except Exception as ex:               # the extra columns are optional: never block a publish
            log(f"[{league}] could not add averages/starters to prop_data: {ex}")
        dump(pdata, tmp / "prop_data.json")
    if dest.exists() and same_data(tmp, dest):
        shutil.rmtree(tmp); log(f"[{league}] nothing changed since the last export; files left as they are"); return True
    if dest.exists(): shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp.rename(dest)
    log(f"[{league}] exported {len(index)} tables to {dest}")
    return True


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--league", action="append", choices=list(LEAGUES), help="repeatable; default all")
    ap.add_argument("--force", action="store_true", help="export even if the run was skipped by a gate")
    a = ap.parse_args(argv)
    for lg in a.league or LEAGUES:
        export_league(lg, force=a.force)
    return 0


if __name__ == "__main__":
    sys.exit(main())
