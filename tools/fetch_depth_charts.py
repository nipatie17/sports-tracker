#!/usr/bin/env python3
"""Fetch every NFL team's offensive depth chart from ESPN and write nfl_tracker/output/depth_chart.json.

ESPN has no depth chart for college football, and no pre-game lineups for the NBA, so this is NFL only.
Written for the export step: {"fetched": ..., "teams": [abbr, ...], "players": {espn_id: {"pos": "WR1", "starter": true, "team": "CIN"}}}
A starter is the first player listed in a slot (QB, RB, TE, WR1, WR2, WR3); everyone else listed is "RB (2nd)" and so on.
Any failure leaves the previous file in place and exits 0: the site simply keeps the last depth chart.
"""
import datetime as dt, json, sys, time
from pathlib import Path
import requests

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "nfl_tracker" / "output" / "depth_chart.json"
BASE = "https://site.api.espn.com/apis/site/v2/sports/football/nfl"
HEADERS = {"User-Agent": "Mozilla/5.0"}
ORD = {2: "2nd", 3: "3rd", 4: "4th", 5: "5th"}
SLOTS = ("qb", "rb", "fb", "te", "wr1", "wr2", "wr3", "wr4", "wr5")


def parse_chart(chart):
    """ESPN depthchart list -> {id: (label, starter)} for the offense."""
    found = {}
    for formation in chart:
        pos = formation.get("positions", {})
        if "qb" not in pos: continue                       # the offensive formation
        for slot in SLOTS:
            for i, a in enumerate((pos.get(slot) or {}).get("athletes", [])):
                label = slot.upper() if i == 0 else f"{slot.upper()} ({ORD.get(i + 1, str(i + 1) + 'th')})"
                cand = (i != 0, i, label)                    # starters beat backups, then the shallower depth wins
                old = found.get(a["id"])
                if old is None or cand[:2] < old[:2]: found[a["id"]] = cand
        break
    return {k: (v[2], not v[0]) for k, v in found.items()}


def main():
    s = requests.Session(); s.headers.update(HEADERS)
    try:
        teams = s.get(f"{BASE}/teams", timeout=30).json()["sports"][0]["leagues"][0]["teams"]
    except Exception as ex:
        print(f"depth charts: could not list teams ({ex}); keeping the previous file"); return 0
    players, got = {}, []
    for t in teams:
        t = t["team"]
        try:
            chart = s.get(f"{BASE}/teams/{t['id']}/depthcharts", timeout=30).json().get("depthchart") or []
            parsed = parse_chart(chart)
        except Exception as ex:
            print(f"depth charts: {t.get('abbreviation')} failed ({ex})"); continue
        if not parsed: continue
        got.append(t["abbreviation"])
        for pid, (label, starter) in parsed.items(): players[pid] = {"pos": label, "starter": starter, "team": t["abbreviation"]}
        time.sleep(0.15)
    if len(got) < 20:
        print(f"depth charts: only {len(got)} teams came back; keeping the previous file"); return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"fetched": dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"), "teams": sorted(got), "players": players}), encoding="utf-8")
    print(f"depth charts: {len(got)} teams, {len(players)} players -> {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
