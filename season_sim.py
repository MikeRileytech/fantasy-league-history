"""
Rest-of-season simulation: the "Rest of Season Simulation" tab.

Plays out the rest of the in-progress regular season many times from where
it stands now, to estimate each team's chance of finishing with the most
points, as the #1 seed, with a first-round bye, in the playoffs and in last
place, plus each team's projected final record and total points.

Where the numbers come from:
- Finished weeks: ESPN's scores (box-score totals for a finished week ESPN
  hasn't closed out yet, as season_refresh does).
- The current week, by default: ESPN's live projection for every team
  (actual points so far plus ESPN's projection for each starter still to
  play) counts as the final score. The tab can simulate the rest of the
  week instead.
- Later weeks: each team's score is drawn around a forecast that averages
  the league-history model (the league average plus a share of the team's
  season-long edge and of its last-three-weeks edge, with the shares fit on
  this league's past seasons for the same number of weeks left) and ESPN's
  projection for the team's best lineup that week, which is how byes and
  injuries get in. Week-to-week noise and a per-team drift come from the
  same history.

Standings follow the league's settings: ESPN's playoff team count, byes for
the top seeds when the bracket isn't a power of two, and record ties broken
by total points scored.

state_from_league() is the only part that talks to ESPN; run() works on its
plain-dict output, so it can be cached and tested without a network.
"""

import json
from datetime import datetime, timezone

import numpy as np
import pandas as pd

PLAYED = ("W", "L", "T")
DEFAULT_SIMS = 100_000
ESPN_BLEND = 0.5          # weight on ESPN's projection in a week's forecast
ESPN_LOOKAHEAD = 3        # weeks ahead ESPN is asked for projections
EXACT_MAX_GAMES = 18      # clinch math enumerates 2^games outcomes
CATEGORIES = ("points", "first", "bye", "playoffs", "last")
LIVE_STATES = ("upcoming", "live")


# ---------------------------------------------------------------- helpers
def bye_count(playoff_teams: int) -> int:
    """Top seeds that skip round one: the gap to the next power of two
    (6 playoff teams -> 2 byes, 4 or 8 -> none)."""
    if playoff_teams <= 1:
        return 0
    size = 1
    while size < playoff_teams:
        size *= 2
    return size - playoff_teams


def _resid_var(df: pd.DataFrame) -> float:
    """Within-team variance of weekly scores once each week's league-wide
    level is removed (a common shift doesn't change who wins). NaN when the
    data is too thin to say."""
    r = (df["team_score"]
         - df.groupby("espn_team_id")["team_score"].transform("mean")
         - df.groupby("week")["team_score"].transform("mean")
         + df["team_score"].mean())
    dof = len(df) - df["espn_team_id"].nunique() - df["week"].nunique() + 1
    return float((r ** 2).sum() / dof) if dof > 0 else float("nan")


def _dev(df: pd.DataFrame) -> pd.Series:
    v = df.groupby("espn_team_id")["team_score"].mean()
    return v - v.mean()


def calibrate(history: pd.DataFrame, weeks_left: int) -> dict:
    """How much of a team's season-long and last-three-weeks scoring edge
    carried into its next `weeks_left` weeks in past seasons, near the same
    point of the season. history: past regular-season games, one row per
    team per week (season, week, espn_team_id, team_score)."""
    rows, windows, sigmas = [], 0, []
    for _, reg in history.groupby("season"):
        last = int(reg["week"].max())
        sigmas.append(_resid_var(reg))
        for c in range(max(3, last - weeks_left - 2), last - weeks_left + 1):
            early = reg[reg["week"] <= c]
            late = reg[(reg["week"] > c) & (reg["week"] <= c + weeks_left)]
            sd = np.sqrt(_resid_var(early))
            if late.empty or not sd > 0:
                continue
            x, l3 = _dev(early) / sd, _dev(early[early["week"] > c - 3]) / sd
            y = _dev(late) / sd
            common = x.index.intersection(y.index)
            rows += list(zip(x[common], l3[common], y[common]))
            windows += 1
    sigma_hist = float(np.sqrt(np.nanmedian(sigmas))) if sigmas else 25.0
    if len(rows) <= windows + 2:
        return {"b_avg": 0.5, "b_last3": 0.15, "drift_ratio": 0.07, "windows": 0,
                "team_windows": 0, "sigma_hist": sigma_hist, "fallback": True}
    cal = np.array(rows)
    beta, *_ = np.linalg.lstsq(cal[:, :2], cal[:, 2], rcond=None)
    res = cal[:, 2] - cal[:, :2] @ beta
    resid = float((res ** 2).sum() / (len(cal) - windows - 2))
    return {"b_avg": float(beta[0]), "b_last3": float(beta[1]),
            "drift_ratio": max(resid - 1 / weeks_left, 0.0), "windows": windows,
            "team_windows": len(cal), "sigma_hist": sigma_hist, "fallback": False}


def best_lineup(roster: list, slot_counts: dict) -> list:
    """ESPN-projected best legal lineup: [(slot, player or None)]. Fills the
    most restrictive slots first, which is optimal for nested slots
    (QB/RB/WR/TE/D/ST/K, then flex, then superflex). Players in an IR slot
    count when ESPN still projects them."""
    slots = [(s, c) for s, c in slot_counts.items() if s not in ("BE", "IR") and c]
    slots.sort(key=lambda sc: len(sc[0].split("/")) + (3 if sc[0] == "OP" else 0))
    used, picks = set(), []
    for slot, count in slots:
        for _ in range(count):
            options = [(p["proj"], i) for i, p in enumerate(roster) if i not in used and slot in p["eligible"]]
            if not options:
                picks.append((slot, None))
                continue
            _, i = max(options)
            used.add(i)
            picks.append((slot, roster[i]))
    return picks


