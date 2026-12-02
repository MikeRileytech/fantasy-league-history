import itertools
import math
import unittest

import numpy as np
import pandas as pd

import bye_report


def build_league(seasons=4, n_teams=8, weeks=6, seed=1):
    """A small league with ESPN's six-team bracket. Returns (teams, matchups,
    raw, truth) where truth lists who had a bye, reached the final and won."""
    rng = np.random.default_rng(seed)
    ids = list(range(1, n_teams + 1))
    raw, games, team_rows, truth = [], [], [], []

    def add(s, w, a, b, sa, sb, playoff, game_type):
        out_a = "W" if sa > sb else "L"
        out_b = "W" if sb > sa else "L"
        raw.append(dict(season=s, week=w, is_playoff_week=playoff, espn_team_id=a, opponent_espn_team_id=b,
                        team_score=sa, opponent_score=sb, outcome=out_a))
        raw.append(dict(season=s, week=w, is_playoff_week=playoff, espn_team_id=b, opponent_espn_team_id=a,
                        team_score=sb, opponent_score=sa, outcome=out_b))
        games.append((s, w, a, b, sa, sb, game_type))
        return a if sa > sb else b

    for s in range(2015, 2015 + seasons):
        level = {t: rng.normal(100, 8) for t in ids}

        def score(t):
            return round(level[t] + rng.normal(0, 20), 2) + rng.uniform(0, 0.001)

        wins = {t: 0 for t in ids}
        pf = {t: 0.0 for t in ids}
        for w in range(1, weeks + 1):
            order = rng.permutation(ids)
            for a, b in zip(order[::2], order[1::2]):
                sa, sb = score(a), score(b)
                wins[add(s, w, int(a), int(b), sa, sb, False, "regular")] += 1
                pf[a] += sa
                pf[b] += sb
        standing = sorted(ids, key=lambda t: (-wins[t], -pf[t]))
        slot = {k + 1: t for k, t in enumerate(standing)}
        w1, w2, w3 = weeks + 1, weeks + 2, weeks + 3
        for k in (1, 2):
            sc = score(slot[k])
            raw.append(dict(season=s, week=w1, is_playoff_week=True, espn_team_id=slot[k], opponent_espn_team_id=slot[k],
                            team_score=sc, opponent_score=sc, outcome="U"))
        w36 = add(s, w1, slot[3], slot[6], score(slot[3]), score(slot[6]), True, "playoff")
        w45 = add(s, w1, slot[4], slot[5], score(slot[4]), score(slot[5]), True, "playoff")
        add(s, w1, slot[7], slot[8], score(slot[7]), score(slot[8]), True, "consolation")
        f1 = add(s, w2, slot[1], w45, score(slot[1]), score(w45), True, "playoff")
        f2 = add(s, w2, slot[2], w36, score(slot[2]), score(w36), True, "playoff")
        champ = add(s, w3, f1, f2, score(f1), score(f2), True, "playoff")
        for k, t in slot.items():
            final_place = 1 if t == champ else 2 if t in (f1, f2) else k + 2
            team_rows.append(dict(season=s, espn_team_id=t, manager=f"Manager {t}", wins=wins[t], losses=weeks - wins[t],
                                  ties=0, points_for=pf[t], regular_season_standing=k, final_standing=final_place,
                                  season_final=True))
            if k <= 6:
                truth.append(dict(season=s, team=t, bye=k <= 2, finalist=t in (f1, f2), champion=t == champ))
    raw = pd.DataFrame(raw)
    matchups = raw[raw.espn_team_id != raw.opponent_espn_team_id].copy()
    kind = {(s, w, a, b): g for s, w, a, b, _, _, g in games}
    kind.update({(s, w, b, a): g for (s, w, a, b), g in list(kind.items())})
    matchups["game_type"] = [kind[(r.season, r.week, r.espn_team_id, r.opponent_espn_team_id)] for r in matchups.itertuples()]
    matchups["manager"] = matchups.espn_team_id.map(lambda t: f"Manager {t}")
    return pd.DataFrame(team_rows), matchups, raw, pd.DataFrame(truth)


