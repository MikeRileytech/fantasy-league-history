"""
League history dashboard.

Run it with:
    streamlit run app.py
"""

import importlib
import json
import os
import uuid

import extra_streamlit_components as stx
import pandas as pd
import streamlit as st
from dotenv import load_dotenv

import articles
import bye_report
import league_data
import live_data
import power_history
import power_rankings
import schedule_swap
import season_sim
import setup_wizard
import trade_draft
import trade_grid

# Streamlit hot-reloads app.py on redeploy but keeps imported modules cached
# in the running process, which has repeatedly left league_data stale (both
# locally and on Streamlit Cloud). Reloading is cheap - the module is only
# function definitions - and guarantees app.py and league_data.py match.
# Wrapped in try/except: if this races with Streamlit Cloud mid-writing the
# file during its own git-pull redeploy step, reload() can throw - better to
# serve one request with the previous (self-heals on the next rerun) than
# crash the whole page.
try:
    articles = importlib.reload(articles)
    league_data = importlib.reload(league_data)
    bye_report = importlib.reload(bye_report)
    live_data = importlib.reload(live_data)
    power_rankings = importlib.reload(power_rankings)
    power_history = importlib.reload(power_history)
    schedule_swap = importlib.reload(schedule_swap)
    season_sim = importlib.reload(season_sim)
    setup_wizard = importlib.reload(setup_wizard)
    trade_grid = importlib.reload(trade_grid)
    trade_draft = importlib.reload(trade_draft)
except Exception:
    pass

load_dotenv()

# Saves each newly finished week of the season to the repo (Streamlit Cloud
# only). Reloaded like the modules above, so a deploy's changes reach its
# background check without a reboot; start() never runs a second one.
import season_refresh

try:
    season_refresh = importlib.reload(season_refresh)
except Exception:
    pass
season_refresh.start()

st.set_page_config(page_title="League History", page_icon="🏈", layout="wide")

@st.cache_data(show_spinner="Loading league data...")
def load_all(cache_key):
    """Load all league data.

    cache_key is a fingerprint of the data files (paths + modification
    times), so editing manager_mapping.csv or reimporting a season
    automatically busts the cache. NOTE: the parameter must NOT start
    with an underscore - Streamlit excludes underscore-prefixed
    parameters from the cache key.
    """
    teams = league_data.load_teams()
    matchups = league_data.load_matchups()
    draft = league_data.load_draft()
    return teams, matchups, draft


# A league that has never named its managers gets the setup screen instead of
# a dashboard, because every screen behind this would otherwise be labelled
# with ESPN usernames rather than people.
try:
    _mapping = league_data.load_mapping_full()
except FileNotFoundError as exc:
    st.error(str(exc))
    st.stop()

if league_data.mapping_is_unconfigured(_mapping):
    setup_wizard.render_gate(_mapping)
    st.stop()


try:
    teams, matchups, draft = load_all(cache_key=league_data.data_fingerprint())
except FileNotFoundError as exc:
    st.error(str(exc))
    st.stop()

def on_phone():
    """Whether the viewer is on a phone, from the browser's user agent -
    for the Trade Tool, which shows two teams there instead of all twelve."""
    agent = st.context.headers.get("User-Agent", "") or ""
    return "Mobi" in agent or "Android" in agent


# The Power Rankings tab's fetch, at module level so the Trade Tool reads
# the same rosters from this cache instead of asking ESPN again.
@st.cache_data(ttl=90, show_spinner="Crunching power rankings from ESPN...")
def load_power_bundle(season, refresh_token):
    league_id, espn_s2, swid = live_data.espn_credentials()
    league = live_data.fetch_live_league(league_id, season, espn_s2, swid)
    return live_data.power_ranking_bundle(league)


def _step_team(others, step):
    """◀ / ▶ on a phone: the next team to compare with, round the league."""
    current = st.session_state.get("vs")
    index = others.index(current) if current in others else 0
    st.session_state["vs"] = others[(index + step) % len(others)]


# The Trade Tool's tappable grid (trade_grid.PICKER_JS). Registering the
# same definition on every rerun is a no-op.
trade_picker = st.components.v2.component(
    "trade_grid_picker", js=trade_grid.PICKER_JS, isolate_styles=False)


def _draft_partner(me, team_ids):
    """The drafted trade's other team ("Trade with"): the one last picked
    from, else - on a phone - the team being compared with, else the first."""
    others = [t for t in team_ids if t != me]
    if st.session_state.get("draft_with") not in others:
        vs = st.session_state.get("vs")
        st.session_state["draft_with"] = vs if vs in others else others[0]
    return st.session_state["draft_with"]


def _apply_pick(me, ids):
    """A tapped player (the grid's "pick" trigger) goes into the drafted
    trade, or comes out if he was in it. Yours go in "You send"; another
    team's go in "You get" and make that team the one you're trading with.
    ids maps the tile's data-pid back to the player_id."""
    pick = (st.session_state.get("trade_grid") or {}).get("pick") or {}
    pid = ids.get(str(pick.get("pid")))
    if pid is None:
        return
    team = int(pick.get("team"))
    if team == me:
        key = f"draft_send_{me}"
    else:
        st.session_state["draft_with"] = team
        key = f"draft_get_{me}_{team}"
    picked = list(st.session_state.get(key) or [])
    if pid in picked:
        picked.remove(pid)
    else:
        picked.append(pid)
    st.session_state[key] = picked


def trade_tool():
    """Every roster side by side (trade_grid.py), yours first. Tapping
    players drafts a trade (draft_trade, below the grid)."""
    st.subheader("🤝 Trade Tool")
    season = league_data.season_in_progress()
    league_id, _, _ = live_data.espn_credentials()
    if season is None:
        st.info("This shows rosters while a season is being played.")
        return
    if league_id is None:
        st.warning(
            "No LEAGUE_ID found. Locally: add it to your .env file. On "
            "Streamlit Community Cloud: add LEAGUE_ID (and SWID/ESPN_S2 for "
            "a private league) under the app's Settings > Secrets."
        )
        return
    try:
        bundle = load_power_bundle(season, st.session_state.get("power_refresh_token", 0))
    except Exception as exc:
        st.error(f"Couldn't reach ESPN: {exc}")
        return
    if not bundle or not bundle.get("teams"):
        st.warning("ESPN sent no rosters - try again in a minute.")
        return

    managers = live_data.latest_manager_by_team_id()
    rankings, _weights = power_rankings.build_power_rankings(
        bundle["teams"], bundle["schedule"], bundle["rosters"], bundle["draft"],
        bundle["current_week"], bundle["reg_season_weeks"],
    )
    team_ranks = (dict(zip(rankings["espn_team_id"].astype(int), rankings["rank"].astype(int)))
                  if not rankings.empty else {})
    team_ids = sorted((int(t["espn_team_id"]) for t in bundle["teams"]),
                      key=lambda t: str(managers.get(t, t)).lower())
    ranks = trade_grid.roster_ranks(bundle["rosters"])

    def name(team_id):
        return managers.get(team_id, f"Team {team_id}")

    phone = on_phone()
    st.caption(
        "Each roster runs QB, RB, WR, TE, K, D/ST, best players first. "
        + ("**PPG**: fantasy points per game. **RB12**: rank at the position by "
           "season fantasy points, among players rostered in this league. "
           "**(10)** after the NFL team: its bye week. **Tap players** to draft a trade."
           if phone else
           "Under each name: NFL team **(bye week)** · fantasy points per game · "
           "rank at the position by season fantasy points, among players "
           "rostered in this league (**RB12**). Point at a player for more. "
           "**Click players** to draft a trade.")
    )
    me = st.selectbox("Your team", team_ids, format_func=name, key="team",
                      bind="query-params")
    columns = trade_grid.team_columns(bundle["rosters"], bundle["teams"], managers,
                                      team_ranks, me)
    partner = _draft_partner(me, team_ids)
    picks = set(st.session_state.get(f"draft_send_{me}") or []) | set(
        st.session_state.get(f"draft_get_{me}_{partner}") or [])
    ids = {str(p["player_id"]): p["player_id"] for p in bundle["rosters"]}

    def draw(grid_html):
        trade_picker(data={"html": grid_html}, key="trade_grid",
                     on_pick_change=lambda: _apply_pick(me, ids))

    if not phone:
        draw(trade_grid.grid_html(columns, ranks, picks=picks))
    elif st.segmented_control("Show", ["Two teams", "Whole league"], default="Two teams",
                              key="tt_zoom") == "Whole league":
        # Zoomed out: every team, scaled to the screen's width. Pinch to
        # zoom in on a part of it.
        st.caption("Every team, zoomed out to fit. Pinch to zoom in.")
        draw(trade_grid.grid_html(columns, ranks, picks=picks, zoom=True))
    else:
        # Yours beside one other team, both in full, with arrows to step
        # through the rest.
        others = [t for t in team_ids if t != me]
        if st.session_state.get("vs") not in others:
            st.session_state.pop("vs", None)
        # A row, not columns: on a phone Streamlit gives columns equal widths.
        with st.container(horizontal=True, vertical_alignment="bottom", gap="small"):
            st.button("◀", key="vs_back", on_click=_step_team, args=(others, -1))
            vs = st.selectbox("Compare with", others, format_func=name, key="vs",
                              bind="query-params", width="stretch")
            st.button("▶", key="vs_ahead", on_click=_step_team, args=(others, 1))
        pair = [c for c in columns if c["team_id"] in (me, vs)]
        draw(trade_grid.grid_html(pair, ranks, fit=True, picks=picks))
    draft_trade(bundle, me, team_ids, name, managers, team_ranks, ranks)


