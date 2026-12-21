# Build brief: sports tracker website (instructions for Claude Code)

Prepared December 11, 2026. This replaces the Google Sheets version of the NBA, NFL and college football trackers with a website that updates itself every day at no per-run cost.

The brief has two parts. Part A is the short setup you do yourself. Part B is written to Claude Code and is what it should follow.

---

## Part A. What you do first (about 20 minutes)

1. Create a free GitHub account at https://github.com if you do not have one.
2. Make sure you have a paid Claude plan. Claude Code is included in every paid plan, starting with Pro at $20 a month, and is not in the Free plan. Source: https://claude.com/pricing
3. Install Claude Code on a computer; this build is not practical from a phone. Setup guide: https://claude.com/product/claude-code
4. Unzip `tracker_site_starter.zip` into an empty folder, for example `tracker-site`. It contains this brief, both tracker scripts, and every game logged so far, so nothing has to be re-downloaded.
5. Open that folder in Claude Code and paste this as your first message:

   > Read BUILD_BRIEF.md in this folder and follow Part B exactly. Work one phase at a time, run the acceptance checks at the end of each phase, and stop and ask me before anything that needs my GitHub login or a decision listed under "Ask the owner".

6. When Claude Code asks, sign in to GitHub so it can create the repository and turn on the daily schedule.

What it costs to run afterwards: GitHub's scheduled runs are free on standard runners in public repositories, and private repositories on the Free plan get 2,000 minutes a month (https://docs.github.com/en/billing/concepts/product-billing/github-actions). GitHub Pages hosts static sites, and on the Free plan it needs a public repository (https://docs.github.com/en/pages/getting-started-with-github-pages/what-is-github-pages). You only pay for Claude when you want something built or changed.

Two things to know before you start:

- The site will be reachable by anyone who has the link. It will not be listed anywhere, but it is not password protected.
- The data comes from ESPN's public but unofficial endpoints. They have worked all season, but ESPN can change them without notice. If a run fails, ask Claude Code to read the failed run's log.

---

## Part B. Instructions for Claude Code

### 1. Goal

Turn the two existing Python tracker scripts into a self-updating static website:

- A scheduled job runs the scripts every morning, saves the newly logged games, and publishes fresh data.
- A static site shows the same tables the Google Sheets showed, plus three interactive tools (Lines, Slip Checker, Sets) that run entirely in the browser.
- No server, no database, no AI calls at run time, no Google account needed.

The owner is not a programmer and checks the site mostly on an Android phone. Everything must work well at phone width.

### 2. What is in this folder

| Path | What it is |
|---|---|
| `nba_tracker/tracker.py` | Basketball script. NBA by default; `TRACKER_LEAGUE=cbb` selects men's college basketball. |
| `nfl_tracker/tracker.py` | Football script. NFL by default; `TRACKER_LEAGUE=cfb` selects FBS college football. |
| `nba_tracker/data/parsed/` | 355 NBA games logged through December 10, 2026, one JSON file per game. |
| `nba_tracker/data/config.json` | Holds `dropped_categories`. Never edit or reset this by hand (see rule 3 in section 4). |
| `nfl_tracker/data/parsed/` | 194 NFL games. |
| `nfl_tracker/cfb/data/parsed/` | 896 college football games, plus `tracked_teams.json` (the FBS team list). |
| `*/data/*_cache.json` | Schedule caches the scripts maintain themselves. |

How the scripts behave today (verified on December 11, 2026 from a copy of this exact folder):

- `python3 nba_tracker/tracker.py --no-sheets` and `python3 nfl_tracker/tracker.py --no-sheets` run with no Google access at all. College football is `TRACKER_LEAGUE=cfb python3 nfl_tracker/tracker.py --no-sheets`.
- Needs Python 3.10+ and `pandas`, `numpy`, `requests`, `openpyxl`.
- Each run fetches only games that are FINAL and not yet in `data/parsed/`, then recomputes everything from the logged games.
- Every run writes one CSV per table into `output/` (for college football, `nfl_tracker/cfb/output/`), an `.xlsx` workbook, and `last_run.json` with `status`, `reason`, `new_games`, `games_today`, `min_team_games` and `meta`.
- Rough run times seen so far: NBA 1 to 2 minutes, NFL 2 to 4 minutes, college football 10 minutes or more.
- ESPN requests must keep the `User-Agent` header the scripts already send.
- Timezone is America/Chicago throughout.

