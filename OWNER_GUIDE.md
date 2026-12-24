# Owner guide

Plain-language notes for running the sports tracker site. You do not need to write any code.

## 1. Where the site is

- Site: **https://nipatie17.github.io/sports-tracker/**
- Pages: `nba.html`, `nfl.html`, `cfb.html`, `cbb.html` (use the buttons at the top to switch). College Basketball shows tables only: no Lines, Sets or Slip Checker.
- The site is public to anyone who has the link. It is not listed anywhere and tells search engines to ignore it, but it has no password.
- The code and all logged games live in a public GitHub repository: https://github.com/nipatie17/sports-tracker

At the top of each league page, "Data as of ..." shows when the data was last refreshed and how many games are logged.

## 2. What runs by itself

Two things start updates:

1. **cron-job.org** (the punctual one, set up December 13, 2026). It tells GitHub to start a run at 6:00 AM Central for all leagues, with extra NBA runs at 12:30, 3:15 and 7:15 PM for injury reports.
2. **GitHub's own schedule** (the backup), every 2 hours. Each run covers every league that is in season.

Season windows for GitHub's own schedule:

| League | Season window |
|---|---|
| NBA | through April 19, 2027 |
| NFL | through January 12, 2027 |
| College football | through January 31, 2027 |
| College basketball | now through March 14, 2027 |

**GitHub's own schedule is not punctual.** On December 12-13, 2026 its runs started 8 to 15 hours late, which is why the cron-job.org timer was added. When you need current data right away, use **Update now** (top right of each page): a run you start yourself begins right away.

Each run adds newly finished games and refreshes the site whenever something changed: new games, a trade, an injury or a lineup change. A run where nothing changed leaves the site alone.

### Looking after the cron-job.org timer

- The jobs use a GitHub token named `cron-job tracker`, limited to the `sports-tracker` repository with only **Actions: Read and write**. It is entered only on cron-job.org. Never paste it anywhere else.
- **The token expires.** When GitHub emails you, create a new one at https://github.com/settings/personal-access-tokens/new with the same settings and replace it in the `Authorization` header (`Bearer YOUR_TOKEN`) of **each** job.
- If you think the token has leaked, delete it at https://github.com/settings/personal-access-tokens and make a new one.
- Turn on failure emails in cron-job.org. A failed job with error 401 usually means the token expired.
- These jobs ignore the season windows. Switch them off on cron-job.org when a season ends.
- Each job sends a POST to `https://api.github.com/repos/nipatie17/sports-tracker/actions/workflows/update.yml/dispatches` with the body `{"ref":"main","inputs":{"league":"all"}}` (`"nba"` for the injury-time jobs).

## 3. Updating by hand

You can start an update yourself at any time, for example right after a trade or an injury announcement.

**On the GitHub website (works in a phone browser):**
1. Open https://github.com/nipatie17/sports-tracker/actions and sign in.
2. Tap **Update trackers** in the list on the left.
3. Tap **Run workflow**.
4. Pick the league (or `all`).
5. Tick **Publish even if some team has too few games** only if you want a refresh before every team has played the minimum number of games (see below). Leave it unticked for a normal run.
6. Tap the green **Run workflow** button.

The **Update now** link at the top of each site page opens this same page. The GitHub phone app has the same Run workflow option in a repository's Actions tab, if your version shows it.

A run takes about 2 minutes for NBA and NFL, and 10 minutes or more for college football or "all". When it shows a green tick, reload the site.

## 4. Was today skipped, and why?

There is no longer a check on how many games are on today's slate. The site refreshes on every run where something changed. The one check left is the sample-size minimum: nothing is published for a league until every team has played enough games (NBA 15, NFL 6, college football 6; college basketball has no minimum since December 21, 2026). Before that point new games are still saved, but the site keeps showing the previous refresh. To see the reason:
1. Open the Actions page (link above) and tap the latest run.
2. Tap the league's job, then the step called **Export site data**.
3. A line such as `[cbb] skipped by gate, site keeps previous data: sample-size gate: every team must have 12+ games` gives the reason.

Signs a run was skipped: "Data as of" on the site is older than expected. This is normal early in a season, not a failure. A manual run with the "publish even if some team has too few games" box ticked overrides it.

## 5. Moving your lines between phone and computer

Lines, Over only ticks and Slip Checker legs are saved only in the browser you typed them into. They survive data refreshes.