def _player_label(player):
    """'Bijan Robinson · RB · ATL · 18.2 PPG', for the trade pickers."""
    avg = player.get("avg_points")
    return " · ".join(filter(None, [
        player.get("player_name"), player.get("position"),
        (player.get("nfl_team") or "").upper(), f"{avg:.1f} PPG" if avg is not None else "",
    ]))


def _show_draft(pair):
    st.session_state["draft_view"] = pair


def _show_schedule(show):
    st.session_state["ros_open"] = show


def draft_trade(bundle, me, team_ids, name, managers, team_ranks, ranks):
    """Pick players from both sides of a trade, see both rosters as they'd
    stand if it went through, and slide out every player's rest-of-season
    NFL schedule with the byes marked (trade_draft.py)."""
    st.divider()
    st.subheader("📝 Draft a trade")
    st.caption("Tap players in the rosters above, or pick them here, then see how "
               "the two rosters would look if the trade went through. Just a sketch - "
               "nothing is sent to ESPN.")
    others = [t for t in team_ids if t != me]
    # trade_tool already settled draft_with (_draft_partner) for the grid.
    partner = st.selectbox("Trade with", others, format_func=name, key="draft_with")
    rosters = bundle["rosters"]
    mine = trade_draft.team_players(rosters, me)
    theirs = trade_draft.team_players(rosters, partner)
    by_id = {p["player_id"]: p for p in mine + theirs}

    # Yours are kept per team of yours, so changing who you trade with
    # keeps them; theirs per pair of teams, so it starts that side afresh.
    left, right = st.columns(2)
    send = left.multiselect("You send", [p["player_id"] for p in mine],
                            format_func=lambda pid: _player_label(by_id[pid]),
                            key=f"draft_send_{me}",
                            placeholder="Players from your roster")
    get = right.multiselect(f"You get from {name(partner)}", [p["player_id"] for p in theirs],
                            format_func=lambda pid: _player_label(by_id[pid]),
                            key=f"draft_get_{me}_{partner}",
                            placeholder=f"Players from {name(partner)}'s roster")
    pair = (me, partner)
    st.button("🔍 Visualize this trade", type="primary", disabled=not (send or get),
              on_click=_show_draft, args=(pair,))
    if st.session_state.get("draft_view") != pair or not (send or get):
        st.session_state["ros_open"] = False
        return

    traded = trade_draft.apply_trade(rosters, me, partner, send, get)
    rankings, _weights = power_rankings.build_power_rankings(
        bundle["teams"], bundle["schedule"], traded, bundle["draft"],
        bundle["current_week"], bundle["reg_season_weeks"],
    )
    after_ranks = (dict(zip(rankings["espn_team_id"].astype(int), rankings["rank"].astype(int)))
                   if not rankings.empty else {})
    slots = bundle.get("lineup_slots") or {}
    roster_spots = sum(slots.values())

    def listed(ids):
        return ", ".join(f"{by_id[i]['player_name']} ({by_id[i].get('position')})"
                         for i in ids) or "nobody"

    st.markdown("#### If the trade goes through")
    for column, team_id, gets, gives in zip(st.columns(2), pair, (get, send), (send, get)):
        you = team_id == me
        who = "You" if you else name(team_id)
        notes = [trade_draft.depth_change(rosters, traded, team_id)]
        before, after = team_ranks.get(team_id), after_ranks.get(team_id)
        if before and after:
            notes.append(f"power ranking stays #{after}" if before == after
                         else f"power ranking #{before} → #{after}")
        size = sum(int(p["espn_team_id"]) == team_id for p in traded)
        with column:
            st.markdown(f"**{who} get{'' if you else 's'}** {listed(gets)}  \n"
                        f"**{who} give{'' if you else 's'}** {listed(gives)}")
            st.caption(" · ".join(filter(None, notes)))
            if roster_spots and size > roster_spots:
                st.warning(f"That's {size} players for {roster_spots} roster spots - "
                           f"{'you' if you else name(team_id)} would have to drop "
                           f"{size - roster_spots} to make it work.")

    teams = [t for t in bundle["teams"] if int(t["espn_team_id"]) in pair]
    after_columns = trade_grid.team_columns(traded, teams, managers, after_ranks, me)
    st.html('<div style="max-width:540px">'
            + trade_grid.grid_html(after_columns, ranks, fit=True) + "</div>")

    first = bundle["current_week"]
    last = bundle.get("final_week") or bundle["reg_season_weeks"]
    showing = st.session_state.get("ros_open", False)
    st.button("📅 Hide the schedule" if showing else "📅 Rest-of-season schedule",
              on_click=_show_schedule, args=(not showing,), disabled=first > last)
    if not showing or first > last:
        return
    blocks = [(name(t), "after the trade" + (" (you)" if t == me else ""),
               trade_draft.team_players(traded, t)) for t in pair]
    with st.container(key="ros_drawer"):
        with st.container(horizontal=True, vertical_alignment="center",
                          horizontal_alignment="distribute"):
            st.html(f'<div class="ros-title">📅 Rest of season · weeks {first}–{last}</div>',
                    width="content")
            st.button("✕ Close", key="ros_close", on_click=_show_schedule, args=(False,))
        st.html(trade_draft.schedule_html(blocks, range(first, last + 1),
                                          bundle["reg_season_weeks"],
                                          bundle.get("pro_schedules") or {}, slots))


# One color per manager, by name order - the Yahoo league's rank chart
# colors. The first eight are the Charts tab's palette.
RANK_CHART_COLORS = ["#2a78d6", "#1baf7a", "#eda100", "#008300", "#4a3aa7", "#e34948",
                     "#e87ba4", "#eb6834", "#00a2b8", "#8a5a2b", "#7d8b99", "#b5179e"]


def power_rank_chart(season, live=None):
    """Each team's power ranking week by week, from power_history's
    snapshots, ending at Now - the live table, when ESPN could be reached.
    One line per team, labelled at its last point."""
    import altair as alt

    saved = power_history.load_history(season)
    if saved.empty:
        return
    history, order = power_history.chart_rows(saved, live)
    manager_by_id = live_data.latest_manager_by_team_id()
    history = history.assign(
        manager=history["espn_team_id"].map(manager_by_id).fillna(history["team_name"])
    )
    managers = sorted(history["manager"].unique())
    colors = [RANK_CHART_COLORS[i % len(RANK_CHART_COLORS)] for i in range(len(managers))]
    team_count = int(history["rank"].max())
    phone = on_phone()
    now = order[-1] == power_history.NOW

    pick = alt.selection_point(fields=["manager"], on="pointerover", nearest=True,
                               clear="pointerout")
    faded = alt.condition(pick, alt.value(1.0), alt.value(0.15))
    base = alt.Chart(history).encode(
        x=alt.X("week:O", title="Week", sort=order, axis=alt.Axis(labelAngle=0)),
        y=alt.Y("rank:Q", title="Rank",
                scale=alt.Scale(domain=[1, team_count], reverse=True, nice=False, padding=10),
                axis=alt.Axis(values=list(range(1, team_count + 1)), grid=False)),
        color=alt.Color("manager:N", legend=None,
                        scale=alt.Scale(domain=managers, range=colors)),
        opacity=faded,
    )
    lines = [base.transform_filter(alt.datum.week != power_history.NOW).mark_line(strokeWidth=2.5)]
    if now:
        # Dashed from the last saved week to Now, which moves with the table
        # until the next week is saved.
        lines.append(base.transform_filter(
            alt.FieldOneOfPredicate(field="week", oneOf=order[-2:])
        ).mark_line(strokeWidth=2.5, strokeDash=[5, 4]))
    points = base.mark_circle(size=70).encode(
        tooltip=[
            alt.Tooltip("manager:N", title="Manager"),
            alt.Tooltip("team_name:N", title="Team"),
            alt.Tooltip("week:O", title="Week"),
            alt.Tooltip("rank:Q", title="Rank"),
            alt.Tooltip("power_score:Q", title="Power", format=".1f"),
        ],
    ).add_params(pick)
    labels = base.transform_filter(
        alt.datum.week == order[-1]
    ).mark_text(align="left", dx=9, fontSize=11 if phone else 12, fontWeight="bold").encode(
        text="manager:N"
    )

    st.markdown("#### Rank by week")
    st.caption(
        "Where each team ranked when that week's Monday night game ended: "
        "records and points through that week, and each roster as it was "
        "that week. A new week is added once its Monday night game is final."
        + (" **Now** is the table above, so roster moves since the last game "
           "show up there first." if now else "")
    )
    st.altair_chart(
        # Room on the right for the names, which sit past the last point.
        alt.layer(*lines, points, labels).properties(
            height=340 if phone else 420, padding={"left": 5, "top": 5, "bottom": 5, "right": 30}
        ),
        width="stretch",
    )


