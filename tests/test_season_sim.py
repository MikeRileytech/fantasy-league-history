import unittest
import warnings
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd

import season_sim


def player(name, pos, proj, eligible=None, bye=False, slot="BE"):
    return {"name": name, "pos": pos, "nfl": "ATL", "injury": "ACTIVE", "slot": slot,
            "eligible": eligible or [pos], "proj": proj, "bye": bye}


def history(seasons=3, weeks=14, teams=6, seed=0):
    """Past seasons where team strength persists, so calibration has a signal."""
    rng = np.random.default_rng(seed)
    rows = []
    for s in range(2020, 2020 + seasons):
        level = rng.normal(110, 8, teams)
        for w in range(1, weeks + 1):
            for t in range(teams):
                rows.append({"season": s, "week": w, "espn_team_id": t + 1,
                             "team_score": level[t] + rng.normal(0, 22)})
    return pd.DataFrame(rows)


def league_state(current=None, remaining_weeks=(4, 5)):
    """Four teams, three finished weeks: team 1 is 3-0, team 2 2-1,
    team 3 1-2, team 4 0-3."""
    played = []
    pairs = [(1, 2), (3, 4)], [(1, 3), (2, 4)], [(1, 4), (2, 3)]
    for w, games in enumerate(pairs, 1):
        for a, b in games:
            # 1 beats everyone, 2 beats 3 and 4, 3 beats 4: the lower id wins.
            a_score, b_score = (120.0, 100.0) if a < b else (100.0, 120.0)
            played.append({"week": w, "a": a, "b": b, "a_score": a_score + w, "b_score": b_score - w})
    remaining = [{"week": w, "a": a, "b": b} for w in remaining_weeks for a, b in ((1, 2), (3, 4))]
    return {"season": 2026, "league_name": "Test", "fetched_at": "2026-11-30T20:00:00+00:00", "reg_weeks": 5,
            "current_week": 4, "playoff_teams": 2, "byes": 0, "tie_rule": "TOTAL_POINTS_SCORED",
            "teams": {str(t): {"name": f"Team {t}", "logo": None} for t in range(1, 5)},
            "played": played, "current": current, "remaining": remaining, "espn_proj": {}, "unavailable": {}}


class BracketTest(unittest.TestCase):
    def test_byes_fill_the_bracket_to_a_power_of_two(self):
        self.assertEqual([season_sim.bye_count(n) for n in (1, 2, 4, 6, 8, 10, 12)], [0, 0, 0, 2, 0, 6, 4])


class LineupTest(unittest.TestCase):
    SLOTS = {"QB": 1, "RB": 2, "WR": 2, "TE": 1, "RB/WR/TE": 1, "D/ST": 1, "BE": 6, "IR": 1}

    def test_best_lineup_fills_dedicated_slots_then_flex(self):
        roster = [player("Q", "QB", 20), player("R1", "RB", 15, ["RB", "RB/WR/TE"]),
                  player("R2", "RB", 12, ["RB", "RB/WR/TE"]), player("R3", "RB", 11, ["RB", "RB/WR/TE"]),
                  player("W1", "WR", 14, ["WR", "RB/WR/TE"]), player("W2", "WR", 9, ["WR", "RB/WR/TE"]),
                  player("W3", "WR", 8, ["WR", "RB/WR/TE"]), player("T", "TE", 7, ["TE", "RB/WR/TE"]),
                  player("D", "D/ST", 6)]
        picks = {slot: p["name"] for slot, p in season_sim.best_lineup(roster, self.SLOTS) if slot != "RB"}
        rbs = sorted(p["name"] for slot, p in season_sim.best_lineup(roster, self.SLOTS) if slot == "RB")
        self.assertEqual(rbs, ["R1", "R2"])
        self.assertEqual(picks["RB/WR/TE"], "R3")
        self.assertEqual((picks["QB"], picks["TE"], picks["D/ST"]), ("Q", "T", "D"))

    def test_a_bye_hole_counts_at_the_free_agent_floor(self):
        slots = {"QB": 1, "TE": 1, "D/ST": 1}
        team1 = [player("Q1", "QB", 18), player("T1", "TE", 0, bye=True), player("D1", "D/ST", 5)]
        team2 = [player("Q2", "QB", 16), player("T2", "TE", 9), player("T3", "TE", 6), player("D2", "D/ST", 4),
                 player("D3", "D/ST", 3)]
        totals, floor = season_sim.lineup_projections({1: team1, 2: team2}, slots)
        self.assertEqual(floor["TE"], 6)        # team 2's spare tight end
        self.assertEqual(floor["D/ST"], 3)      # D/ST keeps its own floor; it isn't a flex slot
        self.assertEqual(totals[1], 18 + 6 + 5)
        self.assertEqual(totals[2], 16 + 9 + 4)