def lineup_projections(rosters: dict, slot_counts: dict) -> tuple[dict, dict]:
    """Each team's best-lineup projection for one week, plus the free-agent
    floor per slot. A slot whose best option projects below that floor (a
    bye or injury hole) counts at the floor: the 25th percentile of the
    position's projections among rostered players in nobody's best lineup."""
    picks = {t: best_lineup(r, slot_counts) for t, r in rosters.items()}
    started = {(t, p["name"]) for t, ps in picks.items() for _, p in ps if p}
    spare = {}
    for t, roster in rosters.items():
        for p in roster:
            if (t, p["name"]) not in started and p["proj"] > 0:
                spare.setdefault(p["pos"], []).append(p["proj"])
    floor = {pos: sorted(v)[int(0.25 * (len(v) - 1))] for pos, v in spare.items()}
    for slot in slot_counts:
        parts = slot.split("/")
        # Flex slots (not D/ST, whose name just has a slash): the better of
        # a free-agent RB or WR, whichever the slot takes.
        if slot == "OP" or (len(parts) > 1 and set(parts) <= {"QB", "RB", "WR", "TE"}):
            floor[slot] = max([floor.get(p, 0.0) for p in ("RB", "WR") if slot == "OP" or p in parts] + [0.0])
    totals = {t: round(sum(max(p["proj"] if p else 0.0, floor.get(s, 0.0)) for s, p in ps), 2)
              for t, ps in picks.items()}
    return totals, floor


# ---------------------------------------------------------------- ESPN
def _kickoffs(league, weeks) -> dict:
    """{week: {NFL team abbrev: kickoff ms}} - a team missing is on bye."""
    from espn_api.football.constant import PRO_TEAM_MAP
    data = league.espn_request.get_pro_schedule()
    out = {w: {} for w in weeks}
    for team in data.get("settings", {}).get("proTeams", []):
        abbrev = PRO_TEAM_MAP.get(team.get("id"), team.get("abbrev"))
        for wk, slate in (team.get("proGamesByScoringPeriod") or {}).items():
            if str(wk).isdigit() and int(wk) in out and slate:
                out[int(wk)][abbrev] = slate[0]["date"]
    return out


def _game_state(kickoff_ms, now) -> str:
    if kickoff_ms is None:
        return "bye"
    hours = (now - datetime.fromtimestamp(kickoff_ms / 1000, timezone.utc)).total_seconds() / 3600
    return "upcoming" if hours < 0 else "live" if hours < 3.75 else "final"


def state_from_league(league) -> dict:
    """Everything run() needs, from ESPN, as plain JSON-able data."""
    from espn_api.football.constant import POSITION_MAP
    from espn_api.football.player import Player

    import season_refresh

    now = datetime.now(timezone.utc)
    s = league.settings
    reg_weeks, cw = int(s.reg_season_count), int(league.current_week)
    playoff_teams = int(s.playoff_team_count)
    slot_counts = {k: v for k, v in (getattr(s, "position_slot_counts", None) or {}).items() if v}
    state = {
        "season": int(league.year), "league_name": s.name, "fetched_at": now.isoformat(timespec="seconds"),
        "reg_weeks": reg_weeks, "current_week": cw, "playoff_teams": playoff_teams,
        "byes": bye_count(playoff_teams), "tie_rule": getattr(s, "playoff_seed_tie_rule", None),
        "teams": {str(t.team_id): {"name": " ".join(t.team_name.split()), "logo": t.logo_url or None}
                  for t in league.teams},
        "played": [], "current": None, "remaining": [], "espn_proj": {}, "unavailable": {},
    }

    def pairs(w):
        seen = set()
        for t in league.teams:
            opp = t.schedule[w - 1] if w - 1 < len(t.schedule) else None
            if opp is None or opp.team_id == t.team_id or (opp.team_id, t.team_id) in seen:
                continue
            seen.add((t.team_id, opp.team_id))
            yield t, opp

    # Finished weeks.
    for w in range(1, min(cw, reg_weeks + 1)):
        open_week = any(t.outcomes[w - 1] not in PLAYED for t in league.teams if w - 1 < len(t.outcomes))
        box = season_refresh.week_scores(league, w) if open_week else {}
        for a, b in pairs(w):
            a_score = box[a.team_id][0] if a.team_id in box else a.scores[w - 1]
            b_score = box[b.team_id][0] if b.team_id in box else b.scores[w - 1]
            state["played"].append({"week": w, "a": a.team_id, "b": b.team_id,
                                    "a_score": round(float(a_score), 2), "b_score": round(float(b_score), 2)})
    if cw > reg_weeks:
        return state

    ahead = [w for w in range(cw, reg_weeks + 1) if w <= cw + ESPN_LOOKAHEAD]
    kick = _kickoffs(league, ahead)

    # The current week: ESPN's live totals and who's still to play.
    raw = league.espn_request.league_get(
        params={"view": ["mMatchupScore", "mScoreboard"], "scoringPeriodId": cw},
        headers={"x-fantasy-filter": json.dumps({"schedule": {"filterMatchupPeriodIds": {"value": [cw]}}})})
    totals = {}
    for m in raw.get("schedule", []):
        if m.get("matchupPeriodId") != cw:
            continue
        for side in ("home", "away"):
            d = m.get(side) or {}
            if "teamId" in d:
                now_pts = d.get("totalPointsLive", d.get("totalPoints", 0)) or 0
                totals[d["teamId"]] = (float(now_pts), float(d.get("totalProjectedPointsLive", now_pts) or now_pts))
    starters = {}
    for box in league.box_scores(cw):
        for side in ("home", "away"):
            team = getattr(box, f"{side}_team")
            if hasattr(team, "team_id"):
                starters[team.team_id] = [
                    {"name": p.name, "pos": p.position, "nfl": p.proTeam, "proj": round(p.projected_points or 0, 2),
                     "points": round(p.points or 0, 2), "state": _game_state(kick[cw].get(p.proTeam), now)}
                    for p in (getattr(box, f"{side}_lineup") or []) if p.slot_position not in ("BE", "IR")]

    def side(t):
        now_pts, proj = totals.get(t, (0.0, 0.0))
        lineup = starters.get(t, [])
        return {"now": round(now_pts, 2), "proj": round(proj, 2),
                "pregame": round(sum(p["proj"] for p in lineup), 2),
                "left": [{"name": p["name"], "nfl": p["nfl"], "proj": p["proj"]}
                         for p in lineup if p["state"] in LIVE_STATES]}

    games = []
    for a, b in pairs(cw):
        sa, sb = side(a.team_id), side(b.team_id)
        games.append({"week": cw, "a": a.team_id, "b": b.team_id,
                      **{f"a_{k}": v for k, v in sa.items()}, **{f"b_{k}": v for k, v in sb.items()}})
    # Whether any of this week's games has kicked off yet.
    started = any(p["state"] in ("live", "final") for lineup in starters.values() for p in lineup)
    state["current"] = {"week": cw, "games": games, "started": started}

    # Later weeks: the schedule, and ESPN's best-lineup projections.
    for w in range(cw + 1, reg_weeks + 1):
        state["remaining"] += [{"week": w, "a": a.team_id, "b": b.team_id} for a, b in pairs(w)]
    for w in ahead:
        data = league.espn_request.league_get(params={"view": ["mRoster"], "scoringPeriodId": w})
        rosters = {}
        for team in data.get("teams", []):
            rows = []
            for e in (team.get("roster") or {}).get("entries", []):
                pl = Player(e, league.year)
                rows.append({"name": pl.name, "pos": pl.position, "nfl": pl.proTeam, "injury": pl.injuryStatus,
                             "eligible": [x for x in pl.eligibleSlots if x not in ("BE", "IR")],
                             "slot": POSITION_MAP.get(e.get("lineupSlotId"), ""),
                             "proj": round(pl.stats.get(w, {}).get("projected_points", 0) or 0, 2),
                             "bye": pl.proTeam not in kick[w]})
            rosters[team["id"]] = rows
        projections, _ = lineup_projections(rosters, slot_counts)
        state["espn_proj"][str(w)] = {str(t): v for t, v in projections.items()}
        if w > cw:
            # This week's starters who won't play that week.
            state["unavailable"][str(w)] = {
                str(t): [f"{p['name']} ({'bye' if p['bye'] else (p['injury'] or 'no projection').lower()})"
                         for p in rows if p["name"] in {x["name"] for x in starters.get(t, [])}
                         and (p["bye"] or p["proj"] == 0)]
                for t, rows in rosters.items()}
    return state


