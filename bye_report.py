"""
The Bye Effect: the "📰 The Bye Effect" tab, a sports-page feature story on
how much a first-round playoff bye has been worth in this league.

Every number in the story is worked out from the saved seasons when the tab
loads, so it rewrites itself as seasons are added. It needs only numpy and
pandas: the tests it uses (Fisher's exact test, Wilson intervals, an exact
permutation test, Poisson-binomial tails, a small logistic regression) are
short enough to write out here.

How a season is read:
- The bracket is ESPN's six-team format this league has always used: seeds
  #1 and #2 sit out week one, #3 plays #6 and #4 plays #5, #1 meets the 4/5
  winner, #2 meets the 3/6 winner. Seasons with any other playoff size are
  left out (none so far).
- A bye is a playoff team listed against itself in the first playoff week.
- Finalists and the champion come from the last week's winners-bracket game
  (league_data.load_matchups' "playoff" game type).
- Team strength is a team's regular-season points per game above that
  week's league average, shrunk toward zero by how much of that edge
  carried into a new week in past seasons (a leave-one-week-out
  regression). A game is won with probability
  Phi(strength gap / (sigma * sqrt 2)), sigma being the week-to-week noise.

compute() is pure (DataFrames in, a dict out) and tested in
tests/test_bye_report.py; render() draws the tab from its output.
"""

import itertools
import math
from datetime import date
from urllib.parse import quote

import numpy as np
import pandas as pd

GREEN = "#23995a"   # bye teams
GOLD = "#d0901a"    # champions
GREY = "#9aa29e"    # everyone else
SLATE = "#5f6b66"   # a non-bye team that reached the final
LABEL = "#7f8884"   # chart text: readable on light and dark backgrounds
PLAYOFF_TEAMS = 6
BYES = 2
Z95 = 1.959964

# The tab's label, and the ?tab= value that opens the app straight to it.
TAB_LABEL = "📰 The Bye Effect"
TAB_SLUG = "bye"
HEADLINE = "The first-round bye nearly triples your shot at the title game. Here’s why."


# ---------------------------------------------------------------- statistics
def phi(z: float) -> float:
    """Standard normal CDF."""
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def wilson(k: int, n: int) -> tuple[float, float]:
    """95% Wilson score interval for k successes in n tries."""
    if n == 0:
        return (float("nan"), float("nan"))
    p = k / n
    den = 1 + Z95 ** 2 / n
    centre = (p + Z95 ** 2 / (2 * n)) / den
    half = Z95 * math.sqrt(p * (1 - p) / n + Z95 ** 2 / (4 * n * n)) / den
    return (max(0.0, centre - half), min(1.0, centre + half))


def fisher_exact(a: int, b: int, c: int, d: int) -> float:
    """Two-sided Fisher's exact p for the table [[a, b], [c, d]]: the chance,
    with the margins fixed, of a table at least as unlikely as this one."""
    r1, r2, c1, n = a + b, c + d, a + c, a + b + c + d
    total = math.comb(n, c1)

    def pmf(x):
        return math.comb(r1, x) * math.comb(r2, c1 - x) / total

    observed = pmf(a)
    lo, hi = max(0, c1 - r2), min(r1, c1)
    return float(min(1.0, sum(pmf(x) for x in range(lo, hi + 1) if pmf(x) <= observed * (1 + 1e-7))))


def binom_sf(k: int, n: int, p: float) -> float:
    """P(X >= k) for X ~ Binomial(n, p)."""
    return float(sum(math.comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(max(k, 0), n + 1)))


def poisson_binomial(ps) -> np.ndarray:
    """Distribution of the number of successes among independent tries with
    success chances ps: element k is P(exactly k)."""
    pmf = np.array([1.0])
    for p in ps:
        pmf = np.convolve(pmf, [1 - p, p])
    return pmf


def logistic(X: np.ndarray, y: np.ndarray) -> dict | None:
    """Maximum-likelihood logistic regression (Newton-Raphson). Returns
    coefficients with Wald standard errors and two-sided p-values, or None
    when the data can't support a fit (e.g. one variable predicts the
    outcome perfectly, so the estimate runs off to infinity)."""
    beta = np.zeros(X.shape[1])
    try:
        for _ in range(100):
            p = 1 / (1 + np.exp(-(X @ beta)))
            hess = X.T @ (X * (p * (1 - p))[:, None])
            step = np.linalg.solve(hess, X.T @ (y - p))
            beta = beta + step
            if np.max(np.abs(step)) < 1e-10:
                break
        else:
            return None
        p = 1 / (1 + np.exp(-(X @ beta)))
        se = np.sqrt(np.diag(np.linalg.inv(X.T @ (X * (p * (1 - p))[:, None]))))
    except np.linalg.LinAlgError:
        return None
    if not (np.all(np.isfinite(beta)) and np.all(np.isfinite(se))) or np.max(np.abs(beta)) > 15:
        return None
    z = beta / se
    return {"coef": beta, "se": se, "p": np.array([2 * (1 - phi(abs(v))) for v in z])}


# ---------------------------------------------------------------- the bracket
def win_matrix(strength, sigma: float) -> np.ndarray:
    """P[i, j]: chance team i beats team j in one game."""
    s = np.asarray(strength, float)
    out = np.full((len(s), len(s)), 0.5)
    for i, j in itertools.permutations(range(len(s)), 2):
        out[i, j] = phi((s[i] - s[j]) / (sigma * math.sqrt(2)))
    return out


def bracket(P: np.ndarray, order=range(6)) -> tuple[list, list]:
    """Exact chances of reaching the final and of winning it for each of six
    bracket slots. P is the win matrix; order[k] is the team in slot k
    (slot 0 = #1 seed). Returns (reach_final, champion) by slot."""
    t = list(order)

    def p(i, j):
        return P[t[i], t[j]]

    reach_semi = {0: 1.0, 1: 1.0, 3: p(3, 4), 4: p(4, 3), 2: p(2, 5), 5: p(5, 2)}
    semi_opp = {0: [3, 4], 3: [0], 4: [0], 1: [2, 5], 2: [1], 5: [1]}
    final = {}
    for i in range(6):
        if i in (0, 1):
            final[i] = sum(reach_semi[o] * p(i, o) for o in semi_opp[i])
        else:
            final[i] = reach_semi[i] * p(i, semi_opp[i][0])
    top, bottom = (0, 3, 4), (1, 2, 5)
    champ = {}
    for half, other in ((top, bottom), (bottom, top)):
        for i in half:
            champ[i] = final[i] * sum(final[o] * p(i, o) for o in other)
    return [final[i] for i in range(6)], [champ[i] for i in range(6)]


# ---------------------------------------------------------------- strength
def strength_model(regular: pd.DataFrame) -> dict:
    """Fit the strength model on regular-season rows (season, week,
    espn_team_id, team_score). Returns the shrink slope b, the single-game
    noise sigma, variance components and each team-season's edge."""
    df = regular.copy()
    df["rel"] = df["team_score"] - df.groupby(["season", "week"])["team_score"].transform("mean")
    g = df.groupby(["season", "espn_team_id"])["rel"]
    n = g.transform("size")
    df["loo"] = (g.transform("sum") - df["rel"]) / (n - 1)
    x, y = df["loo"].to_numpy(), df["rel"].to_numpy()
    xc = x - x.mean()
    b = float((xc * (y - y.mean())).sum() / (xc ** 2).sum())
    resid = y - (y.mean() + b * xc)
    sigma = float(np.sqrt((resid ** 2).sum() / (len(y) - 2)))
    se_b = float(sigma / np.sqrt((xc ** 2).sum()))
    per = df.groupby(["season", "espn_team_id"])["rel"].agg(["mean", "var", "size"])
    within = float(per["var"].mean())
    tau2 = max(float(per["mean"].var()) - within / float(per["size"].mean()), 0.0)
    edge = per["mean"].rename("edge")
    return {"b": b, "se_b": se_b, "sigma": sigma, "within_sd": math.sqrt(within), "tau": math.sqrt(tau2),
            "icc": tau2 / (tau2 + within), "n": int(len(df)), "edge": edge, "rows": df}


def edge_for(prob: float, b: float, sigma: float) -> float:
    """Season points-per-game edge that makes a team a `prob` favorite."""
    lo, hi = 0.0, 500.0
    for _ in range(80):
        mid = (lo + hi) / 2
        if phi(b * mid / (sigma * math.sqrt(2))) < prob:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


# ---------------------------------------------------------------- compute
def _round_name(offset: int) -> str:
    return {0: "wild card", 1: "semifinal", 2: "final"}.get(offset, "playoff")


