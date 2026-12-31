"""
League articles: the "Championship", "Top 48 Players", "Playoff
Predictions", "Week 14" and "Deadline Grades" tabs.

Each article is a finished, self-contained HTML page kept in articles/ (the
2026 playoff predictions, the trade-deadline report card, the Week 14
finishing scenarios, the ranking of the 48 playoff starters and the
championship breakdown were written outside the app, from ESPN's data and
simulations). The app shows it inline with st.html, which doesn't put
content in an iframe, so the page's own stylesheet would otherwise restyle
the whole app.
scoped_article() rewrites every CSS rule to apply only inside one wrapper
element (.drc for the deadline article; each article names its own scope,
since every tab's article is on the page at once), and prefixes the page's
ids and in-page links so they can't collide with the app's or each other's.
Radio-button names aren't rewritten, so a page with controls (the Top 48's
Show and Sort buttons) prefixes its own (t48-...); those controls work
through :root:has(...) rules, which the rewrite turns into the wrapper's
:has(...).

A share link opens the app straight on the article's tab: ?tab=<key>,
which app.py's TAB_LINKS maps to the tab, as it does for The Bye Effect.
"""

import re
from pathlib import Path
from urllib.parse import quote, urlsplit

ARTICLE_DIR = Path(__file__).resolve().parent / "articles"
# Where the league opens this app. Used for share links when the app runs
# locally, where the browser's own address (localhost) would be useless to
# anyone else.
DEPLOYED_URL = "https://fantasy-league-history-c4itnxxk3ir5oeu4jdti37.streamlit.app/"
SCOPE = "drc"

ARTICLES = {
    "final": {
        "tab": "👑 Championship",
        "title": "The 2026 championship: Riley vs. the Cheezers, player by player",
        "file": "2026-championship.html",
        "scope": "ch26",
    },
    "top48": {
        "tab": "📋 Top 48 Players",
        "title": "Ranking the remaining 48 position players in the league",
        "file": "2026-top-48.html",
        "scope": "t48",
    },
    "playoffs": {
        "tab": "🏆 Playoff Predictions",
        "title": "2026 playoff predictions: the Cheezers are the pick, and nobody wants the 6 seed",
        "file": "2026-playoff-predictions.html",
        "scope": "po26",
    },
    "week14": {
        "tab": "🏁 Week 14",
        "title": "Week 14: every way this can end",
        "file": "2026-week-14.html",
        "scope": "wk14",
    },
    "deadline": {
        "tab": "📰 Deadline Grades",
        "title": "Deadline Report Card: every 2026 trade deadline deal, graded",
        "file": "2026-trade-deadline.html",
    },
}


def tab_for(key) -> str | None:
    """The tab label for ?tab=<key>, or None for no (or an unknown) key."""
    article = ARTICLES.get(str(key)) if key else None
    return article["tab"] if article else None


# ---------------------------------------------------------------- CSS scoping
def _rules(css: str) -> list[tuple[str, str]]:
    """Top-level (prelude, block) pairs, with nested braces kept whole."""
    out, i = [], 0
    while True:
        start = css.find("{", i)
        if start < 0:
            return out
        depth, k = 1, start + 1
        while depth and k < len(css):
            depth += {"{": 1, "}": -1}.get(css[k], 0)
            k += 1
        out.append((css[i:start].strip(), css[start + 1:k - 1]))
        i = k


def _scope_selector(sel: str, scope: str = SCOPE) -> str:
    sel = sel.strip()
    if sel == "*":
        return f".{scope},.{scope} *"
    # The page's root (:root, html, body) becomes the wrapper itself, so
    # :root[data-theme=dark] turns into .drc[data-theme=dark].
    m = re.match(r"^(:root|html|body)(?=$|[\[:.#\s>])(.*)$", sel)
    if m:
        return f".{scope}{m.group(2)}"
    return f".{scope} {sel}"