class RunTest(unittest.TestCase):
    def test_odds_add_up_and_repeat(self):
        state = league_state()
        res = season_sim.run(state, history(), sims=20_000)
        odds = {t["id"]: t["odds"] for t in res["teams"]}
        for cat, total in (("playoffs", 2), ("first", 1), ("last", 1), ("points", 1)):
            self.assertAlmostEqual(sum(o[cat] for o in odds.values()), total, places=6, msg=cat)
        self.assertGreater(odds[1]["first"], odds[4]["first"])
        again = season_sim.run(state, history(), sims=20_000)
        self.assertEqual([t["odds"] for t in res["teams"]], [t["odds"] for t in again["teams"]])

    def test_records_and_points_carry_through(self):
        res = season_sim.run(league_state(), history(), sims=5_000)
        t1 = next(t for t in res["teams"] if t["id"] == 1)
        self.assertEqual((t1["wins"], t1["losses"]), (3, 0))
        self.assertAlmostEqual(t1["pf"], 121 + 122 + 123)
        self.assertEqual(sum(t1["record_dist"].values()), 1.0)
        self.assertGreater(t1["exp_pf"], t1["pf"])
        self.assertLessEqual(t1["pf_p10"], t1["exp_pf"])
        self.assertLessEqual(t1["exp_pf"], t1["pf_p90"])

    def current_week(self, a_now, a_proj, b_now, b_proj):
        return {"week": 4, "games": [
            {"week": 4, "a": 1, "b": 2, "a_now": a_now, "a_proj": a_proj, "a_pregame": 110.0, "a_left": [],
             "b_now": b_now, "b_proj": b_proj, "b_pregame": 110.0, "b_left": []},
            {"week": 4, "a": 3, "b": 4, "a_now": 0.0, "a_proj": 110.0, "a_pregame": 110.0,
             "a_left": [{"name": "X", "nfl": "ATL", "proj": 110.0}],
             "b_now": 0.0, "b_proj": 105.0, "b_pregame": 105.0, "b_left": [{"name": "Y", "nfl": "ATL", "proj": 105.0}]},
        ]}

    def test_current_week_counts_at_projections(self):
        state = league_state(current=self.current_week(90.0, 90.0, 130.0, 130.0), remaining_weeks=(5,))
        res = season_sim.run(state, history(), sims=5_000, count_current=True)
        t2 = next(t for t in res["teams"] if t["id"] == 2)
        self.assertEqual((t2["wins"], t2["losses"]), (3, 1))      # 2-1 plus a projected win over team 1
        self.assertEqual(res["weeks_left"], [5])

    def test_current_week_simulated_keeps_finished_games_fixed(self):
        # Team 1 vs 2 is over (nobody left to play); 3 vs 4 hasn't started.
        state = league_state(current=self.current_week(90.0, 90.0, 130.0, 130.0), remaining_weeks=(5,))
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            res = season_sim.run(state, history(), sims=5_000, count_current=False)
        week4 = {(g["a"], g["c"]): g for g in res["swing"] if g["week"] == 4}
        self.assertEqual(week4[(1, 2)]["p_a"], 0.0)
        self.assertNotIn("1", week4[(1, 2)])          # a decided game has no swing
        self.assertTrue(0.0 < week4[(3, 4)]["p_a"] < 1.0)

    def test_unplayed_current_week_is_simulated_not_counted(self):
        # Week 4 hasn't started: nobody has points, every starter is still to play.
        cur = {"week": 4, "started": False, "games": [
            {"week": 4, "a": a, "b": b, "a_now": 0.0, "a_proj": 100.0, "a_pregame": 100.0,
             "a_left": [{"name": "X", "nfl": "ATL", "proj": 100.0}], "b_now": 0.0, "b_proj": 100.0,
             "b_pregame": 100.0, "b_left": [{"name": "Y", "nfl": "ATL", "proj": 100.0}]}
            for a, b in ((1, 2), (3, 4))]}
        state = league_state(current=cur, remaining_weeks=(5,))
        # ESPN's best-lineup projection for week 4 is far above the lineups set
        # right now, so it's easy to tell which one the forecast used.
        state["espn_proj"] = {"4": {str(t): 200.0 for t in range(1, 5)}}
        res = season_sim.run(state, history(), sims=5_000)    # the default: simulate
        self.assertFalse(res["current_counted"])
        self.assertFalse(res["current_started"])
        self.assertEqual(res["weeks_left"], [4, 5])
        t1 = next(t for t in res["teams"] if t["id"] == 1)
        self.assertEqual((t1["wins"], t1["losses"]), (3, 0))             # no week 4 result counted
        self.assertTrue(all(t["forecast"]["4"] > 140 for t in res["teams"]))   # best lineup, not the set one
        self.assertIn(4, res["model"]["espn_weeks"])

    def test_a_picked_winner_always_wins(self):
        state = league_state(remaining_weeks=(4, 5))
        base = season_sim.run(state, history(), sims=20_000)
        picked = season_sim.run(state, history(), sims=20_000, picks=((4, 2, 1, 2),))   # 2 over 1, either order
        p = {(g["week"], g["a"], g["c"]): g["p_a"] for g in picked["swing"]}
        p0 = {(g["week"], g["a"], g["c"]): g["p_a"] for g in base["swing"]}
        self.assertEqual(p[(4, 1, 2)], 0.0)                 # team 1 never beats team 2 now
        self.assertEqual(picked["picks"], [[4, 1, 2, 2]])
        # Every other game keeps exactly the draws it had without picks.
        for game in p0:
            if game != (4, 1, 2):
                self.assertEqual(p[game], p0[game], game)
        odds = {t["id"]: t["odds"] for t in picked["teams"]}
        self.assertAlmostEqual(sum(o["playoffs"] for o in odds.values()), 2, places=6)
        base_odds = {t["id"]: t["odds"] for t in base["teams"]}
        self.assertGreater(odds[2]["first"], base_odds[2]["first"])

    def test_picks_feed_the_clinch_math(self):
        state = league_state(remaining_weeks=(4,))
        res = season_sim.run(state, history(), sims=2_000, picks=((4, 1, 2, 2), (4, 3, 4, 4)))
        ex = res["exact"]
        # 1 and 2 finish 3-1, 3 and 4 finish 1-3: the top two are set.
        self.assertTrue(ex["1"]["playoffs"]["clinched"] and ex["2"]["playoffs"]["clinched"])
        self.assertFalse(ex["3"]["playoffs"]["possible"] or ex["4"]["playoffs"]["possible"])

    def test_picks_for_games_not_left_are_ignored(self):
        res = season_sim.run(league_state(remaining_weeks=(4,)), history(), sims=1_000,
                             picks=((2, 1, 3, 3), (4, 1, 2, 9)))   # a finished week, and a team not in the game
        self.assertEqual(res["picks"], [])

    def test_clinch_math(self):
        res = season_sim.run(league_state(remaining_weeks=(4,)), history(), sims=2_000)
        ex = res["exact"]
        self.assertTrue(ex["1"]["playoffs"]["clinched"])          # 3-0 with one game left, top two get in
        self.assertFalse(ex["4"]["playoffs"]["possible"])         # 0-3 can't catch 1 and 2
        self.assertTrue(ex["4"]["last"]["possible"])
        self.assertFalse(ex["1"]["last"]["possible"])

    def test_season_over(self):
        res = season_sim.run(league_state(remaining_weeks=()), history(), sims=100)
        self.assertEqual(res["weeks_left"], [])
        self.assertEqual(next(t for t in res["teams"] if t["id"] == 1)["odds"]["first"], 1.0)


