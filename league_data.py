"""
Data loading and statistics for the league history dashboard.

Everything in this file is plain pandas - no Streamlit. app.py imports these
functions to display results, and any future tool (a bot, a report script)
can reuse them the same way.

All stats are grouped by REAL manager using manager_mapping.csv, never by
ESPN team ID, because teams changed hands over the years.
"""

import hashlib
import json
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

PROJECT_DIR = Path(__file__).resolve().parent
PROCESSED_DIR = PROJECT_DIR / "data" / "processed"
RAW_DIR = PROJECT_DIR / "data" / "raw"
MAPPING_FILE = PROJECT_DIR / "manager_mapping.csv"


def season_in_progress() -> int | None:
    """The season year that's currently live, or None if we're in the offseason.

    ESPN never shows a manager other teams' pending/declined trade offers or
    losing waiver bids - each side only sees their own negotiations, and only
    the winning FAAB bid is public. Collecting everyone's cookies makes that
    private information visible in this app, which is a real competitive
    advantage if shown while the season is still being played. So those two
    views (trade proposals, waiver bid losers) get hidden for whichever
    season this returns, and only unlock once it's over.

    Fantasy seasons run roughly September through the first two weeks of
    January (regular season + playoffs). This is a date heuristic, not a
    lookup of actual completion - it treats the season as "in progress" a
    little conservatively (through Jan 14) so it does not unlock early.
    """
    today = date.today()
    if today.month >= 9:
        return today.year
    if today.month == 1 and today.day < 15:
        return today.year - 1
    return None


def data_fingerprint() -> str:
    """Hash of every data file's path and modification time.

    Used as the cache key for the app's data loads, so any change to
    manager_mapping.csv or the processed CSVs automatically invalidates
    Streamlit's cache - no manual version bumping.
    """
    digest = hashlib.md5()
    paths = [MAPPING_FILE] + sorted(PROCESSED_DIR.glob("*.csv"))
    for path in paths:
        if path.exists():
            digest.update(str(path).encode())
            digest.update(str(path.stat().st_mtime_ns).encode())
    return digest.hexdigest()


def _load_concat(pattern: str) -> pd.DataFrame:
    files = sorted(PROCESSED_DIR.glob(pattern))
    if not files:
        raise FileNotFoundError(
            f"No files matching {pattern} in {PROCESSED_DIR}. "
            "Run espn_history_importer.py first."
        )
    return pd.concat([pd.read_csv(f) for f in files], ignore_index=True)


def load_mapping() -> pd.DataFrame:
    if not MAPPING_FILE.exists():
        raise FileNotFoundError(
            "manager_mapping.csv not found. Run generate_manager_mapping.py first."
        )
    mapping = pd.read_csv(MAPPING_FILE)
    # Fall back to the ESPN username (or a placeholder) for unmapped rows so
    # they still show up in every screen instead of disappearing.
    mapping["manager"] = (
        mapping["manager"].fillna(mapping["owner_names"]).fillna("Unknown")
    )
    return mapping[["season", "espn_team_id", "manager"]]


def load_teams() -> pd.DataFrame:
    """One row per team-season, with the real manager attached.

    Applies playoff rule: top 6 (by regular season) use playoff placement as final_standing;
    those finishing outside top 6 keep regular_season_standing as their final_standing.

    ESPN reports final_standing as 0 for every team until the playoffs are
    actually decided - importing an in-progress season (see
    update_current_season.py) means that season's rows carry that 0 until it
    finishes. season_final flags whether a season's placements can be
    trusted; while it's False, final_standing is left equal to
    regular_season_standing (i.e. current position) instead of applying the
    playoff rule to numbers ESPN hasn't calculated yet. is_champion is
    season_final's answer to "did this row actually win it all" - used
    instead of a bare final_standing==1 check so an in-progress season's
    current leader is never counted as a champion before the season ends.
    """
    teams = _load_concat("*_teams.csv")
    teams = teams.merge(load_mapping(), on=["season", "espn_team_id"], how="left")
    live_season = season_in_progress()
    if live_season is not None:
        teams = _records_from_matchups(teams, live_season)

    teams["season_final"] = teams.groupby("season")["final_standing"].transform(
        lambda s: bool((s != 0).all())
    )
    teams["final_standing"] = teams.apply(
        lambda row: row["final_standing"]
        if row["season_final"] and row["regular_season_standing"] <= 6
        else row["regular_season_standing"],
        axis=1,
    )
    teams["is_champion"] = teams["season_final"] & (teams["final_standing"] == 1)
    return teams