# ---------------------------------------------------------------- simulation
def run(state: dict, history: pd.DataFrame, count_current: bool = False, sims: int = DEFAULT_SIMS,
        seed: int | None = None, blend: float = ESPN_BLEND, picks=None) -> dict:
    """Simulate the rest of the regular season. history: past seasons'
    regular-season games (season, week, espn_team_id, team_score).

    The current week is simulated from where it stands (points already
    scored stay; only starters still to play are drawn). count_current=True
    instead counts it as final at ESPN's live projections.

    picks: chosen winners, as (week, team, team, winner) tuples. In a picked
    game both teams' scores are drawn again until the pick wins, from a
    separate random stream, so every unpicked game keeps exactly the draws
    it gets without picks and any difference comes from the picks alone."""
    ids = sorted(int(t) for t in state["teams"])
    idx = {t: i for i, t in enumerate(ids)}
    n, P, B = len(ids), int(state["playoff_teams"]), int(state["byes"])
    cur = state.get("current")

    finals = [(g["week"], g["a"], g["b"], g["a_score"], g["b_score"]) for g in state["played"]]
    if cur and count_current:
        finals += [(g["week"], g["a"], g["b"], g["a_proj"], g["b_proj"]) for g in cur["games"]]
    games = sorted((g["week"], min(g["a"], g["b"]), max(g["a"], g["b"])) for g in state["remaining"])
    partial = {}
    if cur and not count_current:
        games = sorted(games + [(g["week"], min(g["a"], g["b"]), max(g["a"], g["b"])) for g in cur["games"]])
        for g in cur["games"]:
            for k in ("a", "b"):
                pre = g[f"{k}_pregame"]
                share = min(max((g[f"{k}_proj"] - g[f"{k}_now"]) / pre, 0.0), 1.0) if pre > 0 else 1.0
                partial[g[k]] = (g[f"{k}_now"], g[f"{k}_proj"] - g[f"{k}_now"], share)
    rows = []
    for w, a, b, sa, sb in finals:
        rows += [(w, a, sa, sb), (w, b, sb, sa)]
    df = pd.DataFrame(rows, columns=["week", "espn_team_id", "team_score", "opponent_score"])
    if df.empty:
        return {"error": "No games have been played yet."}
    last_done = int(df["week"].max())
    weeks_left = sorted({w for w, _, _ in games})
    H = len(weeks_left)
    forced = {}
    for w, a, c, winner in (picks or ()):
        key = (int(w), min(int(a), int(c)), max(int(a), int(c)))
        if key in games and int(winner) in key[1:]:
            forced[key] = int(winner)

    g = df.groupby("espn_team_id")
    result_of = np.sign(df["team_score"] - df["opponent_score"])
    base_w = np.array([((result_of[g.groups[t]] > 0).sum() + 0.5 * (result_of[g.groups[t]] == 0).sum()) if t in g.groups else 0.0
                       for t in ids], float)
    base_l = np.array([(result_of[g.groups[t]] < 0).sum() if t in g.groups else 0 for t in ids], float)
    base_t = np.array([(result_of[g.groups[t]] == 0).sum() if t in g.groups else 0 for t in ids], float)
    base_pf = np.array([df.loc[g.groups[t], "team_score"].sum() if t in g.groups else 0.0 for t in ids], float)
    base_pa = np.array([df.loc[g.groups[t], "opponent_score"].sum() if t in g.groups else 0.0 for t in ids], float)

    # Forecasts.
    cal = calibrate(history, H) if H else {"b_avg": 0.0, "b_last3": 0.0, "drift_ratio": 0.0, "windows": 0,
                                           "team_windows": 0, "sigma_hist": 25.0, "fallback": True}
    sigma2 = _resid_var(df) if df["week"].nunique() >= 3 else float("nan")
    sigma = float(np.sqrt(sigma2)) if sigma2 == sigma2 else cal["sigma_hist"]
    tau = float(np.sqrt(cal["drift_ratio"]) * sigma)
    grand = float(df["team_score"].mean())
    x, l3 = _dev(df), _dev(df[df["week"] > last_done - 3])
    mu_model = np.array([grand + cal["b_avg"] * x.get(t, 0.0) + cal["b_last3"] * l3.get(t, 0.0) for t in ids])
    espn = {int(w): {int(t): float(v) for t, v in d.items()} for w, d in (state.get("espn_proj") or {}).items()}
    mean_w, noise_w, drift_w, espn_weeks = {}, {}, {}, []
    for w in weeks_left:
        proj = espn.get(w, {})
        if all(t in proj for t in ids):
            mean_w[w] = (1 - blend) * mu_model + blend * np.array([proj[t] for t in ids])
            espn_weeks.append(w)
        else:
            mean_w[w] = mu_model.copy()
        noise_w[w] = np.ones(n)
        drift_w[w] = np.ones(n)
    if partial:
        w0 = cur["week"]
        for t, (now_pts, left, share) in partial.items():
            if share >= 0.999 and w0 in espn_weeks:
                # None of its starters has played: forecast it like any later
                # week, from ESPN's best lineup rather than whatever lineup
                # is set right now (which can still hold bye-week players).
                continue
            k = idx[t]
            mean_w[w0][k] = now_pts + (1 - blend) * mu_model[k] * share + blend * left
            noise_w[w0][k] = np.sqrt(share)
            drift_w[w0][k] = share

    # Simulate.
    N = int(sims)
    rng = np.random.default_rng(state["season"] if seed is None else seed)
    drift = tau * rng.standard_normal((N, n))
    wins = np.repeat(base_w[None, :], N, axis=0)
    pf = np.repeat(base_pf[None, :], N, axis=0)
    masks, p_game = {}, {}
    rng_pick = np.random.default_rng((state["season"] if seed is None else seed) + 1)
    for w in weeks_left:
        sc = (mean_w[w] + drift * drift_w[w]) + (sigma * noise_w[w]) * rng.standard_normal((N, n))
        for (gw, a, c), winner in forced.items():
            if gw != w:
                continue
            iw, il = idx[winner], idx[c if winner == a else a]
            scale = sigma * noise_w[w]
            bad = np.nonzero(sc[:, iw] <= sc[:, il])[0]
            for _ in range(1000):
                if not len(bad) or not (scale[iw] or scale[il]):
                    break
                for i in (iw, il):
                    sc[bad, i] = mean_w[w][i] + drift[bad, i] * drift_w[w][i] + scale[i] * rng_pick.standard_normal(len(bad))
                bad = bad[sc[bad, iw] <= sc[bad, il]]
            # A pick that almost never happens (or a game already decided)
            # still has to hold: the picked team edges it.
            sc[bad, iw] = sc[bad, il] + 0.01
        pf += sc
        for gw, a, c in games:
            if gw == w:
                a_won = sc[:, idx[a]] > sc[:, idx[c]]
                wins[:, idx[a]] += a_won
                wins[:, idx[c]] += ~a_won
                masks[(gw, a, c)] = a_won
                p_game[(gw, a, c)] = float(a_won.mean())
    order = np.argsort(-(wins * 1e5 + pf), axis=1)
    seed_of = np.empty_like(order)
    seed_of[np.arange(N)[:, None], order] = np.arange(1, n + 1)
    top_pf = np.argmax(pf, axis=1)
    won_left = wins - base_w[None, :]
    games_left = {t: sum(1 for _, a, c in games if t in (a, c)) for t in ids}

    teams = []
    for t in ids:
        k = idx[t]
        s = seed_of[:, k]
        cats = {"points": top_pf == k, "first": s == 1, "bye": s <= B, "playoffs": s <= P, "last": s == n}
        dist = {j: float((won_left[:, k] == j).mean()) for j in range(games_left[t] + 1)}
        mode_j = max(dist, key=lambda j: (dist[j], j))
        seed_dist = [float((s == i).mean()) for i in range(1, n + 1)]
        teams.append({
            "id": t, "name": state["teams"][str(t)]["name"], "logo": state["teams"][str(t)].get("logo"),
            "wins": float(base_w[k]), "losses": float(base_l[k]), "ties": float(base_t[k]),
            "pf": float(base_pf[k]), "pa": float(base_pa[k]), "games_left": games_left[t],
            "forecast": {str(w): float(mean_w[w][k]) for w in weeks_left},
            "odds": {c: float(v.mean()) for c, v in cats.items()},
            "by_wins_left": {str(j): {"share": dist[j],
                                      **{c: float(v[won_left[:, k] == j].mean()) if dist[j] else 0.0
                                         for c, v in cats.items()}} for j in dist},
            "record_dist": {str(j): dist[j] for j in dist},
            "likely_record": [float(base_w[k] + mode_j), float(base_l[k] + games_left[t] - mode_j), dist[mode_j]],
            "exp_wins": float(wins[:, k].mean()), "exp_pf": float(pf[:, k].mean()),
            "pf_p10": float(np.percentile(pf[:, k], 10)), "pf_p90": float(np.percentile(pf[:, k], 90)),
            "seed_dist": seed_dist, "avg_seed": float(s.mean()),
            "likely_seed": int(np.argmax(seed_dist)) + 1,
        })

    swing = []
    for (w, a, c), a_won in masks.items():
        row = {"week": w, "a": a, "c": c, "p_a": p_game[(w, a, c)]}
        if 0 < p_game[(w, a, c)] < 1:   # a game already decided can't swing anything
            for t, won in ((a, a_won), (c, ~a_won)):
                k = idx[t]
                row[str(t)] = {cat: {"if_win": float(fn(seed_of[won, k]).mean()),
                                     "if_loss": float(fn(seed_of[~won, k]).mean())}
                               for cat, fn in (("playoffs", lambda v: v <= P), ("bye", lambda v: v <= B),
                                               ("first", lambda v: v == 1), ("last", lambda v: v == n))}
        swing.append(row)

    exact = clinch_math(ids, base_w, games, P, B, forced) if len(games) <= EXACT_MAX_GAMES else None
    return {
        "season": state["season"], "league_name": state.get("league_name"), "fetched_at": state.get("fetched_at"),
        "current_week": cur["week"] if cur else None, "current_counted": bool(cur and count_current),
        "current_started": bool(cur.get("started", True)) if cur else None,
        "current_games": cur["games"] if cur else [], "unavailable": state.get("unavailable", {}),
        "last_done": last_done, "weeks_left": weeks_left, "sims": N, "playoff_teams": P, "byes": B,
        "tie_rule": state.get("tie_rule"),
        "model": {**cal, "sigma": sigma, "tau": tau, "grand": grand, "blend": blend, "espn_weeks": espn_weeks},
        "teams": teams, "swing": swing, "exact": exact,
        "picks": [[w, a, c, winner] for (w, a, c), winner in sorted(forced.items())],
    }


