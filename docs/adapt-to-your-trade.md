# Adapt it to your trade and your town

You change three things: the profile, the federal codes, and the local source. Start by copying
the example closest to your business: [`site-contractor.yaml`](../examples/site-contractor.yaml)
for trades and field work, [`video-studio.yaml`](../examples/video-studio.yaml) for creative and
professional services.

## 1. Write the profile in your own words

The profile is what the model reads to decide whether a notice fits. Write it the way you'd brief
a new estimator: what you do, how big a job you can take, where you work, and what you don't do.
The "not" line matters as much as the rest. "Not new buildings, not interior work, not
engineering or design services" is what made the model turn down a design-build school seismic
project for the site contractor.

## 2. Pick your federal codes

Federal notices on SAM.gov are tagged with a NAICS industry code. Look yours up at
<https://www.census.gov/naics/> by searching a plain word ("landscaping", "video"). A shorter code
matches everything under it: `2389` covers all of 2389xx. Leave a comment with each code in
plain English so the next person can read the file.

Set `states:` to where you can do the work. Leave it out if you work anywhere, as the video
studio does.

## 3. Find your local bid source

Work through these in order and use the first that exists:

1. **A bid RSS feed** on your town or county site. CivicPlus sites list their feeds at
   `/rss` (look for "Bids" or "RFPs"); Municode and many others do too. Add it as `type: rss`.
   [`town-bids.yaml`](../examples/town-bids.yaml) is a working example on one Indiana town's feed.
2. **Your city's open-data portal.** NYC and LA publish open bids as datasets and have built-in
   source types (`nyc_city_record`, `la_ramp`). Other cities' portals (often `data.<city>.gov`)
   need a small new source module; `sources/socrata.py` is the pattern to copy.
3. **A state procurement site** with a feed or download.

Before adding any site, check its `robots.txt` and terms. The HTTP client obeys `robots.txt` and
crawl delays, but it can't read terms of use for you. Sites that offer no feed or data download
aren't covered: there's no scraper.

On a broad list, add `keywords:` to the source so only your kind of work reaches the model. LA
RAMP listed 199 open bids on the snapshot day; the site contractor's categories and keywords
cut that to 6.

## 4. Run it and read the Filtered out sheet

```bash
uv run lead-hunter run -c your-config.yaml --collect-only      # what comes in, no model
uv run lead-hunter run -c your-config.yaml --ollama qwen3.5:9b
```

The Filtered out sheet says why each item was dropped. If good bids show up there with stage
`keywords`, loosen the keywords; with stage `model`, sharpen the profile.

## Worked example: the site contractor

The profile describes a Southern California crew of 10 to 20 doing landscaping, grading, paving,
concrete flatwork, storm drains, trails, sweeping and small demolition, and rules out buildings,
interiors and design work.

- **Federal codes:** `561730` landscaping, `2389` site preparation, `237310` streets and bridges,
  `237990` other heavy and civil work, `238990` other specialty trades; `states: [CA]`; notice
  types limited to solicitations, presolicitations and sources-sought.
- **Local source:** LA RAMP (`data.lacity.org`, dataset `hf3r-utnq`), limited to the
  Construction and Personal Services categories and to site-work keywords. RAMP gives only a
  title, so the keyword list is long.
- **Result** on the 2026-12-08 data: 34 notices collected, 19 re-posts folded and 3 closed bids
  dropped before the model, 12 read, 9 kept, all on target. The details and the one bid the model
  wrongly turned down are in [real-runs.md](real-runs.md).

All the options are in [configuration.md](configuration.md).