st.title("🏈 Fantasy League History")
seasons = sorted(teams["season"].unique())
st.caption(f"{seasons[0]}–{seasons[-1]} · {teams['manager'].nunique()} managers")

# A link can open the app on a particular tab: ?tab=bye opens The Bye
# Effect, ?tab=final the Championship article, ?tab=top48 the Top 48
# Players article, ?tab=playoffs the Playoff Predictions article,
# ?tab=week14 the Week 14 article and ?tab=deadline the Deadline Grades
# article (the links their share bars hand out). Anything else opens Live.
TAB_LINKS = {bye_report.TAB_SLUG: bye_report.TAB_LABEL,
             **{slug: a["tab"] for slug, a in articles.ARTICLES.items()}}


def public_app_url():
    """The app's address for share links. APP_URL (in .env or the app's
    secrets) wins; otherwise it's read from the browser's request."""
    app_url = os.getenv("APP_URL")
    if not app_url:
        try:
            app_url = st.secrets.get("APP_URL")
        except Exception:
            app_url = None
    return app_url or st.context.url


tab_live, tab_final, tab_top48, tab_playoffs, tab_week14, tab_news, tab_power, tab_sim, tab_trades, tab_matrix, tab_alltime, tab_trophies, tab_seasons, tab_h2h, tab_tx, tab_draft, tab_charts, tab_bye, tab_rules, tab_ask, tab_settings = st.tabs(
    ["🔴 Live", articles.ARTICLES["final"]["tab"], articles.ARTICLES["top48"]["tab"], articles.ARTICLES["playoffs"]["tab"], articles.ARTICLES["week14"]["tab"], articles.ARTICLES["deadline"]["tab"], "⚡ Power Rankings", "🎲 Rest of Season Simulation", "🤝 Trade Tool", f"📅 {seasons[-1]} Schedule Matrix", "All-Time Standings", "Trophies", "Season Browser", "Head-to-Head", "Transactions", "Draft History", "Charts", bye_report.TAB_LABEL, "2026 Proposed Rule Changes", "Ask the League", "Settings"],
    default=TAB_LINKS.get(st.query_params.get("tab", "")),
)

with tab_live:
    st.subheader("🔴 Live scores")
    st.caption(
        "Pulled straight from ESPN, live - not from the imported season "
        "data the rest of this app uses. Once this season has a couple "
        "weeks in the books it gets imported automatically and starts "
        "showing up in Season Browser and counting toward career records."
    )

    live_season = league_data.season_in_progress()
    live_league_id, _, _ = live_data.espn_credentials()

    if live_season is None:
        st.info("No season is currently in progress.")
    elif live_league_id is None:
        st.warning(
            "No LEAGUE_ID found. Locally: add it to your .env file. On "
            "Streamlit Community Cloud: add LEAGUE_ID (and SWID/ESPN_S2 for "
            "a private league) under the app's Settings > Secrets."
        )
    else:
        if "live_refresh_token" not in st.session_state:
            st.session_state.live_refresh_token = 0
        if st.button("🔄 Refresh live scores"):
            st.session_state.live_refresh_token += 1

        @st.cache_data(ttl=90, show_spinner="Fetching live scores from ESPN...")
        def load_live_bundle(season, refresh_token):
            """refresh_token is unused beyond forcing a fresh fetch when the
            refresh button bumps it - the TTL alone would otherwise serve a
            stale result for up to 90 seconds after a manual click."""
            league_id, espn_s2, swid = live_data.espn_credentials()
            league = live_data.fetch_live_league(league_id, season, espn_s2, swid)
            return {
                "current_week": league.current_week,
                "league_name": league.settings.name,
                "standings": live_data.live_standings(league),
                "matchups": live_data.live_matchups(league, league.current_week),
            }

        try:
            bundle = load_live_bundle(live_season, st.session_state.live_refresh_token)
        except Exception as exc:
            bundle = None
            st.error(f"Couldn't reach ESPN: {exc}")

        if bundle:
            manager_by_id = live_data.latest_manager_by_team_id()
            st.caption(
                f"**{bundle['league_name']}** · {live_season} season · "
                f"Week {bundle['current_week']}"
            )

            st.markdown("#### This week's matchups")
            for m in bundle["matchups"]:
                if m["home_team_id"] is None or m["away_team_id"] is None:
                    bye_id = m["away_team_id"] if m["home_team_id"] is None else m["home_team_id"]
                    bye_name_fallback = m["away_team_name"] if m["home_team_id"] is None else m["home_team_name"]
                    bye_manager = manager_by_id.get(bye_id, bye_name_fallback)
                    st.info(f"{bye_manager} is on a bye this week.")
                    continue

                home_manager = manager_by_id.get(m["home_team_id"], m["home_team_name"])
                away_manager = manager_by_id.get(m["away_team_id"], m["away_team_name"])
                with st.container(border=True):
                    c1, c2, c3 = st.columns([4, 1, 4])
                    with c1:
                        st.markdown(f"**{home_manager}**")
                        st.markdown(f"### {m['home_score']:.1f}")
                        st.caption(f"proj {m['home_projected']:.1f}")
                    with c2:
                        st.markdown(
                            "<div style='text-align:center;padding-top:1.5rem;'>@</div>",
                            unsafe_allow_html=True,
                        )
                    with c3:
                        st.markdown(f"**{away_manager}**")
                        st.markdown(f"### {m['away_score']:.1f}")
                        st.caption(f"proj {m['away_projected']:.1f}")

            st.divider()
            st.markdown("#### Current standings")
            standings_df = pd.DataFrame(bundle["standings"])
            standings_df.insert(
                0,
                "manager",
                standings_df["espn_team_id"].map(manager_by_id).fillna(standings_df["team_name"]),
            )
            st.dataframe(
                standings_df,
                width='stretch',
                hide_index=True,
                column_order=[
                    "logo_url", "manager", "team_name",
                    "wins", "losses", "ties", "points_for", "points_against",
                ],
                column_config={
                    "logo_url": st.column_config.ImageColumn(" "),
                    "manager": "Manager",
                    "team_name": "Team",
                    "wins": "W",
                    "losses": "L",
                    "ties": "T",
                    "points_for": st.column_config.NumberColumn("PF", format="%.1f"),
                    "points_against": st.column_config.NumberColumn("PA", format="%.1f"),
                },
            )

with tab_final:
    # Contained, so a surprise in the article can't stop the tabs after
    # this one from loading.
    try:
        articles.render(st, "final", app_url=public_app_url())
    except Exception as exc:
        st.error(f"The Championship article couldn't load: {exc}")

with tab_top48:
    # Contained, so a surprise in the article can't stop the tabs after
    # this one from loading.
    try:
        articles.render(st, "top48", app_url=public_app_url())
    except Exception as exc:
        st.error(f"The Top 48 Players article couldn't load: {exc}")

with tab_playoffs:
    # Contained, so a surprise in the article can't stop the tabs after
    # this one from loading.
    try:
        articles.render(st, "playoffs", app_url=public_app_url())
    except Exception as exc:
        st.error(f"The Playoff Predictions article couldn't load: {exc}")

with tab_week14:
    # Contained, so a surprise in the article can't stop the tabs after
    # this one from loading.
    try:
        articles.render(st, "week14", app_url=public_app_url())
    except Exception as exc:
        st.error(f"The Week 14 article couldn't load: {exc}")

with tab_news:
    # Contained, so a surprise in the article can't stop the tabs after
    # this one from loading.
    try:
        articles.render(st, "deadline", app_url=public_app_url())
    except Exception as exc:
        st.error(f"The deadline article couldn't load: {exc}")