def _records_from_matchups(teams: pd.DataFrame, season: int) -> pd.DataFrame:
    """The season in progress's records, counted from its saved scores.

    ESPN's records (the W/L/T and points in *_teams.csv) can trail the
    scores by hours after Monday night, so a week can be saved before ESPN
    has counted it (season_refresh.py). When the matchups hold more games
    than the records do, the records and regular-season order are rebuilt
    from the matchups: most wins (a tie is half), then most points.
    """
    files = sorted(PROCESSED_DIR.glob(f"*_season_{season}_matchups.csv"))
    this = teams["season"] == season
    if not files or not this.any():
        return teams
    matchups = pd.concat([pd.read_csv(f) for f in files], ignore_index=True)
    played = matchups[
        (matchups["season"] == season)
        & ~matchups["is_playoff_week"].astype(bool)
        & matchups["outcome"].isin(["W", "L", "T"])
    ]
    if played.empty:
        return teams
    games = teams.loc[this, ["wins", "losses", "ties"]].sum(axis=1).max()
    if played.groupby("espn_team_id").size().max() <= games:
        return teams

    records = played.groupby("espn_team_id").agg(
        wins=("outcome", lambda s: int((s == "W").sum())),
        losses=("outcome", lambda s: int((s == "L").sum())),
        ties=("outcome", lambda s: int((s == "T").sum())),
        points_for=("team_score", "sum"),
        points_against=("opponent_score", "sum"),
    )
    teams = teams.copy()
    ids = teams.loc[this, "espn_team_id"]
    for col in records.columns:
        teams.loc[this, col] = ids.map(records[col]).fillna(0).values
    order = (
        teams.loc[this]
        .assign(score=lambda d: d["wins"] + 0.5 * d["ties"])
        .sort_values(["score", "points_for"], ascending=False)
        .index
    )
    teams.loc[order, "regular_season_standing"] = range(1, len(order) + 1)
    return teams


def manager_logos(teams: pd.DataFrame) -> dict:
    """manager -> logo URL, using each manager's most recent season.

    Logos change nearly every year along with team names, so there is no
    single "correct" logo for a career - this picks their current one, the
    same way a profile picture represents someone without claiming to
    represent every year of their life.
    """
    latest = teams.sort_values("season").dropna(subset=["logo_url"])
    return latest.groupby("manager")["logo_url"].last().to_dict()


def _playoff_team_counts() -> dict:
    """Season -> number of playoff teams, read from the saved raw ESPN JSON."""
    counts = {}
    for f in RAW_DIR.glob("*_raw_league.json"):
        try:
            with open(f, encoding="utf-8") as fh:
                data = json.load(fh)
            season = data["seasonId"]
            counts[season] = data["settings"]["scheduleSettings"]["playoffTeamCount"]
        except (KeyError, json.JSONDecodeError):
            continue
    return counts


def playoff_team_counts() -> dict:
    """Season -> number of playoff teams (ESPN's league setting)."""
    return _playoff_team_counts()


def load_raw_matchups() -> pd.DataFrame:
    """Every saved matchup row exactly as imported. Unlike load_matchups(),
    byes (a team listed against itself) and unplayed weeks are kept: a
    playoff bye week still has a score, which the bye story uses."""
    return _load_concat("*_matchups.csv")


def load_matchups() -> pd.DataFrame:
    """One row per team per week, with manager names and game type attached.

    game_type is one of:
      regular      - a regular season game
      playoff      - playoff weeks, both teams qualified (winners bracket)
      consolation  - playoff weeks, at least one team missed the playoffs
    """
    matchups = _load_concat("*_matchups.csv")
    mapping = load_mapping()
    matchups = matchups.merge(mapping, on=["season", "espn_team_id"], how="left")
    matchups = matchups.merge(
        mapping.rename(
            columns={"espn_team_id": "opponent_espn_team_id", "manager": "opponent_manager"}
        ),
        on=["season", "opponent_espn_team_id"],
        how="left",
    )
    # Drop byes and undecided/unplayed weeks - they aren't real results.
    played = matchups["outcome"].isin(["W", "L", "T"])
    has_opponent = matchups["opponent_espn_team_id"].notna()
    matchups = matchups[played & has_opponent].copy()

    # Classify playoff-week games. League rule: a game is only a "playoff"
    # game if BOTH teams can still win the championship. That means both
    # qualified for the playoffs AND have not lost a playoff game yet this
    # postseason. Everything else in the playoff weeks (non-qualifiers,
    # 3rd-place games, losers bracket) is a consolation game.
    teams = _load_concat("*_teams.csv")
    seeds = teams.set_index(["season", "espn_team_id"])["regular_season_standing"]
    cutoffs = _playoff_team_counts()

    matchups["game_type"] = "regular"
    playoff_rows = matchups[matchups["is_playoff_week"]]
    for season in playoff_rows["season"].unique():
        cutoff = cutoffs.get(season)
        season_rows = playoff_rows[playoff_rows["season"] == season]
        if cutoff is None:
            # No saved settings for this season; count everything as playoff.
            matchups.loc[season_rows.index, "game_type"] = "playoff"
            continue
        # Start with the playoff qualifiers, then knock out each round's losers.
        alive = {
            team_id
            for (s, team_id), seed in seeds.items()
            if s == season and seed <= cutoff
        }
        for week in sorted(season_rows["week"].unique()):
            week_rows = season_rows[season_rows["week"] == week]
            eliminated = set()
            for idx, row in week_rows.iterrows():
                opponent_id = int(row["opponent_espn_team_id"])
                if row["espn_team_id"] in alive and opponent_id in alive:
                    matchups.loc[idx, "game_type"] = "playoff"
                    if row["outcome"] == "L":
                        eliminated.add(row["espn_team_id"])
                else:
                    matchups.loc[idx, "game_type"] = "consolation"
            alive -= eliminated
    return matchups