def clinch_math(ids, base_w, games, P, B, forced=None) -> dict:
    """What's certain on wins alone, over every way the remaining games can
    go (consistent with any picked winners in `forced`). 'clinched' holds
    even if every points tiebreaker goes against the team; 'possible' needs
    them all to go its way."""
    idx = {t: i for i, t in enumerate(ids)}
    G, n = len(games), len(ids)
    bits = ((np.arange(2 ** G, dtype=np.int64)[:, None] >> np.arange(G)) & 1).astype(bool)
    for gi, game in enumerate(games):
        if forced and game in forced:
            bits = bits[bits[:, gi] == (forced[game] == game[1])]
    W = np.repeat(np.asarray(base_w, float)[None, :], len(bits), axis=0)
    for gi, (_, a, c) in enumerate(games):
        W[:, idx[a]] += bits[:, gi]
        W[:, idx[c]] += ~bits[:, gi]
    out = {}
    for t in ids:
        k = idx[t]
        oth = np.delete(W, k, axis=1)
        ge = (oth >= W[:, [k]]).sum(axis=1)
        gt = (oth > W[:, [k]]).sum(axis=1)
        lt = (oth < W[:, [k]]).sum(axis=1)
        le = (oth <= W[:, [k]]).sum(axis=1)
        mine = np.zeros(len(bits), dtype=int)
        for gi, (_, a, c) in enumerate(games):
            if t == a:
                mine += bits[:, gi]
            elif t == c:
                mine += ~bits[:, gi]
        per = {}
        for j in range(int(mine.max()) + 1 if len(mine) else 1):
            sel = mine == j
            per[str(j)] = {"playoffs_in": bool((ge[sel] <= P - 1).all()), "playoffs_possible": bool((gt[sel] <= P - 1).any()),
                           "bye_in": bool((ge[sel] <= B - 1).all()) if B else False,
                           "bye_possible": bool((gt[sel] <= B - 1).any()) if B else False,
                           "first_possible": bool((gt[sel] == 0).any()),
                           "last_safe": bool((lt[sel] >= 1).all()), "last_possible": bool((lt[sel] == 0).any())}
        out[str(t)] = {
            "playoffs": {"clinched": bool((ge <= P - 1).all()), "possible": bool((gt <= P - 1).any())},
            "bye": {"clinched": bool((ge <= B - 1).all()) if B else False, "possible": bool((gt <= B - 1).any()) if B else False},
            "first": {"clinched": bool((ge == 0).all()), "possible": bool((gt == 0).any())},
            "last": {"clinched": bool((le == 0).all()), "possible": bool((lt == 0).any())},
            "by_wins_left": per,
        }
    return out