with tab_power:
    st.subheader("⚡ Power Rankings")

    pr_season = league_data.season_in_progress()
    pr_league_id, _, _ = live_data.espn_credentials()

    if pr_season is None:
        st.info("No season is currently in progress.")
    elif pr_league_id is None:
        st.warning(
            "No LEAGUE_ID found. Locally: add it to your .env file. On "
            "Streamlit Community Cloud: add LEAGUE_ID (and SWID/ESPN_S2 for "
            "a private league) under the app's Settings > Secrets."
        )
    else:
        if "power_refresh_token" not in st.session_state:
            st.session_state.power_refresh_token = 0
        if st.button("🔄 Refresh power rankings"):
            st.session_state.power_refresh_token += 1

        try:
            pr_bundle = load_power_bundle(pr_season, st.session_state.power_refresh_token)
        except Exception as exc:
            pr_bundle = None
            st.error(f"Couldn't reach ESPN: {exc}")

        live_rankings = None
        if pr_bundle:
            manager_by_id = live_data.latest_manager_by_team_id()
            rankings, _weights = power_rankings.build_power_rankings(
                pr_bundle["teams"],
                pr_bundle["schedule"],
                pr_bundle["rosters"],
                pr_bundle["draft"],
                pr_bundle["current_week"],
                pr_bundle["reg_season_weeks"],
            )
            if rankings.empty:
                st.info("No teams found for the current season yet.")
            else:
                live_rankings = rankings
                display = rankings.copy()
                display.insert(
                    1,
                    "manager",
                    display["espn_team_id"].map(manager_by_id).fillna(display["team_name"]),
                )
                st.dataframe(
                    display,
                    width='stretch',
                    hide_index=True,
                    column_order=[
                        "rank", "logo_url", "manager", "team_name",
                        "wins", "losses", "ties", "points_for", "power_score",
                        "record_score", "points_score", "sos_score",
                        "roster_talent_score",
                    ],
                    column_config={
                        "rank": "#",
                        "logo_url": st.column_config.ImageColumn(" "),
                        "manager": "Manager",
                        "team_name": "Team",
                        "wins": "W",
                        "losses": "L",
                        "ties": "T",
                        "points_for": st.column_config.NumberColumn("PF", format="%.1f"),
                        "power_score": st.column_config.NumberColumn("Power", format="%.1f"),
                        "record_score": st.column_config.NumberColumn("Record", format="%.0f"),
                        "points_score": st.column_config.NumberColumn("Points", format="%.0f"),
                        "sos_score": st.column_config.NumberColumn("SOS", format="%.0f"),
                        "roster_talent_score": st.column_config.NumberColumn("Roster", format="%.0f"),
                    },
                )

        # Saved snapshots, so the chart shows even when ESPN can't be
        # reached; when it can, the chart ends at the table above.
        power_rank_chart(pr_season, live_rankings)


# The Rest of Season Simulation tab (season_sim.py): one ESPN pull, cached,
# then the simulation, cached separately so flipping the toggle doesn't ask
# ESPN again.
@st.cache_data(ttl=600, show_spinner="Pulling the league and ESPN's projections...")
def load_sim_state(season, refresh_token):
    league_id, espn_s2, swid = live_data.espn_credentials()
    league = live_data.fetch_live_league(league_id, season, espn_s2, swid)
    return season_sim.state_from_league(league)


@st.cache_data(ttl=600, show_spinner="Simulating the rest of the season...")
def run_sim(state, count_current, data_key, picks=()):
    """data_key (the data files' fingerprint) re-runs this when a season is
    re-imported, since the league-history model reads the saved seasons.
    picks: winners chosen in the tab's 'Pick winners' panel."""
    history = matchups[(matchups["game_type"] == "regular") & (matchups["season"] < state["season"])]
    return season_sim.run(state, history[["season", "week", "espn_team_id", "team_score"]],
                          count_current=count_current, picks=picks)


with tab_sim:
    st.subheader("🎲 Rest of Season Simulation")
    sim_season = league_data.season_in_progress()
    sim_league_id, _, _ = live_data.espn_credentials()

    if sim_season is None:
        st.info("No season is currently in progress.")
    elif sim_league_id is None:
        st.warning(
            "No LEAGUE_ID found. Locally: add it to your .env file. On "
            "Streamlit Community Cloud: add LEAGUE_ID (and SWID/ESPN_S2 for "
            "a private league) under the app's Settings > Secrets."
        )
    else:
        if "sim_refresh_token" not in st.session_state:
            st.session_state.sim_refresh_token = 0
        sim_left, sim_right = st.columns([1, 3])
        with sim_left:
            if st.button("🔄 Refresh simulation"):
                st.session_state.sim_refresh_token += 1

        try:
            sim_state = load_sim_state(sim_season, st.session_state.sim_refresh_token)
        except Exception as exc:
            sim_state = None
            st.error(f"Couldn't reach ESPN: {exc}")

        if sim_state:
            # The current week is simulated from where it stands. Once its
            # games have started, it can instead count at ESPN's projections.
            count_current = False
            sim_current = sim_state.get("current")
            if sim_current and sim_current.get("started"):
                with sim_right:
                    count_current = st.toggle(
                        f"Count week {sim_current['week']} at ESPN's projections",
                        value=False,
                        key="sim_count_week",
                        help="Off: the rest of this week is simulated, with points already scored locked in. "
                             "On: every team finishes this week at ESPN's projection (points so far plus "
                             "ESPN's projection for each starter still to play).",
                    )
            # Contained, so a surprise in ESPN's data can't stop the tabs
            # after this one from loading.
            try:
                sim_managers = live_data.latest_manager_by_team_id()
                sim_key = league_data.data_fingerprint()
                sim_base = run_sim(sim_state, count_current, sim_key)
                season_sim.render_caption(sim_base)
                # Picked winners (if any) re-run the simulation; the run
                # without picks stays as the baseline for comparison.
                sim_picks = season_sim.pick_controls(sim_base, sim_managers)
                sim_result = run_sim(sim_state, count_current, sim_key, sim_picks) if sim_picks else sim_base
                season_sim.render(sim_result, sim_managers, baseline=sim_base if sim_picks else None,
                                  show_caption=False)
            except Exception as exc:
                st.error(f"The simulation couldn't run: {exc}")

with tab_trades:
    trade_tool()

with tab_matrix:
    # Every team's record with every other team's schedule
    # (schedule_swap.py), from the latest season's saved regular-season games.
    matrix_season = seasons[-1]
    st.subheader(f"📅 {matrix_season} Schedule Matrix")
    matrix_games = matchups[(matchups["season"] == matrix_season) & (matchups["game_type"] == "regular")]
    matrix_records = schedule_swap.swap_records(matrix_games)
    if not matrix_records:
        st.info(f"No {matrix_season} games have been played yet.")
    else:
        matrix_teams = teams[teams["season"] == matrix_season].sort_values("regular_season_standing")
        matrix_weeks = int(matrix_games["week"].max())
        st.caption(
            "What each manager's record would be with another team's schedule: their "
            "own score each week, against whoever that team played. Read across a row "
            "for one manager with every schedule; their real record is outlined. In the "
            "week they'd play themselves, they play that schedule's team instead. "
            + (f"All {matrix_weeks} weeks of the regular season."
               if bool(matrix_teams["season_final"].iloc[0]) else f"Through week {matrix_weeks}.")
        )
        st.html(schedule_swap.matrix_html(
            matrix_records,
            dict(zip(matrix_teams["espn_team_id"].astype(int),
                     matrix_teams["manager"].fillna(matrix_teams["team_name"]))),
        ))

with tab_alltime:
    st.subheader("Career records by manager")
    st.caption(
        "Grouped by real manager (not ESPN team), using manager_mapping.csv. "
        "Sorted by championships, then win percentage."
    )
    col1, col2 = st.columns(2)
    with col1:
        view_mode = st.radio(
            "View",
            ["Regular + Playoff", "Playoff Games Only", "Regular Games Only"],
            horizontal=True,
            key="career_view_mode"
        )
    with col2:
        at_consolation = st.checkbox("Include consolation games", value=False, key="at_cons")

    # Set game types based on selected view
    if view_mode == "Regular + Playoff":
        at_game_types = ["regular", "playoff"]
    elif view_mode == "Playoff Games Only":
        at_game_types = ["playoff"]
    else:  # Regular Games Only
        at_game_types = ["regular"]

    if at_consolation:
        at_game_types.append("consolation")

    career = league_data.manager_career_standings(teams, matchups, game_types=at_game_types)
    logos = league_data.manager_logos(teams)
    career.insert(0, "logo", career["manager"].map(logos))

    extra_col_labels = {
        "Seasons": "seasons",
        "First season": "first_season",
        "Last season": "last_season",
        "Points For (PF)": "points_for",
        "Points Against (PA)": "points_against",
    }
    extra_picked = st.multiselect(
        "➕ Show additional stats",
        options=list(extra_col_labels.keys()),
        default=[],
        key="career_extra_cols",
    )
    extra_cols = [extra_col_labels[label] for label in extra_picked]

    st.dataframe(
        career,
        width='stretch',
        hide_index=True,
        column_order=["logo", "manager", "championships", "wins", "losses", "ties", "win_pct"]
        + extra_cols,
        column_config={
            "logo": st.column_config.ImageColumn(" "),
            "manager": "Manager",
            "seasons": "Seasons",
            "first_season": st.column_config.NumberColumn("First", format="%d"),
            "last_season": st.column_config.NumberColumn("Last", format="%d"),
            "wins": "W",
            "losses": "L",
            "ties": "T",
            "win_pct": st.column_config.NumberColumn("Win %", format="%.3f"),
            "points_for": st.column_config.NumberColumn("PF", format="%.1f"),
            "points_against": st.column_config.NumberColumn("PA", format="%.1f"),
            "championships": "🏆",
        },
    )