def load_draft() -> pd.DataFrame:
    draft = _load_concat("*_draft.csv")
    draft = draft.merge(load_mapping(), on=["season", "espn_team_id"], how="left")
    positions_file = PROCESSED_DIR / "player_positions.csv"
    if positions_file.exists():
        positions = pd.read_csv(positions_file)
        draft = draft.merge(positions, on="player_id", how="left")
    else:
        draft["position"] = None
    return draft


def manager_career_standings(
    teams: pd.DataFrame, matchups: pd.DataFrame, game_types: list = None
) -> pd.DataFrame:
    """All-time record per real manager, computed game by game.

    game_types picks which games count toward W/L/T and points, e.g.
    ["regular", "playoff"]. Defaults to regular season + real playoff games
    (no consolation). Seasons and championships always come from the
    season-level data regardless of the filter.
    """
    if game_types is None:
        game_types = ["regular", "playoff"]
    games = matchups[matchups["game_type"].isin(game_types)]

    records = (
        games.groupby("manager")
        .agg(
            wins=("outcome", lambda s: int((s == "W").sum())),
            losses=("outcome", lambda s: int((s == "L").sum())),
            ties=("outcome", lambda s: int((s == "T").sum())),
            points_for=("team_score", "sum"),
            points_against=("opponent_score", "sum"),
        )
        .reset_index()
    )

    seasons_info = (
        teams.groupby("manager")
        .agg(
            seasons=("season", "nunique"),
            first_season=("season", "min"),
            last_season=("season", "max"),
            championships=("is_champion", lambda s: int(s.sum())),
        )
        .reset_index()
    )

    per_manager = seasons_info.merge(records, on="manager", how="left")
    for col in ["wins", "losses", "ties"]:
        per_manager[col] = per_manager[col].fillna(0).astype(int)
    for col in ["points_for", "points_against"]:
        per_manager[col] = per_manager[col].fillna(0.0)

    total = per_manager["wins"] + per_manager["losses"] + per_manager["ties"]
    per_manager["win_pct"] = (
        ((per_manager["wins"] + 0.5 * per_manager["ties"]) / total.where(total > 0))
        .fillna(0)
        .round(3)
    )
    return per_manager.sort_values(
        ["championships", "win_pct"], ascending=False
    ).reset_index(drop=True)


def season_standings(teams: pd.DataFrame, season: int) -> pd.DataFrame:
    """Final standings for one season."""
    one = teams[teams["season"] == season].copy()
    one = one.sort_values("final_standing")
    return one[
        [
            "final_standing",
            "regular_season_standing",
            "logo_url",
            "team_name",
            "manager",
            "wins",
            "losses",
            "ties",
            "points_for",
            "points_against",
        ]
    ].reset_index(drop=True)


def manager_season_history(teams: pd.DataFrame, manager: str) -> pd.DataFrame:
    """One row per season a given manager played, oldest first."""
    one = teams[teams["manager"] == manager].copy()
    one = one.sort_values("season")
    return one[
        [
            "season",
            "final_standing",
            "regular_season_standing",
            "is_champion",
            "logo_url",
            "team_name",
            "wins",
            "losses",
            "ties",
            "points_for",
            "points_against",
        ]
    ].reset_index(drop=True)


def head_to_head(matchups: pd.DataFrame, game_types: list = None) -> pd.DataFrame:
    """Grid of win-loss-tie records: row manager vs column manager.

    game_types picks which games count, e.g. ["regular", "playoff"].
    Defaults to regular season + real playoff games (no consolation).
    """
    if game_types is None:
        game_types = ["regular", "playoff"]
    games = matchups[matchups["game_type"].isin(game_types)]
    managers = sorted(set(games["manager"].dropna()) | set(games["opponent_manager"].dropna()))
    grid = pd.DataFrame(index=managers, columns=managers, dtype=object)
    for row_mgr in managers:
        vs = games[games["manager"] == row_mgr]
        for col_mgr in managers:
            if row_mgr == col_mgr:
                grid.loc[row_mgr, col_mgr] = "-"
                continue
            h2h = vs[vs["opponent_manager"] == col_mgr]
            if h2h.empty:
                grid.loc[row_mgr, col_mgr] = ""
                continue
            w = int((h2h["outcome"] == "W").sum())
            l = int((h2h["outcome"] == "L").sum())
            t = int((h2h["outcome"] == "T").sum())
            grid.loc[row_mgr, col_mgr] = f"{w}-{l}-{t}" if t else f"{w}-{l}"
    return grid