# ---------------------------------------------------------------- the tab
HEAT = ("#cde2fb", "#b7d3f6", "#9ec5f4", "#86b6ef", "#6da7ec")   # one-hue ramp, dark text on all five
CAT_LABEL = {"points": "Most points", "first": "#1 seed", "bye": "Bye", "playoffs": "Playoffs", "last": "Last place"}
CAT_WORD = {"points": "points title", "first": "#1 seed", "bye": "bye", "playoffs": "playoffs", "last": "last place"}


def pct_text(p) -> str:
    """A chance as people read it: '>99%', '23%', '<1%', '<0.1%', or '—'
    when it can't happen."""
    if p is None or p != p:
        return "—"
    if p >= 0.995:
        return ">99%"
    if p >= 0.01:
        return f"{int(p * 100 + 0.5)}%"
    return "<1%" if p >= 0.001 else "<0.1%"


def heat_css(v) -> str:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v:
        return ""
    q = int(v * 100 + 0.5)
    step = 0 if q < 10 else 1 if q < 35 else 2 if q < 65 else 3 if q < 90 else 4
    return f"background-color: {HEAT[step]}; color: #0b0b0b"


def _cell_text(v) -> str:
    """Odds-table cell: words ('In', 'Out', '—') as they are, chances as text."""
    return v if isinstance(v, str) else pct_text(v)