with tab_trophies:
    st.subheader("Trophy case")
    st.caption(
        "Career trophy counts per manager. Championships are the overall "
        "playoff title - the most prestigious award."
    )
    trophies = league_data.season_trophies(teams, matchups)
    weekly_winners = league_data.weekly_high_winners(matchups)
    case = league_data.trophy_case(trophies, weekly_winners)
    case.insert(0, "logo", case["manager"].map(logos))
    st.dataframe(
        case,
        width='stretch',
        hide_index=True,
        column_config={
            "logo": st.column_config.ImageColumn(" "),
            "manager": "Manager",
            "championships": "🏆 Championships",
            "regular_season_titles": "🎖️ Reg. Season Titles",
            "points_titles": "🔥 Points Titles",
            "weekly_highs": "⚡ Weekly Highs",
            "total": "Total",
        },
    )

    st.divider()
    st.subheader("Season by season")
    st.caption(
        "🏆 Champion: won the playoff bracket. 🎖️ Regular Season Winner: best "
        "regular season record. 🔥 Points Leader: most total points in the "
        "regular season. ⚡ Best Week: biggest single-week score of the season."
    )
    st.dataframe(
        trophies.sort_values("season", ascending=False),
        width='stretch',
        hide_index=True,
        column_config={
            "season": st.column_config.NumberColumn("Season", format="%d"),
            "champion": "🏆 Champion",
            "regular_season_winner": "🎖️ Reg. Season Winner",
            "regular_season_record": "Record",
            "points_leader": "🔥 Points Leader",
            "points": st.column_config.NumberColumn("Points", format="%.1f"),
            "best_week": "⚡ Best Week",
            "best_week_score": st.column_config.NumberColumn("Score", format="%.1f"),
            "best_week_number": st.column_config.NumberColumn("Week", format="%d"),
        },
    )

    st.divider()
    st.subheader("⚡ Weekly high scores")
    st.caption(
        "Every regular season week hands out one weekly points award. "
        "13 weeks per season through 2020, 14 since the NFL added an 18th week."
    )
    weekly_season = st.selectbox(
        "Season", sorted(weekly_winners["season"].unique(), reverse=True),
        key="weekly_high_season",
    )
    st.dataframe(
        weekly_winners[weekly_winners["season"] == weekly_season][
            ["week", "manager", "score"]
        ],
        width='stretch',
        hide_index=True,
        column_config={
            "week": st.column_config.NumberColumn("Week", format="%d"),
            "manager": "⚡ Weekly High",
            "score": st.column_config.NumberColumn("Score", format="%.1f"),
        },
    )

with tab_seasons:
    col_season, col_browser_manager = st.columns(2)
    with col_season:
        season = st.selectbox("Season", seasons, index=len(seasons) - 1, key="browser_season")
    with col_browser_manager:
        browser_manager = st.selectbox(
            "Manager",
            ["All"] + sorted(teams["manager"].dropna().unique().tolist()),
            index=0,
            key="browser_manager",
        )

    season_final = bool(teams.loc[teams["season"] == season, "season_final"].iloc[0])

    if browser_manager == "All":
        st.subheader(f"{season} final standings" if season_final else f"{season} standings (season in progress)")
        standings = league_data.season_standings(teams, season)
        leader = standings.iloc[0]
        if season_final:
            st.success(f"🏆 Champion: **{leader['manager']}** ({leader['team_name']})")
        else:
            st.info(f"📊 Currently leading: **{leader['manager']}** ({leader['team_name']}) - season still in progress")
        st.dataframe(
            standings,
            width='stretch',
            height="content",
            hide_index=True,
            column_config={
                "final_standing": "Final",
                "regular_season_standing": "Reg. Season",
                "logo_url": st.column_config.ImageColumn(" "),
                "team_name": "Team",
                "manager": "Manager",
                "wins": "W",
                "losses": "L",
                "ties": "T",
                "points_for": st.column_config.NumberColumn("PF", format="%.1f"),
                "points_against": st.column_config.NumberColumn("PA", format="%.1f"),
            },
        )
    else:
        history = league_data.manager_season_history(teams, browser_manager)
        championships = int(history["is_champion"].sum())
        st.subheader(f"{browser_manager}'s season-by-season history")
        st.caption(f"{len(history)} seasons played · {championships} championship(s)")
        st.dataframe(
            history,
            width='stretch',
            height="content",
            hide_index=True,
            column_order=[
                "season", "final_standing", "regular_season_standing",
                "logo_url", "team_name", "wins", "losses", "ties",
                "points_for", "points_against",
            ],
            column_config={
                "season": st.column_config.NumberColumn("Season", format="%d"),
                "final_standing": "Final",
                "regular_season_standing": "Reg. Season",
                "logo_url": st.column_config.ImageColumn(" "),
                "team_name": "Team",
                "wins": "W",
                "losses": "L",
                "ties": "T",
                "points_for": st.column_config.NumberColumn("PF", format="%.1f"),
                "points_against": st.column_config.NumberColumn("PA", format="%.1f"),
            },
        )

with tab_h2h:
    st.subheader("Head-to-head records")
    st.caption("Read across a row: that manager's record against each opponent.")
    col_view, col_cons = st.columns(2)
    with col_view:
        h2h_view = st.radio(
            "View",
            ["Regular + Playoff", "Playoff Games Only", "Regular Games Only"],
            horizontal=True,
            key="h2h_view_mode",
        )
    with col_cons:
        with_consolation = st.checkbox("Include consolation games", value=False)

    if h2h_view == "Regular + Playoff":
        game_types = ["regular", "playoff"]
    elif h2h_view == "Playoff Games Only":
        game_types = ["playoff"]
    else:  # Regular Games Only
        game_types = ["regular"]

    if with_consolation:
        game_types.append("consolation")
    grid = league_data.head_to_head(matchups, game_types=game_types)
    st.dataframe(grid, width='stretch')

