# lead-hunter

Pulls job postings, freelance gigs and calls for pitches from RSS feeds and public APIs, has Claude turn each one into structured data, filters them against criteria you set in a YAML file, and hands you a sorted Excel workbook.

<!-- TODO: record docs/demo.gif. Suggested: run `uv run lead-hunter demo` in a terminal
     sized to ~100x30, then open output/demo-leads.xlsx and scroll the "All leads" sheet.
     Record with a screen recorder (e.g. Kap or asciinema + agg), keep it under 1 MB,
     then uncomment the image line below. -->
<!-- ![Demo: lead-hunter run and the resulting workbook](docs/demo.gif) -->

[![CI](https://github.com/nireson/lead-hunter/actions/workflows/ci.yml/badge.svg)](https://github.com/nireson/lead-hunter/actions/workflows/ci.yml)

## Why I built this

The best-paid journalism work I've found rarely shows up on the big job sites. It's in association career-center feeds, newsletter roundups, Mastodon hashtags and calls for pitches that circulate for a week and disappear. Checking all of those by hand every few days took hours, and most of what I read was noise: discussion posts, internships, onsite jobs, or rates I wouldn't take. I wrote the first version to do that reading for me and only show me remote work that cleared my rate. This version pulls the journalism specifics out into a config file, so the same pipeline works for any kind of lead. One example config looks for journalism work, the other for freelance Python and automation gigs.

## Quickstart

Requires [uv](https://docs.astral.sh/uv/) and Python 3.11+.

```bash
git clone https://github.com/nireson/lead-hunter.git
cd lead-hunter
uv sync

# Offline demo: synthetic fixtures + recorded model answers. No network, no API key.
uv run lead-hunter demo
# -> output/demo-leads.xlsx

# Tests and lint
uv run pytest
uv run ruff check .
```

Running it for real:

```bash
cp .env.example .env        # add your ANTHROPIC_API_KEY
uv run lead-hunter check-config examples/journalism.yaml
uv run lead-hunter run -c examples/journalism.yaml --collect-only   # see what comes in, no LLM calls
uv run --env-file .env lead-hunter run -c examples/journalism.yaml
```

Other useful flags: `--no-validate` skips the link check, `--no-state` ignores the cache of already-processed leads, and `-o path.xlsx` sets the output file. `uv run lead-hunter demo --live-llm` sends the demo's synthetic leads to Claude instead of replaying recorded answers.

## How it works

```mermaid
flowchart LR
    A[Sources<br/>RSS, Substack,<br/>Mastodon, HN] -->|PoliteClient:<br/>robots.txt, rate limits| B[Raw leads]
    B --> C[Pre-filter<br/>date, keywords,<br/>cross-post dedupe]
    C --> D[Seen cache<br/>skip leads already<br/>sent to the LLM]
    D --> E[Claude Haiku<br/>structured extraction]
    E --> F[Criteria filter<br/>pay, remote, type,<br/>confidence]
    F --> G[Dedupe +<br/>link check]
    G --> H[Excel workbook]
```

1. **Collect.** Each source in the config is fetched concurrently. All HTTP goes through one client that reads `robots.txt` once per host and obeys it, spaces requests to the same host (2 seconds by default, longer if the site sets `Crawl-delay`), and retries 429/5xx a couple of times, honoring `Retry-After`.
2. **Pre-filter.** Old items, items matching exclude keywords, and the same posting cross-posted to several feeds are dropped before any tokens are spent.
3. **Extract.** Batches of leads go to Claude (`claude-haiku-5-5` by default) with a JSON schema enforced through structured outputs. The model describes each post: is it a real opening, who is hiring, the most specific link, pay as stated, and pay converted to dollars per hour.
4. **Filter.** Your thresholds are applied in plain Python, not in the prompt. A pay range passes if its top end clears your minimum. Leads with no stated pay are kept or dropped depending on `include_unknown_pay`.
5. **Check links.** Dead links and links that redirect to a generic `/careers` page are dropped. Links a site blocks bots from (401/403/429) or that `robots.txt` disallows are kept and flagged so you can check them yourself.
6. **Export.** A workbook with "All leads", "Pay stated", "Pay not stated" and "Summary" sheets, sorted so stated, higher pay comes first.

## Configuration

A config has a profile (plain-language description sent to the model), criteria, and a list of sources:

```yaml
profile:
  name: Freelance Python and automation gigs
  description: |
    Freelance or contract Python, data pipeline and LLM integration work for small teams.

criteria:
  lookback_days: 7
  include_keywords: ["python", "automation", "llm"]
  exclude_keywords: ["equity only", "unpaid"]
  min_hourly_rate: 75
  include_unknown_pay: true
  remote_only: true
  lead_types: [freelance, contract, parttime]

sources:
  - type: rss
    url: https://weworkremotely.com/categories/remote-programming-jobs.rss
  - type: hackernews
    query: freelance python
  - type: mastodon
    instance: mastodon.social
    hashtag: fedihire
```

Source types: `rss` (any RSS/Atom feed), `substack` (a publication's public feed), `mastodon` (public hashtag timeline) and `hackernews` (comment search through the Algolia API, optionally scoped to one thread with `story_id`). See [`examples/journalism.yaml`](examples/journalism.yaml) and [`examples/freelance-dev.yaml`](examples/freelance-dev.yaml) for complete files.

## Stack

- Python 3.11+, managed with uv; dependencies locked in `uv.lock`
- [Anthropic Python SDK](https://github.com/anthropics/anthropic-sdk-python) with structured outputs (JSON schema) for extraction
- httpx for HTTP, `urllib.robotparser` for robots.txt, feedparser and BeautifulSoup for feeds and HTML
- Pydantic for config and data models, PyYAML for config files
- openpyxl for the workbook, SQLite for the seen-leads cache
- pytest with recorded synthetic fixtures (no live network in tests), ruff, GitHub Actions

```
src/leadhunter/
  cli.py         run / demo / check-config commands
  config.py      YAML schema (pydantic)
  http.py        PoliteClient: robots.txt, per-host spacing, retries
  sources/       rss.py, mastodon.py, hackernews.py
  extract.py     Claude extraction + replay extractor for offline runs
  filters.py     pre-filter, criteria, URL normalization, dedupe
  validate.py    link checking
  export.py      Excel workbook
  pipeline.py    wires the stages together
  fixtures.py    offline HTTP transport used by the demo and tests
  demo_data/     synthetic feeds, routes and recorded model answers
```

## Limitations

- **Feeds and APIs only.** There is no generic HTML scraper. Job-board markup changes often and many boards forbid scraping, so a board without a feed or API isn't covered. Reddit and Bluesky, which my original personal version read, are not included: Reddit's robots.txt disallows all crawlers, and the original version needed account credentials for both, which doesn't fit a clone-and-run tool.
- **Feeds rot.** Some sites advertise an RSS link that actually serves HTML, or stop updating a feed. Those show up as source errors in the run output rather than failing the run.
- **Pay normalization is an estimate.** Converting "$1.50/word" or "$600 per piece" to an hourly figure depends on the model's guess at the hours involved. The workbook shows the original wording next to the estimate.
- **The model can be wrong.** It occasionally misreads who is hiring or whether a post is still open. Confidence scores and the "Why it matched" column help, but check before you apply.
- **Link checks are shallow.** A 200 response means the page exists, not that the posting is still open. Links that return 5xx, 401/403/429 or time out are kept and flagged as unverified rather than dropped.
- **One request at a time per host.** Requests to the same host are serialized for politeness, so one slow host slows link checks for every lead on that host. That's fine at this scale (tens to low hundreds of leads per run).
- No scheduler is built in; run it from cron or a CI schedule if you want it daily.

## License

MIT. Copyright (c) 2026 Nelson Ireson.
