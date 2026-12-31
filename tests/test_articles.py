import re
import unittest
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlsplit

import articles


class ScopeCssTests(unittest.TestCase):
    def test_every_rule_is_inside_the_wrapper(self):
        css = """/* plan */
:root{color-scheme:light dark;--bg:light-dark(#fff,#000)}
:root[data-theme=dark]{color-scheme:dark}
*{box-sizing:border-box}
body{margin:0}
h1,.dek{font-size:40px}
@media(max-width:600px){.a b{display:none}table{font-size:13px}}
@media(prefers-reduced-motion:no-preference){.s{animation:t 1s}@keyframes t{from{opacity:0}to{opacity:1}}}"""
        out = articles.scope_css(css)
        self.assertIn(".drc{color-scheme:light dark;", out)
        self.assertIn(".drc[data-theme=dark]{color-scheme:dark}", out)
        self.assertIn(".drc,.drc *{box-sizing:border-box}", out)
        self.assertIn(".drc{margin:0}", out)
        self.assertIn(".drc h1,.drc .dek{font-size:40px}", out)
        self.assertIn("@media(max-width:600px){.drc .a b{display:none}\n.drc table{font-size:13px}}", out)
        # Keyframe steps are not selectors and stay as written.
        self.assertIn("@keyframes t{from{opacity:0}to{opacity:1}}", out)
        self.assertNotIn("plan", out)

    def test_selectors_that_only_start_like_root_names_are_scoped_normally(self):
        self.assertEqual(articles._scope_selector(".body-text"), ".drc .body-text")
        self.assertEqual(articles._scope_selector("bodyish"), ".drc bodyish")


class ScopedArticleTests(unittest.TestCase):
    PAGE = """<!DOCTYPE html><html><head>
<link href="https://fonts.googleapis.com/css2?family=A&amp;display=swap" rel="stylesheet">
<style>body{margin:0}.x{color:red}</style></head>
<body><nav><a href="#t1">One</a></nav><section id="t1" aria-labelledby="h1"><h2 id="h1">Hi</h2></section></body></html>"""

    def test_body_ids_and_links_are_prefixed(self):
        out = articles.scoped_article(self.PAGE, "dark")
        self.assertNotIn("<body", out)
        self.assertNotIn("<head", out)
        self.assertIn('<div class="drc" data-theme="dark">', out)
        self.assertIn('href="#drc-t1"', out)
        self.assertIn('id="drc-t1"', out)
        self.assertIn('aria-labelledby="drc-h1"', out)
        self.assertIn('@import url("https://fonts.googleapis.com/css2?family=A&display=swap");', out)
        self.assertIn(".drc .x{color:red}", out)

    def test_unknown_theme_is_left_to_the_viewer(self):
        self.assertIn('<div class="drc">', articles.scoped_article(self.PAGE, ""))

    def test_real_article_scopes_cleanly(self):
        for article in articles.ARTICLES.values():
            scope = article.get("scope", articles.SCOPE)
            page = (articles.ARTICLE_DIR / article["file"]).read_text(encoding="utf-8")
            out = articles.scoped_article(page, "light", scope)
            self.assertIn(f'<div class="{scope}" data-theme="light">', out)
            css = out.split("</style>")[0]
            for line in css.splitlines()[1:]:
                if line and not line.startswith(("@import", "@media", "@keyframes")):
                    self.assertTrue(line.startswith(f".{scope}"), line)
            # Every in-page link still has a target.
            ids = set(re.findall(r'id="([^"]+)"', out))
            for target in re.findall(r'href="#([^"]+)"', out):
                self.assertIn(target, ids)

    def test_each_article_has_its_own_scope(self):
        # Every tab's article is on the page at once, so two articles
        # sharing a scope would restyle each other and share ids.
        scopes = [a.get("scope", articles.SCOPE) for a in articles.ARTICLES.values()]
        self.assertEqual(len(scopes), len(set(scopes)))

    def test_scope_argument_replaces_the_default(self):
        out = articles.scoped_article(self.PAGE, "dark", "wk14")
        self.assertIn('<div class="wk14" data-theme="dark">', out)
        self.assertIn(".wk14 .x{color:red}", out)
        self.assertIn('href="#wk14-t1"', out)
        self.assertIn('id="wk14-t1"', out)
        self.assertNotIn("drc", out)


