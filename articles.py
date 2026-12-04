"""
League articles: the "Deadline Grades" tab.

Each article is a finished, self-contained HTML page kept in articles/ (the
2026 trade-deadline report card was written and graded outside the app, from
ESPN projections and a season simulation). The app shows it inline with
st.html, which doesn't put content in an iframe, so the page's own
stylesheet would otherwise restyle the whole app. scoped_article() rewrites
every CSS rule to apply only inside one wrapper element (.drc), and prefixes
the page's ids and in-page links so they can't collide with the app's.

A share link opens the app straight on the article's tab: ?tab=<key>, read
by tab_for() when app.py builds its tabs.
"""

import re
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit

ARTICLE_DIR = Path(__file__).resolve().parent / "articles"
# Where the league opens this app. Used for share links when the app runs
# locally, where the browser's own address (localhost) would be useless to
# anyone else.
DEPLOYED_URL = "https://fantasy-league-history-c4itnxxk3ir5oeu4jdti37.streamlit.app/"
SCOPE = "drc"

ARTICLES = {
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


def _scope_selector(sel: str) -> str:
    sel = sel.strip()
    if sel == "*":
        return f".{SCOPE},.{SCOPE} *"
    # The page's root (:root, html, body) becomes the wrapper itself, so
    # :root[data-theme=dark] turns into .drc[data-theme=dark].
    m = re.match(r"^(:root|html|body)(?=$|[\[:.#\s>])(.*)$", sel)
    if m:
        return f".{SCOPE}{m.group(2)}"
    return f".{SCOPE} {sel}"


def scope_css(css: str) -> str:
    """Rewrite a stylesheet so every rule applies only inside .drc. @media
    and @supports blocks are scoped inside; @keyframes and other at-rules
    are kept as they are."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    parts = []
    for prelude, block in _rules(css):
        if prelude.startswith(("@media", "@supports")):
            parts.append(f"{prelude}{{{scope_css(block)}}}")
        elif prelude.startswith("@"):
            parts.append(f"{prelude}{{{block}}}")
        else:
            parts.append(",".join(_scope_selector(s) for s in prelude.split(",")) + f"{{{block}}}")
    return "\n".join(parts)


def scoped_article(page: str, theme: str = "") -> str:
    """A full HTML page as one st.html body: its fonts and scoped styles,
    then its <body> inside the wrapper. theme ('light' or 'dark') follows
    the app's theme; empty leaves it to the viewer's system setting."""
    css = "\n".join(re.findall(r"<style[^>]*>(.*?)</style>", page, flags=re.S))
    fonts = re.findall(r'<link[^>]+href="(https://fonts\.googleapis\.com/[^"]+)"', page)
    body = re.search(r"<body[^>]*>(.*)</body>", page, flags=re.S)
    body = body.group(1) if body else page
    # Ids and the links and labels that point at them get the scope prefix.
    body = re.sub(r'\b(id|aria-labelledby)="([^"]+)"', rf'\1="{SCOPE}-\2"', body)
    body = re.sub(r'href="#([^"]+)"', rf'href="#{SCOPE}-\1"', body)
    imports = "".join(f'@import url("{u.replace("&amp;", "&")}");\n' for u in fonts)
    # Inside the app the article's section bar scrolls with the page: stuck
    # to the top, it would sit under Streamlit's own header.
    extra = f"\n.{SCOPE} .links{{position:static}}"
    theme_attr = f' data-theme="{theme}"' if theme in ("light", "dark") else ""
    return f'<style>\n{imports}{scope_css(css)}{extra}\n</style>\n<div class="{SCOPE}"{theme_attr}>{body}</div>'


# ---------------------------------------------------------------- sharing
def app_link(base_url: str, key: str) -> str:
    """The app's address with ?tab=<key>, any other query or fragment dropped."""
    parts = urlsplit(base_url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path or "/", f"tab={key}", ""))


def whatsapp_link(text: str) -> str:
    """Opens WhatsApp (app or web) with the message filled in; the person
    picks who to send it to."""
    return "https://wa.me/?text=" + quote(text, safe="")


def _app_url(st) -> str:
    url = getattr(st.context, "url", None) or ""
    host = urlsplit(url).hostname or ""
    if not url or host in ("localhost", "127.0.0.1", "::1"):
        return DEPLOYED_URL
    return url


def _theme(st) -> str:
    theme = getattr(st.context, "theme", None)
    return getattr(theme, "type", None) or ""


def render(st, key: str) -> None:
    """Draw one article: share links, then the article itself."""
    article = ARTICLES[key]
    path = ARTICLE_DIR / article["file"]
    if not path.exists():
        st.info("This article isn't available right now.")
        return
    link = app_link(_app_url(st), key)
    left, right = st.columns([1, 3], vertical_alignment="center")
    with left:
        st.link_button("Share on WhatsApp", whatsapp_link(f"{article['title']}\n{link}"),
                       icon=":material/share:", type="primary")
    with right:
        st.caption(f"Link to this page: {link}")
    st.html(scoped_article(path.read_text(encoding="utf-8"), _theme(st)))