with tab_tx:
    st.subheader("Transactions")
    st.caption(
        "Trades, waiver claims, and roster moves. ESPN only retains "
        "transaction logs from 2018 onward, and its player detail on some "
        "older trades is incomplete."
    )

    @st.cache_data(show_spinner=False)
    def load_transactions_cached(cache_key):
        return league_data.load_transactions()

    try:
        transactions = load_transactions_cached(league_data.data_fingerprint())
    except FileNotFoundError:
        st.info("No transaction data imported yet. Run espn_transactions_importer.py --all first.")
        transactions = None

    if transactions is not None:
        st.markdown("### 💰 Biggest FAAB bids of all time")
        bids = league_data.faab_bids(transactions)
        st.dataframe(
            bids.head(20).drop(columns=["date"]),
            width='stretch',
            hide_index=True,
            column_config={
                "season": st.column_config.NumberColumn("Season", format="%d"),
                "week": st.column_config.NumberColumn("Week", format="%d"),
                "manager": "Manager",
                "player_name": "Player",
                "bid_amount": st.column_config.NumberColumn("Bid", format="$%d"),
            },
        )

        st.divider()
        st.markdown("### ⚔️ Waiver bid history & bidding wars")
        st.caption(
            "Every bid ever placed, including the losers. Bids on the same "
            "player in the same week sit together (highest first), so each "
            "bidding war reads top to bottom. 'Contested only' keeps just "
            "the players multiple managers fought over. For the season "
            "currently being played, only winning bids are shown (ESPN makes "
            "those public already) - losing bids stay hidden until the "
            "season ends, since a manager never sees what others bid and lost."
        )
        bids_all = league_data.waiver_bids(transactions)
        col_bw1, col_bw2, col_bw3 = st.columns(3)
        with col_bw1:
            bw_season = st.selectbox(
                "Season",
                ["All"] + sorted(bids_all["season"].unique().tolist(), reverse=True),
                key="bw_season",
            )
        with col_bw2:
            bw_manager = st.selectbox(
                "Manager",
                ["All"] + sorted(bids_all["manager"].dropna().unique().tolist()),
                key="bw_manager",
            )
        with col_bw3:
            bw_outcomes = st.multiselect(
                "Outcomes",
                sorted(bids_all["outcome"].unique().tolist()),
                default=["Won", "Lost"],
                key="bw_outcomes",
            )
        col_bw4, col_bw5 = st.columns(2)
        with col_bw4:
            bw_player = st.text_input("Player search", key="bw_player")
        with col_bw5:
            bw_contested = st.checkbox(
                "Contested only (2+ bids on the player that week)", key="bw_contested"
            )

        shown_bids = bids_all
        if bw_season != "All":
            shown_bids = shown_bids[shown_bids["season"] == bw_season]
        if bw_outcomes:
            shown_bids = shown_bids[shown_bids["outcome"].isin(bw_outcomes)]
        if bw_contested:
            counts = shown_bids.groupby(["season", "week", "player_name"])[
                "manager"
            ].transform("nunique")
            shown_bids = shown_bids[counts > 1]
        # Manager and player filters come last so a bidding war stays intact
        # while 'contested' is judged against all managers' bids.
        if bw_manager != "All":
            shown_bids = shown_bids[shown_bids["manager"] == bw_manager]
        if bw_player:
            shown_bids = shown_bids[
                shown_bids["player_name"].str.contains(bw_player, case=False, na=False)
            ]

        st.caption(f"{len(shown_bids)} bids shown")
        st.dataframe(
            shown_bids.drop(columns=["date"]),
            width='stretch',
            hide_index=True,
            height=420,
            column_config={
                "season": st.column_config.NumberColumn("Season", format="%d"),
                "week": st.column_config.NumberColumn("Week", format="%d"),
                "manager": "Manager",
                "player_name": "Player",
                "bid_amount": st.column_config.NumberColumn("Bid", format="$%d"),
                "outcome": "Outcome",
            },
        )

        st.divider()
        st.markdown("### 📋 Transaction log")
        st.caption(
            "Every executed roster move since 2018. Click any column header "
            "to sort; combine the filters to answer questions like 'every "
            "FAAB claim George made in 2022'."
        )
        log = league_data.transaction_log(transactions)
        col_season, col_mgr, col_action = st.columns(3)
        with col_season:
            log_season = st.selectbox(
                "Season",
                ["All"] + sorted(log["season"].unique().tolist(), reverse=True),
                key="log_season",
            )
        with col_mgr:
            log_manager = st.selectbox(
                "Manager",
                ["All"] + sorted(log["manager"].dropna().unique().tolist()),
                key="log_manager",
            )
        with col_action:
            log_actions = st.multiselect(
                "Move types",
                ["Waiver claim", "Free agent pickup", "Drop"],
                default=["Waiver claim", "Free agent pickup", "Drop"],
                key="log_actions",
            )

        shown_log = log
        if log_season != "All":
            shown_log = shown_log[shown_log["season"] == log_season]
        if log_manager != "All":
            shown_log = shown_log[shown_log["manager"] == log_manager]
        if log_actions:
            shown_log = shown_log[shown_log["action"].isin(log_actions)]

        faab_shown = int(shown_log.loc[shown_log["action"] == "Waiver claim", "bid_amount"].sum())
        st.caption(f"{len(shown_log)} moves shown · ${faab_shown} FAAB spent in this view")
        st.dataframe(
            shown_log.drop(columns=["date"]),
            width='stretch',
            hide_index=True,
            height=420,
            column_config={
                "season": st.column_config.NumberColumn("Season", format="%d"),
                "week": st.column_config.NumberColumn("Week", format="%d"),
                "manager": "Manager",
                "action": "Action",
                "player_name": "Player",
                "bid_amount": st.column_config.NumberColumn("FAAB", format="$%d"),
            },
        )

        st.divider()
        st.markdown("### 🔄 Roster activity by manager (2018+)")
        st.caption("Who actually works the wire - total adds, drops, and FAAB spent.")
        activity = league_data.transaction_activity(transactions)
        st.dataframe(
            activity,
            width='stretch',
            hide_index=True,
            column_config={
                "manager": "Manager",
                "adds": "Adds",
                "drops": "Drops",
                "waiver_claims": "Waiver Claims",
                "faab_spent": st.column_config.NumberColumn("FAAB Spent", format="$%d"),
            },
        )

with tab_draft:
    st.subheader("Draft history")
    st.caption(
        "Filter by season, round, and manager to answer questions like "
        "'every first-round pick I've ever made' - pick 'All' seasons and "
        "round 1, then your manager."
    )
    table = league_data.draft_table(draft)
    col1, col2, col3 = st.columns(3)
    with col1:
        draft_season = st.selectbox(
            "Season", ["All"] + seasons, index=0, key="draft_season"
        )
    with col2:
        draft_round = st.selectbox(
            "Round",
            ["All"] + sorted(table["round"].unique().tolist()),
            index=0,
            key="draft_round",
        )
    with col3:
        draft_manager = st.selectbox(
            "Filter Manager",
            ["All"] + sorted(table["manager"].dropna().unique().tolist()),
            index=0,
            key="draft_manager",
        )
    player_search = st.text_input("Search player", key="draft_player_search")

    if draft_season != "All":
        table = table[table["season"] == draft_season]
    if draft_round != "All":
        table = table[table["round"] == draft_round]
    if draft_manager != "All":
        table = table[table["manager"] == draft_manager]
    if player_search:
        table = table[
            table["player_name"].str.contains(player_search, case=False, na=False)
        ]
    st.dataframe(
        table,
        width='stretch',
        hide_index=True,
        column_config={
            "season": st.column_config.NumberColumn("Season", format="%d"),
            "round": "Rd",
            "pick_in_round": "Pick",
            "overall_pick": "Overall",
            "player_name": "Player",
            "position": "Pos",
            "manager": "Manager",
            "team_name": "Team",
            "is_keeper": "Keeper",
        },
    )

with tab_charts:
    import altair as alt

    # Colorblind-validated categorical palette; each manager keeps a fixed
    # color regardless of which managers are selected.
    PALETTE = ["#2a78d6", "#1baf7a", "#eda100", "#008300",
               "#4a3aa7", "#e34948", "#e87ba4", "#eb6834"]

    st.subheader("Career win percentage")
    st.caption("Regular season + playoff games (consolation excluded).")
    career = league_data.manager_career_standings(teams, matchups)
    career_active = career[career["wins"] + career["losses"] + career["ties"] > 0]

    # Fixed color per manager, assigned in career-table order so the managers
    # people actually chart (top of the table, the default selection) always
    # get distinct colors.
    all_managers = career_active["manager"].tolist() + sorted(
        set(teams["manager"].dropna()) - set(career_active["manager"])
    )
    manager_colors = {m: PALETTE[i % len(PALETTE)] for i, m in enumerate(all_managers)}
    winpct_chart = (
        alt.Chart(career_active)
        .mark_bar(color="#2a78d6", cornerRadiusEnd=4, height={"band": 0.6})
        .encode(
            x=alt.X("win_pct:Q", title="Career win %", axis=alt.Axis(format=".0%")),
            y=alt.Y("manager:N", sort="-x", title=None),
            tooltip=[
                alt.Tooltip("manager:N", title="Manager"),
                alt.Tooltip("wins:Q", title="Wins"),
                alt.Tooltip("losses:Q", title="Losses"),
                alt.Tooltip("win_pct:Q", title="Win %", format=".3f"),
                alt.Tooltip("championships:Q", title="Championships"),
            ],
        )
        .properties(height=480)
    )
    st.altair_chart(winpct_chart, width='stretch')

    st.divider()
    st.subheader("Manager history over time")
    default_managers = career_active.head(6)["manager"].tolist()
    picked = st.multiselect(
        "Managers to show (up to 8)",
        all_managers,
        default=default_managers,
        max_selections=8,
    )

    if picked:
        color_scale = alt.Scale(
            domain=picked, range=[manager_colors[m] for m in picked]
        )
        seasons_axis = alt.X(
            "season:O", title="Season", axis=alt.Axis(labelAngle=0)
        )

        st.markdown("**Final standing by season** (1 = champion)")
        finish = teams[teams["manager"].isin(picked)]
        finish_chart = (
            alt.Chart(finish)
            .mark_line(point=alt.OverlayMarkDef(size=70), strokeWidth=2)
            .encode(
                x=seasons_axis,
                y=alt.Y(
                    "final_standing:Q",
                    title="Final standing",
                    scale=alt.Scale(reverse=True, domainMin=1),
                    axis=alt.Axis(tickMinStep=1),
                ),
                color=alt.Color("manager:N", scale=color_scale, title="Manager"),
                tooltip=[
                    alt.Tooltip("manager:N", title="Manager"),
                    alt.Tooltip("season:O", title="Season"),
                    alt.Tooltip("final_standing:Q", title="Finished"),
                    alt.Tooltip("team_name:N", title="Team"),
                ],
            )
            .properties(height=340)
        )
        st.altair_chart(finish_chart, width='stretch')

        st.markdown("**Cumulative career wins** (regular season + playoffs)")
        cumwins = league_data.cumulative_wins(matchups)
        cumwins = cumwins[cumwins["manager"].isin(picked)]
        cumwins_chart = (
            alt.Chart(cumwins)
            .mark_line(point=alt.OverlayMarkDef(size=70), strokeWidth=2)
            .encode(
                x=seasons_axis,
                y=alt.Y("cumulative_wins:Q", title="Career wins"),
                color=alt.Color("manager:N", scale=color_scale, title="Manager"),
                tooltip=[
                    alt.Tooltip("manager:N", title="Manager"),
                    alt.Tooltip("season:O", title="Season"),
                    alt.Tooltip("cumulative_wins:Q", title="Career wins"),
                ],
            )
            .properties(height=340)
        )
        st.altair_chart(cumwins_chart, width='stretch')
    else:
        st.info("Pick at least one manager to see the history charts.")

