#!/usr/bin/env python3
"""Decides which leagues the update workflow runs, and prints a GitHub Actions matrix.

  schedule        run every league that is inside its season window. The time of day is deliberately ignored: GitHub starts
                  scheduled runs late (8 to 15 hours late was seen on Dec 12-13, 2026), so a run must do its work whenever
                  it arrives. A run with nothing new makes no commit.
  workflow_dispatch   run the league(s) chosen by hand, any day, any time
  push            no league; the workflow only redeploys the site

Writes matrix=..., any=... and deploy=... to $GITHUB_OUTPUT (or prints them).
"""
import argparse, datetime as dt, json, os, sys
from zoneinfo import ZoneInfo

CT = ZoneInfo("America/Chicago")
LEAGUES = {
    "nba": dict(window=(None, dt.date(2027, 4, 19)),                  script="nba_tracker/tracker.py", env="nba", data="nba_tracker/data"),
    "nfl": dict(window=(None, dt.date(2027, 1, 12)),                  script="nfl_tracker/tracker.py", env="nfl", data="nfl_tracker/data"),
    "cfb": dict(window=(None, dt.date(2027, 1, 31)),                  script="nfl_tracker/tracker.py", env="cfb", data="nfl_tracker/cfb/data"),
    "cbb": dict(window=(dt.date(2026, 12, 28), dt.date(2027, 3, 14)), script="nba_tracker/tracker.py", env="cbb", data="nba_tracker/cbb/data"),
}
def entry(lg):
    c = LEAGUES[lg]
    return dict(league=lg, script=c["script"], tracker_league=c["env"], data=c["data"])


def decide(event, league="all", now=None):
    now = now or dt.datetime.now(CT)
    if event == "workflow_dispatch":
        names = list(LEAGUES) if league in ("", "all") else [league]
        return [entry(n) for n in names], f"manual run: {', '.join(names)}"
    if event == "schedule":
        today = now.date()
        names = [n for n, c in LEAGUES.items() if not ((c["window"][0] and today < c["window"][0]) or (c["window"][1] and today > c["window"][1]))]
        return [entry(n) for n in names], f"scheduled run: {', '.join(names) or 'no league is in season'}"
    return [], f"{event}: redeploy only"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--event", required=True); ap.add_argument("--league", default="all")
    a = ap.parse_args()
    include, why = decide(a.event, a.league)
    deploy = bool(include) or a.event == "push"
    print(why, file=sys.stderr)
    out = {"matrix": json.dumps({"include": include}), "any": str(bool(include)).lower(), "deploy": str(deploy).lower()}
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a") as f:
            for k, v in out.items(): f.write(f"{k}={v}\n")
    else:
        print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