To move them:
1. On the old device, open any league's **Lines** tab and tap **Export my lines**.
2. Tap **Copy** (or **Download file**).
3. On the new device, open **Lines**, tap **Import my lines**, paste the text (or choose the file) and tap **Import**.

The export covers all three leagues. Importing replaces the saved lines for each league in the file. If you clear your browser data, your lines are lost unless you exported them first, so export now and then.

## 6. If a run fails

A failed run never damages the site: it keeps showing the last good data, and nothing from the failed league is saved.

How you will notice: a run with a red cross on the Actions page (GitHub may also email you).

What to do:
1. Open the failed run and note which league and step went red.
2. Often it is ESPN being briefly unavailable. Try **Run workflow** again for that league in an hour.
3. If it fails again, open Claude Code in your tracker folder and say: *"The latest GitHub run for <league> failed. Please read its log and fix it."* The data comes from ESPN's public but unofficial endpoints, which can change without notice.

## 7. After an off-season

GitHub switches off scheduled runs in a public repository after 60 days with no activity. The daily data saves count as activity during the season, but a long pause can switch it off.

To turn it back on: open the repository's **Actions** tab, select **Update trackers**, and tap **Enable workflow** if the banner appears. Then do one manual run to check it works.

When a new season starts, the scripts and dates (season windows, minimum game counts) may need updating. Ask Claude Code.

## 8. Asking Claude Code for a rule change

Open Claude Code in your tracker folder and describe the change in plain words. Keep the rules in `BUILD_BRIEF.md` (section 4) in mind: they are your standing rules, and Claude Code treats breaking one as a bug. Good examples:

- "Change the green highlight to 85 or higher."
- "Add a Last 10 column to the Lines tab."

Claude Code will tell you before it changes a number, a threshold or a rule, and it will ask before anything that needs your GitHub login. Changes to the site appear after it saves them to GitHub (the site redeploys automatically).

## 9. Things worth knowing

- **Cost:** GitHub's scheduled runs and Pages are free for a public repository. Nothing here needs a Google account, an API key or a paid service. You only pay for Claude when you ask it to build or change something.
- **Google Sheets:** the old Sheets code is still in the scripts but unused. You could go back to it if needed.
- **Sets, Lines and starters (added December 15, 2026):** Sets has a "Picks in each set" menu from 2 up to the maximum (8 NBA/NFL, 6 college football); it is remembered per league in your browser. Each Lines box shows where that player landed ("Set 1", "Set 2", "Backup") with the pick side and Safety score, updating as you type. Sets shows Avg, Floor and Ceiling (a star means the plain season P10/P90 because no next-game figure exists). NBA "Expected to start" is his last 5 games (ESPN publishes no lineup ahead of time); NFL comes from ESPN's depth chart, fetched on each NFL run; college football has no starter data.
- **Sets controls (added December 20, 2026):** choose 1 to 6 sets, and a pick count for each set. Tap a row to swap in another pick (only swaps that keep the rules are offered) or clear that line, which also clears it on Lines. Tap a line number to edit it. "Reset all swaps" returns to the automatic picks without touching your lines.
- **Team point totals are each team's own score (changed December 22, 2026):** the team tables (Team Totals for NBA and college basketball, Teams for NFL and college football) and the Away/Home Avg Pts columns in Upcoming Games now use a team's own points per game, not both teams added together. Game-level tables (Games, Daily Totals, Weekly Totals, League Totals) still show the combined score of a game.
- **All categories stay in play:** the old rule that dropped a category for the season (it had dropped 3PM and AST) is retired. 3PM is also on the NBA Lines tab.
- **College basketball:** its page (`cbb.html`) has been on since December 21, 2026, with tables only. It runs with no start date and no game minimum, so early-season numbers rest on small samples.
- **Tie order:** rows that tie in a table now appear in the same order every run. This is fixed on purpose so that a re-run with no new games changes nothing.

## Dec 24, 2026: Upcoming Games "Sum of Team Avgs vs O/U" column, nav order

- Upcoming Games (all four leagues) has a new column next to Defense Matchup: the two teams' own average points added together, compared with the posted over/under. "OVER +4.0 (sum 231.5 vs O/U 227.5)" means the teams' averages add up 4.0 above the line. It is blank when no O/U is posted yet or a team has no average (this is common for college basketball, where ESPN often posts no line until game day).
- The College Basketball button now sits right beside College Football; "Update now" stays on the right.
