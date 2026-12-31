# Fantasy League History Dashboard

A complete history dashboard for our ESPN fantasy football league (2014–present):
all-time standings by real manager, season-by-season results, head-to-head
records, 12 years of draft picks, and an AI chat historian that answers
league trivia. Built with Python and Streamlit.

The data comes from ESPN via an importer script, with a manual
manager-mapping layer so records follow the real people — not ESPN team
slots, which changed hands over the years.

This guide assumes you have never used Python, a terminal, or GitHub before.
Follow the steps in order.

---

## 1. Install Python

1. Go to https://www.python.org/downloads/ and download the latest Python 3
   installer for Windows.
2. Run the installer. **On the very first screen, check the box that says
   "Add python.exe to PATH"** before clicking Install. This step is easy to
   miss and if you skip it, none of the commands below will work.
3. When it finishes, open a terminal. In this project we use **PowerShell**
   (search "PowerShell" in the Windows Start menu).
4. Check Python installed correctly by typing:
   ```powershell
   python --version
   ```
   You should see something like `Python 3.12.x`. If you instead see an error
   or a Microsoft Store popup, Python isn't on your PATH yet — reinstall and
   make sure to check that box in step 2.

## 2. Open the project folder in your terminal

In PowerShell, navigate to this project folder (adjust the path if you moved
it):
```powershell
cd "C:\Claude\Projects\FantasyApp"
```
Every command in the rest of this guide assumes your terminal is sitting in
this folder.

## 3. Create and activate a virtual environment

A "virtual environment" is a private, isolated copy of Python just for this
project, so the packages we install don't interfere with anything else on
your computer. Create one once:
```powershell
python -m venv .venv
```
This creates a `.venv` folder inside the project. Every time you open a new
terminal to work on this project, activate it first:
```powershell
.venv\Scripts\Activate.ps1
```
You'll know it worked because your prompt line now starts with `(.venv)`.

> If PowerShell blocks the activation script with a message about "running
> scripts is disabled on this system," run this once, then try activating
> again:
> ```powershell
> Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
> ```

## 4. Install the project's dependencies

With `.venv` activated, install everything this project needs:
```powershell
pip install -r requirements.txt
```
This reads `requirements.txt` and installs `espn_api` (talks to ESPN),
`python-dotenv` (loads your secret credentials), and `pandas` (writes clean
CSV files).

## 5. Set up your `.env` file (your private credentials)

Credentials should never be typed directly into code or committed to GitHub,
so this project keeps them in a separate file named `.env` that is listed in
`.gitignore` (meaning Git will always ignore it).

1. In the project folder, make a copy of `.env.example` and name the copy
   exactly `.env`. In PowerShell:
   ```powershell
   Copy-Item .env.example .env
   ```
2. Open `.env` in any text editor (Notepad works fine).
3. Fill in `LEAGUE_ID`. You can find it in your league's URL on
   fantasy.espn.com, e.g.:
   ```
   https://fantasy.espn.com/football/league?leagueId=1234567
   ```
   means `LEAGUE_ID=1234567`.
4. **If your league is public**, leave `SWID` and `ESPN_S2` blank and skip to
   step 6.
5. **If your league is private**, you also need `SWID` and `ESPN_S2`, which
   are two values ESPN stores in your browser after you log in:
   - Log in to fantasy.espn.com in Chrome or Edge.
   - Press `F12` to open Developer Tools, then click the **Application** tab
     (Chrome) or **Application/Storage** tab (Edge).
   - In the left sidebar, expand **Cookies** and click
     `https://fantasy.espn.com`.
   - Find the row named `SWID` and copy its Value (it looks like
     `{ABC12345-...}`, curly braces included) into `.env`.
   - Find the row named `espn_s2` and copy its Value (a long string of
     letters/numbers) into `.env`.
   - These values expire periodically (typically once a year or when you log
     out). If the importer later says access was denied, come back and
     re-copy fresh values.

Your finished `.env` should look like:
```
LEAGUE_ID=1234567
SWID={ABC12345-1234-1234-1234-123456789ABC}
ESPN_S2=AEA1abcdEFGH...
```

## 6. Run the importer

With `.venv` still activated, run the script and tell it which season
(year) to retrieve:
```powershell
python espn_history_importer.py 2019
```
Replace `2019` with any season you actually want. Run it again with a
different year any time you want another season — nothing is deleted or
overwritten between seasons, since each season's files are named with the
year.

### What you'll see

- A short summary printed to the terminal: each team, its owner(s), record,
  points for/against, and standing.
- New files under `data/raw/` — the original JSON exactly as ESPN sent it,
  untouched, for that league and season.