class StateFromLeagueTest(unittest.TestCase):
    """state_from_league() against a fake espn_api League."""

    def setUp(self):
        now = datetime.now(timezone.utc)
        self.done = int((now - timedelta(hours=6)).timestamp() * 1000)
        self.later = int((now + timedelta(hours=2)).timestamp() * 1000)

        teams = {t: SimpleNamespace(team_id=t, team_name=f"Team  {t} ", logo_url=None, schedule=[], scores=[],
                                    outcomes=[]) for t in range(1, 5)}
        weeks = [((1, 2), (3, 4)), ((1, 3), (2, 4)), ((1, 4), (2, 3)), ((1, 2), (3, 4))]
        for w, games in enumerate(weeks, 1):
            for a, b in games:
                teams[a].schedule.append(teams[b])
                teams[b].schedule.append(teams[a])
                decided = w < 3
                teams[a].scores.append(110.0 + w if decided else 0.0)
                teams[b].scores.append(100.0 + w if decided else 0.0)
                teams[a].outcomes.append("W" if decided else "U")
                teams[b].outcomes.append("L" if decided else "U")

        def entry(name, slot_id, slots, team_id, proj, week):
            return {"lineupSlotId": slot_id, "playerPoolEntry": {"player": {
                "id": hash(name) % 10_000, "fullName": name, "eligibleSlots": slots, "proTeamId": team_id,
                "injuryStatus": "ACTIVE", "stats": [{"seasonId": 2026, "scoringPeriodId": week, "statSourceId": 1,
                                                     "statSplitTypeId": 1, "appliedTotal": proj}]}}}

        def roster(t, week):
            # Each team: a QB on NFL team 1 (ATL) and an RB on NFL team 2 (BUF, on bye in week 4).
            return [entry(f"QB{t}", 0, [0, 20], 1, 15.0 + t, week),
                    entry(f"RB{t}", 2, [2, 20], 2, 0.0 if week == 4 else 10.0, week),
                    entry(f"RBB{t}", 20, [2, 20], 3, 5.0, week)]

        def league_get(params, headers=None):
            view = params["view"]
            if "mMatchupScore" in view:
                return {"schedule": [
                    {"matchupPeriodId": 3, "home": {"teamId": 1, "totalPointsLive": 50.0, "totalProjectedPointsLive": 62.0},
                     "away": {"teamId": 4, "totalPointsLive": 70.0, "totalProjectedPointsLive": 70.0}},
                    {"matchupPeriodId": 3, "home": {"teamId": 2, "totalPointsLive": 80.0, "totalProjectedPointsLive": 80.0},
                     "away": {"teamId": 3, "totalPointsLive": 75.0, "totalProjectedPointsLive": 75.0}}]}
            week = params["scoringPeriodId"]
            return {"teams": [{"id": t, "roster": {"entries": roster(t, week)}} for t in teams]}

        def kick(week_ms):
            return {"settings": {"proTeams": [
                {"id": 1, "proGamesByScoringPeriod": {"3": [{"date": self.later}], "4": [{"date": self.later}]}},
                {"id": 2, "proGamesByScoringPeriod": {"3": [{"date": self.done}]}},
                {"id": 3, "proGamesByScoringPeriod": {"3": [{"date": self.done}], "4": [{"date": self.later}]}}]}}

        def lineup_player(name, nfl, proj, points):
            return SimpleNamespace(name=name, position="QB", proTeam=nfl, projected_points=proj, points=points,
                                   slot_position="QB")

        def box_scores(week):
            return [SimpleNamespace(home_team=teams[1], away_team=teams[4],
                                    home_lineup=[lineup_player("QB1", "ATL", 12.0, 0.0)],
                                    away_lineup=[lineup_player("QB4", "BUF", 18.0, 22.0)]),
                    SimpleNamespace(home_team=teams[2], away_team=teams[3],
                                    home_lineup=[lineup_player("QB2", "BUF", 16.0, 20.0)],
                                    away_lineup=[lineup_player("QB3", "CHI", 17.0, 19.0)])]

        self.league = SimpleNamespace(
            year=2026, current_week=3, teams=list(teams.values()),
            settings=SimpleNamespace(reg_season_count=4, playoff_team_count=2, name="Fake League",
                                     position_slot_counts={"QB": 1, "RB": 1, "BE": 2},
                                     playoff_seed_tie_rule="TOTAL_POINTS_SCORED"),
            espn_request=SimpleNamespace(league_get=league_get, get_pro_schedule=lambda: kick(None)),
            box_scores=box_scores)

    def test_reads_finished_current_and_future_weeks(self):
        state = season_sim.state_from_league(self.league)
        self.assertEqual(state["teams"]["1"]["name"], "Team 1")
        self.assertEqual(len(state["played"]), 4)
        self.assertEqual({(g["week"], g["a"], g["b"]) for g in state["played"]},
                         {(1, 1, 2), (1, 3, 4), (2, 1, 3), (2, 2, 4)})
        self.assertTrue(state["current"]["started"])     # BUF and CHI have played
        cur = {g["a"]: g for g in state["current"]["games"]}
        self.assertEqual((cur[1]["a_now"], cur[1]["a_proj"]), (50.0, 62.0))
        self.assertEqual([p["name"] for p in cur[1]["a_left"]], ["QB1"])   # ATL kicks off later
        self.assertEqual(cur[1]["b_left"], [])                              # BUF's game is over
        self.assertEqual(state["remaining"], [{"week": 4, "a": 1, "b": 2}, {"week": 4, "a": 3, "b": 4}])
        # Week 3 lineup: QB + best RB (10). Week 4: the BUF RB is on bye, so the bench RB (5) starts.
        self.assertEqual(state["espn_proj"]["3"]["1"], 16.0 + 10.0)
        self.assertEqual(state["espn_proj"]["4"]["1"], 16.0 + 5.0)
        self.assertEqual(state["byes"], 0)

        res = season_sim.run(state, history(weeks=4, teams=4), sims=2_000, count_current=True)
        self.assertEqual(res["weeks_left"], [4])
        self.assertEqual(res["model"]["espn_weeks"], [4])

    def test_a_week_before_kickoff_has_not_started(self):
        later = {"settings": {"proTeams": [
            {"id": team_id, "proGamesByScoringPeriod": {"3": [{"date": self.later}], "4": [{"date": self.later}]}}
            for team_id in (1, 2, 3)]}}
        self.league.espn_request.get_pro_schedule = lambda: later
        state = season_sim.state_from_league(self.league)
        self.assertFalse(state["current"]["started"])
        self.assertTrue(all(g["a_left"] and g["b_left"] for g in state["current"]["games"]))


if __name__ == "__main__":
    unittest.main()
