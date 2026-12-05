#!/usr/bin/env python3
"""
indexwatch: audit how your sites look to search engines, and tell IndexNow
only about the pages that actually changed.

  python3 indexwatch.py                  # every target; new/changed URLs go to IndexNow
  python3 indexwatch.py example.com      # one target (by name or host)
  python3 indexwatch.py --dry-run        # report only, send nothing
  python3 indexwatch.py --all            # submit every URL, changed or not

What it does, per site:
  * robots.txt -> sitemap(s) (sitemap indexes are followed) -> every URL:
    status code, noindex, canonical, title and meta description length.
    A URL listed in a sitemap must return 200 and must not redirect.
  * Follows internal links from sitemap pages and lists pages that are
    indexable but missing from the sitemap.
  * Flags a www. copy that serves 200 instead of redirecting to the apex.
  * Hashes the visible text of each page and compares it with the previous
    run: new and changed URLs are submitted to IndexNow and printed as a
    "request indexing in Search Console" list.
  * Optionally watches Google Play listing titles per language and warns
    while a recent title change is still settling.

Google does not support IndexNow and retired the sitemap ping endpoint in
2023. Its counterpart is "Request indexing" in Search Console, limited to
roughly 10 URLs per property per day, so the list puts new pages first.

Standard library only; runs on Python 3.9+.
"""
import argparse
import concurrent.futures as cf
import datetime as dt
import hashlib
import html
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

__version__ = "0.1.0"

UA = "Mozilla/5.0 (compatible; indexwatch/%s)" % __version__
TIMEOUT = 20
TITLE_SETTLE_DAYS = 28
SEARCH_CONSOLE_DAILY_QUOTA = 10
TITLE_MAX = 65
DESCRIPTION_MAX = 165
WORKERS = 8
ACCEPT_LANGUAGE = "en"


class Response:
    def __init__(self, status, url, headers, body):
        self.status, self.url, self.headers, self.body = status, url, headers, body


class NoRedirect(urllib.request.HTTPRedirectHandler):
    # A sitemap URL that redirects is a finding in itself; report it, don't follow it.
    def redirect_request(self, *a, **k):
        return None


_plain = urllib.request.build_opener(NoRedirect)
_following = urllib.request.build_opener()