- New files under `data/processed/` — clean, flat files ready for analysis:
  - `*_teams.csv` / `.json` — one row per team: ESPN team ID, team name,
    owner(s), wins/losses/ties, points for/against, regular-season standing,
    final standing.
  - `*_matchups.csv` / `.json` — one row per team per week: opponent, both
    scores, and the outcome (win/loss/tie).
  - `*_draft.csv` / `.json` — one row per draft pick: round, pick number,
    which team picked, and which player.

## Troubleshooting

The script tries to explain problems in plain language, but here's what each
one means:

- **"LEAGUE_ID is missing"** — you haven't created `.env` yet, or forgot to
  fill in `LEAGUE_ID`. Revisit step 5.
- **"ESPN denied access to this league"** — your league is private and
  `SWID`/`ESPN_S2` are missing, wrong, or expired. Revisit step 5.5 and
  re-copy fresh values.
- **"ESPN could not find league ... for the ... season"** — either
  `LEAGUE_ID` is wrong, or that league didn't exist / you weren't in it that
  year. Double check the league ID and the season number.
- **"Could not reach ESPN's servers"** — a network problem; check your
  internet connection and try again.
- **"ESPN's response ... was missing expected field"** — very old seasons
  are sometimes stored by ESPN in a format the underlying `espn_api` library
  doesn't understand. There's no fix on our end for this; try a more recent
  season.

## Important note for later: teams vs. managers

ESPN's "team" records are tied to a team slot in the league, not to a person.
Over the years, people leave a league and a new manager can take over their
existing ESPN team, and ESPN's history keeps crediting all of that team's
seasons to one team ID — real ownership changes are not reflected. This
importer only pulls ESPN's own team-centric data as-is (including the owner
ID/name ESPN reports for that season). Do **not** assume `espn_team_id` is a
consistent proxy for "manager" across seasons. A later stage of this project
will add a manual mapping file that assigns each ESPN team, for each season
or date range, to the correct real-life manager — you'll build that once
you've imported the seasons you care about.

## Running the dashboard

Once you've imported your seasons and filled in `manager_mapping.csv`, start
the dashboard with:
```powershell
streamlit run app.py
```
**Breakdown:**
- **`streamlit`** — the dashboard program (installed by requirements.txt)
- **`run`** — command: run an app
- **`app.py`** — the dashboard script to run

Your browser opens automatically at http://localhost:8501. The dashboard has
four tabs:
- **All-Time Standings** — career records per real manager (championships,
  win %, points), using your manager mapping
- **Season Browser** — final standings for any single season
- **Head-to-Head** — every manager's all-time record vs. every other manager
- **Draft History** — all draft picks, filterable by season, searchable by
  player or manager
- **👑 Championship** — a breakdown of the 2026 final, Riley against the New
  York Cheezers: all 18 starters slot by slot, who's hot and who's cooling
  off, and every matchup graded and ranked. A throw map sets where each
  player's targets go (deep, intermediate, short; left, middle, right)
  against what that week's defense gives up there, a table does the same for
  the running backs against the run and the pass, and every player gets a
  write-up. All 10 bench players get the same treatment, since lineups don't
  lock until kickoff. The win chance comes from 400,000 simulations built on
  ESPN's projections and how far off they've been this season. It's a
  snapshot from the Wednesday before Week 17. A finished page in
  `articles/`, with a WhatsApp share link (`?tab=final`).
- **📋 Top 48 Players** — the eight starters on each of the six 2026
  playoff teams, all 48 ranked by projected points over Weeks 15–17, with a
  write-up for every player. The schedule is weighted heavily: every game
  gets a matchup grade from how many points that defense allows to the
  position compared with what the same offenses score elsewhere, and each
  projection blends a form-and-volume model with ESPN's. Also a big board,
  team totals, the Week 15 matchups slot by slot, and the defenses that
  matter most. Show and Sort buttons above the board and the list narrow
  either one to a single team's starters or group them by lineup (plain
  HTML and CSS, no scripts). A finished page in `articles/`, with a
  WhatsApp share link (`?tab=top48`).
- **🏆 Playoff Predictions** — a playoff preview written after the 2026
  regular season ended: the bracket with a pick for every game, each team's
  title odds from 200,000 simulated brackets, Round 1 previews, a matchup
  map of every projected starter against the defense he faces in Weeks
  15–17, and five bold predictions. Players are rated on points a game with
  Weeks 8–14 counted three times as heavily as Weeks 1–7, adjusted for the
  points each NFL defense allows to the position, and blended with ESPN's
  weekly projections. A finished page in `articles/`, like Week 14, with a
  WhatsApp share link (`?tab=playoffs`).
- **🏁 Week 14** — every finish each team can still reach going into the
  2026 regular season's last week, and what it takes: every seed's chance
  if the team wins and if it loses, the points margins that break record
  ties, and the races for No. 1, the byes, the last playoff spots, last
  place and most points. Like Deadline Grades, it's a finished page in
  `articles/` (`articles.py` shows it), with a WhatsApp share link
  (`?tab=week14`).