def build_ask_context(teams: pd.DataFrame, matchups: pd.DataFrame, draft: pd.DataFrame) -> str:
    """Condense all league history into one compact text block for the LLM.

    Kept deliberately terse (one line per game/pick) to hold down API token
    costs while still letting the model answer any history question.
    """
    lines = ["# LEAGUE SEASONS (final standings)"]
    lines.append("season|final_standing|manager|team_name|W-L-T|PF|PA")
    for _, r in teams.sort_values(["season", "final_standing"]).iterrows():
        lines.append(
            f"{r.season}|{r.final_standing}|{r.manager}|{r.team_name}|"
            f"{r.wins}-{r.losses}-{r.ties}|{r.points_for:.1f}|{r.points_against:.1f}"
        )

    lines.append("\n# GAMES (one line per game; winner listed first except ties)")
    lines.append("season|week|type|winner|winner_pts|loser|loser_pts (type: R=regular P=playoff C=consolation)")
    type_code = {"regular": "R", "playoff": "P", "consolation": "C"}
    # Each game appears twice (once per team); keep the winner's row, or one
    # side of a tie, so every game is listed exactly once.
    games = matchups[
        (matchups["outcome"] == "W")
        | ((matchups["outcome"] == "T") & (matchups["espn_team_id"] < matchups["opponent_espn_team_id"]))
    ]
    for _, r in games.sort_values(["season", "week"]).iterrows():
        tie_marker = " TIE" if r.outcome == "T" else ""
        lines.append(
            f"{r.season}|{r.week}|{type_code[r.game_type]}|{r.manager}|{r.team_score}|"
            f"{r.opponent_manager}|{r.opponent_score}{tie_marker}"
        )

    lines.append("\n# DRAFT PICKS")
    lines.append("season|round.pick|player|position|manager")
    for _, r in draft.sort_values(["season", "overall_pick"]).iterrows():
        keeper = " (keeper)" if r.is_keeper else ""
        position = r.position if pd.notna(r.position) else "?"
        lines.append(
            f"{r.season}|{r['round']}.{r.pick_in_round}|{r.player_name}|{position}|{r.manager}{keeper}"
        )

    return "\n".join(lines)


def _games_table(matchups: pd.DataFrame) -> pd.DataFrame:
    """One row per game (not per team), matching build_ask_context's GAMES section."""
    type_code = {"regular": "R", "playoff": "P", "consolation": "C"}
    games = matchups[
        (matchups["outcome"] == "W")
        | ((matchups["outcome"] == "T") & (matchups["espn_team_id"] < matchups["opponent_espn_team_id"]))
    ].copy()
    games["game_type_code"] = games["game_type"].map(type_code)
    return games.rename(
        columns={
            "manager": "winner",
            "team_score": "winner_pts",
            "opponent_manager": "loser",
            "opponent_score": "loser_pts",
        }
    )[
        [
            "season",
            "week",
            "game_type_code",
            "winner",
            "winner_pts",
            "loser",
            "loser_pts",
            "outcome",
        ]
    ]


QUERY_DATASETS = {
    "draft_picks": [
        "season",
        "round",
        "pick_in_round",
        "overall_pick",
        "player_name",
        "position",
        "manager",
        "team_name",
        "is_keeper",
    ],
    "games": [
        "season",
        "week",
        "game_type_code",
        "winner",
        "winner_pts",
        "loser",
        "loser_pts",
        "outcome",
    ],
    "standings": [
        "season",
        "manager",
        "team_name",
        "final_standing",
        "regular_season_standing",
        "wins",
        "losses",
        "ties",
        "points_for",
        "points_against",
    ],
}


def _json_safe(obj):
    """Recursively convert numpy/pandas scalar types to plain Python types.

    query_dataset's output gets passed through json.dumps() as an Anthropic
    tool_result, which chokes on numpy.int64/float64/bool_ and NaN - none of
    which are valid JSON on their own.
    """
    if isinstance(obj, dict):
        return {k: _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_json_safe(v) for v in obj]
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating,)):
        return None if np.isnan(obj) else float(obj)
    if isinstance(obj, (np.bool_, bool)):
        return bool(obj)
    if obj is None or isinstance(obj, (str, int, float)):
        return obj
    try:
        if pd.isna(obj):
            return None
    except (TypeError, ValueError):
        pass
    return str(obj)


AGG_FUNCS = {"mean", "sum", "min", "max", "count"}