def scope_css(css: str, scope: str = SCOPE) -> str:
    """Rewrite a stylesheet so every rule applies only inside .<scope>.
    @media and @supports blocks are scoped inside; @keyframes and other
    at-rules are kept as they are."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    parts = []
    for prelude, block in _rules(css):
        if prelude.startswith(("@media", "@supports")):
            parts.append(f"{prelude}{{{scope_css(block, scope)}}}")
        elif prelude.startswith("@"):
            parts.append(f"{prelude}{{{block}}}")
        else:
            parts.append(",".join(_scope_selector(s, scope) for s in prelude.split(",")) + f"{{{block}}}")
    return "\n".join(parts)


def scoped_article(page: str, theme: str = "", scope: str = SCOPE) -> str:
    """A full HTML page as one st.html body: its fonts and scoped styles,
    then its <body> inside the wrapper. theme ('light' or 'dark') follows
    the app's theme; empty leaves it to the viewer's system setting."""
    css = "\n".join(re.findall(r"<style[^>]*>(.*?)</style>", page, flags=re.S))
    fonts = re.findall(r'<link[^>]+href="(https://fonts\.googleapis\.com/[^"]+)"', page)
    body = re.search(r"<body[^>]*>(.*)</body>", page, flags=re.S)
    body = body.group(1) if body else page
    # Ids and the links and labels that point at them get the scope prefix.
    body = re.sub(r'\b(id|aria-labelledby)="([^"]+)"', rf'\1="{scope}-\2"', body)
    body = re.sub(r'href="#([^"]+)"', rf'href="#{scope}-\1"', body)
    imports = "".join(f'@import url("{u.replace("&amp;", "&")}");\n' for u in fonts)
    # Inside the app the article's section bar scrolls with the page: stuck
    # to the top, it would sit under Streamlit's own header.
    extra = f"\n.{scope} .links{{position:static}}"
    theme_attr = f' data-theme="{theme}"' if theme in ("light", "dark") else ""
    return f'<style>\n{imports}{scope_css(css, scope)}{extra}\n</style>\n<div class="{scope}"{theme_attr}>{body}</div>'


# ---------------------------------------------------------------- sharing
def app_link(app_url: str | None, key: str) -> str:
    """The direct link to an article: the app's address plus ?tab=<key>.

    Streamlit Community Cloud runs the app inside a frame whose address
    ends in /~/+/, and any query string or #anchor belongs to the current
    visit, so all three are dropped (as bye_report.share_link does). A
    local or missing address gives the deployed app's link instead, since
    localhost is no use to anyone else."""
    base = (app_url or "").split("#")[0].split("?")[0].split("/~/+")[0].rstrip("/")
    host = urlsplit(base).hostname or ""
    if not base.startswith(("http://", "https://")) or host in ("localhost", "127.0.0.1", "::1"):
        base = DEPLOYED_URL.rstrip("/")
    return f"{base}/?tab={key}"


def whatsapp_link(text: str) -> str:
    """Opens WhatsApp (app or web) with the message filled in; the person
    picks who to send it to."""
    return "https://wa.me/?text=" + quote(text, safe="")


def _theme(st) -> str:
    theme = getattr(st.context, "theme", None)
    return getattr(theme, "type", None) or ""


def render(st, key: str, app_url: str | None = None) -> None:
    """Draw one article: share links, then the article itself. app_url is
    the app's public address (app.py's public_app_url())."""
    article = ARTICLES[key]
    path = ARTICLE_DIR / article["file"]
    if not path.exists():
        st.info("This article isn't available right now.")
        return
    link = app_link(app_url, key)
    share, mode, note = st.columns([1.3, 1, 3], vertical_alignment="center")
    with share:
        st.link_button("Share on WhatsApp", whatsapp_link(f"{article['title']}\n{link}"),
                       icon=":material/share:", type="primary")
    with mode:
        # Flips the article only; it starts out matching the app's theme.
        # Streamlit's own theme (Settings in the app menu) stays as it is.
        dark = st.toggle("Dark mode", value=_theme(st) == "dark", key=f"{key}_dark_mode")
    with note:
        st.caption(f"Link to this page: {link}")
    st.html(scoped_article(path.read_text(encoding="utf-8"), "dark" if dark else "light",
                           article.get("scope", SCOPE)))
