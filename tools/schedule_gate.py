#!/usr/bin/env python3
"""Decides which leagues the update workflow runs, and prints a GitHub Actions matrix.

  schedule        run the league whose slot fired, if Chicago time is inside that slot's window and today is inside the league's
                  season window. GitHub cron is UTC and can start late, so every slot is scheduled at both possible UTC hours and
                  this check drops the one that is not at the right Chicago time.
  workflow_dispatch   run the league(s) chosen by hand, any day, any time
  push            no league; the workflow only redeploys the site

Every league runs every day of its season window (no slate gate). NBA also gets three extra runs a day to pick up injury reports.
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
# slot: league, the two cron (minute, UTC hour) pairs (winter / summer Chicago time) and the Chicago hours the run may land in.
# A late start of up to an hour still counts. Keep this table in step with the cron lines in .github/workflows/update.yml.
SLOTS = [
    dict(name="morning",      league="nba", crons=[(0, 11), (0, 12)],    hours=(6, 7)),
    dict(name="morning",      league="cbb", crons=[(15, 11), (15, 12)],  hours=(6, 7)),
    dict(name="morning",      league="nfl", crons=[(30, 11), (30, 12)],  hours=(6, 7)),
    dict(name="morning",      league="cfb", crons=[(45, 11), (45, 12)],  hours=(6, 7)),
    dict(name="injuries-noon",  league="nba", crons=[(30, 17), (30, 18)], hours=(12, 13)),   # 12:30 PM Chicago
    dict(name="injuries-3pm",   league="nba", crons=[(15, 20), (15, 21)], hours=(15, 16)),   # 3:15 PM Chicago
    dict(name="injuries-7pm",   league="nba", crons=[(15, 0), (15, 1)],   hours=(19, 20)),   # 7:15 PM Chicago
]


def entry(lg):
    c = LEAGUES[lg]
    return dict(league=lg, script=c["script"], tracker_league=c["env"], data=c["data"])


def find_slot(schedule):
    p = schedule.split()
    if len(p) < 2 or not (p[0].isdigit() and p[1].isdigit()): return None
    key = (int(p[0]), int(p[1]))
    return next((s for s in SLOTS if key in s["crons"]), None)


def decide(event, schedule="", league="all", now=None):
    now = now or dt.datetime.now(CT)
    if event == "workflow_dispatch":
        names = list(LEAGUES) if league in ("", "all") else [league]
        return [entry(n) for n in names], f"manual run: {', '.join(names)}"
    if event == "schedule":
        slot = find_slot(schedule)
        if not slot: return [], f"no slot matches the schedule '{schedule}'"
        lg = slot["league"]; today = now.date(); lo, hi = LEAGUES[lg]["window"]
        if now.hour not in slot["hours"]: return [], f"Chicago hour is {now.hour}, not in {slot['hours']}: the other daylight-saving slot handles this run"
        if (lo and today < lo) or (hi and today > hi): return [], f"{lg} is outside its season window ({lo} to {hi})"
        return [entry(lg)], f"scheduled run: {lg} ({slot['name']})"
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