def compute(teams: pd.DataFrame, matchups: pd.DataFrame, raw: pd.DataFrame,
            playoff_counts: dict, live_season: int | None = None, sims: int = 20000) -> dict:
    """Everything the story needs.

    teams: league_data.load_teams(); matchups: league_data.load_matchups()
    (with game_type); raw: every saved matchup row, byes included
    (league_data.load_raw_matchups()); playoff_counts: season -> playoff
    teams; live_season: the season in progress, for the bye race."""
    seed_of = teams.set_index(["season", "espn_team_id"])["regular_season_standing"].to_dict()
    mgr_of = teams.set_index(["season", "espn_team_id"])["manager"].to_dict()
    rec_of = {(r.season, r.espn_team_id): (int(r.wins), int(r.losses), int(r.ties)) for r in teams.itertuples()}
    finished = sorted(int(s) for s in teams.loc[teams["season_final"], "season"].unique()
                      if playoff_counts.get(int(s)) == PLAYOFF_TEAMS and s != live_season)

    regular = raw[(~raw["is_playoff_week"].astype(bool)) & raw["outcome"].isin(["W", "L", "T"])
                  & raw["season"].isin(finished)]
    model = strength_model(regular[["season", "week", "espn_team_id", "team_score", "outcome"]])
    b, sigma = model["b"], model["sigma"]
    edge = model["edge"].to_dict()
    mu = {k: b * v for k, v in edge.items()}

    # All-play: each week, the share of the other teams you outscored.
    rr = model["rows"].copy()
    wk = rr.groupby(["season", "week"])["team_score"]
    rr["allplay"] = (wk.rank(method="average") - 1) / (wk.transform("size") - 1)
    ap = rr.groupby(["season", "espn_team_id"]).agg(
        allplay=("allplay", "mean"), games=("rel", "size"), ppg=("team_score", "mean"),
        wins=("outcome", lambda s: float((s == "W").sum() + 0.5 * (s == "T").sum())))
    ap["luck"] = ap["wins"] - ap["allplay"] * ap["games"]
    ap["ap_rank"] = ap.groupby(level="season")["allplay"].rank(ascending=False, method="min")
    ap = ap.to_dict("index")

    team_rows, games, phantom = [], [], []
    used = []
    for s in finished:
        pw = raw[(raw["season"] == s) & raw["is_playoff_week"].astype(bool)]
        if pw.empty:
            continue
        first = int(pw["week"].min())
        wk1 = pw[pw["week"] == first]
        slot = {seed_of[(s, t)]: t for (ss, t) in seed_of if ss == s and seed_of[(ss, t)] <= PLAYOFF_TEAMS}
        byes = {int(t) for t in wk1.loc[wk1["espn_team_id"] == wk1["opponent_espn_team_id"], "espn_team_id"]
                if seed_of.get((s, int(t)), 99) <= PLAYOFF_TEAMS}
        po = matchups[(matchups["season"] == s) & (matchups["game_type"] == "playoff")]
        if len(byes) != BYES or len(slot) != PLAYOFF_TEAMS or po.empty:
            continue
        last = int(po["week"].max())
        final_rows = po[po["week"] == last]
        finalists = {int(t) for t in final_rows["espn_team_id"]}
        champs = {int(t) for t in final_rows.loc[final_rows["outcome"] == "W", "espn_team_id"]}
        if len(finalists) != 2 or len(champs) != 1:
            continue
        used.append(s)
        ids = [slot[k] for k in range(1, PLAYOFF_TEAMS + 1)]
        P = win_matrix([mu[(s, t)] for t in ids], sigma)
        p_final, p_champ = bracket(P)
        # Same six teams, every bracket arrangement: what each would expect
        # in a bye slot vs a wild-card slot.
        in_bye = {k: [] for k in range(6)}
        in_wc = {k: [] for k in range(6)}
        for order in itertools.permutations(range(6)):
            f, c = bracket(P, order)
            for slot_i, team_i in enumerate(order):
                (in_bye if slot_i < BYES else in_wc)[team_i].append((f[slot_i], c[slot_i]))
        scores = wk1.set_index("espn_team_id")["team_score"].to_dict()
        wildcards = ids[BYES:]
        for k, t in enumerate(ids):
            a = ap[(s, t)]
            w, l, tie = rec_of[(s, t)]
            row = dict(
                season=s, team=t, manager=mgr_of[(s, t)], seed=k + 1, bye=t in byes, finalist=t in finalists,
                champion=t in champs, record=f"{w}-{l}" + (f"-{tie}" if tie else ""), ppg=a["ppg"],
                edge=edge[(s, t)], allplay=a["allplay"], win_pct=a["wins"] / a["games"], luck=a["luck"],
                ap_rank=int(a["ap_rank"]), p_final=p_final[k], p_champ=p_champ[k],
                p_final_random=float(np.mean([x[0] for x in in_bye[k] + in_wc[k]])),
                p_final_if_bye=float(np.mean([x[0] for x in in_bye[k]])),
                p_final_if_wc=float(np.mean([x[0] for x in in_wc[k]])),
                p_champ_if_bye=float(np.mean([x[1] for x in in_bye[k]])),
                p_champ_if_wc=float(np.mean([x[1] for x in in_wc[k]])),
            )
            if t in byes:
                mine = scores[t]
                beat = sum(1.0 if mine > scores[o] else 0.5 if mine == scores[o] else 0.0 for o in wildcards)
                row["phantom"] = beat
                row["bye_week_score"] = float(mine)
                # Chance of losing one game to an average wild-card team.
                row["elim_risk"] = float(np.mean([1 - P[k, ids.index(o)] for o in wildcards]))
                phantom.append(row)
            team_rows.append(row)
        wk_mean = raw[raw["season"] == s].groupby("week")["team_score"].mean().to_dict()
        for r in po.itertuples():
            a_, o_ = int(r.espn_team_id), int(r.opponent_espn_team_id)
            if seed_of[(s, a_)] > seed_of[(s, o_)]:
                continue
            games.append(dict(
                season=s, round=_round_name(int(r.week) - first), hi_seed=seed_of[(s, a_)], lo_seed=seed_of[(s, o_)],
                hi=mgr_of[(s, a_)], lo=mgr_of[(s, o_)], hi_score=float(r.team_score), lo_score=float(r.opponent_score),
                hi_won=r.outcome == "W", hi_bye=a_ in byes, lo_bye=o_ in byes,
                gap=ap[(s, a_)]["ppg"] - ap[(s, o_)]["ppg"], p_hi=phi((mu[(s, a_)] - mu[(s, o_)]) / (sigma * math.sqrt(2))),
                hi_resid=float(r.team_score - wk_mean[r.week] - mu[(s, a_)]),
                lo_resid=float(r.opponent_score - wk_mean[r.week] - mu[(s, o_)]),
            ))

    df = pd.DataFrame(team_rows)
    gm = pd.DataFrame(games)
    out = {"seasons": used, "teams": df, "games": gm, "model": {k: v for k, v in model.items() if k not in ("edge", "rows")}}
    if df.empty:
        return out
    n_seasons = len(used)
    by, nb = df[df["bye"]], df[~df["bye"]]

    # Headline 2x2 and the tests on it.
    a, b_, c, d = int(by.finalist.sum()), int((~by.finalist).sum()), int(nb.finalist.sum()), int((~nb.finalist).sum())
    rate_b, rate_n = a / (a + b_), c / (c + d)
    rr_ = rate_b / rate_n if rate_n else float("inf")
    se = math.sqrt(1 / a - 1 / (a + b_) + 1 / c - 1 / (c + d)) if a and c else float("nan")
    ca, cc = int(by.champion.sum()), int(nb.champion.sum())
    finals_with_bye = int(df[df.bye & df.finalist].groupby("season").size().reindex(used, fill_value=0).gt(0).sum())
    bye_vs_bye = int(df[df.bye & df.finalist].groupby("season").size().eq(2).sum())
    # Exact permutation: byes handed to two random playoff teams each season.
    hyp = np.array([math.comb(BYES, k) * math.comb(PLAYOFF_TEAMS - BYES, 2 - k) / math.comb(PLAYOFF_TEAMS, 2)
                    for k in range(3)])
    perm = np.array([1.0])
    for _ in used:
        perm = np.convolve(perm, hyp)
    # Season-cluster bootstrap of the gap in final rates.
    rng = np.random.default_rng(2014)
    per_season = {s: (int((df.season.eq(s) & df.bye & df.finalist).sum()), int((df.season.eq(s) & ~df.bye & df.finalist).sum()))
                  for s in used}
    nb_per = PLAYOFF_TEAMS - BYES
    draws = rng.choice(np.array([per_season[s] for s in used]), size=(5000, n_seasons))
    gaps = draws[:, :, 0].sum(1) / (BYES * n_seasons) - draws[:, :, 1].sum(1) / (nb_per * n_seasons)
    post = rng.beta(1 + a, 1 + b_, 100000) > rng.beta(1 + c, 1 + d, 100000)
    pmf_model = poisson_binomial(by.p_final)
    head = dict(
        n_seasons=n_seasons, first=used[0], last=used[-1], n_bye=a + b_, n_non=c + d,
        bye_final=a, non_final=c, bye_rate=rate_b, non_rate=rate_n, bye_ci=wilson(a, a + b_), non_ci=wilson(c, c + d),
        rr=rr_, rr_ci=(rr_ * math.exp(-Z95 * se), rr_ * math.exp(Z95 * se)), odds_ratio=(a * d) / (b_ * c) if b_ and c else float("inf"),
        fisher_p=fisher_exact(a, b_, c, d), phi=float(np.corrcoef(df.bye, df.finalist)[0, 1]),
        perm_expected=float((perm * np.arange(len(perm))).sum()), perm_p=float(perm[a:].sum()),
        boot_gap=rate_b - rate_n, boot_ci=(float(np.percentile(gaps, 2.5)), float(np.percentile(gaps, 97.5))),
        bayes_p=float(post.mean()),
        bye_champ=ca, non_champ=cc, bye_champ_rate=ca / (a + b_), non_champ_rate=cc / (c + d),
        champ_fisher_p=fisher_exact(ca, a + b_ - ca, cc, c + d - cc),
        champ_phi=float(np.corrcoef(df.bye, df.champion)[0, 1]),
        finals_with_bye=finals_with_bye, bye_vs_bye=bye_vs_bye,
        no_bye_finals=[int(s) for s in used if not ((df.season == s) & df.bye & df.finalist).any()],
        model_bye_finals=float(by.p_final.sum()), model_p=float(pmf_model[a:].sum()),
        struct_p=binom_sf(a, a + b_, 0.5),
    )
    out["head"] = head

    out["decomp"] = dict(
        stages=[("No advantage at all", "Equal teams, byes don't matter", 1 / 3, 1 / 3),
                ("Strength only", "Real teams, random bracket slots", float(by.p_final_random.mean()), float(nb.p_final_random.mean())),
                ("Bracket only", "Equal teams, real bracket", 0.5, 0.25),
                ("Strength + bracket", "The model's expectation", float(by.p_final.mean()), float(nb.p_final.mean())),
                ("What happened", f"{a} of {a + b_} vs {c} of {c + d}", rate_b, rate_n)],
        top2_if_bye=float(by.p_final_if_bye.mean()), top2_if_wc=float(by.p_final_if_wc.mean()),
        top2_champ_if_bye=float(by.p_champ_if_bye.mean()), top2_champ_if_wc=float(by.p_champ_if_wc.mean()),
        value_min=float((df.p_final_if_bye - df.p_final_if_wc).min()), value_max=float((df.p_final_if_bye - df.p_final_if_wc).max()),
        champ_model_bye=float(by.p_champ.mean()), champ_model_non=float(nb.p_champ.mean()),
    )

    seeds = []
    for k in range(1, PLAYOFF_TEAMS + 1):
        sd = df[df.seed == k]
        f, ch = int(sd.finalist.sum()), int(sd.champion.sum())
        seeds.append(dict(seed=k, n=len(sd), finals=f, titles=ch, final_rate=f / len(sd), final_ci=wilson(f, len(sd)),
                          title_rate=ch / len(sd), title_ci=wilson(ch, len(sd)),
                          model_final=float(sd.p_final.mean()), model_title=float(sd.p_champ.mean())))
    out["seeds"] = seeds
    trend = logistic(np.column_stack([np.ones(len(df)), df.seed.to_numpy(float)]), df.finalist.to_numpy(float))
    out["seed_trend"] = dict(odds_per_seed=math.exp(trend["coef"][1]), p=float(trend["p"][1])) if trend else None

    # Round by round, against the model.
    def tally(sub: pd.DataFrame, who_won, p_who) -> dict:
        wins, ps = int(np.sum(who_won)), np.asarray(p_who, float)
        pmf = poisson_binomial(ps)
        exp = float(ps.sum())
        tail = float(pmf[: wins + 1].sum()) if wins < exp else float(pmf[wins:].sum())
        return dict(n=len(sub), wins=wins, losses=len(sub) - wins, expected=exp, p=tail)

    if not gm.empty:
        wc = gm[gm["round"] == "wild card"]
        semi = gm[gm["round"] == "semifinal"]
        fin = gm[gm["round"] == "final"]
        mixed = fin[fin.hi_bye != fin.lo_bye]
        one = fin[fin.hi_seed == 1]
        two = fin[(fin.hi_seed == 2) | (fin.lo_seed == 2)]
        two_won = np.where(two.hi_seed == 2, two.hi_won, ~two.hi_won.astype(bool))
        two_p = np.where(two.hi_seed == 2, two.p_hi, 1 - two.p_hi)
        mixed_bye_won = np.where(mixed.hi_bye, mixed.hi_won, ~mixed.hi_won.astype(bool))
        mixed_bye_p = np.where(mixed.hi_bye, mixed.p_hi, 1 - mixed.p_hi)
        fav_won = np.where(gm.p_hi >= 0.5, gm.hi_won, ~gm.hi_won.astype(bool))
        fav_p = np.maximum(gm.p_hi, 1 - gm.p_hi)
        out["rounds"] = dict(
            wildcard=tally(wc, wc.hi_won, wc.p_hi), semis=tally(semi, semi.hi_won, semi.p_hi),
            final_mixed=tally(mixed, mixed_bye_won, mixed_bye_p), final_one=tally(one, one.hi_won, one.p_hi),
            final_two=tally(two, two_won, two_p), all_higher=tally(gm, gm.hi_won, gm.p_hi),
            favorite=tally(gm, fav_won, fav_p),
            one_seed_games=one.to_dict("records"),
            brier=float(((gm.p_hi - gm.hi_won.astype(float)) ** 2).mean()),
            max_gap=float(gm.gap.abs().max()),
        )
        diff = (semi.hi_resid - semi.lo_resid).to_numpy()
        out["rust"] = dict(bye=float(semi.hi_resid.mean()), wc=float(semi.lo_resid.mean()), diff=float(diff.mean()),
                           t=float(diff.mean() / (diff.std(ddof=1) / math.sqrt(len(diff)))) if len(diff) > 1 else float("nan"))
        # Calibration in bands of the scoring gap.
        bands = []
        for lo_, hi_ in ((0, 5), (5, 10), (10, 20), (20, 999)):
            sub = gm[(gm.gap.abs() >= lo_) & (gm.gap.abs() < hi_)]
            if len(sub):
                won = np.where(sub.p_hi >= 0.5, sub.hi_won, ~sub.hi_won.astype(bool))
                bands.append(dict(lo=lo_, hi=hi_, n=len(sub), won=int(won.sum()),
                                  expected=float(np.maximum(sub.p_hi, 1 - sub.p_hi).sum())))
        out["bands"] = bands

    # Regular-season favorites, from each team's other weeks.
    rows = model["rows"]
    opp = rows[["season", "week", "espn_team_id", "loo"]].rename(columns={"espn_team_id": "opp", "loo": "opp_loo"})
    reg = regular[["season", "week", "espn_team_id", "opponent_espn_team_id", "outcome"]].merge(
        rows[["season", "week", "espn_team_id", "loo"]], on=["season", "week", "espn_team_id"]).merge(
        opp, left_on=["season", "week", "opponent_espn_team_id"], right_on=["season", "week", "opp"])
    reg = reg[(reg.espn_team_id < reg.opponent_espn_team_id) & (reg.loo != reg.opp_loo) & reg.outcome.isin(["W", "L"])]
    reg_fav = np.where(reg.loo > reg.opp_loo, reg.outcome == "W", reg.outcome == "L")
    out["predict"] = dict(
        b=b, se_b=model["se_b"], sigma=sigma, icc=model["icc"], tau=model["tau"], n=model["n"],
        edge_60=edge_for(0.6, b, sigma), edge_70=edge_for(0.7, b, sigma),
        reg_games=int(len(reg)), reg_fav_rate=float(reg_fav.mean()) if len(reg) else float("nan"),
    )

    # Phantom bye-week games and the eliminations the bye spared.
    ph = pd.DataFrame(phantom)
    out["phantom"] = dict(
        won=float(ph.phantom.sum()), pairs=int(len(ph) * (PLAYOFF_TEAMS - BYES)),
        outscored_by_any=int((ph.phantom < PLAYOFF_TEAMS - BYES).sum()), outscored_by_all=int((ph.phantom == 0).sum()),
        swept=int((ph.phantom == PLAYOFF_TEAMS - BYES).sum()), spared=float(ph.elim_risk.sum()), risk=float(ph.elim_risk.mean()),
        bye_allplay=float(by.allplay.mean()), rows=ph,
        finalist_rate=float(ph[ph.finalist].phantom.mean() / (PLAYOFF_TEAMS - BYES)) if ph.finalist.any() else float("nan"),
        other_rate=float(ph[~ph.finalist].phantom.mean() / (PLAYOFF_TEAMS - BYES)) if (~ph.finalist).any() else float("nan"),
    )

    # Luck: byes go by record, and records include schedule luck.
    earned, lucky, denied = by[by.ap_rank <= BYES], by[by.ap_rank > BYES], nb[nb.ap_rank <= BYES]
    out["luck"] = dict(
        bye_edge=float(by.edge.mean()), non_edge=float(nb.edge.mean()), bye_luck=float(by.luck.mean()),
        non_luck=float(nb.luck.mean()), bye_lucky=int((by.luck > 0).sum()),
        earned=(len(earned), int(earned.finalist.sum()), float(earned.p_final.sum())),
        lucky=(len(lucky), int(lucky.finalist.sum()), float(lucky.p_final.sum())),
        denied=(len(denied), int(denied.finalist.sum()), float(denied.p_final.sum())),
    )

    # Regressions: reaching the final, and winning it.
    X = np.column_stack([np.ones(len(df)), df.bye.astype(float), df.edge / 10])
    out["regress"] = dict(final=logistic(X, df.finalist.to_numpy(float)), title=logistic(X, df.champion.to_numpy(float)),
                          bye_only=logistic(X[:, :2], df.finalist.to_numpy(float)))

    # Eras by regular-season length.
    reg_len = raw[~raw["is_playoff_week"].astype(bool)].groupby("season")["week"].max().to_dict()
    eras = []
    for weeks_, grp in df.groupby(df.season.map(reg_len)):
        bb, nn = grp[grp.bye], grp[~grp.bye]
        eras.append(dict(weeks=int(weeks_), first=int(grp.season.min()), last=int(grp.season.max()),
                         bye=(int(bb.finalist.sum()), len(bb)), non=(int(nn.finalist.sum()), len(nn)),
                         bye_title=(int(bb.champion.sum()), len(bb)),
                         p=fisher_exact(int(bb.finalist.sum()), int((~bb.finalist).sum()),
                                        int(nn.finalist.sum()), int((~nn.finalist).sum()))))
    out["eras"] = eras

    # The longest shot to win it all, for the story's opening.
    ch = df[df.champion].sort_values(["seed", "season"], ascending=[False, False])
    if not ch.empty and not gm.empty:
        hero = ch.iloc[0]
        path = gm[(gm.season == hero.season) & ((gm.hi == hero.manager) | (gm.lo == hero.manager))].copy()
        order = {"wild card": 0, "semifinal": 1, "final": 2}
        path = path.sort_values("round", key=lambda s: s.map(order))
        steps = []
        for g in path.itertuples():
            mine_hi = g.hi == hero.manager
            steps.append(dict(round=g.round, opp=g.lo if mine_hi else g.hi, opp_seed=g.lo_seed if mine_hi else g.hi_seed,
                              score=g.hi_score if mine_hi else g.lo_score, opp_score=g.lo_score if mine_hi else g.hi_score))
        out["longshot"] = dict(manager=hero.manager, season=int(hero.season), seed=int(hero.seed), record=hero.record, steps=steps)

    # Manager ledger.
    led = df.groupby("manager").apply(lambda g: pd.Series(dict(
        byes=int(g.bye.sum()), finals_after=int((g.bye & g.finalist).sum()), titles_after=int((g.bye & g.champion).sum()),
        finals_without=int((~g.bye & g.finalist).sum()), titles_without=int((~g.bye & g.champion).sum()))),
        include_groups=False).reset_index()
    out["ledger"] = led[led.byes > 0].sort_values(["byes", "finals_after", "titles_after"], ascending=False)

    out["live"] = live_race(teams, matchups, raw, live_season, head, sims) if live_season else None
    return out