def query_dataset(
    teams: pd.DataFrame,
    matchups: pd.DataFrame,
    draft: pd.DataFrame,
    dataset: str,
    filters: dict = None,
    group_by: str = None,
    agg_column: str = None,
    agg_func: str = None,
    limit: int = 50,
) -> dict:
    """Exact filtered/grouped/aggregated query for the Ask the League tool.

    Returns a plain, JSON-safe dict. This exists so the LLM never has to
    manually tally or average rows from a giant text context (unreliable at
    this scale - it has visibly misattributed picks between managers when
    asked to count by reading) - filtering and math happen here in real
    pandas code, which is exact by construction.

    filters values may be a scalar (exact match) or a list (matches any of
    the values, e.g. a range of seasons). group_by counts matching rows per
    group by default; pass agg_column + agg_func (mean/sum/min/max/count) to
    aggregate a numeric column per group instead (e.g. average points_for).
    """
    if dataset == "draft_picks":
        df = draft_table(draft)
    elif dataset == "games":
        df = _games_table(matchups)
    elif dataset == "standings":
        df = teams[QUERY_DATASETS["standings"]]
    else:
        return {"error": f"unknown dataset '{dataset}', expected one of {list(QUERY_DATASETS)}"}

    filters = filters or {}
    valid_cols = QUERY_DATASETS[dataset]
    RANGE_OPS = {"$gte", "$lte", "$gt", "$lt", "$in", "$eq"}
    for col, val in filters.items():
        if col not in valid_cols:
            return {"error": f"unknown filter column '{col}' for dataset '{dataset}', expected one of {valid_cols}"}
        if isinstance(val, dict):
            unknown_ops = set(val) - RANGE_OPS
            if unknown_ops:
                return {"error": f"unknown filter operator(s) {sorted(unknown_ops)} for column '{col}', expected one of {sorted(RANGE_OPS)}"}
            for op, threshold in val.items():
                if op == "$gte":
                    df = df[df[col] >= threshold]
                elif op == "$lte":
                    df = df[df[col] <= threshold]
                elif op == "$gt":
                    df = df[df[col] > threshold]
                elif op == "$lt":
                    df = df[df[col] < threshold]
                elif op == "$in":
                    df = df[df[col].isin(threshold)]
                elif op == "$eq":
                    df = df[df[col] == threshold]
        elif isinstance(val, (list, tuple, set)):
            if pd.api.types.is_string_dtype(df[col]):
                lowered = {str(v).lower() for v in val}
                df = df[df[col].astype(str).str.lower().isin(lowered)]
            else:
                df = df[df[col].isin(val)]
        elif pd.api.types.is_string_dtype(df[col]):
            df = df[df[col].astype(str).str.lower() == str(val).lower()]
        else:
            df = df[df[col] == val]

    total = int(len(df))
    if group_by:
        if group_by not in valid_cols:
            return {"error": f"unknown group_by column '{group_by}', expected one of {valid_cols}"}
        if agg_column:
            if agg_column not in valid_cols:
                return {"error": f"unknown agg_column '{agg_column}', expected one of {valid_cols}"}
            func = agg_func or "mean"
            if func not in AGG_FUNCS:
                return {"error": f"unknown agg_func '{func}', expected one of {sorted(AGG_FUNCS)}"}
            grouped = df.groupby(group_by)[agg_column].agg(func).sort_values(ascending=False).round(2)
            return _json_safe(
                {"total_matching_rows": total, f"{func}_{agg_column}_by_{group_by}": grouped.to_dict()}
            )
        counts = df[group_by].value_counts().to_dict()
        return _json_safe({"total_matching_rows": total, f"counts_by_{group_by}": counts})

    rows = df.head(limit).to_dict(orient="records")
    return _json_safe({"total_matching_rows": total, "rows_returned": len(rows), "rows": rows})


def cumulative_wins(matchups: pd.DataFrame, game_types: list = None) -> pd.DataFrame:
    """Career wins accumulated season by season, per manager.

    One row per manager per season they played, with running total wins.
    """
    if game_types is None:
        game_types = ["regular", "playoff"]
    games = matchups[matchups["game_type"].isin(game_types)]
    wins = (
        games[games["outcome"] == "W"]
        .groupby(["manager", "season"])
        .size()
        .rename("wins")
        .reset_index()
    )
    # Include seasons with zero wins so lines don't skip years.
    played = games.groupby(["manager", "season"]).size().rename("games").reset_index()
    wins = played.merge(wins, on=["manager", "season"], how="left").fillna({"wins": 0})
    wins = wins.sort_values(["manager", "season"])
    wins["cumulative_wins"] = wins.groupby("manager")["wins"].cumsum().astype(int)
    return wins[["manager", "season", "cumulative_wins"]]