class ShareTests(unittest.TestCase):
    def test_app_link_drops_query_fragment_and_cloud_frame(self):
        self.assertEqual(articles.app_link("https://x.streamlit.app/?tab=live#top", "deadline"),
                         "https://x.streamlit.app/?tab=deadline")
        self.assertEqual(articles.app_link("https://x.streamlit.app", "deadline"),
                         "https://x.streamlit.app/?tab=deadline")
        # Streamlit Community Cloud's frame address.
        self.assertEqual(articles.app_link("https://x.streamlit.app/~/+/?tab=bye", "deadline"),
                         "https://x.streamlit.app/?tab=deadline")

    def test_local_or_missing_address_shares_the_deployed_app(self):
        deployed = articles.DEPLOYED_URL.rstrip("/") + "/?tab=deadline"
        self.assertEqual(articles.app_link("http://localhost:8501/", "deadline"), deployed)
        self.assertEqual(articles.app_link(None, "deadline"), deployed)
        self.assertEqual(articles.app_link("not a url", "deadline"), deployed)

    def test_whatsapp_link_carries_the_whole_message(self):
        link = articles.whatsapp_link("Grades & more\nhttps://x.app/?tab=deadline")
        self.assertTrue(link.startswith("https://wa.me/?text="))
        self.assertEqual(parse_qs(urlsplit(link).query)["text"][0], "Grades & more\nhttps://x.app/?tab=deadline")
        self.assertNotIn(" ", link)

    def test_tab_for(self):
        self.assertEqual(articles.tab_for("deadline"), articles.ARTICLES["deadline"]["tab"])
        self.assertEqual(articles.tab_for("playoffs"), articles.ARTICLES["playoffs"]["tab"])
        self.assertEqual(articles.tab_for("top48"), articles.ARTICLES["top48"]["tab"])
        self.assertEqual(articles.tab_for("final"), articles.ARTICLES["final"]["tab"])
        self.assertIsNone(articles.tab_for("nope"))
        self.assertIsNone(articles.tab_for(None))



class FakeSt:
    """Just enough of streamlit for articles.render()."""

    class _Col:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def __init__(self, app_theme, toggle_to=None):
        self.context = SimpleNamespace(theme=SimpleNamespace(type=app_theme))
        self.toggle_to = toggle_to
        self.toggles, self.html_bodies = [], []

    def columns(self, spec, **kw):
        return [self._Col() for _ in spec]

    def link_button(self, *a, **kw):
        pass

    def caption(self, *a, **kw):
        pass

    def info(self, *a, **kw):
        pass

    def toggle(self, label, value=False, key=None):
        self.toggles.append((label, value, key))
        return value if self.toggle_to is None else self.toggle_to

    def html(self, body):
        self.html_bodies.append(body)


class ThemeToggleTests(unittest.TestCase):
    def test_toggle_starts_on_the_app_theme(self):
        for app_theme, expected in (("dark", True), ("light", False), (None, False)):
            st = FakeSt(app_theme)
            articles.render(st, "deadline", app_url="https://x.streamlit.app/")
            self.assertEqual(st.toggles[0][1], expected)
            self.assertEqual(st.toggles[0][2], "deadline_dark_mode")

    def test_toggle_sets_the_article_theme(self):
        for flipped, theme in ((True, "dark"), (False, "light")):
            st = FakeSt("light", toggle_to=flipped)
            articles.render(st, "deadline", app_url="https://x.streamlit.app/")
            self.assertIn(f'<div class="drc" data-theme="{theme}">', st.html_bodies[0])


if __name__ == "__main__":
    unittest.main()