def live_race(teams, matchups, raw, season, head, sims) -> dict | None:
    """The season in progress: bye odds from the league's own simulator
    (season_sim.run, saved scores only), or who has the byes once the
    regular season is over."""
    import season_sim

    rows = raw[raw["season"] == season]
    this = teams[teams["season"] == season]
    if rows.empty or this.empty:
        return None
    names = this.set_index("espn_team_id")["manager"].to_dict()
    reg_rows = rows[~rows["is_playoff_week"].astype(bool)]
    played, remaining, seen = [], [], set()
    for r in reg_rows.itertuples():
        a, o = int(r.espn_team_id), int(r.opponent_espn_team_id)
        if a == o or (r.week, o, a) in seen:
            continue
        seen.add((r.week, a, o))
        if r.outcome in ("W", "L", "T"):
            other = reg_rows[(reg_rows["week"] == r.week) & (reg_rows["espn_team_id"] == o)]["team_score"]
            played.append({"week": int(r.week), "a": a, "b": o, "a_score": float(r.team_score), "b_score": float(other.iloc[0])})
        else:
            remaining.append({"week": int(r.week), "a": a, "b": o})
    if not played:
        return None
    hist_rate = (head["bye_rate"], head["non_rate"], head["bye_champ_rate"], head["non_champ_rate"])
    if not remaining:
        top = this.sort_values("regular_season_standing").head(BYES)
        return {"season": season, "done": True, "byes": list(top["manager"]), "rates": hist_rate}
    state = {"season": int(season), "reg_weeks": int(reg_rows["week"].max()), "current_week": None,
             "playoff_teams": PLAYOFF_TEAMS, "byes": BYES,
             "teams": {str(t): {"name": names.get(t, str(t)), "logo": None} for t in names},
             "played": played, "current": None, "remaining": remaining, "espn_proj": {}, "unavailable": {}}
    history = matchups[(matchups["game_type"] == "regular") & (matchups["season"] < season)][
        ["season", "week", "espn_team_id", "team_score"]]
    res = season_sim.run(state, history, sims=sims, seed=int(season))
    if res.get("error"):
        return None
    table = []
    for t in res["teams"]:
        o = t["odds"]
        rec = f"{int(t['wins'])}-{int(t['losses'])}" + (f"-{int(t['ties'])}" if t["ties"] else "")
        table.append({"manager": names.get(t["id"], t["name"]), "record": rec, "points": t["pf"], "bye": o["bye"],
                      "first": o["first"], "playoffs": o["playoffs"],
                      "final": o["bye"] * hist_rate[0] + (o["playoffs"] - o["bye"]) * hist_rate[1],
                      "title": o["bye"] * hist_rate[2] + (o["playoffs"] - o["bye"]) * hist_rate[3]})
    table.sort(key=lambda r: (-r["bye"], -r["playoffs"]))
    swings = []
    for sw in res["swing"]:
        for tid in (sw["a"], sw["c"]):
            d = sw.get(str(tid))
            if d and d["bye"]["if_win"] - d["bye"]["if_loss"] >= 0.05:
                swings.append({"week": sw["week"], "manager": names.get(tid, str(tid)),
                               "opponent": names.get(sw["c"] if tid == sw["a"] else sw["a"]),
                               "if_win": d["bye"]["if_win"], "if_loss": d["bye"]["if_loss"]})
    swings.sort(key=lambda r: (r["week"], -(r["if_win"] - r["if_loss"])))
    return {"season": season, "done": False, "last_week": res["last_done"], "weeks_left": len(res["weeks_left"]),
            "table": table, "swings": swings, "rates": hist_rate, "sims": res["sims"]}