def season_trophies(teams: pd.DataFrame, matchups: pd.DataFrame) -> pd.DataFrame:
    """One row per season with the three league awards.

    champion             - final_standing 1 (playoff bracket winner)
    regular_season_winner - regular_season_standing 1
    points_leader        - most total points in regular season games only
    best_week            - biggest single-week score of the season (the season's
                           standout weekly high; every week's winner is in
                           weekly_high_winners)

    A season still being played (season_final is False - see load_teams())
    has no champion or regular-season-standing winner yet, so it's left out
    of this table entirely rather than crowning whoever is currently
    leading. Its scores are still real, so it still shows up for a live
    look via the Live tab / Season Browser.
    """
    reg = matchups[matchups["game_type"] == "regular"]
    points = (
        reg.groupby(["season", "manager"])["team_score"].sum().reset_index()
    )

    rows = []
    for season in sorted(teams["season"].unique()):
        one = teams[teams["season"] == season]
        if not bool(one["season_final"].iloc[0]):
            continue
        champ = one[one["final_standing"] == 1].iloc[0]
        reg_winner = one[one["regular_season_standing"] == 1].iloc[0]
        season_pts = points[points["season"] == season]
        leader = season_pts.loc[season_pts["team_score"].idxmax()]
        season_games = reg[reg["season"] == season]
        big_week = season_games.loc[season_games["team_score"].idxmax()]
        rows.append(
            {
                "season": season,
                "champion": champ["manager"],
                "regular_season_winner": reg_winner["manager"],
                "regular_season_record": f"{reg_winner['wins']}-{reg_winner['losses']}"
                + (f"-{reg_winner['ties']}" if reg_winner["ties"] else ""),
                "points_leader": leader["manager"],
                "points": round(leader["team_score"], 1),
                "best_week": big_week["manager"],
                "best_week_score": round(big_week["team_score"], 1),
                "best_week_number": int(big_week["week"]),
            }
        )
    return pd.DataFrame(rows)


def weekly_high_winners(matchups: pd.DataFrame) -> pd.DataFrame:
    """One row per regular season week: who scored the most points that week.

    Every regular season week hands out this award (13 weeks per season
    before the NFL's 18th week, 14 after). If two teams tie for the top
    score in a week, both get a row.
    """
    reg = matchups[matchups["game_type"] == "regular"]
    week_max = reg.groupby(["season", "week"])["team_score"].transform("max")
    winners = reg[reg["team_score"] == week_max]
    winners = winners[["season", "week", "manager", "team_score"]].copy()
    winners = winners.rename(columns={"team_score": "score"})
    winners["score"] = winners["score"].round(1)
    return winners.sort_values(["season", "week"]).reset_index(drop=True)


def trophy_case(trophies: pd.DataFrame, weekly_winners: pd.DataFrame) -> pd.DataFrame:
    """Career trophy counts per manager, sorted by championships."""
    managers = sorted(
        set(trophies["champion"])
        | set(trophies["regular_season_winner"])
        | set(trophies["points_leader"])
        | set(weekly_winners["manager"])
    )
    rows = []
    for manager in managers:
        rows.append(
            {
                "manager": manager,
                "championships": int((trophies["champion"] == manager).sum()),
                "regular_season_titles": int(
                    (trophies["regular_season_winner"] == manager).sum()
                ),
                "points_titles": int((trophies["points_leader"] == manager).sum()),
                "weekly_highs": int((weekly_winners["manager"] == manager).sum()),
            }
        )
    result = pd.DataFrame(rows)
    result["total"] = (
        result["championships"]
        + result["regular_season_titles"]
        + result["points_titles"]
        + result["weekly_highs"]
    )
    return result.sort_values(
        ["championships", "total"], ascending=False
    ).reset_index(drop=True)


def load_transactions() -> pd.DataFrame:
    """One row per player moved (or event), with the acting manager attached.

    Covers 2018+ only - ESPN retains no transaction logs for this league's
    earlier seasons.
    """
    tx = _load_concat("*_transactions.csv")
    # Some 2018 events have a missing acting team id (ESPN's int-min
    # sentinel). The item itself still knows the team: ADDs go to a team,
    # DROPs come from one. Everything goes through nullable Int64 so the
    # float fallback columns never fight the int id column over dtype.
    team = tx["espn_team_id"].astype("Int64")
    fallback = (
        tx["to_team_id"]
        .where(tx["item_type"] == "ADD", tx["from_team_id"])
        .astype("Int64")
    )
    tx["espn_team_id"] = team.mask((team <= 0) | team.isna(), fallback)
    mapping = load_mapping()
    mapping["espn_team_id"] = mapping["espn_team_id"].astype("Int64")
    return tx.merge(mapping, on=["season", "espn_team_id"], how="left")


