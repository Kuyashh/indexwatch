import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import indexwatch as iw  # noqa: E402

PAGE = """<!doctype html><html><head>
<title>  Hello &amp; welcome </title>
<meta name="description" content="A short description">
<meta name="robots" content="index,follow">
<link rel="canonical" href="https://example.com/a/">
<script>var build = "abc123";</script>
</head><body>
<a href="/b/">b</a> <a href="https://example.com/c/?q=1">c</a>
<a href="https://other.com/d/">d</a> <a href="/logo.png">img</a> <a href="#top">top</a>
<p>Visible text</p></body></html>"""


class ParsingTest(unittest.TestCase):
    def test_title_unescaped_and_trimmed(self):
        self.assertEqual(iw.title(PAGE), "Hello & welcome")

    def test_meta(self):
        self.assertEqual(iw.meta(PAGE, "description"), "A short description")
        self.assertIsNone(iw.meta(PAGE, "og:title"))

    def test_canonical(self):
        self.assertEqual(iw.canonical(PAGE), "https://example.com/a/")
        self.assertIsNone(iw.canonical("<html></html>"))

    def test_digest_ignores_scripts(self):
        other_build = PAGE.replace("abc123", "def456")
        self.assertEqual(iw.text_digest(PAGE), iw.text_digest(other_build))
        self.assertNotEqual(iw.text_digest(PAGE), iw.text_digest(PAGE.replace("Visible", "Changed")))

    def test_internal_links(self):
        links = iw.internal_links(PAGE, "https://example.com/a/", "example.com")
        self.assertEqual(links, {"https://example.com/b/"})

    def test_robots_blocks_everything(self):
        self.assertTrue(iw.robots_blocks_everything("User-agent: *\nDisallow: /\n"))
        self.assertFalse(iw.robots_blocks_everything("User-agent: *\nDisallow: /admin/\n"))
        self.assertFalse(iw.robots_blocks_everything("User-agent: BadBot\nDisallow: /\n"))

    def test_noindex_header_or_meta(self):
        r = iw.Response(200, "u", {"X-Robots-Tag": "noindex"}, "<html></html>")
        self.assertTrue(iw.is_noindex(r))
        r = iw.Response(200, "u", {}, '<meta name="robots" content="NOINDEX">')
        self.assertTrue(iw.is_noindex(r))
        r = iw.Response(200, "u", {}, PAGE)
        self.assertFalse(iw.is_noindex(r))


if __name__ == "__main__":
    unittest.main()