# ---------------------------------------------------------------- words
def pct(x: float) -> str:
    return f"{round(100 * x)}%"


def pnum(p: float) -> str:
    """A p-value to two significant figures, for tables."""
    return "< 0.001" if p < 0.001 else f"{p:.2g}"


def pval(p: float) -> str:
    """A p-value for prose: 'p = 0.003' or 'p < 0.001'."""
    return "p < 0.001" if p < 0.001 else f"p = {p:.2g}"


def names_list(items: list) -> str:
    items = list(items)
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + (", and " if len(items) > 2 else " and ") + items[-1]


def seed_word(k: int) -> str:
    return f"No. {k}"


WORDS = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
         "seventeen eighteen nineteen twenty").split()


def num(n: int, start: bool = False) -> str:
    """AP style: words for one through nine (and for any number up to
    twenty that starts a sentence), figures otherwise."""
    n = int(n)
    if (0 <= n <= 9) or (start and 0 <= n <= 20):
        w = WORDS[n]
        return w.capitalize() if start else w
    return str(n)


# ---------------------------------------------------------------- sharing
def share_link(app_url: str | None) -> str | None:
    """The direct link to the story: the app's address plus ?tab=bye.

    app_url is the address the app is running at (APP_URL if set, else
    Streamlit's st.context.url). Streamlit Community Cloud runs the app
    inside a frame whose address ends in /~/+/, and any query string or
    #anchor belongs to the current visit, so both are dropped."""
    if not app_url:
        return None
    base = app_url.split("#")[0].split("?")[0].split("/~/+")[0].rstrip("/")
    if not base.startswith(("http://", "https://")):
        return None
    return f"{base}/?tab={TAB_SLUG}"


def whatsapp_link(link: str) -> str:
    """A link that opens WhatsApp with the headline and the story's link
    typed into a new message, ready to pick a chat and send."""
    return "https://wa.me/?text=" + quote(f"{HEADLINE}\n{link}", safe="")


# ---------------------------------------------------------------- render
STYLE = """
<style>
@import url('https://fonts.googleapis.com/css2?family=Barlow+Condensed:wght@600;700&display=swap');
.st-key-bye_article{max-width:780px;margin:0 auto}
.st-key-bye_article p,.st-key-bye_article li{font-size:1.07rem;line-height:1.68}
.ba-kicker{color:#23995a;font-weight:700;font-size:.95rem;margin-top:.5rem}
.ba-head{font-family:'Barlow Condensed','Arial Narrow',sans-serif;font-weight:700;font-size:clamp(2.1rem,4.6vw,3.2rem);line-height:1.04;margin:.25rem 0 .7rem;letter-spacing:-.01em}
.ba-deck{font-size:1.22rem;line-height:1.45;opacity:.82;margin-bottom:1rem}
.ba-byline{display:flex;flex-wrap:wrap;gap:.25rem 1.25rem;font-size:.92rem;opacity:.75;border-top:1px solid rgba(128,128,128,.35);border-bottom:1px solid rgba(128,128,128,.35);padding:.55rem 0;margin:0 0 1.2rem}
.ba-byline b{opacity:1}
.ba-sub{font-family:'Barlow Condensed','Arial Narrow',sans-serif;font-weight:700;font-size:1.85rem;line-height:1.1;margin:2.2rem 0 .4rem}
.ba-pull{font-family:'Barlow Condensed','Arial Narrow',sans-serif;font-weight:600;font-size:1.75rem;line-height:1.18;border-left:5px solid #23995a;padding:.25rem 0 .25rem 1.1rem;margin:1.6rem 0}
.ba-box{border:1px solid rgba(128,128,128,.35);border-top:5px solid #23995a;border-radius:4px;padding:.9rem 1.1rem 1rem;margin:1.2rem 0 1.4rem}
.ba-box h4{margin:0 0 .6rem;font-size:1rem}
.ba-nums{display:grid;grid-template-columns:repeat(auto-fit,minmax(9.5rem,1fr));gap:.9rem 1.2rem}
.ba-nums .n{font-family:'Barlow Condensed','Arial Narrow',sans-serif;font-weight:700;font-size:2.5rem;line-height:1}
.ba-nums .n.g{color:#23995a}
.ba-nums .l{font-size:.9rem;line-height:1.3;opacity:.8;margin-top:.2rem}
.ba-cap{font-size:.86rem;opacity:.72;line-height:1.4;margin:-.3rem 0 1rem}
.st-key-bye_share{margin:-.4rem 0 1.1rem}
.st-key-bye_share [data-testid=stCode]{margin:0}
.ba-end{font-size:.95rem;opacity:.8;border-top:1px solid rgba(128,128,128,.35);padding-top:.8rem;margin-top:2rem}
</style>
"""


def _p(text: str) -> None:
    import streamlit as st
    st.markdown(text)


def _sub(text: str) -> None:
    import streamlit as st
    st.markdown(f"<div class='ba-sub'>{text}</div>", unsafe_allow_html=True)


def _pull(text: str) -> None:
    import streamlit as st
    st.markdown(f"<div class='ba-pull'>{text}</div>", unsafe_allow_html=True)