def faab_bids(transactions: pd.DataFrame) -> pd.DataFrame:
    """Every winning FAAB bid: who paid what for which player."""
    waivers = transactions[
        (transactions["transaction_type"] == "WAIVER")
        & (transactions["status"] == "EXECUTED")
        & (transactions["item_type"] == "ADD")
    ]
    bids = waivers[["season", "week", "date", "manager", "player_name", "bid_amount"]]
    return bids.sort_values("bid_amount", ascending=False).reset_index(drop=True)


# NOTE: a per-manager "trade negotiations" table (proposals sent, declines
# issued) was built and removed: ESPN's mTransactions2 view personalizes
# trade proposal/accept detail to the logged-in account, so with one login
# the counts are complete for that manager and badly undercounted for
# everyone else. Revisit if multiple managers' credentials are collected.


def transaction_log(transactions: pd.DataFrame) -> pd.DataFrame:
    """Every executed roster move as one readable row.

    action is one of:
      Waiver claim       - added off waivers (bid_amount = FAAB paid)
      Free agent pickup  - added as a free agent
      Drop               - dropped to waivers/free agency
    """
    executed = transactions[transactions["status"] == "EXECUTED"]

    adds = executed[
        executed["transaction_type"].isin(["WAIVER", "FREEAGENT"])
        & (executed["item_type"] == "ADD")
    ].copy()
    adds["action"] = adds["transaction_type"].map(
        {"WAIVER": "Waiver claim", "FREEAGENT": "Free agent pickup"}
    )

    drops = executed[
        executed["transaction_type"].isin(["WAIVER", "FREEAGENT", "ROSTER"])
        & (executed["item_type"] == "DROP")
    ].copy()
    drops["action"] = "Drop"
    drops["bid_amount"] = 0  # a bid belongs to the claim, not the drop

    log = pd.concat([adds, drops], ignore_index=True)
    log = log[["season", "week", "date", "manager", "action", "player_name", "bid_amount"]]
    return log.sort_values(
        ["season", "week", "date"], ascending=False
    ).reset_index(drop=True)


def waiver_bids(transactions: pd.DataFrame) -> pd.DataFrame:
    """Every waiver bid ever placed - winners AND losers.

    outcome is one of:
      Won             - claim executed
      Lost            - another team won the player that week
      Failed (rules)  - blocked by roster/budget/acquisition limits
      Withdrawn       - canceled before waivers processed
      Never processed - leftover backup claim that became moot

    ESPN only ever shows a manager the WINNING bid on a waiver claim - losing
    bids are private to the teams that made them. For the season currently
    being played (see season_in_progress()), every non-winning outcome is
    hidden here so this app never hands out a live competitive edge; those
    rows appear once the season is over. Winning bids are shown for every
    season since ESPN already makes those public.
    """
    outcome_map = {
        "EXECUTED": "Won",
        "FAILED_INVALIDPLAYERSOURCE": "Lost",
        "FAILED_MATCHUPACQUISITIONLIMIT": "Failed (rules)",
        "FAILED_ROSTERLIMIT": "Failed (rules)",
        "FAILED_POSITIONLIMIT": "Failed (rules)",
        "FAILED_AUCTIONBUDGETEXCEEDED": "Failed (rules)",
        "FAILED_PLAYERALREADYDROPPED": "Failed (rules)",
        "CANCELED": "Withdrawn",
        "PENDING": "Never processed",
    }
    bids = transactions[
        (transactions["transaction_type"] == "WAIVER")
        & (transactions["item_type"] == "ADD")
    ].drop_duplicates("transaction_id").copy()
    bids["outcome"] = bids["status"].map(outcome_map).fillna(bids["status"])

    live_season = season_in_progress()
    if live_season is not None:
        hide = (bids["season"] == live_season) & (bids["outcome"] != "Won")
        bids = bids[~hide]

    bids = bids[
        ["season", "week", "date", "manager", "player_name", "bid_amount", "outcome"]
    ]
    # Sort so every bid on the same player in the same week sits together,
    # highest bid first - bidding wars read top to bottom.
    return bids.sort_values(
        ["season", "week", "player_name", "bid_amount"],
        ascending=[False, False, True, False],
    ).reset_index(drop=True)


def transaction_activity(transactions: pd.DataFrame) -> pd.DataFrame:
    """Career transaction counts per manager (2018+): adds, drops, FAAB spent."""
    executed = transactions[transactions["status"] == "EXECUTED"]
    adds = executed[
        executed["transaction_type"].isin(["WAIVER", "FREEAGENT"])
        & (executed["item_type"] == "ADD")
    ]
    drops = executed[
        executed["transaction_type"].isin(["WAIVER", "FREEAGENT", "ROSTER"])
        & (executed["item_type"] == "DROP")
    ]
    waiver_adds = adds[adds["transaction_type"] == "WAIVER"]

    result = pd.DataFrame(
        {
            "adds": adds.groupby("manager").size(),
            "drops": drops.groupby("manager").size(),
            "waiver_claims": waiver_adds.groupby("manager").size(),
            "faab_spent": waiver_adds.groupby("manager")["bid_amount"].sum(),
        }
    ).fillna(0).astype(int)
    return (
        result.sort_values("adds", ascending=False)
        .reset_index()
        .rename(columns={"index": "manager"})
    )