# The Bye Effect tab (bye_report.py): a feature story on what a first-round
# bye has been worth, recomputed from the saved seasons. data_key busts the
# cache when a season is re-imported, so the story's numbers stay current.
@st.cache_data(show_spinner="Running the numbers on the bye...")
def load_bye_report(data_key):
    return bye_report.compute(teams, matchups, league_data.load_raw_matchups(),
                              league_data.playoff_team_counts(), live_season=league_data.season_in_progress())


with tab_bye:
    # Contained, so a surprise in the data can't stop the tabs after this
    # one from loading.
    try:
        bye_report.render(load_bye_report(league_data.data_fingerprint()),
                          app_url=public_app_url())
    except Exception as exc:
        st.error(f"The bye story couldn't load: {exc}")

with tab_rules:
    st.subheader("2026 Proposed Rule Changes")
    st.caption(
        "Propose a rule change for next season, or vote on existing "
        "proposals. Proposing and voting both require a name. Voting is "
        "limited to once per proposal per browser - it's tracked with a "
        "cookie, not a login, so it isn't foolproof, but it's the best "
        "option without making everyone create an account."
    )

    import rule_changes

    github_token = os.getenv("GITHUB_TOKEN")
    if not github_token:
        try:
            github_token = st.secrets.get("GITHUB_TOKEN")
        except FileNotFoundError:
            github_token = None
    GITHUB_REPO = "MikeRileytech/fantasy-league-history"

    if not github_token:
        st.warning(
            "No GITHUB_TOKEN found. Locally: add it to your .env file. On "
            "Streamlit Community Cloud: add it under the app's Settings > "
            "Secrets. See README.md for how to create one."
        )
        st.stop()

    # A persistent anonymous voter id, stored in a first-party cookie so a
    # browser is recognized on return visits without any login.
    #
    # This uses extra_streamlit_components.CookieManager rather than a
    # hand-rolled JS snippet via st.components.v1.html. That approach (an
    # injected <script>document.cookie=...</script>) worked locally but not
    # on Streamlit Community Cloud - st.components.v1.html renders inside a
    # sandboxed srcdoc iframe, which gets its own opaque origin; whatever
    # extra framing Streamlit Cloud's hosting adds on top of that apparently
    # blocks reaching the real page's cookie jar there, even via
    # window.parent. CookieManager is a real declared Streamlit component
    # (served from the app's own origin, not srcdoc) that bridges through
    # Streamlit's own component protocol instead of raw DOM access, which is
    # the standard, reliable way to persist an identifier like this.
    # get_all() defaults to {} before the component's JS has reported the
    # real browser cookies back on this run - that's indistinguishable from
    # "no cookie exists" by return value alone, and it settles over an
    # async round-trip that a manually forced st.rerun() reliably outraces
    # (confirmed by testing: even one forced extra rerun still produced a
    # fresh random id every load). So this never writes a cookie at page
    # render time, only at the moment a vote is actually submitted - by then
    # the user has spent several real seconds on the page (typing,
    # clicking), which is enough time for the component's real value to
    # have arrived and settled naturally, no forced rerun required.
    cookie_manager = stx.CookieManager(key="rule_changes_cookie_manager")
    _all_cookies = cookie_manager.get_all(key="rule_changes_cookies_read") or {}
    voter_id = _all_cookies.get("league_voter_id")
    if not voter_id:
        if "_voter_id_fallback" not in st.session_state:
            st.session_state["_voter_id_fallback"] = str(uuid.uuid4())
        voter_id = st.session_state["_voter_id_fallback"]

    def _confirm_voter_cookie():
        """Call right before a vote is recorded. Re-reads cookies (which by
        now reflect the real browser state) and only writes if genuinely
        still missing, so a returning voter never gets a second identity
        just because their cookie hadn't loaded yet on initial render."""
        current = cookie_manager.get_all(key="rule_changes_cookie_recheck") or {}
        real_id = current.get("league_voter_id")
        if real_id:
            return real_id
        cookie_manager.set(
            "league_voter_id", voter_id, max_age=157680000,
            key="rule_changes_cookie_write",
        )
        return voter_id

    @st.cache_data(ttl=10)
    def load_rule_data(_token, repo):
        proposals = rule_changes.load_proposals(_token, repo)
        votes = rule_changes.load_votes(_token, repo)
        return proposals, votes

    proposals, votes = load_rule_data(github_token, GITHUB_REPO)

    st.markdown("### Propose a new rule")
    with st.form("propose_rule_form", clear_on_submit=True):
        proposer_name = st.text_input("Your name (required)")
        proposal_text = st.text_area("Proposed rule change (required)")
        submitted = st.form_submit_button("Submit proposal")
        if submitted:
            if not proposer_name.strip() or not proposal_text.strip():
                st.error("Both your name and the proposal text are required.")
            else:
                with st.spinner("Saving proposal..."):
                    rule_changes.add_proposal(github_token, GITHUB_REPO, proposer_name, proposal_text)
                st.cache_data.clear()
                st.success("Proposal submitted!")
                st.rerun()

    st.divider()
    st.markdown("### Proposals")
    if proposals.empty:
        st.info("No proposals yet - be the first to submit one above.")
    else:
        for _, proposal in proposals.iterrows():
            proposal_id = proposal["proposal_id"]
            tally = rule_changes.vote_tally(votes, proposal_id)
            my_vote = rule_changes.existing_vote(votes, proposal_id, voter_id)

            with st.container(border=True):
                st.markdown(f"**{proposal['proposer_name']}** proposes:")
                st.markdown(proposal["proposal_text"])
                st.caption(
                    f"✅ {tally['up']} · ❌ {tally['down']} · ➖ {tally['abstain']}"
                )

                proposal_votes = votes[votes["proposal_id"] == proposal_id]
                if not proposal_votes.empty:
                    st.markdown(
                        "  \n".join(
                            f"**{row['voter_name']}**: {rule_changes.VOTE_CHOICES[row['vote']]}"
                            for _, row in proposal_votes.sort_values("created_at").iterrows()
                        )
                    )

                if my_vote:
                    st.info(f"You voted: {rule_changes.VOTE_CHOICES[my_vote]}")
                else:
                    with st.form(f"vote_form_{proposal_id}", clear_on_submit=True):
                        voter_name = st.text_input("Your name (required)", key=f"voter_name_{proposal_id}")
                        vote_choice = st.radio(
                            "Your vote",
                            list(rule_changes.VOTE_CHOICES),
                            format_func=lambda v: rule_changes.VOTE_CHOICES[v],
                            horizontal=True,
                            key=f"vote_choice_{proposal_id}",
                        )
                        vote_submitted = st.form_submit_button("Cast vote")
                        if vote_submitted:
                            if not voter_name.strip():
                                st.error("Your name is required to vote.")
                            else:
                                confirmed_voter_id = _confirm_voter_cookie()
                                try:
                                    with st.spinner("Saving vote..."):
                                        rule_changes.add_vote(
                                            github_token, GITHUB_REPO, proposal_id,
                                            confirmed_voter_id, voter_name, vote_choice,
                                        )
                                    st.cache_data.clear()
                                    st.rerun()
                                except rule_changes.AlreadyVotedError:
                                    st.cache_data.clear()
                                    st.warning("You've already voted on this proposal.")
                                    st.rerun()