def _height(df) -> int:
    """Tall enough to show every row without an inner scrollbar."""
    return 35 * (len(df) + 1) + 3


def _record(w, l, t=0) -> str:
    w = int(w) if float(w).is_integer() else w
    return f"{w}-{int(l)}" + (f"-{int(t)}" if t else "")


def _current_week_note(result) -> str:
    w = result["current_week"]
    if result["current_counted"]:
        return (f"Week {w} counts as final at ESPN's projections: actual points so far plus ESPN's projection "
                "for each starter still to play.")
    if not result.get("current_started", True):
        return f"Week {w} hasn't started, so it's simulated like the weeks after it."
    return f"Week {w} is under way: points already scored count, and the rest of it is simulated."


def _possible(result, t, cat) -> bool:
    ex = result.get("exact")
    return True if cat == "points" or not ex else ex[str(t)][cat]["possible"]


def _status(result, t) -> str:
    ex = (result.get("exact") or {}).get(str(t))
    if not ex:
        return ""
    if ex["first"]["clinched"]:
        return "Clinched #1 seed"
    if result["byes"] and ex["bye"]["clinched"]:
        return "Clinched a bye"
    if ex["playoffs"]["clinched"]:
        return "Clinched playoffs"
    if ex["last"]["clinched"]:
        return "Locked into last"
    if not ex["playoffs"]["possible"]:
        return "Eliminated"
    return ""


def render_caption(result: dict) -> None:
    """The line under the tab's title: what's simulated, and when ESPN's
    data is from."""
    import streamlit as st

    weeks = result.get("weeks_left") or []
    if result.get("error"):
        return
    if not weeks:
        st.info(f"The {result['season']} regular season is over. These are the final standings.")
        return
    when = ""
    if result.get("fetched_at"):
        # Built by hand: strftime's %-d / %-I don't exist on Windows.
        dt = datetime.fromisoformat(result["fetched_at"])
        when = f"{dt:%b} {dt.day}, {dt.hour % 12 or 12}:{dt:%M} {'AM' if dt.hour < 12 else 'PM'} UTC"
    st.caption(
        f"{result['sims']:,} simulations of week{'s' if len(weeks) > 1 else ''} "
        f"{', '.join(map(str, weeks))}. "
        + (_current_week_note(result) + " " if result.get("current_week") in weeks or result["current_counted"] else "")
        + (f"ESPN data from {when}." if when else ""))


def _pick_key(week, a, c) -> str:
    return f"sim_pick_{week}_{a}_{c}"


def pick_controls(result: dict, manager_by_id: dict) -> tuple:
    """The 'pick winners' panel: one control per game still to be decided,
    with each team's chance from the simulation without picks. Returns the
    picks as (week, team, team, winner) tuples."""
    import streamlit as st

    games = [g for g in result.get("swing", []) if 0 < g["p_a"] < 1]
    if not games:
        return ()
    who = {t["id"]: manager_by_id.get(t["id"]) or t["name"] for t in result["teams"]}
    keys = [_pick_key(g["week"], g["a"], g["c"]) for g in games]
    picked = sum(st.session_state.get(k) is not None for k in keys)

    def clear():
        for k in keys:
            st.session_state[k] = None

    # The label and starting state never change, so the panel stays open
    # while someone picks and un-picks (a new label would close it).
    with st.expander("🔮 Pick winners: see how different results change the odds", expanded=False):
        st.caption("Pick the winner of any game left and the rest stay simulated. Everything below updates to "
                   "match, with a table of what your picks change. Click a pick again to undo it.")
        st.button(f"Clear all picks ({picked})" if picked else "Clear all picks", on_click=clear,
                  disabled=not picked, key="sim_pick_clear")
        for w in sorted({g["week"] for g in games}):
            st.markdown(f"**Week {w}**")
            cols = st.columns(2)
            for i, g in enumerate(gw for gw in games if gw["week"] == w):
                with cols[i % 2]:
                    st.segmented_control(
                        f"Week {w}: {who[g['a']]} vs {who[g['c']]}", options=[g["a"], g["c"]],
                        format_func=lambda t, g=g: f"{who[t]} · {pct_text(g['p_a'] if t == g['a'] else 1 - g['p_a'])}",
                        key=_pick_key(g["week"], g["a"], g["c"]), label_visibility="collapsed")
    return tuple((g["week"], g["a"], g["c"], int(st.session_state[k]))
                 for g, k in zip(games, keys) if st.session_state.get(k) is not None)