def draft_table(draft: pd.DataFrame) -> pd.DataFrame:
    cols = [
        "season",
        "round",
        "pick_in_round",
        "overall_pick",
        "player_name",
        "position",
        "manager",
        "team_name",
        "is_keeper",
    ]
    return draft[cols].sort_values(["season", "overall_pick"]).reset_index(drop=True)


# ---------------------------------------------------------------------------
# Manager-name setup
#
# The mapping file is the one piece of this app that cannot be derived from
# ESPN: it takes someone who knows the league to say which real person was
# behind which ESPN account. These helpers back the in-app setup screen so a
# commissioner can do that from a browser, instead of hand-editing a CSV.
# ---------------------------------------------------------------------------

MAPPING_COLUMNS = ["season", "espn_team_id", "team_name", "owner_names", "owner_ids", "manager"]


def load_mapping_full() -> pd.DataFrame:
    """The whole mapping file, including the ESPN owner columns.

    load_mapping() deliberately returns only what the stats need; the setup
    screen needs owner_names to group rows by ESPN account.
    """
    if not MAPPING_FILE.exists():
        raise FileNotFoundError(
            "manager_mapping.csv not found. Run generate_manager_mapping.py first."
        )
    return pd.read_csv(MAPPING_FILE)


def mapping_is_unconfigured(mapping: pd.DataFrame | None = None) -> bool:
    """True when nobody has named a single manager yet.

    generate_manager_mapping.py seeds every row's manager with the ESPN
    username, so "still equal to the username (or blank) on every row" means
    the league has never been set up.
    """
    if mapping is None:
        mapping = load_mapping_full()
    if mapping.empty:
        return True
    manager = mapping["manager"].fillna("").astype(str).str.strip()
    owner = mapping["owner_names"].fillna("").astype(str).str.strip()
    return bool((manager.eq(owner) | manager.eq("")).all())


def espn_accounts(mapping: pd.DataFrame | None = None) -> pd.DataFrame:
    """One row per distinct ESPN account, with the context needed to name it.

    This is what the setup screen asks about: a league with 12 years of
    history still only has as many accounts as it has had members, so the
    commissioner types a handful of names rather than editing every
    team-season row.
    """
    if mapping is None:
        mapping = load_mapping_full()

    rows = []
    for username, group in mapping.groupby(mapping["owner_names"].fillna("(no ESPN owner)")):
        seasons = sorted(group["season"].unique())
        # The name already on file, if the league has been set up before.
        # Falling back to the username gives a sensible starting value.
        named = [m for m in group["manager"].dropna().unique() if str(m).strip() and m != username]
        current = named[0] if len(named) == 1 else (username if not named else "")
        rows.append(
            {
                "espn_account": username,
                "manager": current,
                "seasons": f"{seasons[0]}-{seasons[-1]}" if len(seasons) > 1 else str(seasons[0]),
                "teams": ", ".join(dict.fromkeys(group["team_name"].dropna().astype(str)))[:120],
                "split": len(named) > 1,
            }
        )
    return pd.DataFrame(rows).sort_values("espn_account").reset_index(drop=True)


def apply_account_names(mapping: pd.DataFrame, names: dict) -> pd.DataFrame:
    """Set the manager for every season an ESPN account played, per `names`.

    Rows that were deliberately set to something else (a team that changed
    hands mid-history, edited in the per-season table) are left alone: those
    are exactly the cases the account-level screen cannot express, so it must
    not stomp them. A row counts as deliberate when its current manager is
    neither the ESPN username nor the account's prevailing name.
    """
    mapping = mapping.copy()
    for username, real_name in names.items():
        real_name = str(real_name).strip()
        if not real_name:
            continue
        rows = mapping["owner_names"].fillna("(no ESPN owner)") == username
        if not rows.any():
            continue

        current = mapping.loc[rows, "manager"].fillna("").astype(str)
        prevailing = current.mode()
        prevailing = prevailing.iloc[0] if len(prevailing) else ""
        replaceable = current.isin({"", username, prevailing, real_name})

        mapping.loc[rows & replaceable.reindex(mapping.index, fill_value=False), "manager"] = real_name
    return mapping


def save_mapping(mapping: pd.DataFrame) -> str:
    """Write the mapping back to disk and return the CSV text.

    The text is returned so callers that also need to persist it off-box
    (Streamlit Cloud wipes the container's filesystem on every redeploy)
    can push the identical bytes without re-reading the file.
    """
    mapping = mapping.reindex(columns=MAPPING_COLUMNS)
    mapping.to_csv(MAPPING_FILE, index=False)
    return MAPPING_FILE.read_text(encoding="utf-8")