- **⚡ Power Rankings** — while a season is on, every team's power score,
  live from ESPN (`power_rankings.py`). Players who can't play (ruled out,
  on IR or suspended) don't count toward it. Under the table, **Rank by week**
  charts where each team ranked at the end of every week so far, the same
  chart as the Yahoo league's site. It ends at **Now**, the table itself
  (dashed), so roster moves since the last game show up there first.
  Point at a line to pick out one team.
  Once a week's Monday night game is final, the app saves that week's
  rankings to `data/processed/power_rankings_<season>.csv` on its own
  (`power_history.py`), so the chart shows even when ESPN can't be reached.
- **🎲 Rest of Season Simulation** — while a season is on, plays out the
  rest of the regular season 100,000 times from where it stands
  (`season_sim.py`). It shows each team's projected final record and total
  points, and its odds of finishing with the most points, as the #1 seed,
  with a first-round bye, in the playoffs and in last place. The current
  week is simulated from where it stands, with points already scored locked
  in; once its games are under way, a toggle can instead count it at ESPN's
  projections (points so far plus ESPN's projection for every starter still
  to play). Later weeks average a league-history scoring model
  (fit on this league's past seasons) with ESPN's projection for each
  team's best lineup, so byes and injuries count. Below the odds: what each
  team needs, every remaining game's win chances, and the games that swing
  the most. **Pick winners** lets anyone choose the winner of any game left
  (the rest stay simulated); the whole page updates, and a "What your picks
  change" table shows every team's odds next to the change from no picks.
  Picks belong to each viewer's own session. It asks ESPN for fresh data at
  most every 10 minutes, or when you press Refresh.
- **🤝 Trade Tool** — while a season is on, every team's roster side by
  side (`trade_grid.py`), the same tool as the Yahoo league's site. Each
  column runs QB, RB, WR, TE, K, D/ST, best first by season points. On a
  computer all the teams fit on one screen; on a phone it's your team next
  to one other, with ◀ ▶ to step through the league, or "Whole league" to
  see every roster zoomed out to the screen's width. Tap players in the
  grid (or pick them below it) to draft a trade: "Visualize this trade"
  shows both rosters afterward, and a rest-of-season schedule slides out
  with every player's opponents and byes (`trade_draft.py`). The rosters
  come from the Power Rankings tab's ESPN fetch, so it asks ESPN for
  nothing extra.
- **📅 2026 Schedule Matrix** — what each manager's record would be with
  every other team's schedule (`schedule_swap.py`): their own score each
  week, against whoever that team played. Each record is colored by how many
  more (green) or fewer (red) wins it is than their real record; the real
  records run down the diagonal, outlined. It shows the latest season,
  through its last finished week.

To stop the dashboard, go back to PowerShell and press `Ctrl+C`.

### Setting up "Ask the League" (optional, costs a little money)

The fifth tab lets you ask questions in plain English ("what year did the
ties happen?"). It uses Anthropic's Claude API, which is pay-per-use — a
question costs a few cents at most, and a whole season of league usage is
typically a few dollars. To enable it:

1. Go to https://console.anthropic.com and create an account.
2. Add a small amount of credit (e.g. $5) under **Billing**.
3. Under **API Keys**, click **Create Key**, and copy the key (it starts
   with `sk-ant-`). It is only shown once.
4. Open your `.env` file and paste it in:
   ```
   ANTHROPIC_API_KEY=sk-ant-...
   ```
5. Restart the dashboard (`Ctrl+C`, then `streamlit run app.py` again).

The key is a secret, just like your ESPN credentials — it lives only in
`.env`, which Git never commits. If the tab shows an authentication error,
re-copy the key and restart.

#### Draft-strategy takes (optional)

The assistant can also answer draft-strategy questions ("who should I
target in round 2?") from `draft_takes.md` in the project root. Write one
bullet per player with a short "why", and the assistant presents them as
the league's scouting notes — it won't add player opinions of its own, and
it says so when the notes have no take on someone. Edit the file and push
to GitHub to redeploy; no code changes needed.

## Project files

```
espn_history_importer.py   the importer script you run
trade_grid.py              the Trade Tool's roster grid (HTML)
power_history.py           the Power Rankings tab's week-by-week rank chart data
schedule_swap.py           the Schedule Matrix tab's matrix (HTML)
season_sim.py              the Rest of Season Simulation tab (simulation and page)
bye_report.py              The Bye Effect tab: a feature story on first-round byes (stats and page)
tests/                     unit tests: python -m unittest discover -s tests
requirements.txt           Python packages this project needs
.env.example                template for your local .env (safe to commit)
.env                        your real credentials (never committed; see .gitignore)
data/raw/                   untouched JSON exactly as ESPN returned it
data/processed/             clean CSV/JSON files, one set per league/season
```