def render(result: dict, manager_by_id: dict, baseline: dict | None = None, show_caption: bool = True) -> None:
    """Draw the tab from run()'s output. With picks, `baseline` is the
    simulation without them, for the 'What your picks change' table."""
    import streamlit as st

    if result.get("error"):
        st.info(result["error"])
        return
    teams = result["teams"]
    who = {t["id"]: manager_by_id.get(t["id"]) or t["name"] for t in teams}
    cats = [c for c in CATEGORIES if c != "bye" or result["byes"]]
    standing = sorted(teams, key=lambda t: (-t["wins"], -t["pf"]))
    weeks = result["weeks_left"]
    picks = {(w, a, c): winner for w, a, c, winner in result.get("picks", [])}
    if show_caption:
        render_caption(result)

    # What the picks change, against the simulation without them.
    if picks and baseline and not baseline.get("error"):
        st.markdown("#### What your picks change")
        st.caption("Your picks: " + "; ".join(
            f"week {w}, {who[winner]} over {who[c if winner == a else a]}" for (w, a, c), winner in sorted(picks.items()))
            + ". Each chance is shown with the change from no picks, in percentage points.")
        base = {t["id"]: t for t in baseline["teams"]}
        rows, values = [], []
        for t in standing:
            b = base[t["id"]]
            w = int(round(t["exp_wins"]))
            row = {"Manager": who[t["id"]], "Team": t["name"],
                   "Projected record": _record(w, t["wins"] + t["losses"] + t["ties"] + t["games_left"] - w - t["ties"], t["ties"])}
            vals = {}
            for c in cats:
                new, old = t["odds"][c], b["odds"][c]
                if not _possible(result, t["id"], c):
                    row[CAT_LABEL[c]], vals[CAT_LABEL[c]] = "—", float("nan")
                    continue
                change = int(round((new - old) * 100))
                row[CAT_LABEL[c]] = pct_text(new) + (f" ({change:+d})" if change else "")
                vals[CAT_LABEL[c]] = new
            rows.append(row)
            values.append(vals)
        df, num = pd.DataFrame(rows), pd.DataFrame(values)
        odds_cols = [CAT_LABEL[c] for c in cats]
        st.dataframe(df.style.apply(lambda col: [heat_css(v) for v in num[col.name]], subset=odds_cols),
                     hide_index=True, width="stretch", height=_height(df))

    # The current week at ESPN's projections.
    if result["current_counted"] and result["current_games"]:
        st.markdown(f"#### Week {result['current_week']} at ESPN's projections")
        rows = []
        for g in result["current_games"]:
            sides = sorted((("a", g["a"]), ("b", g["b"])), key=lambda kv: -g[f"{kv[0]}_proj"])
            (wk, wt), (lk, lt) = sides
            left = [f"{who[t]}: " + ", ".join(f"{p['name']} {p['proj']:.1f}" for p in g[f"{k}_left"])
                    for k, t in sides if g[f"{k}_left"]]
            rows.append({"Winner": who[wt], "Score": g[f"{wk}_proj"], "Loser": who[lt], "Score ": g[f"{lk}_proj"],
                         "Status": "Final" if not left else "Projected · " + "; ".join(left)})
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch",
                     column_config={"Score": st.column_config.NumberColumn(format="%.2f"),
                                    "Score ": st.column_config.NumberColumn("Score", format="%.2f")})
        st.caption("Actual points so far plus ESPN's projection for every starter still to play.")

    # Projected final standings: average wins rounded, ordered the league's
    # way (record, then points).
    st.markdown("#### Projected final standings")
    rows = []
    for t in teams:
        played = t["wins"] + t["losses"] + t["ties"]
        w = int(round(t["exp_wins"]))
        rows.append({"Manager": who[t["id"]], "Team": t["name"], "Now": _record(t["wins"], t["losses"], t["ties"]),
                     "Projected record": _record(w, played + t["games_left"] - w - t["ties"], t["ties"]),
                     "Chance": t["record_dist"].get(str(int(round(w - t["wins"]))), 0.0), "Avg wins": t["exp_wins"],
                     "Projected points": t["exp_pf"], "Points range": f"{t['pf_p10']:,.0f}–{t['pf_p90']:,.0f}",
                     "Playoffs": t["odds"]["playoffs"], "_w": w})
    rows.sort(key=lambda r: (-r["_w"], -r["Projected points"]))
    df = pd.DataFrame([{"#": i, **{k: v for k, v in r.items() if k != "_w"}} for i, r in enumerate(rows, 1)])
    st.dataframe(
        df.style.format({"Chance": pct_text, "Playoffs": pct_text, "Avg wins": "{:.1f}", "Projected points": "{:,.1f}"})
          .map(heat_css, subset=["Playoffs"]),
        hide_index=True, width="stretch", height=_height(df))
    st.caption("Projected record is each team's average wins across the simulations, rounded; Chance is how often "
               "it finishes with exactly that record. Projected points is the average final total, and the range "
               "covers the middle 80% of simulations. Ordered like the real standings: record, then points.")

    # The odds.
    st.markdown("#### The odds")
    rows = []
    for i, t in enumerate(standing, 1):
        row = {"#": i, "Manager": who[t["id"]], "Team": t["name"], "W-L": _record(t["wins"], t["losses"], t["ties"])}
        for c in cats:
            row[CAT_LABEL[c]] = t["odds"][c] if _possible(result, t["id"], c) else "—"
        row["PF"] = t["pf"]
        row["Status"] = _status(result, t["id"])
        rows.append(row)
    df = pd.DataFrame(rows)
    if not any(df["Status"]):
        df = df.drop(columns="Status")
    odds_cols = [CAT_LABEL[c] for c in cats]
    st.dataframe(df.style.format({**{c: _cell_text for c in odds_cols}, "PF": "{:,.2f}"}).map(heat_css, subset=odds_cols),
                 hide_index=True, width="stretch", height=_height(df))
    st.caption(f"Current standings. Top {result['playoff_teams']} make the playoffs"
               + (f" and the top {result['byes']} get a first-round bye" if result["byes"] else "")
               + ". Teams with the same record are ranked by total points. A dash means it can't happen.")

    if not weeks:
        return

    # What each team needs.
    st.markdown("#### What each team needs")
    pick = st.segmented_control("Odds of", [CAT_LABEL[c] for c in cats], default=CAT_LABEL["playoffs"],
                                key="sim_needs_cat") or CAT_LABEL["playoffs"]
    cat = next(c for c in cats if CAT_LABEL[c] == pick)
    live = [t for t in standing if 0.0005 < t["odds"][cat] < 0.9995]
    rows = []
    for t in live:
        ex = (result.get("exact") or {}).get(str(t["id"]), {}).get("by_wins_left", {})
        n = t["games_left"]
        row = {"Manager": who[t["id"]], "Team": t["name"]}
        for j in range(n, -1, -1):
            e, p = ex.get(str(j), {}), t["by_wins_left"][str(j)][cat]
            if cat in ("playoffs", "bye") and e.get(f"{cat}_in"):
                val = "In"
            elif cat in ("playoffs", "bye") and e and not e.get(f"{cat}_possible", True):
                val = "Out"
            elif cat == "first" and e and not e.get("first_possible", True):
                val = "Out"
            elif cat == "last" and e and (e.get("last_safe") or not e.get("last_possible", True)):
                val = "Safe"
            else:
                val = p
            row[f"Go {j}-{n - j}"] = val
        rows.append(row)
    sure = [who[t["id"]] for t in standing if t["odds"][cat] >= 0.9995]
    gone = [who[t["id"]] for t in standing if t["odds"][cat] <= 0.0005]
    left_out = " ".join(x for x in (
        f"Not shown: {', '.join(sure)} (over 99.9%)." if sure else "",
        f"{'Also not shown' if sure else 'Not shown'}: {', '.join(gone)} (under 0.1%)." if gone else "") if x)
    if rows:
        df = pd.DataFrame(rows)
        cols = [c for c in df.columns if c.startswith("Go ")]
        st.dataframe(df.style.format({c: _cell_text for c in cols}).map(heat_css, subset=cols),
                     hide_index=True, width="stretch", height=_height(df))
        st.caption(f"Chance of the {CAT_WORD[cat]} by each team's record in its remaining games. In, Out and Safe "
                   f"are certain no matter what else happens; percentages come from the simulations. {left_out}")
    else:
        st.caption(f"Nothing left to decide for the {CAT_WORD[cat]}. {left_out}")

    # Remaining schedule.
    st.markdown("#### Remaining schedule")
    games = {}
    for g in result["swing"]:
        games.setdefault(g["a"], []).append((g["week"], g["c"], g["p_a"]))
        games.setdefault(g["c"], []).append((g["week"], g["a"], 1 - g["p_a"]))
    rows = []
    for t in standing:
        row = {"Manager": who[t["id"]], "Team": t["name"]}
        for w, opp, p in sorted(games.get(t["id"], [])):
            winner = picks.get((w, min(t["id"], opp), max(t["id"], opp)))
            row[f"Week {w}"] = (f"vs {who[opp]} · {pct_text(p)}" if winner is None else
                                f"vs {who[opp]} · {'win' if winner == t['id'] else 'loss'} (picked)")
        row["Forecast"] = " / ".join(f"{t['forecast'][str(w)]:.1f}" for w in weeks)
        missing = [f"Wk {w}: " + ", ".join(result["unavailable"][str(w)][str(t["id"])])
                   for w in weeks if result["unavailable"].get(str(w), {}).get(str(t["id"]))]
        row["Missing"] = "; ".join(missing)
        rows.append(row)
    df = pd.DataFrame(rows)
    st.dataframe(df, hide_index=True, width="stretch", height=_height(df))
    st.caption("Each team's chance to win each game, and the points per week the model expects. Missing lists "
               "this week's starters who are on bye or have no ESPN projection that week.")

    # Games to watch.
    st.markdown("#### Games to watch")
    for w in weeks:
        scored = []
        for g in (g for g in result["swing"] if g["week"] == w and str(g["a"]) in g):
            size = max(abs(g[str(t)][c]["if_win"] - g[str(t)][c]["if_loss"])
                       for t in (g["a"], g["c"]) for c in ("playoffs", "bye", "first", "last"))
            scored.append((size, g))
        lines = []
        for size, g in sorted(scored, key=lambda x: -x[0])[:3]:
            if size < 0.05:
                continue
            why = []
            for t in (g["a"], g["c"]):
                for c in ("playoffs", "bye", "first", "last"):
                    s = g[str(t)][c]
                    if abs(s["if_win"] - s["if_loss"]) >= 0.10:
                        why.append(f"{who[t]} {CAT_WORD[c]}: {pct_text(s['if_win'])} with a win, "
                                   f"{pct_text(s['if_loss'])} with a loss")
            lines.append(f"- **{who[g['a']]}** ({pct_text(g['p_a'])}) vs **{who[g['c']]}** "
                         f"({pct_text(1 - g['p_a'])}). " + "; ".join(why) + ".")
        if lines:
            st.markdown(f"**Week {w}**\n" + "\n".join(lines))

    with st.expander("How the simulation works"):
        m = result["model"]
        espn_weeks = ", ".join(map(str, m["espn_weeks"])) or "none"
        st.markdown("\n".join([
            f"- The rest of the regular season is played out {result['sims']:,} times.",
            (f"- {_current_week_note(result)}" if result.get("current_week") in weeks or result["current_counted"]
             else ""),
            f"- Each team's expected score in a week is the average of two forecasts. One is the league-history "
            f"model: the league average plus {int(m['b_avg'] * 100 + 0.5)}% of the team's season-long edge and "
            f"{int(m['b_last3'] * 100 + 0.5)}% of its edge over the last three weeks, the mix that best predicted "
            f"the same stretch of past seasons in this league ({m['windows']} past stretches). The other is ESPN's "
            f"projection for the team's best lineup that week (weeks {espn_weeks}), which is how byes and injuries "
            "get in. Weeks further out use the league-history model alone.",
            f"- Scores swing about {m['sigma']:.0f} points from week to week, and each team's level can drift a little.",
            f"- Top {result['playoff_teams']} make the playoffs"
            + (f", the top {result['byes']} get byes" if result["byes"] else "")
            + ", and teams tied on record are ranked by total points"
            + ("" if result.get("tie_rule") in (None, "TOTAL_POINTS_SCORED")
               else f" (ESPN lists this league's tiebreaker as {result['tie_rule']}, which this doesn't model)") + ".",
            "- Clinched, In, Out and Safe are mathematical certainties, where a team clinches only if it gets in even "
            "after losing every points tiebreaker." if result.get("exact") else
            "- Too many games are left to work out clinching exactly; that starts with three weeks to go.",
            "- It doesn't know about waiver pickups or lineup mistakes, and ESPN's projections change during the week.",
        ]))
