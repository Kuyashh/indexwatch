# indexwatch

A small, dependency-free command-line tool that audits how your sites look to
search engines and tells [IndexNow](https://www.indexnow.org/) (Bing, Yandex,
Seznam, Naver and others) **only about pages whose content actually changed**.

It grew out of maintaining a handful of small business sites and Android apps,
where "why isn't this page indexed?" kept coming down to the same few mistakes.

## What it checks

For every site in the config:

- **robots.txt**: reachable, has a `Sitemap:` line, doesn't block the whole site.
- **Sitemaps**: follows sitemap indexes; every listed URL must answer `200`
  without redirecting.
- **Every page**: `noindex` (meta or `X-Robots-Tag`) while listed in the
  sitemap, missing or foreign `canonical`, missing or over-long `<title>` and
  meta description.
- **Orphans**: indexable internal pages that are linked but missing from the
  sitemap.
- **www duplicate**: `www.` answering `200` instead of a `301` to the apex.
- **IndexNow key file**: present and correct before anything is submitted.
- **Change detection**: hashes the *visible text* of each page (scripts and
  styles ignored, so build hashes don't count as changes) and compares it with
  the previous run. New and changed URLs are submitted to IndexNow and printed
  as a list to request in Google Search Console, new pages first.

Optionally, for Android apps:

- **Google Play listing titles** per language, with a warning while a recent
  title change is still settling (28 days), and whether any indexable web page
  links to the listing at all.

Google does not support IndexNow and retired its sitemap ping endpoint in 2023;
its counterpart is "Request indexing" in Search Console (about 10 URLs per
property per day), which is why indexwatch prints that list for you.

## Install

Python 3.9+ and nothing else.

```bash
pip install git+https://github.com/Kuyashh/indexwatch
```

or just download `indexwatch.py` and run it with `python3`.

## Use

```bash
cp indexwatch.example.json indexwatch.json   # edit hosts, keys, apps
indexwatch --dry-run        # first run: audit + save a baseline
indexwatch                  # later runs: submit new/changed pages
indexwatch example.com      # one target only
indexwatch --all            # submit every URL, changed or not
```

The first run only records a baseline; nothing is submitted. State is kept in
`indexwatch.state.json` next to the config (`--state` to move it).

### Config

```json
{
  "sites": [
    { "name": "example", "host": "example.com", "indexnow_key": "your-key" }
  ],
  "apps": [
    { "name": "example-app", "package": "com.example.app", "languages": ["en", "de"] }
  ]
}
```

`indexnow_key` is optional; without it the audit still runs and nothing is
submitted. The key file must be served at `https://<host>/<key>.txt`.

### Output

```
== example (example.com)
   sitemap: 18 URLs
   ! https://example.com/services/: title too long (81 chars, ~60 shown)
   ? indexable but not in the sitemap: https://example.com/old-landing/
   + new: https://example.com/blog/launch/
   IndexNow: 1 URLs -> HTTP 202

== Search Console 'Request indexing' (~10 per property per day, new pages first)
   [new] https://example.com/blog/launch/
```

## Tests

```bash
python3 -m unittest discover -s tests
```

## Who made it

Built by [AskarTech](https://askartech.net), a small software studio in Denizli,
Turkey, to keep its own and its clients' sites indexed.

## License

MIT