The code between `# ==== PROP TOOLS BEGIN ====` and `# ==== PROP TOOLS END ====` (identical in both scripts) builds the Lines, Slip Checker and Sets tools as Google Sheets formulas. That block is the specification for the browser versions in Phase 4.

### 3. Architecture to build

```
repo/
  nba_tracker/  nfl_tracker/        the scripts and their data, as delivered
  site/                             static site source (plain HTML, CSS, JS; no build step unless needed)
  site/data/<league>/               published JSON, written by the export step
  tools/export_site_data.py         turns each league's output/ into site/data/<league>/
  tests/                            Python and JS tests
  .github/workflows/update.yml      scheduled and manual runs, then publish to GitHub Pages
```

- Hosting: GitHub Pages, deployed from the workflow.
- Scheduler: GitHub Actions `schedule` plus `workflow_dispatch` for manual runs.
- State: after each run the workflow commits `data/parsed/`, the cache files, `config.json` and `site/data/` back to the repository. Do not commit `data/raw/`, `output/` or `.xlsx` files.
- Keep the Google Sheets code in the scripts untouched and unused (`--no-sheets`), so the owner can go back to Sheets if needed.

### 4. Rules that must not change

These are the owner's standing rules. Treat a violation of any of them as a bug.

1. Do not change how any metric is calculated. Consistency scores, thresholds, key-player resets and notes come from the scripts as they are. Fix a script only when a run error requires it, and keep both profiles of each script working.
2. ~~Slate gate~~ **Retired by the owner on December 11, 2026.** The site refreshes on every run, on any day, whenever the data changed. The workflow always passes `--min-slate 0`, so a quiet day or a day with lineup news (trades, off-court injuries) still updates the site.
3. ~~Sticky category rule~~ **Retired by the owner on December 11, 2026.** No category is ever dropped; 3PM and AST are back in play for the NBA. `evaluate_categories` in `nba_tracker/tracker.py` now keeps every category and `config.json` holds an empty `dropped_categories`. 3PM is also a Lines category.
4. Sample-size gate (still in force): nothing publishes for a league until every team has the minimum games (NBA 15, NFL 6, college football 6). Changed December 21, 2026: the owner removed this gate and the December 28 start date for college basketball, which now publishes on every run.
5. Upcoming Players shows every player-category with a consistency score of 78 or higher, one row per qualifying category. A team with none gets a single line reading "No valid players" with N/A in the data columns. That line keeps its text and is greyed out (fill `#F0F0F0`, text `#8C8C8C`).
6. Upcoming Players rows are colour-banded by game day and the header row stays visible while scrolling.
7. Green highlight for consistency of 80 or higher appears on the player tables only (NBA Players; football Passing, Rushing, Receiving, Combo), never on Upcoming Players, and never on rows marked LOW SAMPLE.
8. Key-player resets are expected behaviour, not errors. When a key starter is out for multiple games the script rebuilds that team's numbers from only the games without him, prints `key-player window: ... STATS RESET` lines, and fills Data Note columns. Show those notes; never hold a publish back because of a reset.
9. Football combined stat: passing + rushing yards for quarterbacks, rushing + receiving yards for everyone else.
10. Three-point attempts are not tracked as a category.
11. ~~No college football on a Friday~~ **Retired December 11, 2026** together with the slate gate (college football now runs daily through January 31, 2027).

### 5. Phases

Finish each phase, run its checks, and summarise what you did in plain language before starting the next.

#### Phase 1. Confirm the starting point

- Create a virtual environment, install the four packages, and run all three commands from section 2 with `--no-sheets`.
- Check: each exits 0, writes `last_run.json`, and reports season totals of at least 355 (NBA), 194 (NFL) and 896 (college football) games.
- Add a `.gitignore` for `output/`, `data/raw/`, `__pycache__/`, `*.xlsx` and the virtual environment.

#### Phase 2. Export step

Write `tools/export_site_data.py`:

