# How it works

`src/leadhunter/pipeline.py` runs these stages in order. Every decision about what to keep is
made in code; the model only reads text and says what a post is and whether the work fits.

## 1. Collect

Each source is fetched concurrently. All HTTP goes through one client (`http.py`) that reads
`robots.txt` once per host and obeys it, spaces requests to the same host (2 seconds by default,
longer if the site sets `Crawl-delay`), and retries 429 and 5xx responses, honoring
`Retry-After`. A source that fails is reported in the run output and on the Overview sheet; the
run goes on without it.

The bid and grant sources (`samgov`, `grantsgov`, `nyc_city_record`, `la_ramp`) keep the
structured fields their publishers give: due date with time zone, solicitation number, notice
type, agency. They never request contact columns, and `scrub.py` removes emails, US phone numbers
and marked contact names ("POC:", "Name, Contracting Officer") from the text. The workbook writer
runs the scrubber again.

SAM.gov's terms allow downloading its public extract and forbid scraping the site, so the
`samgov` source downloads the daily CSV (about 230 MB) at most once every 20 hours into
`.lead-hunter/cache/` and filters it locally.

## 2. Drop what's already settled, before the model

These cost nothing and are listed on the Filtered out sheet with a stage and a reason:

- **The same post twice**, by URL or by title and opening text within one feed.
- **Re-posts.** Amendments and re-posts of one solicitation are folded into the newest notice
  (stage `repost`). They match on solicitation number (Sol#, PIN, opportunity number) when the
  titles are similar, including SAM.gov's republished `1-` prefix, or on agency and title once
  prefixes like "Bid Extension:" and "Correction:" are stripped. NYC reuses PINs for different
  projects, so a matching number with a different title stays separate.
- **Closed per source.** If the source gives a due date and it has passed, the item is dropped
  ("closed 2026-12-04 17:00, per source"). Grants.gov's `01/01/2099` close date means
  open-ended, not a real date. A grant forecast announced more than `max_forecast_age_days` ago
  (365 by default) with no close date is dropped as stale.
- **Too old.** Items posted before the lookback window. LA RAMP lists only open bids, so it skips
  this check unless `apply_lookback: true`.
- **Keywords.** Per-source `keywords:` and the criteria's include and exclude lists, matched as
  whole words.

Then a small SQLite cache skips posts the model already read in an earlier run.

## 3. Read thin posts

Many town bid feeds carry only a title and a link. For an item with almost no text, the tool
fetches the posting page through the same client, keeps the main content and reads any due date
on it in code. Turn this off with `llm.read_thin_posts: false`.

## 4. Extract with the model

Posts go to the model in batches with a JSON schema enforced through structured outputs. It
returns whether each post is a real opening, who is offering it, the best link, the deadline, the
pay as written (numbers, currency and unit), a summary and a one-line reason it fits or doesn't.
Newsletter roundups (`roundup: true`) are split into parts and come back as one lead per
opportunity. A reply cut off at `max_tokens` is split in half and retried.

## 5. Convert pay and apply your criteria in code

- Salaries divide by 2,080 hours, monthly pay by 173, day rates by 8. Per-word and per-piece
  rates use the model's estimate of hours, but never faster than 100 finished words an hour or 4
  hours a piece. Estimates are marked `~`; anything over $250/hr is flagged and sorted after real
  rates. Grant awards, contract values and project budgets stay as stated.
- Pay, remote and lead-type thresholds are compared in Python. A range passes if its top end
  clears your minimum.
- A deadline before the day of the run drops the lead. A due date from the source beats the one
  the model read; if neither exists, a date read from the posting page is used.

## 6. Dedupe and check links

Leads that point at the same posting (normalized URL, tracking parameters removed) or share an
organization and title are merged, keeping the most confident copy. Dead links and links that redirect to a generic careers or home page are dropped. Links a
site blocks bots from, that time out, or that `robots.txt` disallows are kept and flagged.

## 7. Export, then remember

The workbook is written even when nothing matched, so the Overview and Filtered out sheets still
show what the run looked at. Only after it is saved are the posts the model answered added to the
seen cache; a failed batch or export means those posts are read again next time.

## The workbook

- **Overview:** the top five leads with "Dec 15, 7 days" style due cells, the criteria used, the
  funnel from collected to kept (including what was dropped before the model), counts by source,
  and anything that went wrong.
- **All leads:** Title, Organization, Due, Days left, Type, Why it fits (model), Link, then pay,
  source, dates, confidence and Summary (model). Hourly-rate leads sort first, then bids and
  grants by due date, soonest first. Leads due within 7 days are shaded orange.
- **Pay stated / Pay not stated:** the same rows split in two.
- **Filtered out:** everything dropped, with its stage (closed, repost, keywords, duplicate,
  model, criteria, link check) and the reason.

Columns marked (model) are written by the language model. Everything else comes from the source
or is computed in code.

## What a 9B local model gets wrong, and what the code does about it

- It copies pay ("$0.40/word") but leaves the numbers empty. The code reads the amount and unit
  from the copied wording.
- It rejects posts over job type or location even when told not to. When its reason is only
  about logistics and says the skills fit, the code keeps the lead and lets your `lead_types` and
  `remote_only` decide.
- It reads "Project budget $18,000" as $18,000 per piece. A per-piece amount of $2,000 or more on
  a contract-style lead is kept as a budget with no hourly rate.
- It judged a title-only town bid as open with 0.85 confidence. That's why thin posts get their
  page read; if the page can't be read, confidence is capped at 60%.
- It rejects Grants.gov forecasts as "not yet open". Grants.gov marks forecasts, so the code
  keeps them and tags them `forecast`.
- It turns down a lead it should keep now and then (see the brush-clearance bid in
  [real-runs.md](real-runs.md)), and the same items can get different answers on another run.