def _cap(text: str) -> None:
    import streamlit as st
    st.markdown(f"<div class='ba-cap'>{text}</div>", unsafe_allow_html=True)


def board_chart(df: pd.DataFrame):
    import altair as alt

    d = df.copy()
    d["outcome"] = np.where(d.champion, "Won the title", np.where(d.finalist & d.bye, "Lost final (bye)",
                            np.where(d.finalist, "Lost final", "Out earlier")))
    d["name"] = d.manager.map(lambda m: m if len(m.split()) == 1 else f"{m.split()[0]} {m.split()[1][0]}.")
    d["slot"] = d.seed.map(lambda k: f"#{k} (bye)" if k <= BYES else f"#{k}")
    slots = [f"#{k} (bye)" if k <= BYES else f"#{k}" for k in range(1, PLAYOFF_TEAMS + 1)]
    x = alt.X("slot:N", sort=slots, title=None, axis=alt.Axis(orient="top", labelAngle=0, labelFontSize=13, ticks=False, domain=False))
    y = alt.Y("season:O", title=None, axis=alt.Axis(labelFontSize=13, ticks=False, domain=False))
    tip = [alt.Tooltip("season:O", title="Season"), alt.Tooltip("seed:Q", title="Seed"), alt.Tooltip("manager:N", title="Manager"),
           alt.Tooltip("record:N", title="Record"), alt.Tooltip("outcome:N", title="Result"),
           alt.Tooltip("p_final:Q", title="Model chance to reach final", format=".0%")]
    domain = ["Won the title", "Lost final (bye)", "Lost final", "Out earlier"]
    colour = alt.Color("outcome:N", scale=alt.Scale(domain=domain, range=[GOLD, GREEN, SLATE, GREY]),
                       legend=alt.Legend(title=None, orient="bottom", direction="horizontal", columns=2, symbolSize=140, labelFontSize=13))
    band = alt.Chart(pd.DataFrame({"slot": slots[:BYES]})).mark_rect(color=GREEN, opacity=0.12).encode(x=alt.X("slot:N", sort=slots))
    filled = alt.Chart(d[d.outcome != "Out earlier"]).mark_point(filled=True, size=230, opacity=1).encode(
        x=x, y=y, color=colour, tooltip=tip)
    rings = alt.Chart(d[d.champion]).mark_point(filled=False, size=520, strokeWidth=2, color=GOLD).encode(x=x, y=y, tooltip=tip)
    hollow = alt.Chart(d[d.outcome == "Out earlier"]).mark_point(filled=False, size=180, strokeWidth=2).encode(
        x=x, y=y, color=colour, tooltip=tip)
    names = alt.Chart(d).mark_text(dy=17, fontSize=11, color=LABEL).encode(x=x, y=y, text="name:N")
    return (band + hollow + filled + rings + names).properties(height=48 * d.season.nunique() + 30).configure_view(stroke=None)


def seed_chart(seeds: list, kind: str):
    import altair as alt

    rows = []
    for s in seeds:
        rate, ci, model = (s["final_rate"], s["final_ci"], s["model_final"]) if kind == "final" else (s["title_rate"], s["title_ci"], s["model_title"])
        k = s["finals"] if kind == "final" else s["titles"]
        rows.append(dict(label=f"#{s['seed']}" + (" (bye)" if s["seed"] <= BYES else ""), group="Bye" if s["seed"] <= BYES else "No bye",
                         rate=rate, lo=ci[0], hi=ci[1], model=model, count=f"{k} of {s['n']}"))
    d = pd.DataFrame(rows)
    order = list(d.label)
    colour = alt.Color("group:N", scale=alt.Scale(domain=["Bye", "No bye"], range=[GREEN, SLATE]), legend=None)
    base = alt.Chart(d).encode(y=alt.Y("label:N", sort=order, title=None, axis=alt.Axis(labelFontSize=13, ticks=False, domain=False)))
    tip = [alt.Tooltip("label:N", title="Seed"), alt.Tooltip("count:N", title="Count"), alt.Tooltip("rate:Q", title="Rate", format=".0%"),
           alt.Tooltip("lo:Q", title="95% low", format=".0%"), alt.Tooltip("hi:Q", title="95% high", format=".0%"),
           alt.Tooltip("model:Q", title="Model expected", format=".0%")]
    xs = alt.X("lo:Q", scale=alt.Scale(domain=[0, 1]), title=None, axis=alt.Axis(format="%", tickCount=5, grid=True))
    ci = base.mark_rule(strokeWidth=5, opacity=0.35, strokeCap="round").encode(x=xs, x2="hi:Q", color=colour, tooltip=tip)
    model = base.mark_point(shape="diamond", filled=False, size=110, strokeWidth=2, color="#888888").encode(x="model:Q", tooltip=tip)
    dots = base.mark_point(filled=True, size=150, opacity=1).encode(x="rate:Q", color=colour, tooltip=tip)
    return (ci + model + dots).properties(height=210)


def decomp_chart(stages: list):
    import altair as alt

    rows = []
    for name, note, bye, non in stages:
        rows += [dict(stage=name, note=note, group="Bye teams", rate=bye), dict(stage=name, note=note, group="Everyone else", rate=non)]
    d = pd.DataFrame(rows)
    order = [s[0] for s in stages]
    enc = dict(y=alt.Y("stage:N", sort=order, title=None, axis=alt.Axis(labelFontSize=13, ticks=False, domain=False, labelLimit=180)),
               yOffset=alt.YOffset("group:N", sort=["Bye teams", "Everyone else"]))
    bars = alt.Chart(d).mark_bar(height=13, cornerRadiusEnd=3).encode(
        x=alt.X("rate:Q", scale=alt.Scale(domain=[0, 0.75]), title="Chance to reach the final", axis=alt.Axis(format="%", tickCount=4)),
        color=alt.Color("group:N", scale=alt.Scale(domain=["Bye teams", "Everyone else"], range=[GREEN, GREY]),
                        legend=alt.Legend(title=None, orient="top", labelFontSize=13)),
        tooltip=[alt.Tooltip("stage:N", title="Scenario"), alt.Tooltip("note:N", title="Meaning"),
                 alt.Tooltip("group:N", title="Group"), alt.Tooltip("rate:Q", title="Chance", format=".1%")], **enc)
    labels = alt.Chart(d).mark_text(align="left", dx=5, fontSize=12, color=LABEL).encode(
        x="rate:Q", text=alt.Text("rate:Q", format=".0%"), **enc)
    return (bars + labels).properties(height=330)


def curve_chart(gm: pd.DataFrame, b: float, sigma: float, bands: list):
    import altair as alt

    xmax = max(35.0, math.ceil(gm.gap.abs().max() / 5) * 5)
    line = pd.DataFrame({"gap": np.linspace(0, xmax, 71)})
    line["p"] = [phi(b * g / (sigma * math.sqrt(2))) for g in line.gap]
    g = gm.copy()
    g["abs_gap"] = g.gap.abs()
    g["fav_won"] = np.where(g.gap >= 0, g.hi_won, ~g.hi_won.astype(bool))
    g["y"] = np.where(g.fav_won, 1.06, 0.19)
    g["result"] = np.where(g.fav_won, "Favorite won", "Favorite lost")
    g["game"] = g.apply(lambda r: f"{r.season} {r['round']}: #{r.hi_seed} {r.hi} {r.hi_score:.1f}, #{r.lo_seed} {r.lo} {r.lo_score:.1f}", axis=1)
    ys = alt.Y("p:Q", scale=alt.Scale(domain=[0.15, 1.1]), title="Chance the favorite wins",
               axis=alt.Axis(format="%", values=[0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0]))
    xs = alt.X("gap:Q", scale=alt.Scale(domain=[0, xmax]), title="Gap in regular-season points per game")
    curve = alt.Chart(line).mark_line(color=GREEN, strokeWidth=3).encode(x=xs, y=ys)
    half = alt.Chart(pd.DataFrame({"p": [0.5]})).mark_rule(strokeDash=[4, 4], opacity=0.6).encode(y="p:Q")
    ticks = alt.Chart(g).mark_tick(thickness=2, size=16, opacity=0.8).encode(
        x=alt.X("abs_gap:Q"), y=alt.Y("y:Q"),
        color=alt.Color("result:N", scale=alt.Scale(domain=["Favorite won", "Favorite lost"], range=[GREEN, SLATE]),
                        legend=alt.Legend(title=None, orient="top", labelFontSize=13)),
        tooltip=[alt.Tooltip("game:N", title="Game"), alt.Tooltip("abs_gap:Q", title="Gap (pts/game)", format=".1f")])
    bd = pd.DataFrame([dict(mid=(x["lo"] + min(x["hi"], xmax * 0.75)) / 2, rate=x["won"] / x["n"],
                            label=f"{x['won']}/{x['n']}", band=f"{x['lo']}–{x['hi'] if x['hi'] < 999 else '+'} pts") for x in bands])
    squares = alt.Chart(bd).mark_square(size=110, color="#888888").encode(
        x="mid:Q", y="rate:Q", tooltip=[alt.Tooltip("band:N", title="Gap"), alt.Tooltip("label:N", title="Favorite won")])
    sq_text = alt.Chart(bd).mark_text(dy=-13, fontSize=12, color=LABEL).encode(x="mid:Q", y="rate:Q", text="label:N")
    return (half + curve + ticks + squares + sq_text).properties(height=380)