- For each league, convert every CSV in that league's `output/` folder into JSON under `site/data/<league>/`, keeping column names and order exactly. Also copy `last_run.json` as `meta.json`.
- The scripts build the prop-tool data in memory (`PT_DATA`, returned by `pt_build`) but only send it to Google Sheets. Add the smallest possible change to each script's `main()` so that, when `PT_DATA` exists, it is also written to `output/prop_data.json`. The structure is: `rows` (each with `id`, `player`, `team`, `status`, `avail`, `note`, `gp`, `next`, and `blocks`, one list of game values per category, newest first), plus `W`, `stamp` and `league`. Category names and order come from `PT_CFG`.
- Only export when `last_run.json` says the run was not skipped by a gate (rule 2 and rule 4). A `--force` flag overrides this for manual runs.
- Large tables (Player Game Log, Player vs Opponent, With-Without Teammate, especially for college football) must not be loaded on first page view. Split them or load them only when their tab is opened.
- Check: a test compares row and column counts of each JSON file against its CSV.

#### Phase 3. Site: the tables

- One page per league (NBA, NFL, College Football), with a league switcher. Leave a disabled slot for College Basketball; its season data starts December 28, 2026 and it has no prop tools.
- Inside a league, tabs in this order: Upcoming Players, Upcoming Games, Lines, Sets, Slip Checker, Dashboard, then every remaining table the script outputs.
- Each table: sticky header, a search box that filters rows as you type, click a column header to sort, horizontal scroll on narrow screens with the first one or two columns pinned.
- Show "Data as of" using `meta.updated`, the number of games logged, and the upcoming note from `meta.upcoming_note`.
- Apply rules 5, 6 and 7 from section 4.
- Add `<meta name="robots" content="noindex">` to every page.
- Check: at 390 px width nothing overflows the page, the header stays visible, and a "No valid players" line is grey.

#### Phase 4. Site: Lines, Slip Checker, Sets

Port the PROP TOOLS block to JavaScript that reads `prop_data.json`. The formulas in `pt_*` functions are the specification; the points below are the behaviour to verify.

Lines

- Lists every player in the league, grouped by team, with status and next game. No dropdowns or pre-filled values; the owner finds players with the search box.
- For each category there is a number field for the line and an "Over Only" tick box. Categories: NBA has Points, Rebounds, Assists, PRA, Pts+Reb, Pts+Ast, Ast+Reb and 3PM (3PM added December 11, 2026). NFL and college football have Receiving, Passing, Rushing, Rush+Rec, Pass+Rush.
- Entries are saved automatically in the browser (localStorage), keyed by league and player id, and survive data refreshes and roster changes.
- A "Clear all lines" button erases every line number and leaves the Over Only boxes as they are. Ask for confirmation first.
- A blank line means that player-category is ignored everywhere.
- Add "Export my lines" and "Import my lines" (a small text or file) so entries can be moved between phone and computer.

Sets

- Built only from players who have at least one line entered. At most 300 players with lines are weighed.
- For each entered line, count games over and under the line for the season (`n` games) and for the last 10.
- Safety for a side = `0.55 × (hits + 1) / (n + 2) + 0.45 × (last-10 hits / last-10 games)`. Subtract 0.05 if the player is Questionable (`avail` is `Q`). Shown as 0 to 100, rounding halves up.
- A player-category is not eligible with fewer than 3 games, or when `avail` is `OUT` (Out or Doubtful). Under is not eligible when Over Only is ticked.
- Each player's best pick is the eligible category and side with the highest safety; the second-best pick is the best one in a different category.
- Set 1 (the safer set) is the top N players by best pick. Set 2 is the top N where players already in Set 1 use their second-best pick and everyone else uses their best pick. N is 8 for NBA and NFL, 6 for college football.
- No player appears twice in a set. The same player and category never appears in both sets.
- Four backups, each labelled "Either set", "Set 1 only" or "Set 2 only" so that using it never breaks the two rules above.
- Ties are broken by roster order (earlier row first).
- Each pick shows: player, team, category, Over or Under, line, season hits, last 10, last 5, the last 10 results newest first, safety, status, flags, and the context note.
- Flags, exactly as in `pt_flag_expr`: "LISTED OUT", "Questionable (voids if he sits)", "Recent absence (see note)", "Under 3 games", "Below usual bar" (season hit rate under 60% or last-10 under 70%), "Small sample" (3 to 7 games), and "k of last 10 within m of the line" when k is 3 or more, where m is the margin the block computes from the line.
- A game that lands exactly on the line counts for neither Over nor Under.
- List separately the players left out because they are Out or Doubtful, and those left out for having under 3 games or a line that is not a number.

Slip Checker

- Up to 10 legs for NBA and NFL, 6 for college football.
- Each leg: pick a player (type to search) and a category, type a line, and set Type to "O/U" or "Over only".
- Shows season over and under counts with percentages, last 10, last 5, the better side by the same safety formula, the last 10 results, status, flags and context note.

