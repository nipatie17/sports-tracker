#!/usr/bin/env python3
"""Decides which leagues the update workflow runs, and prints a GitHub Actions matrix.

  schedule        run the league whose cron fired, if Chicago time is in the 6-7 AM window, it is one of the league's
                  days and today is inside the league's season window (GitHub cron is UTC and can start late, so both
                  possible UTC hours are scheduled and this check drops the wrong one)
  workflow_dispatch   run the league(s) chosen by hand, any day, any time
  push            no league; the workflow only redeploys the site
Writes matrix=..., any=... and deploy=... to $GITHUB_OUTPUT (or prints them).
"""
import argparse, datetime as dt, json, os, sys
from zoneinfo import ZoneInfo

CT = ZoneInfo("America/Chicago")
LEAGUES = {
    "nba": dict(minute=0,  days={0, 1, 2, 3, 4, 5, 6}, window=(None, dt.date(2027, 4, 19)),  script="nba_tracker/tracker.py", env="",    data="nba_tracker/data"),
    "nfl": dict(minute=30, days={6, 0, 1, 4},          window=(None, dt.date(2027, 1, 12)),  script="nfl_tracker/tracker.py", env="",    data="nfl_tracker/data"),
    "cfb": dict(minute=45, days={4, 5},                window=(None, None),                  script="nfl_tracker/tracker.py", env="cfb", data="nfl_tracker/cfb/data"),
    "cbb": dict(minute=15, days={0, 1, 2, 3, 4, 5, 6}, window=(dt.date(2026, 12, 28), dt.date(2027, 3, 14)), script="nba_tracker/tracker.py", env="cbb", data="nba_tracker/cbb/data"),
}   # days: Python weekday numbers (Mon=0 ... Sun=6), America/Chicago
HOURS = (6, 7)


def entry(lg):
    c = LEAGUES[lg]
    return dict(league=lg, script=c["script"], tracker_league=c["env"], data=c["data"])


def decide(event, schedule="", league="all", now=None):
    now = now or dt.datetime.now(CT)
    if event == "workflow_dispatch":
        names = list(LEAGUES) if league in ("", "all") else [league]
        return [entry(n) for n in names], f"manual run: {', '.join(names)}"
    if event == "schedule":
        parts = schedule.split()
        minute = int(parts[0]) if parts and parts[0].isdigit() else -1
        names = [n for n, c in LEAGUES.items() if c["minute"] == minute]
        if not names: return [], f"no league is scheduled at minute {minute}"
        c = LEAGUES[names[0]]; today = now.date()
        if now.hour not in HOURS: return [], f"Chicago hour is {now.hour}, not in {HOURS}: the other daylight-saving slot handles this run"
        if now.weekday() not in c["days"]: return [], f"{names[0]} does not run on {now:%A}"
        lo, hi = c["window"]
        if (lo and today < lo) or (hi and today > hi): return [], f"{names[0]} is outside its season window ({lo} to {hi})"
        return [entry(names[0])], f"scheduled run: {names[0]}"
    return [], f"{event}: redeploy only"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--event", required=True); ap.add_argument("--schedule", default=""); ap.add_argument("--league", default="all")
    a = ap.parse_args()
    include, why = decide(a.event, a.schedule, a.league)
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