def phantom_chart(ph: pd.DataFrame):
    import altair as alt

    d = ph.sort_values(["phantom", "finalist"], ascending=[True, False]).copy()
    d["k"] = d.phantom.round().astype(int)
    d["idx"] = d.groupby("k").cumcount()
    d["label"] = d.k.map(lambda k: f"{k} of 4")
    d["result"] = np.where(d.finalist, "Reached the final", "Lost in the semifinal")
    d["who"] = d.apply(lambda r: f"{r.season} #{r.seed} {r.manager}: {r.bye_week_score:.1f} in the bye week", axis=1)
    x = alt.X("label:N", sort=[f"{k} of 4" for k in range(5)], title="Wild-card teams outscored in the bye week",
              axis=alt.Axis(labelAngle=0, labelFontSize=13))
    y = alt.Y("idx:Q", title=None, axis=None, scale=alt.Scale(domain=[-0.6, max(6, d.idx.max() + 0.6)]))
    tip = [alt.Tooltip("who:N", title="Team"), alt.Tooltip("result:N", title="Then")]
    colour = alt.Color("result:N", scale=alt.Scale(domain=["Reached the final", "Lost in the semifinal"], range=[GREEN, GREY]),
                       legend=alt.Legend(title=None, orient="top", labelFontSize=13))
    filled = alt.Chart(d[d.finalist]).mark_point(filled=True, size=300, opacity=1).encode(x=x, y=y, color=colour, tooltip=tip)
    hollow = alt.Chart(d[~d.finalist]).mark_point(filled=False, size=260, strokeWidth=2.5).encode(x=x, y=y, color=colour, tooltip=tip)
    return (filled + hollow).properties(height=260)


def luck_chart(df: pd.DataFrame):
    import altair as alt

    d = df.copy()
    d["group"] = np.where(d.bye, "Bye team", "No bye")
    d["who"] = d.apply(lambda r: f"{r.season} #{r.seed} {r.manager}" + (" (champion)" if r.champion else ""), axis=1)
    xs = alt.X("allplay:Q", scale=alt.Scale(domain=[0.3, 0.9]), title="All-play win % (scoring only)", axis=alt.Axis(format="%"))
    ys = alt.Y("win_pct:Q", scale=alt.Scale(domain=[0.35, 1.0]), title="Actual win %", axis=alt.Axis(format="%"))
    diag = alt.Chart(pd.DataFrame({"allplay": [0.35, 0.9], "win_pct": [0.35, 0.9]})).mark_line(strokeDash=[5, 5], opacity=0.6, color="#888888").encode(x=xs, y=ys)
    pts = alt.Chart(d).mark_circle(size=95, opacity=0.95).encode(
        x=xs, y=ys,
        color=alt.Color("group:N", scale=alt.Scale(domain=["Bye team", "No bye"], range=[GREEN, GREY]),
                        legend=alt.Legend(title=None, orient="top", labelFontSize=13)),
        tooltip=[alt.Tooltip("who:N", title="Team"), alt.Tooltip("record:N", title="Record"),
                 alt.Tooltip("win_pct:Q", title="Actual", format=".0%"), alt.Tooltip("allplay:Q", title="All-play", format=".0%"),
                 alt.Tooltip("luck:Q", title="Wins above scoring", format="+.1f")])
    champs = alt.Chart(d[d.champion]).mark_point(filled=False, size=240, strokeWidth=2.5, color=GOLD).encode(x=xs, y=ys)
    note = alt.Chart(pd.DataFrame({"allplay": [0.32], "win_pct": [0.95], "t": ["Above the line: won more than their scoring earned"]})).mark_text(
        align="left", fontSize=12, color=LABEL).encode(x=xs, y=ys, text="t:N")
    return (diag + pts + champs + note).properties(height=400)


