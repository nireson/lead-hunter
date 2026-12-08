# lead-hunter

Pulls job postings, freelance gigs, RFPs and calls for pitches from RSS feeds and public APIs, has an LLM turn each one into structured data, filters them against criteria you set in a YAML file, and hands you a sorted Excel workbook. It runs on Claude or on a local model through Ollama.

![The demo run in a terminal, then the workbook's All leads, Overview and Filtered out sheets](docs/demo.gif)

Try it without an API key or network access:

```bash
git clone https://github.com/nireson/lead-hunter.git && cd lead-hunter
uv sync
uv run lead-hunter demo        # writes output/demo-leads.xlsx from bundled sample data
```

## Why I built this

The best-paid journalism work I've found rarely shows up on the big job sites. It's in association career-center feeds, newsletter roundups, Mastodon hashtags and calls for pitches that circulate for a week and disappear. Checking all of those by hand every few days took hours, and most of what I read was noise: discussion posts, internships, onsite jobs, or rates I wouldn't take. I wrote the first version to do that reading for me and only show me remote work that cleared my rate.

This version pulls the specifics out into a config file, so the same pipeline works for any kind of lead. The examples cover journalism work, freelance Python gigs, and contract work and funding notices for a small agency.

## What you get

A workbook that opens on an **Overview** sheet: the criteria the run used, the funnel from items collected to leads kept, per-source counts and anything that went wrong.

![Overview sheet: criteria, funnel and sources](docs/overview.png)

The **All leads** sheet has one row per lead, sorted so stated, higher pay comes first. Pay is in two numeric columns (Min and Max $/hr) so Excel's sort and number filters work. Next to them is the pay wording quoted from the post and how the hourly figure was worked out. Estimates from per-word or per-piece rates show with a `~`. Dates are real date cells, and each row links to the posting with tracking parameters removed. The link-check column is colored: green for a link that loaded, amber for one the site blocked or that `robots.txt` told the tool not to fetch.

![All leads sheet](docs/workbook.png)

**Pay stated** and **Pay not stated** split the same rows. **Filtered out** lists everything the run dropped, with the stage and the reason ("pay $16/hr < $50/hr", "not remote (onsite)", "dead link (HTTP 404)", "contains excluded keyword 'unpaid'"), so you can check the filter instead of trusting it.

The screenshots and GIF come from the offline demo, which uses fictional organizations and `.example` domains. `scripts/make_demo.sh` regenerates them.

## Running it for real

Requires [uv](https://docs.astral.sh/uv/) and Python 3.11+.

```bash
uv run lead-hunter check-config examples/journalism.yaml          # validate, show what it will do
uv run lead-hunter run -c examples/journalism.yaml --collect-only # see what comes in; no LLM calls
```

With Claude (the default in the example configs):

```bash
cp .env.example .env        # add your ANTHROPIC_API_KEY
uv run --env-file .env lead-hunter run -c examples/journalism.yaml
```

With a local model through [Ollama](https://ollama.com), no key and nothing sent to a cloud API:

```bash
ollama pull qwen3.5:9b
uv run lead-hunter run -c examples/journalism.yaml --ollama qwen3.5:9b
# or put the model in the config: see examples/ollama.yaml
```

Any OpenAI-compatible server works the same way (LM Studio, vLLM, OpenAI): set `llm.provider: openai`, `base_url`, `model`, and `api_key_env` if it needs a key.

Each run writes `output/<name>-<date>.xlsx`. A second run on the same day writes `-2.xlsx` instead of overwriting the first. Other flags: `--no-validate` skips the link check, `--no-state` ignores the cache of already-processed posts, `-o path.xlsx` sets the output file, `-v` shows why each lead was dropped. `run` exits with status 1 if every source failed or an LLM batch failed (`--strict`: if any source failed), so a cron job notices.

### One real run

On 2026-12-08 I ran `examples/journalism.yaml` against the live feeds with `--ollama qwen3.5:9b` on a Mac:

```
Sources
    25  JournalismJobs.com
     1  Substack: journojobs  (19 older than lookback)
     2  Substack: whatedswant  (18 older than lookback)
     0  Mastodon journa.host #journojobs  (3 older than lookback)
     0  Mastodon mastodon.social #callforpitches  (6 older than lookback)
     1  Mastodon mastodon.social #mediajobs  (39 older than lookback)

Funnel
    29  collected
    27  after keyword/date/duplicate filter  (-2)
    27  not seen in an earlier run
    39  opportunities the model found  (+12)
    15  meet your criteria  (-24)
    14  after de-duplication  (-1)
    12  after link check  (-2)
        links: 9 OK, 3 flagged
```

The count goes up at the model step because the two newsletter issues are roundups: each was split into parts and came back as a couple of dozen separate calls for pitches. Most of what was dropped at the criteria step was onsite (20 of 24); the rest paid under $50/hr. The run took about 7.5 minutes, nearly all of it the local model working through 22,000 input and 22,000 output tokens, and cost nothing. It also showed what a 9B local model gets wrong: one per-piece range ("$25-$400") came out as $3-50/hr, which is why estimates are marked and the original wording sits next to them.

The fetched posts and the workbook stay on my machine; only these counts are here.

## How it works

```mermaid
flowchart LR
    A[Sources<br/>RSS, Substack,<br/>Mastodon, HN] -->|PoliteClient:<br/>robots.txt, rate limits| B[Raw posts]
    B --> C[Pre-filter<br/>date, keywords,<br/>duplicates]
    C --> D[Seen cache<br/>skip posts already<br/>read by the model]
    D --> E[LLM extraction<br/>Claude or Ollama,<br/>JSON schema]
    E --> F[Criteria filter<br/>pay, remote, type,<br/>confidence]
    F --> G[Dedupe +<br/>link check]
    G --> H[Excel workbook]
```

1. **Collect.** Each source is fetched concurrently. All HTTP goes through one client that reads `robots.txt` once per host and obeys it, spaces requests to the same host (2 seconds by default, longer if the site sets `Crawl-delay`), and retries 429/5xx a couple of times, honoring `Retry-After`. Error messages say what went wrong: DNS failure, `robots.txt` disallows, HTTP 404, or a feed URL that serves an HTML page.
2. **Pre-filter.** Items older than the lookback window, items matching exclude keywords, and the same posting seen twice (by URL, or by title within one feed) are dropped before any tokens are spent.
3. **Extract.** Batches go to the model with a JSON schema enforced through structured outputs. The model says whether each post is a real opening, who is hiring, the most specific link, and the pay *as written*: the numbers, the currency and the unit (hour, day, month, year, word or piece). Newsletter roundups (`roundup: true`) are split into parts and the model returns one lead per opportunity in each part. If a reply is cut off at `max_tokens`, the batch is split in half and retried.
4. **Convert pay in code.** Salaries divide by 2,080 hours, monthly pay by 173, day rates by 8. Per-word and per-piece rates use the model's estimate of hours per piece and are marked as estimates. Non-USD amounts are kept as stated and not converted.
5. **Filter.** Pay, remote and lead-type thresholds are applied in Python, not in the prompt; the model only judges whether the kind of work fits your description. A pay range passes if its top end clears your minimum. Leads with no stated pay are kept or dropped by `include_unknown_pay`.
6. **Check links.** Dead links and links that redirect to a generic `/careers` page are dropped. Links a site blocks bots from (401/403/429), that time out or return 5xx, or that `robots.txt` disallows are kept and flagged.
7. **Export** the workbook described above. Posts the model answered for go into a small SQLite cache so the next run skips them. A batch that failed is not cached, so it's retried next time.

## Configuration

A config has a profile (a plain-language description sent to the model), criteria, and a list of sources. Unknown keys are errors, so a typo like `min_hourly_rte` is caught with a suggestion instead of silently doing nothing.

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
  remote_only: true
  lead_types: [freelance, contract, parttime]

sources:
  - type: rss
    url: https://weworkremotely.com/categories/remote-back-end-programming-jobs.rss
    limit: 30
  - type: hackernews
    thread: who_is_hiring      # this month's "Ask HN: Who is hiring?", found automatically
    query: contract
  - type: mastodon
    instance: mastodon.social
    hashtag: fedihire

output:
  path: "output/dev-gigs-{date}.xlsx"   # quote paths that contain {date}
```

| `criteria` key | What it does | Default |
| --- | --- | --- |
| `lookback_days` | Ignore items older than this | 14 |
| `include_keywords` | Cheap pre-filter: an item must mention at least one (whole words) | none |
| `exclude_keywords` | Drop items that mention any of these | none |
| `min_hourly_rate` | Minimum USD per hour, after conversion | none |
| `include_unknown_pay` | Keep leads that don't state pay | true |
| `remote_only` | Drop onsite and hybrid leads | false |
| `lead_types` | Any of `fulltime`, `parttime`, `freelance`, `contract`, `call_for_pitches`, `fellowship`, `rfp`, `grant`, `other` | all |
| `min_confidence` | Drop leads the model is unsure are real, open opportunities | 0.6 |

| Source type | Reads | Options |
| --- | --- | --- |
| `rss` | Any RSS or Atom feed | `url`, `limit`, `roundup` |
| `substack` | A Substack publication's public feed | `publication` (name or URL), `limit`, `roundup` |
| `mastodon` | A public hashtag timeline, no account needed | `instance`, `hashtag`, `limit` |
| `hackernews` | Comments through the Algolia API | `query`, `thread: who_is_hiring` or `story_id`, `limit` |

The `llm` block picks the backend (`provider: anthropic` or `openai`), `model`, `base_url`, `batch_size` (up to 20) and limits; `http`, `validation`, `output` and `state` cover the rest. Every source also takes `name` and `enabled`. Complete files: [`journalism.yaml`](examples/journalism.yaml), [`freelance-dev.yaml`](examples/freelance-dev.yaml), [`agency-leads.yaml`](examples/agency-leads.yaml), [`ollama.yaml`](examples/ollama.yaml).

## Adapting it

The journalism and developer configs are for one person looking for work. [`agency-leads.yaml`](examples/agency-leads.yaml) shows the other use: a small business looking for sales leads. It reads Federal Register funding notices that mention small businesses and Hacker News posts from companies that want contractors, and keeps RFPs, grants and contract work.

Pointing it at a different market is mostly config: describe the work in `profile`, set the thresholds in `criteria`, and list the feeds your market publishes (state and city procurement feeds, association job boards, trade newsletters, industry hashtags). New source types are small modules in `src/leadhunter/sources/`. A typical custom setup adds a scheduled run, delivery by email or to a shared drive, or a Google Sheet instead of a workbook.

If you want a version of this set up for your business, get in touch through my GitHub profile.

## Stack

- Python 3.11+, managed with uv; dependencies locked in `uv.lock`
- [Anthropic Python SDK](https://github.com/anthropics/anthropic-sdk-python) with structured outputs, or any OpenAI-compatible API over httpx (Ollama, LM Studio, vLLM)
- httpx for HTTP, `urllib.robotparser` for robots.txt, feedparser and BeautifulSoup for feeds and HTML
- Pydantic for config and data models, PyYAML for config files
- openpyxl for the workbook, SQLite for the seen-posts cache
- pytest with recorded synthetic fixtures (no live network in tests), ruff, GitHub Actions

```
src/leadhunter/
  cli.py         run / demo / check-config commands
  config.py      YAML schema (pydantic) and readable config errors
  http.py        PoliteClient: robots.txt, per-host spacing, retries
  sources/       rss.py, mastodon.py, hackernews.py
  extract.py     prompt, schema, Claude and OpenAI-compatible backends, pay conversion
  filters.py     pre-filter, roundup splitting, criteria, URL normalization, dedupe
  validate.py    link checking
  export.py      Excel workbook
  pipeline.py    wires the stages together
  fixtures.py    offline HTTP transport used by the demo and tests
  demo_data/     synthetic feeds, routes and recorded model answers
scripts/
  make_demo.sh        regenerates docs/demo.gif and the screenshots
  render_workbook.py  draws a workbook sheet as HTML for headless-browser screenshots
```

## Limitations

- **Feeds and APIs only.** There is no generic HTML scraper. Job-board markup changes often and many boards forbid scraping, so a board without a feed or API isn't covered. Reddit and Bluesky, which my original personal version read, are not included: Reddit's robots.txt disallows all crawlers, and the original version needed account credentials for both, which doesn't fit a clone-and-run tool.
- **Feeds rot.** Some sites advertise an RSS link that serves HTML, or stop updating a feed, and hashtags go quiet. Those show up as source errors or as "0 items (N older than lookback)" in the run output rather than failing the run.
- **Per-piece pay is an estimate.** Turning "$1.50/word" into an hourly figure depends on the model's guess at the hours a piece takes. Those cells are marked `~` and the workbook says how each figure was worked out.
- **The model can be wrong.** It occasionally misreads who is hiring or whether a post is still open, and small local models are less careful than Claude Haiku. The confidence score, the "Why it matched" column and the Filtered out sheet help, but check before you apply.
- **Link checks are shallow.** A 200 response means the page exists, not that the posting is still open.
- **One request at a time per host.** Requests to the same host are serialized for politeness, so one slow host slows link checks for every lead on it. That's fine at tens to low hundreds of leads per run.
- No scheduler is built in; run it from cron or a CI schedule if you want it daily. Paths in a config are relative to the directory you run it from.

## License

MIT. Copyright (c) 2026 Nelson Ireson.