class StatsTest(unittest.TestCase):
    def test_fisher_matches_reference_values(self):
        # Reference values from scipy.stats.fisher_exact (two-sided).
        self.assertAlmostEqual(bye_report.fisher_exact(14, 10, 10, 38), 0.002975908955056763, places=12)
        self.assertAlmostEqual(bye_report.fisher_exact(7, 17, 5, 43), 0.089345867210562, places=12)
        self.assertAlmostEqual(bye_report.fisher_exact(3, 3, 3, 3), 1.0)

    def test_wilson_interval(self):
        lo, hi = bye_report.wilson(14, 24)
        self.assertAlmostEqual(lo, 0.38834665724338885, places=10)
        self.assertAlmostEqual(hi, 0.7553239749980565, places=10)
        self.assertEqual(bye_report.wilson(0, 10)[0], 0.0)

    def test_poisson_binomial(self):
        ps = [0.2, 0.5, 0.9, 0.35]
        pmf = bye_report.poisson_binomial(ps)
        self.assertAlmostEqual(pmf.sum(), 1.0)
        self.assertAlmostEqual((pmf * np.arange(len(pmf))).sum(), sum(ps))
        # Brute force over all outcomes.
        brute = np.zeros(len(ps) + 1)
        for outcome in itertools.product([0, 1], repeat=len(ps)):
            brute[sum(outcome)] += np.prod([p if o else 1 - p for p, o in zip(ps, outcome)])
        np.testing.assert_allclose(pmf, brute)

    def test_binom_sf(self):
        self.assertAlmostEqual(bye_report.binom_sf(14, 24, 0.5), 0.27062809467315674, places=12)
        self.assertAlmostEqual(bye_report.binom_sf(0, 5, 0.3), 1.0)

    def test_logistic_reproduces_the_sample_odds_ratio(self):
        # One binary predictor: the fitted odds ratio is exactly (a*d)/(b*c).
        x = np.array([1] * 24 + [0] * 48, float)
        y = np.array([1] * 14 + [0] * 10 + [1] * 10 + [0] * 38, float)
        fit = bye_report.logistic(np.column_stack([np.ones(72), x]), y)
        self.assertAlmostEqual(math.exp(fit["coef"][1]), 5.32, places=6)
        self.assertAlmostEqual(fit["p"][1], 0.002189716826939649, places=6)

    def test_logistic_gives_up_on_perfect_separation(self):
        x = np.array([0, 0, 0, 1, 1, 1], float)
        self.assertIsNone(bye_report.logistic(np.column_stack([np.ones(6), x]), x))

    def test_edge_for_inverts_the_win_curve(self):
        b, sigma = 0.5, 22.0
        e = bye_report.edge_for(0.6, b, sigma)
        self.assertAlmostEqual(bye_report.phi(b * e / (sigma * math.sqrt(2))), 0.6, places=6)


class BracketTest(unittest.TestCase):
    def test_equal_teams_give_the_bracket_arithmetic(self):
        final, champ = bye_report.bracket(np.full((6, 6), 0.5))
        np.testing.assert_allclose(final, [0.5, 0.5, 0.25, 0.25, 0.25, 0.25])
        np.testing.assert_allclose(champ, [0.25, 0.25, 0.125, 0.125, 0.125, 0.125])

    def test_probabilities_add_up_for_any_strengths(self):
        rng = np.random.default_rng(3)
        for _ in range(20):
            P = bye_report.win_matrix(rng.normal(0, 10, 6), 22.0)
            for order in (range(6), (5, 4, 3, 2, 1, 0)):
                final, champ = bye_report.bracket(P, order)
                self.assertAlmostEqual(sum(final), 2.0)
                self.assertAlmostEqual(sum(champ), 1.0)

    def test_a_dominant_team_with_a_bye_needs_one_win(self):
        strength = [100, 0, 0, 0, 0, 0]
        final, champ = bye_report.bracket(bye_report.win_matrix(strength, 1.0))
        self.assertAlmostEqual(final[0], 1.0)
        self.assertAlmostEqual(champ[0], 1.0)