def render(r: dict, today: date | None = None, app_url: str | None = None) -> None:
    """Draw the story from compute()'s output. app_url is the app's own
    address, for the share bar's direct link (left out when unknown)."""
    import streamlit as st
    import altair as alt

    st.markdown(STYLE, unsafe_allow_html=True)
    if "head" not in r:
        st.info("The story needs at least one finished season with a six-team playoff.")
        return
    h, dc, pr = r["head"], r["decomp"], r["predict"]
    df, gm = r["teams"], r["games"]
    rd = r.get("rounds", {})
    today = today or date.today()
    span = f"{h['first']}–{h['last']}"

    with st.container(key="bye_article"):
        st.markdown(
            f"<div class='ba-kicker'>Playoff analytics</div>"
            f"<div class='ba-head'>{HEADLINE}</div>"
            f"<div class='ba-deck'>{num(h['n_seasons'], True)} seasons of league history say the top two seeds reach the championship "
            f"at {h['rr']:.1f} times the rate of everyone else. The edge isn’t rest or talent. It’s arithmetic, "
            f"and it disappears the moment they get there.</div>"
            f"<div class='ba-byline'><span>By <b>League History Desk</b></span><span>{today:%B} {today.day}, {today.year}</span>"
            f"<span>Data through the {h['last']} season</span></div>",
            unsafe_allow_html=True)

        link = share_link(app_url)
        if link:
            with st.container(key="bye_share", horizontal=True, vertical_alignment="center"):
                st.link_button("Share on WhatsApp", whatsapp_link(link), icon=":material/share:")
                st.code(link, language=None, width="content")

        st.altair_chart(board_chart(df), width="stretch")
        _cap(f"Every playoff team since {h['first']}, by seed. The shaded columns are the bye seeds. "
             "Hover a dot for the team, its record and its pregame odds.")

        ls = r.get("longshot")
        if ls and ls["seed"] > BYES:
            steps = ls["steps"]
            path = []
            for step in steps[:-1]:
                path.append(f"{seed_word(step['opp_seed'])} seed {step['opp']} {step['score']:.1f}–{step['opp_score']:.1f}")
            final = steps[-1]
            _p(f"Nobody gave {ls['manager']} much of a chance in {ls['season']}. The {seed_word(ls['seed'])} seed went into the "
               f"playoffs at {ls['record'].replace('-', '–')}, beat {names_list(path)}, then put up {final['score']:.1f} on "
               f"{seed_word(final['opp_seed'])} seed {final['opp']} in the championship game.")
            _p("It’s the kind of run that makes every wild-card team believe. It’s also the exception.")
        _p(f"Since {h['first']}, the two teams that earn first-round byes have reached the championship game "
           f"**{h['bye_final']} times in {h['n_bye']} tries ({pct(h['bye_rate'])})**. The other four playoff teams each year have "
           f"made it {h['non_final']} times in {h['n_non']} ({pct(h['non_rate'])}). "
           f"In {h['finals_with_bye']} of {h['n_seasons']} seasons, at least one bye team played for the title.")

        st.markdown(
            "<div class='ba-box'><h4>By the numbers</h4><div class='ba-nums'>"
            f"<div><div class='n g'>{pct(h['bye_rate'])}</div><div class='l'>of bye teams reached the title game ({h['bye_final']} of {h['n_bye']})</div></div>"
            f"<div><div class='n'>{pct(h['non_rate'])}</div><div class='l'>of everyone else did ({h['non_final']} of {h['n_non']})</div></div>"
            f"<div><div class='n'>{h['rr']:.1f}×</div><div class='l'>the rate, 95% range {h['rr_ci'][0]:.1f}× to {h['rr_ci'][1]:.1f}×</div></div>"
            f"<div><div class='n'>{h['finals_with_bye']} of {h['n_seasons']}</div><div class='l'>title games with at least one bye team</div></div>"
            "</div></div>", unsafe_allow_html=True)

        # --- significance
        _sub("This isn’t a small-sample fluke")
        chance = (f"about 1 in {round(1 / h['fisher_p']):,}" if h["fisher_p"] >= 0.0001 else "less than 1 in 10,000")
        _p(f"{num(h['n_seasons'], True)} seasons isn’t a lot of football, so we checked the gap every way we could. Fisher’s exact test, "
           f"the standard check for small two-way tables, puts the chance of a gap this big showing up if byes didn’t matter at "
           f"{chance} ({pval(h['fisher_p'])}). Shuffle the byes randomly among each season’s six playoff teams and you’d expect "
           f"{h['perm_expected']:.0f} bye teams in the title game, not {h['bye_final']} ({pval(h['perm_p'])}). Resample whole seasons "
           f"5,000 different ways and the gap between bye teams and everyone else is {100 * h['boot_gap']:.1f} percentage points, with "
           f"a 95% range of {100 * h['boot_ci'][0]:.1f} to {100 * h['boot_ci'][1]:.1f}.")
        trend = r["seed_trend"]
        if trend and trend["odds_per_seed"] < 1:
            _p(f"The pecking order holds seed by seed. Each step down the bracket has cut a team’s odds of reaching the final "
               f"by about {pct(1 - trend['odds_per_seed'])} ({pval(trend['p'])}).")
        c1, c2 = st.columns(2)
        with c1:
            st.markdown("**Reached the title game**")
            st.altair_chart(seed_chart(r["seeds"], "final"), width="stretch")
        with c2:
            st.markdown("**Won the title**")
            st.altair_chart(seed_chart(r["seeds"], "title"), width="stretch")
        _cap("Dots are what happened; bars are 95% confidence ranges; diamonds are what the strength model expected.")

        # --- the math
        _sub("It’s math, not rest")
        _p("Here’s the part that might surprise you: the bye doesn’t make teams better. It makes their road shorter. "
           "A bye team needs one playoff win to reach the championship. Everyone else needs two.")
        _p(f"Imagine a league where all six playoff teams were exactly equal, every game a coin flip. Bye teams would reach the final "
           f"50% of the time and everyone else 25%. This league’s real numbers, {pct(h['bye_rate'])} and {pct(h['non_rate'])}, "
           "sit almost on top of that.")
        s_only, model_ = dc["stages"][1], dc["stages"][3]
        _p(f"To separate the bye from the teams that earn it, we built a strength model from every team’s regular-season scoring "
           f"and worked out the exact odds of every bracket. Strength alone lifts the top two seeds from 33% to {pct(s_only[2])}. "
           f"Put those same teams in the bye slots and it jumps to {pct(model_[2])}. The model expected "
           f"{h['model_bye_finals']:.1f} bye teams in the title game. There were {h['bye_final']}.")
        st.altair_chart(decomp_chart(dc["stages"]), width="stretch")
        _cap("Average chance to reach the final under each scenario. “Random bracket slots” averages each season over all 720 ways "
             "to arrange its six playoff teams, which keeps the teams but cancels the bye.")
        _pull(f"For the same team, the bye moves its chances of reaching the final from {pct(dc['top2_if_wc'])} to "
              f"{pct(dc['top2_if_bye'])}.")
        _p(f"That’s worth roughly {round(100 * (dc['top2_if_bye'] - dc['top2_if_wc']))} percentage points, and it barely changes "
           f"with how good a team is: between {round(100 * dc['value_min'])} and {round(100 * dc['value_max'])} points for every "
           f"playoff team in league history. For the title itself the bye is worth about "
           f"{round(100 * (dc['top2_champ_if_bye'] - dc['top2_champ_if_wc']))} points "
           f"({pct(dc['top2_champ_if_wc'])} to {pct(dc['top2_champ_if_bye'])}).")

        # --- noise
        _sub("Why being better doesn’t buy you much")
        allr = rd.get("all_higher", {})
        _p(f"The bye matters this much because a single fantasy matchup is close to a coin flip. Only about {pct(pr['b'])} of a "
           f"team’s scoring edge over a season carries into any given week. Weekly scores swing by {pr['sigma']:.1f} points either way, "
           f"and team quality explains just {pct(pr['icc'])} of the week-to-week variation in scores.")
        _p(f"To be a 60/40 favorite in one game, a team needs to have averaged about {pr['edge_60']:.0f} more points a week than its "
           f"opponent over the season. To be 70/30, about {pr['edge_70']:.0f}. The biggest gap in any playoff game in league history "
           f"was {rd.get('max_gap', 0):.1f}. Higher seeds are {allr.get('wins', 0)}–{allr.get('losses', 0)} in playoff games.")
        st.altair_chart(curve_chart(gm, pr["b"], pr["sigma"], r.get("bands", [])), width="stretch")
        fav = rd.get("favorite", {})
        _cap(f"The curve is the model. Ticks are all {len(gm)} playoff games, placed by the scoring gap; squares are how often the "
             f"favorite actually won in each band. Overall, playoff favorites won {fav.get('wins', 0)} of {fav.get('n', 0)} "
             f"(model: {fav.get('expected', 0):.1f}). In the regular season the better-scoring team wins {pct(pr['reg_fav_rate'])} of the time.")

        # --- rust
        semis, ru = rd.get("semis"), r.get("rust")
        if semis and ru:
            _sub("No rust, no momentum")
            verdict = "well inside the noise" if abs(ru["t"]) < 2 else "large enough to take seriously"
            tval = f"{ru['t']:.2f}".replace("-", "−")
            _p("Every year somebody argues the week off cools a team down. Somebody else says the wild-card winners show up hot. "
               f"The numbers back neither. Bye teams are {semis['wins']}–{semis['losses']} in the semifinals against wild-card winners; "
               f"the model expected {semis['expected']:.1f} wins. Measured against their own expected scores, bye teams have beaten "
               f"expectation by {ru['bye']:.1f} points in the semifinal and wild-card winners by {ru['wc']:.1f}, a difference "
               f"that is {verdict} (t = {tval}).")

        # --- phantom
        ph = r["phantom"]
        _sub("The phantom game")
        _p(f"Bye teams still put up points in their week off. So what if they’d had to play? Against that week’s four wild-card "
           f"teams, bye teams won {ph['won']:.0f} of {ph['pairs']} hypothetical matchups ({pct(ph['won'] / ph['pairs'])}), even "
           f"though they’d won {pct(ph['bye_allplay'])} of all-play matchups during the regular season.")
        _p(f"{num(ph['outscored_by_any'], True)} of {h['n_bye']} bye teams were outscored by at least one wild-card team, and "
           f"{num(ph['outscored_by_all'])} were outscored by all four. By the model’s math, a top seed forced to play that week would "
           f"have lost about {pct(ph['risk'])} of the time. Across {h['n_seasons']} seasons, the bye spared the top two seeds "
           f"roughly {ph['spared']:.0f} early exits.")
        st.altair_chart(phantom_chart(ph["rows"]), width="stretch")
        _cap("Each dot is a bye team, placed by how many of the four wild-card teams it outscored during its bye week. "
             f"The bye-week score didn’t predict the semifinal either: finalists had won {pct(ph['finalist_rate'])} of their phantom "
             f"games, the others {pct(ph['other_rate'])}.")

        # --- luck
        lk = r["luck"]
        _sub("Lucky byes still cash")
        _p(f"Seeds are decided by record, and records carry schedule luck. All-play win percentage, your record if you’d played "
           f"every team every week, strips that out. Bye teams really were better, scoring {lk['bye_edge']:.1f} points a week "
           f"above the league average compared with {lk['non_edge']:.1f} for the other playoff teams. They were also lucky: "
           f"{lk['bye_lucky']} of {h['n_bye']} won more games than their scoring deserved, by {lk['bye_luck']:+.1f} wins on average.")
        e, l_, dn = lk["earned"], lk["lucky"], lk["denied"]
        _p(f"Only {e[0]} of {h['n_bye']} byes went to one of the season’s two best all-play teams. The other {num(l_[0])} are a "
           f"natural experiment, and they reached the final {l_[1]} times ({pct(l_[1] / l_[0]) if l_[0] else '0%'}), close to the "
           f"{pct(e[1] / e[0]) if e[0] else '0%'} of the deserving bye teams. The best scoring teams that missed out on a bye "
           f"made it {num(dn[1])} of {num(dn[0])} times.")
        _pull("The slot matters more than the team.")
        st.altair_chart(luck_chart(df), width="stretch")
        _cap("All playoff teams since " + str(h["first"]) + ". Gold rings mark champions.")

        # --- title game
        mixed = rd.get("final_mixed")
        reg = r["regress"]
        fb, ft = reg["final"], reg["title"]
        _sub("The title game is a different story")
        sig = "isn’t statistically significant on its own" if h["champ_fisher_p"] >= 0.05 else "is statistically significant"
        _p(f"Once the bracket is down to two teams, the bye’s advantage is spent. Bye teams are "
           f"{mixed['wins']}–{mixed['losses']} in title games against teams that came through the wild-card round. "
           f"They do win more championships overall, {pct(h['bye_champ_rate'])} to {pct(h['non_champ_rate'])}, but that’s mostly "
           f"because more of them get there, and the title gap {sig} ({pval(h['champ_fisher_p'])})." if mixed else "")
        if fb and ft:
            _p(f"A logistic regression that controls for team strength tells the same story. For reaching the final, the bye "
               f"multiplies a team’s odds by {math.exp(fb['coef'][1]):.1f} ({pval(fb['p'][1])}) even after accounting for scoring. "
               f"For winning the title, regular-season scoring is the bigger factor (odds ×{math.exp(ft['coef'][2]):.1f} per 10 "
               f"points a week, {pval(ft['p'][2])}) and the bye fades (×{math.exp(ft['coef'][1]):.1f}, {pval(ft['p'][1])}).")

        # --- the No. 1 seed
        one, two = rd.get("final_one"), rd.get("final_two")
        if one and two and one["n"]:
            s1 = next(s for s in r["seeds"] if s["seed"] == 1)
            slump = one["wins"] / one["n"] < 0.4
            _sub("The No. 1 seed’s title-game problem" if slump else "How the top two seeds finish")
            _p(f"The top seed has reached {s1['finals']} of {s1['n']} finals, against {s1['model_final'] * s1['n']:.1f} expected, and "
               f"won {one['wins']} of them. The No. 2 seed is {two['wins']}–{two['losses']} in title games.")
            if slump:
                _p(f"A curse? Probably not. The model gave No. 1 seeds {one['expected']:.1f} expected wins in those {num(one['n'])} games; "
                   f"doing this badly or worse happens about {pct(one['p'])} of the time ({pval(one['p'])}). With six seeds and two "
                   "directions to look, a streak like this was bound to turn up somewhere.")
            g1 = pd.DataFrame(rd["one_seed_games"])
            g1 = pd.DataFrame({"Season": g1.season, "No. 1 seed": g1.hi, "Opponent": "#" + g1.lo_seed.astype(str) + " " + g1.lo,
                               "Pregame odds": (100 * g1.p_hi).round(), "Result": np.where(g1.hi_won, "W ", "L ") + g1.hi_score.map("{:.1f}".format)
                               + "–" + g1.lo_score.map("{:.1f}".format)})
            st.dataframe(g1, hide_index=True, width="stretch",
                         column_config={"Season": st.column_config.NumberColumn(format="%d"),
                                        "Pregame odds": st.column_config.NumberColumn(format="%d%%")})

        # --- this season
        lv = r.get("live")
        if lv:
            rate_b, rate_n = lv["rates"][0], lv["rates"][1]
            if lv["done"]:
                _sub(f"What it means for {lv['season']}")
                _p(f"The {lv['season']} byes went to {names_list(lv['byes'])}. If history holds, each has about a "
                   f"{pct(rate_b)} chance of reaching the title game, against {pct(rate_n)} for the other playoff teams.")
            else:
                t = lv["table"]
                best = max(t, key=lambda x: (int(x["record"].split("-")[0]), x["points"]))["record"]
                tied = [x["manager"] for x in t if x["record"] == best]
                contenders = [x for x in t if x["bye"] >= 0.05]
                _sub(f"What it means for {lv['season']}")
                lead = (f"{num(len(tied))} teams are tied at {best.replace('-', '–')}" if len(tied) > 1
                        else f"{tied[0]} leads at {best.replace('-', '–')}")
                weeks = f"{num(lv['weeks_left'])} week{'s' if lv['weeks_left'] != 1 else ''}"
                _p(f"Through week {lv['last_week']}, with {weeks} left in the regular season, {lead}, and "
                   f"{num(len(contenders))} teams have at least a 5% shot at a bye. Ties are broken by total points, so a few points "
                   "here or there can decide it.")
                top = sorted(contenders, key=lambda x: -x["bye"])[:2]
                if top:
                    favs = names_list([x["manager"] + " (" + pct(x["bye"]) + ")" for x in top])
                    _p(f"The league’s own simulator makes {favs} the "
                       f"favorites for the byes. History says whoever gets them will reach the title game about {pct(rate_b)} of "
                       f"the time, against {pct(rate_n)} for everyone else.")
                tbl = pd.DataFrame([x for x in t if x["playoffs"] >= 0.005])
                for col in ("bye", "first", "playoffs", "final", "title"):
                    tbl[col] = (100 * tbl[col]).round()
                st.dataframe(
                    tbl.rename(columns={"manager": "Team", "record": "Record", "points": "Points", "bye": "Bye",
                                        "first": "#1 seed", "playoffs": "Playoffs", "final": "Final", "title": "Title"}),
                    hide_index=True, width="stretch",
                    column_config={"Bye": st.column_config.ProgressColumn("Bye odds", format="%d%%", min_value=0, max_value=100),
                                   "Points": st.column_config.NumberColumn(format="%.1f"),
                                   "#1 seed": st.column_config.NumberColumn(format="%d%%"),
                                   "Playoffs": st.column_config.NumberColumn(format="%d%%"),
                                   "Final": st.column_config.NumberColumn("Final", format="%d%%",
                                                                          help="Bye and playoff odds times the league's historical rates"),
                                   "Title": st.column_config.NumberColumn(format="%d%%")})
                if lv["swings"]:
                    st.markdown("**The games that swing the byes**")
                    sw = pd.DataFrame(lv["swings"])
                    sw[["if_win", "if_loss"]] = (100 * sw[["if_win", "if_loss"]]).round()
                    sw = sw.rename(columns={"week": "Week", "manager": "Team", "opponent": "Opponent",
                                                                    "if_win": "Bye odds with a win", "if_loss": "With a loss"})
                    st.dataframe(sw, hide_index=True, width="stretch",
                                 column_config={"Bye odds with a win": st.column_config.NumberColumn(format="%d%%"),
                                                "With a loss": st.column_config.NumberColumn(format="%d%%")})
                _cap(f"Odds from {lv['sims']:,} runs of the league’s rest-of-season simulator on the saved scores, without ESPN’s "
                     "weekly projections, so they can differ from the Rest of Season Simulation tab. Final and title chances apply "
                     "the historical rates above.")

        # --- under the hood
        _sub("Under the hood")
        with st.expander("Every test we ran"):
            tests = pd.DataFrame([
                ("Fisher's exact test", pval(h["fisher_p"]), "Two-sided, bye vs reached the final"),
                ("Rate ratio", f"{h['rr']:.2f}×", f"95% CI {h['rr_ci'][0]:.2f}–{h['rr_ci'][1]:.2f} (log method)"),
                ("Odds ratio", f"{h['odds_ratio']:.2f}", "Sample odds ratio"),
                ("Phi correlation", f"{h['phi']:.3f}", f"Bye vs reached final; {h['champ_phi']:.3f} for titles"),
                ("Within-season permutation", pval(h["perm_p"]), f"Exact; {h['perm_expected']:.0f} bye finalists expected if byes were random"),
                ("Season bootstrap", f"{100 * h['boot_gap']:+.1f} pts", f"95% CI {100 * h['boot_ci'][0]:+.1f} to {100 * h['boot_ci'][1]:+.1f}"),
                ("Bayesian, Beta(1,1)", f"{100 * h['bayes_p']:.1f}%", "Posterior chance bye teams have the higher rate"),
                ("Equal-teams bracket", pval(h["struct_p"]), f"{h['bye_final']} bye finalists vs {h['n_bye'] / 2:.0f} expected with coin-flip games"),
                ("Strength model", pval(h["model_p"]), f"{h['bye_final']} bye finalists vs {h['model_bye_finals']:.1f} expected (Poisson-binomial)"),
                ("Titles: Fisher's exact", pval(h["champ_fisher_p"]),
                 f"{h['bye_champ']} of {h['n_bye']} vs {h['non_champ']} of {h['n_non']}"),
            ], columns=["Test", "Result", "Notes"])
            st.dataframe(tests, hide_index=True, width="stretch")
        with st.expander("The regression"):
            def row(name, model, i, label):
                ci = (math.exp(model["coef"][i] - Z95 * model["se"][i]), math.exp(model["coef"][i] + Z95 * model["se"][i]))
                return (name, label, f"{math.exp(model['coef'][i]):.2f}", f"{ci[0]:.2f}–{ci[1]:.2f}", pnum(model["p"][i]))
            reg_rows = []
            for name, model, terms in (("Final ~ bye", reg["bye_only"], [(1, "Bye")]),
                                       ("Final ~ bye + strength", fb, [(1, "Bye"), (2, "Strength (per 10 pts/wk)")]),
                                       ("Title ~ bye + strength", ft, [(1, "Bye"), (2, "Strength (per 10 pts/wk)")])):
                if model:
                    reg_rows += [row(name, model, i, label) for i, label in terms]
            st.dataframe(pd.DataFrame(reg_rows, columns=["Model", "Term", "Odds ratio", "95% CI", "p"]), hide_index=True, width="stretch")
            st.caption("Logistic regressions on every playoff team-season. Strength is regular-season points per game above the "
                       "weekly league average. Wald intervals.")
        with st.expander("By era and by manager"):
            st.dataframe(pd.DataFrame([{"Era": f"{e['first']}–{e['last']} ({e['weeks']}-game regular season)",
                                        "Bye → final": f"{e['bye'][0]} of {e['bye'][1]}", "Others → final": f"{e['non'][0]} of {e['non'][1]}",
                                        "Bye → title": f"{e['bye_title'][0]} of {e['bye_title'][1]}", "Fisher p": pnum(e["p"])}
                                       for e in r["eras"]]), hide_index=True, width="stretch")
            led = r["ledger"].rename(columns={"manager": "Manager", "byes": "Byes", "finals_after": "Finals after a bye",
                                              "titles_after": "Titles after a bye", "finals_without": "Finals without",
                                              "titles_without": "Titles without"})
            st.dataframe(led, hide_index=True, width="stretch", height=35 * (len(led) + 1) + 3)
        with st.expander("Season by season"):
            rows = []
            for s in r["seasons"]:
                sd = df[df.season == s].sort_values("seed")
                byes = sd[sd.bye]
                fin = gm[(gm.season == s) & (gm["round"] == "final")]
                f = fin.iloc[0] if len(fin) else None
                rows.append({"Season": s,
                             "#1 seed": f"{byes.iloc[0].manager} ({pct(byes.iloc[0].p_final)})",
                             "#2 seed": f"{byes.iloc[1].manager} ({pct(byes.iloc[1].p_final)})",
                             "Title game": f"#{f.hi_seed} {f.hi} {f.hi_score:.1f}, #{f.lo_seed} {f.lo} {f.lo_score:.1f}" if f is not None else "",
                             "Byes in final": int((sd.bye & sd.finalist).sum()), "Expected": round(float(byes.p_final.sum()), 1)})
            st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch", height=35 * (len(rows) + 1) + 3,
                         column_config={"Season": st.column_config.NumberColumn(format="%d")})
            st.caption("Percentages are each bye team's pregame chance of reaching the final from the strength model.")
        with st.expander("How we did it"):
            st.markdown(
                f"- **Data.** Every finished season in this app, {span}, from the saved ESPN history.\n"
                "- **Format.** Six playoff teams, seeded by record with total points as the tiebreaker. Seeds 1 and 2 skip the first "
                "playoff week. The bracket is fixed: No. 1 plays the 4/5 winner and No. 2 plays the 3/6 winner.\n"
                f"- **Strength model.** A team’s edge is its regular-season points per game above that week’s league average. "
                f"A leave-one-week-out regression on {pr['n']:,} team-weeks says {pr['b']:.3f} of that edge (SE {pr['se_b']:.3f}) carries "
                f"into a new week, with {pr['sigma']:.1f} points of single-game noise. A game is won with probability "
                f"Φ(gap × {pr['b']:.3f} / ({pr['sigma']:.1f} × √2)). Bracket odds are computed exactly, not simulated.\n"
                "- **Tests.** Fisher’s exact test, Wilson intervals, an exact within-season permutation test, a season-cluster "
                "bootstrap (5,000 resamples), a Beta-binomial posterior, Poisson-binomial tests against the model, and logistic "
                "regression, all computed fresh from the data each time this page loads.\n"
                f"- **Caveats.** {num(h['n_seasons'], True)} seasons is a small sample, and one upset moves a seed’s rate by about 8 points. "
                "Results within a season aren’t independent (there are always exactly two finalists); the permutation test and the "
                "season bootstrap allow for that. Strength comes from the regular season only and ignores trades, injuries and late-"
                "season form.")
        st.markdown(f"<div class='ba-end'>This story updates itself as seasons are added. Numbers reflect every finished season "
                    f"from {span}.</div>", unsafe_allow_html=True)