def fetch(url, follow=False, max_bytes=3_000_000):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": ACCEPT_LANGUAGE})
    opener = _following if follow else _plain
    try:
        with opener.open(req, timeout=TIMEOUT) as r:
            return Response(r.status, r.geturl(), dict(r.headers), r.read(max_bytes).decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        return Response(e.code, url, dict(e.headers or {}), "")
    except Exception as e:  # network error, timeout
        return Response(0, url, {}, str(e))


def today():
    return dt.date.today().isoformat()


# --- HTML parsing ---------------------------------------------------------

def meta(body, name):
    for m in re.finditer(r"<meta\b[^>]*>", body, re.I):
        tag = m.group(0)
        if re.search(r'(?:name|property)\s*=\s*["\']%s["\']' % re.escape(name), tag, re.I):
            c = re.search(r'content\s*=\s*["\']([^"\']*)["\']', tag, re.I)
            return html.unescape(c.group(1)) if c else ""
    return None


def canonical(body):
    for m in re.finditer(r"<link\b[^>]*>", body, re.I):
        tag = m.group(0)
        if re.search(r'rel\s*=\s*["\']canonical["\']', tag, re.I):
            h = re.search(r'href\s*=\s*["\']([^"\']*)["\']', tag, re.I)
            return h.group(1) if h else ""
    return None


def title(body):
    m = re.search(r"<title[^>]*>(.*?)</title>", body, re.I | re.S)
    return html.unescape(re.sub(r"\s+", " ", m.group(1))).strip() if m else None


def text_digest(body):
    # Only visible text is hashed, so asset file names that change on every
    # build don't mark the page as changed.
    t = re.sub(r"<(script|style|noscript)\b.*?</\1>", " ", body, flags=re.I | re.S)
    t = re.sub(r"<[^>]+>", " ", t)
    t = re.sub(r"\s+", " ", html.unescape(t)).strip()
    return hashlib.sha1(t.encode()).hexdigest()[:16]


def internal_links(body, base, host):
    out = set()
    for h in re.findall(r'<a\b[^>]*href\s*=\s*["\']([^"\'#]+)', body, re.I):
        full = urllib.parse.urljoin(base, html.unescape(h))
        p = urllib.parse.urlparse(full)
        if p.scheme in ("http", "https") and p.netloc == host and not p.query:
            if not re.search(r"\.(png|jpe?g|webp|gif|svg|pdf|mp4|txt|xml|ico|zip)$", p.path, re.I):
                out.add(urllib.parse.urlunparse((p.scheme, p.netloc, p.path, "", "", "")))
    return out


def is_noindex(resp):
    return "noindex" in (meta(resp.body, "robots") or "").lower() \
        or "noindex" in (resp.headers.get("X-Robots-Tag") or "").lower()


def robots_blocks_everything(robots_txt):
    return bool(re.search(
        r"(?im)^\s*user-agent:\s*\*\s*$(?:\n(?!\s*user-agent).*)*?\n\s*disallow:\s*/\s*$", robots_txt))


# --- Site -----------------------------------------------------------------

def sitemap_urls(address, seen=None):
    seen = seen if seen is not None else set()
    if address in seen:
        return [], []
    seen.add(address)
    r = fetch(address, follow=True)
    if r.status != 200:
        return [], ["sitemap %s -> HTTP %s" % (address, r.status)]
    locs = [html.unescape(x.strip()) for x in re.findall(r"<loc>([^<]+)</loc>", r.body)]
    if "<sitemapindex" in r.body:
        urls, problems = [], []
        for child in locs:
            u, p = sitemap_urls(child, seen)
            urls += u
            problems += p
        return urls, problems
    return locs, []


def inspect_page(url):
    r = fetch(url)
    page = {"url": url, "status": r.status, "problems": []}
    if r.status in (301, 302, 307, 308):
        page["problems"].append("redirects -> %s (sitemap should list the final URL)" % r.headers.get("Location"))
        return page, r
    if r.status != 200:
        page["problems"].append("HTTP %s" % r.status)
        return page, r
    if is_noindex(r):
        page["problems"].append("noindex, but listed in the sitemap")
    can = canonical(r.body)
    if can is None:
        page["problems"].append("no canonical")
    elif urllib.parse.urljoin(url, can).rstrip("/") != url.rstrip("/"):
        page["problems"].append("canonical points elsewhere: %s" % can)
    t = title(r.body)
    if not t:
        page["problems"].append("no title")
    elif len(t) > TITLE_MAX:
        page["problems"].append("title too long (%d chars, ~60 shown)" % len(t))
    d = meta(r.body, "description")
    if not d:
        page["problems"].append("no meta description")
    elif len(d) > DESCRIPTION_MAX:
        page["problems"].append("description too long (%d chars)" % len(d))
    page["title"] = t
    page["digest"] = text_digest(r.body)
    return page, r


def scan_site(target, previous, apps):
    host = target["host"]
    root = "https://%s/" % host
    report = {"problems": [], "page_problems": [], "new": [], "changed": [], "removed": [],
              "outside_sitemap": [], "play_links": {}}

    r = fetch(root + "robots.txt", follow=True)
    sitemaps = []
    if r.status != 200:
        report["problems"].append("robots.txt -> HTTP %s" % r.status)
    else:
        if robots_blocks_everything(r.body):
            report["problems"].append("robots.txt blocks the whole site (Disallow: /)")
        sitemaps = re.findall(r"(?im)^\s*sitemap:\s*(\S+)", r.body)
        if not sitemaps:
            report["problems"].append("no Sitemap line in robots.txt")
    if not sitemaps:
        sitemaps = [root + "sitemap-index.xml", root + "sitemap.xml"]

    urls, seen = [], set()
    for sm in sitemaps:
        u, p = sitemap_urls(sm, seen)
        urls += u
        report["problems"] += p
    urls = list(dict.fromkeys(urls))
    if not urls:
        report["problems"].append("no URLs found in any sitemap")

    # The same content answering 200 on two hosts gets one of them treated as
    # a duplicate ("Crawled - currently not indexed"). A canonical tag helps;
    # a 301 settles it.
    if not host.startswith("www."):
        w = fetch("https://www.%s/" % host)
        if w.status == 200:
            report["problems"].append("www.%s answers 200 without redirecting -- duplicate content; "
                                      "301 to the apex is recommended" % host)

    key = target.get("indexnow_key")
    if key:
        k = fetch(root + key + ".txt", follow=True)
        if k.status != 200 or k.body.strip() != key:
            report["problems"].append("IndexNow key file missing or wrong (HTTP %s) -- submissions would get 403"
                                      % k.status)
            target = dict(target, indexnow_key=None)

    current, links = {}, set()
    with cf.ThreadPoolExecutor(WORKERS) as pool:
        for page, resp in pool.map(inspect_page, urls):
            if page["problems"]:
                report["page_problems"].append(page)
            if resp.status == 200:
                links |= internal_links(resp.body, page["url"], host)
                for app in apps:
                    if ("id=" + app["package"]) in resp.body and not is_noindex(resp):
                        report["play_links"].setdefault(app["name"], []).append(page["url"])
            if page.get("digest"):
                current[page["url"]] = page["digest"]

    old = previous.get("urls", {})
    record = {}
    for url, digest in current.items():
        e = old.get(url)
        if e is None:
            report["new"].append(url)
            record[url] = {"digest": digest, "first_seen": today(), "changed": today()}
        elif e["digest"] != digest:
            report["changed"].append(url)
            record[url] = dict(e, digest=digest, changed=today())
        else:
            record[url] = e
    report["removed"] = sorted(set(old) - set(current))
    report["first_run"] = not old

    known = {u.rstrip("/") for u in urls}
    candidates = sorted(l for l in links if l.rstrip("/") not in known)
    with cf.ThreadPoolExecutor(WORKERS) as pool:
        for link, resp in zip(candidates, pool.map(fetch, candidates)):
            if resp.status == 200 and not is_noindex(resp):
                report["outside_sitemap"].append(link)

    report["url_count"] = len(urls)
    return report, {"urls": record, "last_run": today()}, target


def submit_indexnow(target, urls, endpoint="https://api.indexnow.org/indexnow"):
    body = json.dumps({
        "host": target["host"], "key": target["indexnow_key"],
        "keyLocation": "https://%s/%s.txt" % (target["host"], target["indexnow_key"]),
        "urlList": urls,
    }).encode()
    req = urllib.request.Request(endpoint, data=body, method="POST",
                                 headers={"Content-Type": "application/json; charset=utf-8", "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.status, ""
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:200]
    except Exception as e:
        return 0, str(e)


# --- Google Play listing --------------------------------------------------

def scan_play(app, previous):
    report, record = {"languages": {}, "warnings": []}, dict(previous)
    for lang in app["languages"]:
        url = "https://play.google.com/store/apps/details?id=%s&hl=%s" % (app["package"], lang)
        r = fetch(url, follow=True)
        if r.status != 200:
            report["languages"][lang] = "HTTP %s -- listing not reachable" % r.status
            continue
        t = title(r.body) or ""
        t = re.sub(r"\s*-\s*(Google Play.*|Apps on Google Play)$", "", t).strip()
        report["languages"][lang] = t
        e = previous.get(lang)
        if e is None:
            record[lang] = {"title": t, "changed": None, "first_seen": today()}
        elif e["title"] != t:
            record[lang] = {"title": t, "changed": today(), "previous": e["title"],
                            "first_seen": e.get("first_seen")}
            report["warnings"].append("%s title CHANGED: '%s' -> '%s'. Rankings will resettle; "
                                      "leave it alone for %d days." % (lang, e["title"], t, TITLE_SETTLE_DAYS))
        elif e.get("changed"):
            elapsed = (dt.date.today() - dt.date.fromisoformat(e["changed"])).days
            if elapsed < TITLE_SETTLE_DAYS:
                report["warnings"].append("%s title changed %d days ago; leave it alone for %d more days."
                                          % (lang, elapsed, TITLE_SETTLE_DAYS - elapsed))
    return report, record


# --- Main -----------------------------------------------------------------

def parse_args(argv):
    p = argparse.ArgumentParser(prog="indexwatch", description=__doc__.split("\n\n")[0].strip())
    p.add_argument("targets", nargs="*", help="limit the run to these names or hosts")
    p.add_argument("-c", "--config", default="indexwatch.json", help="config file (default: %(default)s)")
    p.add_argument("-s", "--state", default=None,
                   help="state file (default: <config name>.state.json next to the config)")
    p.add_argument("-n", "--dry-run", action="store_true", help="report only, submit nothing")
    p.add_argument("-a", "--all", action="store_true", help="submit every URL, not only new/changed ones")
    p.add_argument("--version", action="version", version="%(prog)s " + __version__)
    return p.parse_args(argv)


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    config_path = Path(args.config)
    if not config_path.exists():
        sys.exit("config not found: %s (copy indexwatch.example.json to start)" % config_path)
    state_path = Path(args.state) if args.state else config_path.with_suffix(".state.json")

    config = json.loads(config_path.read_text("utf-8"))
    state = json.loads(state_path.read_text("utf-8")) if state_path.exists() else {}
    state.setdefault("sites", {})
    state.setdefault("apps", {})

    def selected(t):
        return not args.targets or t["name"] in args.targets or t.get("host") in args.targets

    apps = config.get("apps", [])
    search_console, play_links, sites_scanned = [], {}, False

    for target in filter(selected, config.get("sites", [])):
        print("\n== %s (%s)" % (target["name"], target["host"]))
        sites_scanned = True
        report, record, target = scan_site(target, state["sites"].get(target["host"], {}), apps)
        state["sites"][target["host"]] = record
        for name, pages in report["play_links"].items():
            play_links.setdefault(name, []).extend(pages)

        print("   sitemap: %d URLs" % report["url_count"])
        for p in report["problems"]:
            print("   ! " + p)
        for p in report["page_problems"]:
            print("   ! %s: %s" % (p["url"], "; ".join(p["problems"])))
        for u in report["outside_sitemap"]:
            print("   ? indexable but not in the sitemap: " + u)
        for u in report["removed"]:
            print("   - dropped from the sitemap: " + u)

        if report["first_run"]:
            print("   first run: %s, nothing submitted. Check Search Console coverage by hand."
                  % ("baseline not saved (--dry-run)" if args.dry_run else "baseline saved"))
            submit = list(record["urls"]) if args.all else []
        else:
            for u in report["new"]:
                print("   + new: " + u)
            for u in report["changed"]:
                print("   ~ changed: " + u)
            submit = list(record["urls"]) if args.all else report["new"] + report["changed"]
            search_console += [(target["host"], "new", u) for u in report["new"]]
            search_console += [(target["host"], "changed", u) for u in report["changed"]]

        if submit:
            if args.dry_run:
                print("   IndexNow: --dry-run, %d URLs not submitted" % len(submit))
            elif not target.get("indexnow_key"):
                print("   IndexNow: no valid key, skipped")
            else:
                status, detail = submit_indexnow(target, submit)
                ok = status in (200, 202)
                print("   IndexNow: %d URLs -> HTTP %s%s" % (len(submit), status, "" if ok else " " + detail))
        elif not report["first_run"]:
            print("   nothing changed, nothing to submit")

    for app in filter(selected, apps):
        print("\n== %s (Play: %s)" % (app["name"], app["package"]))
        report, record = scan_play(app, state["apps"].get(app["package"], {}))
        state["apps"][app["package"]] = record
        for lang, t in report["languages"].items():
            print("   %s: %s" % (lang, t))
        for w in report["warnings"]:
            print("   ! " + w)
        # Without a site scan this question can't be answered.
        pages = sorted(set(play_links.get(app["name"], [])))
        if pages:
            print("   indexable web pages linking to this listing: %d (%s ...)" % (len(pages), pages[0]))
        elif sites_scanned:
            print("   ! no indexable page links to this app's Play listing "
                  "-- in web search the listing is its only presence")

    if search_console:
        print("\n== Search Console 'Request indexing' (~%d per property per day, new pages first)"
              % SEARCH_CONSOLE_DAILY_QUOTA)
        for host, kind, u in search_console:
            print("   [%s] %s" % (kind, u))

    if not args.dry_run:
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n", "utf-8")
        print("\nstate: %s" % state_path)


if __name__ == "__main__":
    main()