class ShareTest(unittest.TestCase):
    def test_share_link_points_at_the_story_tab(self):
        self.assertEqual(bye_report.share_link("https://league.streamlit.app/"), "https://league.streamlit.app/?tab=bye")
        self.assertEqual(bye_report.share_link("https://league.streamlit.app"), "https://league.streamlit.app/?tab=bye")

    def test_share_link_drops_the_cloud_frame_and_the_current_visit(self):
        for url in ("https://league.streamlit.app/~/+/", "https://league.streamlit.app/~/+/?tab=bye&x=1",
                    "https://league.streamlit.app/?embed=true#top"):
            self.assertEqual(bye_report.share_link(url), "https://league.streamlit.app/?tab=bye", url)
        self.assertEqual(bye_report.share_link("http://localhost:8501/"), "http://localhost:8501/?tab=bye")

    def test_no_link_without_a_usable_address(self):
        for url in (None, "", "league.streamlit.app", "javascript:alert(1)"):
            self.assertIsNone(bye_report.share_link(url), url)

    def test_whatsapp_link_carries_headline_and_link(self):
        from urllib.parse import parse_qs, urlparse
        link = "https://league.streamlit.app/?tab=bye"
        wa = urlparse(bye_report.whatsapp_link(link))
        self.assertEqual((wa.scheme, wa.netloc, wa.path), ("https", "wa.me", "/"))
        text = parse_qs(wa.query)["text"][0]
        self.assertEqual(text, f"{bye_report.HEADLINE}\n{link}")


class ComputeTest(unittest.TestCase):
    def setUp(self):
        self.teams, self.matchups, self.raw, self.truth = build_league()
        self.result = bye_report.compute(self.teams, self.matchups, self.raw, {s: 6 for s in self.teams.season.unique()})

    def test_finds_byes_finalists_and_champions(self):
        df = self.result["teams"].set_index(["season", "team"])
        truth = self.truth.set_index(["season", "team"])
        self.assertEqual(len(df), len(truth))
        for col in ("bye", "finalist", "champion"):
            self.assertEqual(df[col].sort_index().tolist(), truth[col].sort_index().tolist(), col)

    def test_headline_counts(self):
        h, t = self.result["head"], self.truth
        self.assertEqual(h["n_bye"], int(t.bye.sum()))
        self.assertEqual(h["bye_final"], int((t.bye & t.finalist).sum()))
        self.assertEqual(h["non_final"], int((~t.bye & t.finalist).sum()))
        self.assertEqual(h["bye_final"] + h["non_final"], 2 * t.season.nunique())
        self.assertAlmostEqual(h["perm_expected"], 2 * 2 / 6 * t.season.nunique())

    def test_model_probabilities_are_consistent(self):
        df = self.result["teams"]
        for _, season in df.groupby("season"):
            self.assertAlmostEqual(season.p_final.sum(), 2.0)
            self.assertAlmostEqual(season.p_champ.sum(), 1.0)
            self.assertAlmostEqual(season.p_final_random.sum(), 2.0)
        self.assertTrue((df.p_final_if_bye > df.p_final_if_wc).all())
        stages = dict((s[0], s[2:]) for s in self.result["decomp"]["stages"])
        self.assertEqual(stages["Bracket only"], (0.5, 0.25))

    def test_unfinished_and_other_formats_are_left_out(self):
        counts = {s: 6 for s in self.teams.season.unique()}
        counts[2015] = 4
        result = bye_report.compute(self.teams, self.matchups, self.raw, counts)
        self.assertNotIn(2015, result["seasons"])
        result = bye_report.compute(self.teams, self.matchups, self.raw, counts, live_season=2016)
        self.assertNotIn(2016, result["seasons"])


if __name__ == "__main__":
    unittest.main()
