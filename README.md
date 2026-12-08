# lead-hunter

Pulls contract leads, grants, RFPs, job postings and calls for pitches from RSS feeds and public APIs, has an LLM turn each one into structured data, filters them against criteria you set in a YAML file, and hands you a sorted Excel workbook. It runs on Claude or on a local model through Ollama.

![Six steps from a real run on 2026-12-08 public bid data: the site contractor's config, the run, the All leads sheet, the Overview's top leads, the funnel and sources, and the Filtered out sheet](docs/demo.gif)

Try it without an API key or network access:

```bash
git clone https://github.com/nireson/lead-hunter.git && cd lead-hunter
uv sync
uv run lead-hunter demo --agency   # small-business sample: grants, city RFPs, contract posts
uv run lead-hunter demo            # journalism sample: jobs and calls for pitches
```

Both write a workbook to `output/`. The sample data is fictional and the model's answers are replayed, so nothing is fetched and no model is called.

On live feeds it does the same job: on 2026-12-08, with a local qwen3.5:9b model, the agency config took 23 posts to 10 leads in about 4.5 minutes. I judged 8 of the 10 on target, and the 2 misses led to a code fix. A real town's bid feed went through it too. Details are in [Real runs](#real-runs).

**Running a small business?** Skip to [Adapting it](#adapting-it) for a real town's bid feed and a landscaping example, and to [what a setup involves](#if-you-want-this-for-your-business).

## You write this, you get this

The whole setup for a small agency looking for contracts and funding is a file like this (trimmed from [`agency-leads.yaml`](examples/agency-leads.yaml)):

```yaml
profile:
  name: Contract work and funding for a small automation agency
  description: |
    Contracts and RFPs for websites, internal tools, data pipelines and AI
    integrations, companies asking for contractors, and grants a small
    for-profit business can apply for. Not staff jobs, not hardware.
criteria:
  min_hourly_rate: 90
  lead_types: [contract, freelance, rfp, grant, other]
sources:
  - type: grantsgov
    categories: [business_and_commerce, information_and_statistics]
  - type: hackernews
    thread: who_is_hiring
    query: contractor
```

And a run gives you a workbook like this one, from the site-contractor config on SAM.gov and LA RAMP bids retrieved 2026-12-08:

![All leads sheet from a real run: nine open site-work bids from the VA, LA Public Works, the Forest Service, NOAA and LA County, with due dates and days left](docs/site-contractor-leads.png)

## Why I built this

The best-paid journalism work I've found rarely shows up on the big job sites. It's in association career-center feeds, newsletter roundups, Mastodon hashtags and calls for pitches that circulate for a week and disappear. Checking all of those by hand every few days took hours, and most of what I read was noise: discussion posts, internships, onsite jobs, or rates I wouldn't take. I wrote the first version to do that reading for me and only show me remote work that cleared my rate.

This version pulls the specifics out into a config file, so the same pipeline works for any kind of lead. The examples cover journalism work, freelance Python gigs, and contract work and funding notices for a small agency.

## What you get

A workbook that opens on an **Overview** sheet: the top five leads with links and deadlines, then the criteria the run used, the funnel from items collected to leads kept (drawn as bars in Excel), what each link-check result means, per-source counts and anything that went wrong.

![Overview sheet from the real site-contractor run: top leads, criteria, the funnel from 34 notices to 9 leads, and counts by source](docs/overview.png)

The **All leads** sheet has one row per lead:

- **Order.** Hourly rates (stated or estimated) first, highest top end on top; then bids, grants and project budgets by deadline, soonest first; then leads that don't state pay.
- **Link and link check** sit right after the title and organization, so you can open a lead without scrolling. The check is green for a link that loaded and amber for one the site blocked or that `robots.txt` told the tool not to fetch.
- **Deadline** comes right after the type and is shaded orange when it is a week or less away.
- **Pay** is in two numeric columns (Min and Max $/hr), so Excel's sort and number filters work, next to the pay wording quoted from the post and a column saying how the hourly figure was worked out.
- **Estimates** from per-word or per-piece rates show with a `~`. A grant award, a bid's contract value or a project budget stays the amount the post states, not an hourly rate.
- **Housekeeping.** Dates are real date cells, links have tracking parameters removed, and the sheets print landscape, one page wide, with the header row repeated.

Here it is for the video-studio config, on SAM.gov, Grants.gov, NYC City Record and LA RAMP data from the same day:

![All leads sheet from a real run: five media and communications leads from the NEA, Port of Long Beach, Ginnie Mae, the Housing Authority of LA and the NEH](docs/video-studio-leads.png)

**Pay stated** and **Pay not stated** split the same rows. **Filtered out** lists everything the run dropped, with the stage and the reason ("pay $16/hr < $50/hr (post says: $16/hour)", "you may not be eligible: open only to public libraries", "deadline passed (2026-11-13)", "dead link (HTTP 404)", "contains excluded keyword 'janitorial'"), so you can check the filter instead of trusting it. The stage column is tinted so rows group at a glance. Rows on every sheet are sized to their wrapped text, so the sheets read the same in Excel, Numbers or Google Sheets.

The screenshots and GIF come from real public data: the 2026-12-08 snapshot in `snapshots/`, replayed offline with the qwen3.5:9b answers recorded when I ran both configs live that day (sources and licenses in [SOURCES.md](SOURCES.md)). The Why it fits column is model output. They aren't Excel screenshots: `scripts/render_workbook.py` draws each sheet as HTML from the workbook's own cells, widths and styles, and `scripts/make_demo.sh` screenshots that with headless Chrome. The All leads images show the first six columns; the rest (link, link check, pay, source, dates, confidence, summary) continue to the right.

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

Any OpenAI-compatible server works the same way (LM Studio, vLLM, OpenAI): set `llm.provider: openai`, `base_url`, `model`, and `api_key_env` if it needs a key. With a local reasoning model, also set `reasoning_effort: none`. Without it a model like qwen3.5 thinks before every answer: in one test a two-post batch took 106 seconds and 4,800 output tokens with thinking on, and 10 seconds and 640 tokens with it off. The tool sends `none` automatically when `base_url` is an Ollama server on port 11434.

Each run writes `output/<name>-<date>.xlsx` and never overwrites an earlier workbook (a second run writes `-2.xlsx`). The output path is checked before anything is fetched, so a typo in `-o` fails in the first second, not after the model has done its work. Other flags: `--no-validate` skips the link check, `--no-state` ignores the seen-posts cache, `-v` logs each step and why each lead was dropped (`lead-hunter run -v -c ...` and `lead-hunter -v run -c ...` both work). In a terminal, a run prints one line per stage as it goes ("Model: batch 3/9..."), so a long local-model run doesn't look stuck. With a local model, the tool checks that the server is up and has the model before it fetches anything. `run` exits with status 1 if every source failed or an LLM batch failed (`--strict`: if any source failed).

To run it every morning, a cron line is enough:

```cron
# 7:00 every weekday; the workbook lands in output/ with the date in its name
0 7 * * 1-5  cd ~/lead-hunter && ~/.local/bin/uv run --env-file .env lead-hunter run -c examples/agency-leads.yaml >> output/cron.log 2>&1
```

Cron runs with a short `PATH`, so give the full path to `uv` (`which uv` prints it).

### Real runs

These runs were made on my machine against the live feeds on 2026-12-08, with `--ollama qwen3.5:9b`. The fetched posts and the workbooks stay on my machine; only these counts are here.

| Config | Sources | Collected | Model found | Kept | Links OK / flagged | Time |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| `journalism.yaml` | JournalismJobs, 2 Substack roundups, 3 Mastodon hashtags | 29 | 39 | 12 | 9 / 3 | ~7.5 min |
| `agency-leads.yaml` | 2 Grants.gov searches, 2 HN hiring-thread searches | 29 | 16 | 12 | 11 / 1 | ~4 min |
| `agency-leads.yaml`, later the same day | same | 23 | 16 | 10 | 10 / 0 | ~4.5 min |
| `freelance-dev.yaml` | 2 We Work Remotely feeds, HN hiring thread, 2 Mastodon hashtags | 120 | 21 | 3 | 3 / 0 | ~8.5 min |
| [`town-bids.yaml`](examples/town-bids.yaml) | One town's bids and RFPs feed (Griffith, Indiana) | 2 | 1 | 0 | - | ~1 min |

**The town feed is the case most small businesses will meet first.** It carries only a title and a link for each bid: no date, no description. The previous version sent just those titles to the model, and a test run with it kept the "Erie Lackawanna Bike Trial Bid" as a confident lead with no deadline, though its page says bids were due August 18, 2026. Now, for feed items with almost no text, the tool reads the posting page (the site allows it, with a 15-second crawl delay) and gives the model that text. In the run above, the model read the due date from the page and the bid was dropped as "deadline passed (2026-08-18)"; the other bid, for refuse collection, was rejected as the wrong kind of work for a site-work contractor. Zero leads is the right answer for that feed that day, and the Filtered out sheet shows why.

**Counts swing from run to run**, and not only because new posts appear. The HN search for "contractor" returned 20 comments in the first agency run, 14 in the later one and as few as 4 in another run that day, with no config change. If you clone this and get fewer leads than the table, that's the feeds, not a broken install. The developer config is the thinnest: in its run, 43 of the 120 posts got past the keyword filter, all 3 leads came from HN, and the two Mastodon hashtags (80 posts) produced nothing, so they are now switched off in the example.

### What a 9B local model gets wrong, and what the code does about it

- It sometimes copies the pay ("$0.40/word") but leaves the numbers empty. The tool reads dollar amounts and the unit from the copied wording itself, so that lead is still checked against your minimum instead of slipping through as "pay not stated". If it can't read the amount, the How $/hr column says "amount not read; check the post".
- It rejects posts on job type or location even though the prompt says not to ("Fits Python skills but is a full-time role in Belgium"). When the stated reason is only about logistics and says the skills fit, the tool keeps the lead and lets your `lead_types` and `remote_only` settings decide.
- It labels eligibility problems ("open only to nonprofits") as "not an open opportunity" and prefixes its reasons with "Included:" or "Excluded:". Those labels are stripped and the reasons filed as "you may not be eligible".
- It guesses hours per piece low, and once turned "$25-$400" into $3-50/hr. Estimates are marked `~` and have a floor (see below).
- It reads "Project budget $18,000, about 6 weeks" as $18,000 per piece with no hours, which an 8-hour default would have turned into $2,250/hr at the top of the sheet. A per-piece amount of $2,000 or more on a contract-style lead (or one that says budget, project or fixed price) is now kept as a project budget with no hourly rate unless the model or the wording gives the hours.
- It judges a title-only bid ("Erie Lackawanna Bike Trial Bid") as open with 0.85 confidence. For feed items with almost no text, the tool reads the posting page first, and also finds the due date on that page in code, so a past deadline is dropped even if the model misses it. If the page can't be read, confidence is capped at 60% and the Why column says the lead was judged from its title only.
- It rejects Grants.gov forecasts ("not yet open") even though an early notice is what a small business wants for planning a bid. Grants.gov marks forecasts, so the code keeps them, tags them `forecast` and says so in the Why column.
- It once named an HN poster's job title ("Director of Coders", from a Telegram handle) as the organization. For HN posts, a name that appears nowhere in the post gives way to the company at the start of the header.

Getting the agency config right took a few passes. My first version read Federal Register notices, which turned out to be almost all paperwork (Medicare premiums, closed NIH meetings), and the model rightly rejected every one. Grants.gov's search API returns actual funding calls, but a plain "SBIR" search is mostly NIH lab research, so the example filters by category and searches the exact phrase. The profile also has to say plainly that funding the agency can apply for itself counts; without that line the model rejected every grant as "not a contract for automation work."

<details><summary>Notes from real runs: what the leads were and what a run costs</summary>

I went through the ten leads in the later agency run's workbook. Eight read as what the profile asks for: NSF's SBIR/STTR call, an AI coding-agent evaluation contract at up to $100/hr, and six contract engineering roles in AI, automation or full-stack work. One of those had the organization wrong: the model named the poster's job title ("Director of Coders") instead of the company. The other two were misses, both commission-only sales roles. They got through a rule I was testing that keeps leads the model rejected only over location or job type; their reasons also said the work didn't fit, so I tightened the rule and added both reasons to the tests. I judged these from the workbook's title, summary and pay columns, not by reading every post.

In the journalism run the count goes up at the model step because the two newsletter issues are roundups: each was split into parts and came back as a couple of dozen separate calls for pitches. Most of what the criteria dropped was onsite (20 of 24); the rest paid under $50/hr. The agency run's 12 leads were two federal funding calls (the Economic Development Administration's Build to Scale program and NSF's SBIR/STTR call) and ten HN posts the model read as contract work, one quoting up to $100/hr. Some of those are "full-time or contract" roles, which is how the posts describe themselves; worth a glance before pitching.

#### Raw output of the first journalism and agency runs

```
journalism.yaml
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

agency-leads.yaml
Sources
     4  Grants.gov - business, community and information programs  (21 older than lookback)
     2  Grants.gov - SBIR/STTR  (9 older than lookback)
    20  HN - hiring contractors
     3  HN - hiring freelancers
Funnel
    29  collected
    26  after keyword/date/duplicate filter  (-3)
    26  not seen in an earlier run
    16  opportunities the model found  (-10)
    12  meet your criteria  (-4)
    12  after de-duplication
    12  after link check
```

#### What a run costs on Claude

The default model is Claude Haiku 5.5, at $0.10 per million input tokens and $0.50 per million output. The local runs above used about 22,000 in and 22,000 out (journalism) and 16,000 in and 9,000 out (agency). At those prices that's about 1.3 cents and 0.6 cents a run. Claude's tokenizer counts text differently from qwen's, so treat that as an estimate. A daily run comes to well under a dollar a month. `llm.max_items_per_run` (200 by default) caps how many new posts one run sends to the model; anything over the cap waits for the next run.

</details>

## How it works

```mermaid
flowchart LR
    A[Sources<br/>RSS, Substack,<br/>Mastodon, HN,<br/>Grants.gov] -->|PoliteClient:<br/>robots.txt, rate limits| B[Raw posts]
    B --> C[Pre-filter<br/>date, keywords,<br/>duplicates]
    C --> D[Seen cache<br/>skip posts already<br/>read by the model]
    D --> P[Thin posts:<br/>read the<br/>posting page]
    P --> E[LLM extraction<br/>Claude or Ollama,<br/>JSON schema]
    E --> F[Criteria filter<br/>pay, remote, type,<br/>confidence]
    F --> G[Dedupe +<br/>link check]
    G --> H[Excel workbook]
```

1. **Collect.** Each source is fetched concurrently. All HTTP goes through one client that reads `robots.txt` once per host and obeys it, spaces requests to the same host (2 seconds by default, longer if the site sets `Crawl-delay`), and retries 429/5xx a couple of times, honoring `Retry-After`. Error messages say what went wrong: DNS failure, `robots.txt` disallows, HTTP 404, or a feed URL that serves an HTML page.
2. **Pre-filter.** Items older than the lookback window, items matching exclude keywords, and the same post collected twice (by URL, or by title and opening text within one feed) are dropped before any tokens are spent.
3. **Read thin posts.** Many city and county bid feeds carry only a title and a link. For a feed item with almost no text, the tool fetches its posting page through the same polite client, keeps the main content (no menus or footers), and reads any due date on it in code. The link check later reuses that response instead of fetching the page again. Turn it off with `llm.read_thin_posts: false`.
4. **Extract.** Batches go to the model with a JSON schema enforced through structured outputs. The model says whether each post is a real opening, who is hiring, the most specific link, and the pay *as written*: the numbers, the currency and the unit (hour, day, month, year, word or piece). Newsletter roundups (`roundup: true`) are split into parts and the model returns one lead per opportunity in each part. If a reply is cut off at `max_tokens`, the batch is split in half and retried.
5. **Convert pay in code.** Salaries divide by 2,080 hours, monthly pay by 173, day rates by 8. Per-word and per-piece rates use the model's estimate of hours per piece, but never faster than 100 finished words an hour or 4 hours a piece, because small models guess low (one said a 2,000-word reported feature takes 8 hours, which made $1.50/word look like $375/hr). These are marked as estimates; anything over $250/hr is flagged and sorted after real rates. Grant awards, contract values and project budgets (a per-piece amount of $2,000 or more on a contract, or one the post calls a budget) aren't turned into hourly rates unless the hours are stated. Non-USD amounts are kept as stated and not converted.
6. **Filter.** Pay, remote and lead-type thresholds are applied in Python, not in the prompt; the model only judges whether the kind of work fits your description. A posting the model called a contract but that quotes a yearly salary or mentions benefits, 401(k) or full-time hours, and never says contract or freelance, is relabeled full-time. A pay range passes if its top end clears your minimum. Leads with no stated pay are kept or dropped by `include_unknown_pay`. A lead whose deadline is before the day of the run is dropped as "deadline passed"; the prompt also asks the model to skip closed posts, but the date comparison happens in code. If the model gives no deadline, a due date read from the posting page is used.
7. **Check links.** Dead links and links that redirect to a generic `/careers` page or the site's home page are dropped. Links a site blocks bots from (401/403/429), that time out or return 5xx, or that `robots.txt` disallows are kept and flagged.
8. **Export** the workbook described above. Only after it is saved do the posts the model answered for go into a small SQLite cache, so the next run skips them. If the export fails or you stop the run during the link check, nothing is cached and the next run reads those posts again. A batch that failed is not cached either.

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
| `drop_past_deadlines` | Drop leads whose deadline has already passed | true |

| Source type | Reads | Options |
| --- | --- | --- |
| `rss` | Any RSS or Atom feed | `url`, `limit` (newest 100 by default; the run says how many more were cut), `roundup` |
| `substack` | A Substack publication's public feed | `publication` (name or URL), `limit`, `roundup` |
| `mastodon` | A public hashtag timeline, no account needed | `instance`, `hashtag`, `limit` |
| `hackernews` | Top-level comments through the Algolia API | `query`, `thread: who_is_hiring` or `story_id`, `limit` |
| `grantsgov` | Open and forecast federal funding through the public Grants.gov API; forecasts are kept and tagged `forecast` | `keyword`, `categories`, `eligibility`, `agencies`, `include_forecasts`, `details`, `limit` |

The `llm` block picks the backend (`provider: anthropic` or `openai`), `model`, `base_url`, `batch_size` (up to 20), `max_items_per_run`, `read_thin_posts` and other limits; `http`, `validation`, `output` and `state` cover the rest. Every source also takes `name` and `enabled`. Complete files: [`journalism.yaml`](examples/journalism.yaml), [`freelance-dev.yaml`](examples/freelance-dev.yaml), [`agency-leads.yaml`](examples/agency-leads.yaml), [`town-bids.yaml`](examples/town-bids.yaml), [`ollama.yaml`](examples/ollama.yaml). Mistyped values get a suggestion too (`lead_types: [contrac]` asks "Did you mean 'contract'?").

## Adapting it

The journalism and developer configs are for one person looking for work. [`agency-leads.yaml`](examples/agency-leads.yaml) shows the other use: a small business looking for sales leads. It reads open federal funding calls from Grants.gov and Hacker News posts from companies that want contractors, and keeps grants, RFPs and contract work. Federal contract RFPs are on SAM.gov, whose API needs a key, so that source isn't built in.

Pointing it at a different market is mostly config: describe the work in `profile`, set the thresholds in `criteria`, and list the feeds your market publishes (state and city procurement feeds, association job boards, trade newsletters, industry hashtags). [`town-bids.yaml`](examples/town-bids.yaml) is a working example on one real town's bid feed. Here is roughly what a landscaping company watching its own city and county would write; swap the placeholder URLs for your local bid feeds (CivicPlus and Municode town sites usually have one).

```yaml
profile:
  name: Grounds and landscaping bids
  description: |
    Public bids and requests for quotes for landscaping, grounds maintenance,
    tree work, irrigation and snow removal in our county. Not construction,
    not janitorial, not anything needing a general contractor's license.
criteria:
  lookback_days: 30
  include_keywords: ["landscaping", "landscape", "grounds", "mowing", "tree", "irrigation", "snow removal"]
  exclude_keywords: ["janitorial", "paving", "roofing"]
  lead_types: [rfp, contract]
sources:
  - type: rss
    name: City bids
    url: https://bids.example-city.gov/rss
  - type: rss
    name: County procurement
    url: https://procurement.example-county.gov/feed.xml
```

Keywords match whole words and only decide what the model gets to read, so the list can be loose; the model judges fit from the profile. New source types are small modules in `src/leadhunter/sources/`. A typical custom setup adds a scheduled run, delivery by email or to a shared drive, or a Google Sheet instead of a workbook.

### If you want this for your business

I set up this kind of lead search for small teams through [Tidemill](https://tidemillworks.com).

What I need from you: the kinds of work you bid on and the kinds you don't, the area you cover, your minimum job size or rate, and a few examples of leads you'd want and leads you'd throw away. Where you look for work now helps too, even if it's "I check the city website on Mondays."

What you get: a config written for your market and the feeds it actually publishes, a scheduled daily or weekly run, and the workbook delivered where your team already looks (email, a shared drive or a Google Sheet), with the newest bids and their deadlines at the top. After the first two weeks we look at what came in and what got filtered out, and tune it. You can reach me through [tidemillworks.com](https://tidemillworks.com).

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
  sources/       rss.py, mastodon.py, hackernews.py, grantsgov.py
  extract.py     prompt, schema, Claude and OpenAI-compatible backends, pay conversion
  filters.py     pre-filter, roundup splitting, criteria, URL normalization, dedupe
  validate.py    link checking
  export.py      Excel workbook
  pipeline.py    wires the stages together
  fixtures.py    offline HTTP transport used by the demo and tests
  demo_data/     synthetic feeds, routes and recorded model answers (agency/ for --agency)
scripts/
  make_demo.sh        regenerates docs/demo.gif, the screenshots and samples/ from the snapshot
  render_workbook.py  draws a workbook sheet as HTML for headless-browser screenshots
```

## Limitations

- **Feeds and APIs only.** There is no generic HTML scraper. Job-board markup changes often and many boards forbid scraping, so a board without a feed or API isn't covered. Reddit and Bluesky, which my original personal version read, are not included: Reddit's robots.txt disallows all crawlers, and the original version needed account credentials for both, which doesn't fit a clone-and-run tool.
- **Feeds rot.** Some sites advertise an RSS link that serves HTML, or stop updating a feed, and hashtags go quiet. Those show up as source errors or as "0 items (N older than lookback)" in the run output rather than failing the run.
- **Per-piece pay is an estimate.** Turning "$1.50/word" into an hourly figure depends on the model's guess at the hours a piece takes. Those cells are marked `~` and the workbook says how each figure was worked out.
- **The model can be wrong.** It occasionally misreads who is hiring or whether a post is still open, and small local models are less careful than Claude Haiku. The confidence score, the "Why it matched" column and the Filtered out sheet help, but check before you apply.
- **Deadlines are only as good as the reading.** The past-deadline filter compares dates in code, but the date comes from the model or, for thin feed items, from a due-date label on the posting page. A post with no clear deadline is kept.
- **Undated feed items skip the lookback window.** Many bid feeds carry no dates, so `lookback_days` can't screen them; the run says how many items had no date, next to the source.
- **Some sites block unusual user agents.** One town's firewall answered HTTP 520 to a user agent containing a URL. The default user agent works there; if a source fails on `robots.txt` with a 5xx, try the default.
- **Link checks are shallow.** A 200 response means the page exists, not that the posting is still open.
- **One request at a time per host.** Requests to the same host are serialized for politeness, so one slow host slows link checks for every lead on it. That's fine at tens to low hundreds of leads per run.
- No scheduler or delivery is built in. Run it from cron (example above) or a CI schedule; email or Google Sheets delivery would be added per setup. Paths in a config are relative to the directory you run it from.
- **An interrupted run starts over.** If you stop a run partway through the model step, the answers so far aren't kept; the next run sends those posts again.

## License

MIT. Copyright (c) 2026 Nelson Ireson.