Checks for this phase

- Write a Python reference of the Sets rules and a test that feeds the same `prop_data.json` and the same sample lines to both the Python reference and the JavaScript, and requires identical output for all three leagues.
- Unit tests for: no repeat within a set, no player-category in both sets, backups valid for their label, no Under on an Over Only line, no Out or Doubtful player, blank lines ignored, clear keeps Over Only.
- Spot check with the delivered data (games through December 10, 2026): Jayson Tatum (BOS) Pts+Reb over 22.5 hit in 21 of 22 games and 10 of the last 10.

#### Phase 5. Schedule and publishing

Ask the owner for the GitHub login at this point, create the repository, and add `.github/workflows/update.yml`.

| League | Days | Time (America/Chicago) | Season window |
|---|---|---|---|
| NBA | Every day, plus 12:30 PM, 3:15 PM and 7:15 PM for injury reports (added December 11, 2026) | 6:00 AM | through April 19, 2027 |
| NFL | Every day (was Sun/Mon/Tue/Fri) | 6:30 AM | through January 12, 2027 |
| College football | Every day (was Fri/Sat) | 6:45 AM | through January 31, 2027 |
| College basketball | Every day | 6:15 AM | December 28, 2026 through March 14, 2027; tables only |

- **Changed December 13, 2026:** the times in this table are no longer enforced. Scheduled runs arrived 8 to 15 hours late, so the workflow now asks for a run every 2 hours and each run updates every league that is in season.
- GitHub schedules are in UTC and can start late at busy times, so do not rely on the exact minute. Handle daylight saving by scheduling both possible UTC hours and letting a first step exit unless the Chicago hour matches. Background: https://developer-service.blog/stop-paying-for-cron-running-scheduled-jobs-on-github-actions/
- Each league runs as its own job so one failure does not block the others. Use a concurrency group so two runs never commit at the same time.
- Job steps: check out, install packages, run the script with `--no-sheets`, run the export step, commit changed data, deploy Pages.
- Manual runs: `workflow_dispatch` with a league choice and a "publish even if fewer than 2 games" tick box. The tick box passes `--min-slate 0` to the script and `--force` to the export. This is how the owner requests a push on a one-game day or a Friday.
- Scheduled workflows in a public repository are switched off after 60 days without repository activity. The daily data commits count as activity during the season; say in the handover notes how to re-enable the schedule after an off-season.
- If a run fails, the site must keep serving the last good data.
- Check: trigger each league by hand once, confirm a commit appears, the site updates, and a second run with no new games makes no commit.

#### Phase 6. Handover

Write `OWNER_GUIDE.md` in plain language covering: the site address, how to run an update by hand from the GitHub phone app or website, how to tell whether today was skipped and why, how to move lines between devices, what to do when a run fails, and how to ask Claude Code for a rule change. Keep `BUILD_BRIEF.md` in the repository.

### 6. Ask the owner

Stop and ask before doing any of these:

- Signing in to GitHub, creating the repository, or making anything public.
- Whether the repository should be public (free) or private (needs a paid GitHub plan for Pages, and private repositories have a monthly minutes allowance).
- Anything that would change a number, a threshold or a rule in section 4.
- Adding any paid service.

### 7. Definition of done

- All three leagues show the same tables as the script's CSV output, readable on a phone.
- Lines, Sets and Slip Checker match the behaviour in Phase 4 and pass their tests.
- The schedule runs by itself, respects the slate and sample-size gates, and logs games even on skipped days.
- A manual run can force a publish.
- No Google account, API key or paid service is required to run it.

---

## Sources

- Claude plans that include Claude Code: https://claude.com/pricing
- Claude Code product page: https://claude.com/product/claude-code
- GitHub Actions billing (free for public repositories on standard runners; 2,000 minutes a month for private repositories on the Free plan): https://docs.github.com/en/billing/concepts/product-billing/github-actions
- What GitHub Pages is and which plans can use it: https://docs.github.com/en/pages/getting-started-with-github-pages/what-is-github-pages
- GitHub Pages limits (1 GB site size, 100 GB a month soft bandwidth limit): https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits
- Scheduled runs on GitHub Actions (UTC schedules, delays, 60-day inactivity rule): https://developer-service.blog/stop-paying-for-cron-running-scheduled-jobs-on-github-actions/