with tab_ask:
    st.subheader("Ask the League")
    st.caption(
        "Ask anything about league history — records, streaks, draft picks, "
        "head-to-head trivia — or about draft strategy. History answers come "
        "from the imported data only; draft takes come from the league's "
        "scouting notes (draft_takes.md)."
    )

    # Local runs read the key from .env; the hosted app reads it from
    # Streamlit Community Cloud's Secrets settings.
    api_key = os.getenv("ANTHROPIC_API_KEY")
    if not api_key:
        try:
            api_key = st.secrets.get("ANTHROPIC_API_KEY")
        except FileNotFoundError:
            api_key = None
    if not api_key:
        st.warning(
            "No ANTHROPIC_API_KEY found. Locally: add it to your .env file "
            "(see README.md, 'Setting up Ask the League'). On Streamlit "
            "Community Cloud: add it under the app's Settings > Secrets."
        )
        st.stop()

    import anthropic

    @st.cache_data
    def get_ask_context(cache_key):
        """cache_key busts the cache when data files change - see load_all()."""
        return league_data.build_ask_context(teams, matchups, draft)

    def load_draft_takes():
        """Scouting notes for draft-strategy questions. Edited by hand in
        draft_takes.md - a missing or empty file just means the assistant
        says it has no takes yet."""
        try:
            with open("draft_takes.md", encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            return ""

    @st.cache_resource
    def get_client():
        return anthropic.Anthropic(api_key=api_key)

    QUERY_TOOL = {
        "name": "query_league_data",
        "description": (
            "Run an exact filtered/grouped query against the league's "
            "structured data. ALWAYS use this for any question that requires "
            "counting, filtering, or aggregating rows (e.g. 'how many RBs has "
            "X drafted in round 1', 'how many times has Y beaten Z', 'who has "
            "the most 1st place finishes') instead of counting by reading the "
            "LEAGUE DATA text - manually tallying thousands of rows is "
            "unreliable and must be avoided for anything countable."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "dataset": {
                    "type": "string",
                    "enum": ["draft_picks", "games", "standings"],
                    "description": (
                        "draft_picks: one row per draft pick (season, round, "
                        "pick_in_round, overall_pick, player_name, position, "
                        "manager, team_name, is_keeper). "
                        "games: one row per game (season, week, "
                        "game_type_code [R=regular/P=playoff/C=consolation], "
                        "winner, winner_pts, loser, loser_pts, outcome). "
                        "standings: one row per team-season (season, manager, "
                        "team_name, final_standing, regular_season_standing, "
                        "wins, losses, ties, points_for, points_against)."
                    ),
                },
                "filters": {
                    "type": "object",
                    "description": (
                        "Column filters for the chosen dataset. A filter "
                        "value can be: a single value for exact match, e.g. "
                        "{\"manager\": \"Kyle Schwartz\"}; a list to match any "
                        "of several values, e.g. {\"position\": [\"RB\", "
                        "\"WR\"]}; or an operator object for numeric ranges - "
                        "{\"$gte\": x}, {\"$lte\": x}, {\"$gt\": x}, "
                        "{\"$lt\": x}, {\"$in\": [...]} - combine multiple "
                        "operators in one object, e.g. {\"season\": {\"$gte\": "
                        "2020, \"$lte\": 2025}} for a season range in a single "
                        "call. Only use column names listed for that dataset "
                        "above."
                    ),
                },
                "group_by": {
                    "type": "string",
                    "description": (
                        "Optional column to aggregate matching rows per "
                        "group, e.g. 'manager'. Combine with agg_column + "
                        "agg_func for sums/averages (e.g. average points_for "
                        "per manager); omit both to just count rows per "
                        "group instead. Omit group_by entirely to get the "
                        "actual matching rows."
                    ),
                },
                "agg_column": {
                    "type": "string",
                    "description": (
                        "Numeric column to aggregate per group (requires "
                        "group_by), e.g. 'points_for'. Use this instead of "
                        "averaging/summing numbers yourself from listed rows - "
                        "manual arithmetic over many rows is unreliable, this "
                        "computes the exact value."
                    ),
                },
                "agg_func": {
                    "type": "string",
                    "enum": ["mean", "sum", "min", "max", "count"],
                    "description": "How to aggregate agg_column per group. Defaults to 'mean'.",
                },
            },
            "required": ["dataset"],
        },
    }

    def run_query_tool(tool_input):
        return league_data.query_dataset(
            teams,
            matchups,
            draft,
            dataset=tool_input.get("dataset"),
            filters=tool_input.get("filters"),
            group_by=tool_input.get("group_by"),
            agg_column=tool_input.get("agg_column"),
            agg_func=tool_input.get("agg_func"),
        )

    SYSTEM_PROMPT = [
        {
            "type": "text",
            "text": (
                "You are the historian and draft analyst for a fantasy "
                "football league. For league-history questions, answer "
                "using ONLY the league data below and the "
                "query_league_data tool. If neither contains the answer, say so "
                "- never guess or invent results. "
                "For draft-strategy questions - who to target or avoid, "
                "sleepers, busts, player outlooks for the upcoming season - "
                "answer from the SCOUTING NOTES section below instead. Those "
                "notes are the honest opinions of the league's resident "
                "analyst: present them as takes rather than facts, attribute "
                "them to the scouting notes, and do not mix in your own "
                "player opinions - your training data is out of date. If the "
                "notes have no take on a player or topic, say the scouting "
                "notes don't cover it yet rather than improvising one. You "
                "may pair a take with league history from the data (e.g. a "
                "manager's past draft tendencies) when it adds color. "
                "For ANY question that requires counting, filtering, summing, "
                "or averaging rows - how many, who has the most, average points "
                "over some seasons, every pick/game matching some condition - "
                "you MUST call query_league_data and report its exact result. "
                "Do not manually count, sum, or average numbers yourself from "
                "the LEAGUE DATA text or from rows the tool returns; with "
                "thousands of rows that is unreliable and has produced wrong, "
                "misattributed counts before - use group_by with agg_column/"
                "agg_func for any sum or average instead of doing the math "
                "yourself. The LEAGUE DATA text is for context, spot lookups, "
                "and narrative questions only. Never rely on your own "
                "knowledge of which position a player plays - query the data "
                "or read it from the text; a position of '?' means it could not "
                "be resolved, say so rather than guessing. Recompute every "
                "counting question fresh (via the tool) even if a similar "
                "question was already asked earlier in this conversation - "
                "never reuse or lightly revise a previous answer. "
                "Managers are real people; the data already maps every season to "
                "the correct real manager. Playoff games (type P) are games where "
                "both teams could still win the championship; consolation games "
                "(type C) do not count toward records unless the user asks. Be "
                "concise and conversational, and include the relevant numbers.\n\n"
            ),
        },
        {
            "type": "text",
            "text": "",  # filled with league data below
            "cache_control": {"type": "ephemeral", "ttl": "1h"},
        },
        {
            "type": "text",
            "text": "",  # filled with draft_takes.md below
            "cache_control": {"type": "ephemeral", "ttl": "1h"},
        },
    ]

    if "ask_messages" not in st.session_state:
        st.session_state.ask_messages = []

    if st.session_state.ask_messages:
        if st.button("🗑️ Clear chat and start fresh"):
            st.session_state.ask_messages = []
            st.rerun()

    for msg in st.session_state.ask_messages:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])

    question = st.chat_input(
        "e.g. What year did the ties happen? Or: who should I target in round 1?"
    )
    if question:
        st.session_state.ask_messages.append({"role": "user", "content": question})
        with st.chat_message("user"):
            st.markdown(question)

        system = [dict(block) for block in SYSTEM_PROMPT]
        system[1]["text"] = "# LEAGUE DATA\n" + get_ask_context(league_data.data_fingerprint())
        takes = load_draft_takes()
        system[2]["text"] = "# SCOUTING NOTES\n" + (
            takes or "(No scouting notes yet - draft_takes.md is missing or empty.)"
        )

        with st.chat_message("assistant"):
            try:
                # Tool-use loop: Claude may call query_league_data one or more
                # times (e.g. to look something up before answering) before
                # producing its final text. Only the finished text is kept in
                # ask_messages - the tool round-trips don't need to persist.
                api_messages = [
                    {"role": m["role"], "content": m["content"]}
                    for m in st.session_state.ask_messages
                ]
                with st.spinner("Checking the record books..."):
                    for _ in range(8):  # safety cap on tool-call round-trips
                        response = get_client().messages.create(
                            model="claude-haiku-4-5",
                            max_tokens=2000,
                            system=system,
                            messages=api_messages,
                            tools=[QUERY_TOOL],
                        )
                        if response.stop_reason != "tool_use":
                            break
                        api_messages.append({"role": "assistant", "content": response.content})
                        tool_results = []
                        for block in response.content:
                            if block.type != "tool_use":
                                continue
                            result = run_query_tool(block.input)
                            tool_results.append(
                                {
                                    "type": "tool_result",
                                    "tool_use_id": block.id,
                                    "content": json.dumps(result),
                                }
                            )
                        api_messages.append({"role": "user", "content": tool_results})
                    else:
                        # Loop exhausted without a final end_turn response - the
                        # last response.content is mid-reasoning (e.g. "Let me
                        # check each season..."), not a real answer. Don't show
                        # it as if it were one.
                        response = None
                if response is None:
                    answer = (
                        "That question needed more lookups than I could finish - "
                        "try breaking it into a narrower question (e.g. one "
                        "season or manager at a time)."
                    )
                else:
                    answer = next(
                        (b.text for b in response.content if b.type == "text"),
                        "Sorry, I couldn't produce an answer.",
                    )
            except anthropic.AuthenticationError:
                answer = (
                    "Your ANTHROPIC_API_KEY appears to be invalid. Double-check "
                    "the value in your .env file and restart the app."
                )
            except anthropic.APIStatusError as exc:
                answer = f"The Claude API returned an error: {exc.message}"
            except anthropic.APIConnectionError:
                answer = "Couldn't reach the Claude API - check your internet connection."
            st.markdown(answer)

        st.session_state.ask_messages.append({"role": "assistant", "content": answer})

with tab_settings:
    setup_wizard.render_editor(_mapping)
