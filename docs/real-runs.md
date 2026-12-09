# Real runs and a hand check

Everything here comes from public government data. Sources, licenses and retrieval dates are in
[SOURCES.md](../SOURCES.md).

## The 2026-12-08 snapshot runs

On 2026-12-08 I downloaded the sources for two trade configs with `scripts/fetch_snapshot.py`
(retrieved 22:41 UTC). I ran both configs on that snapshot twice: on 2026-12-08 with `qwen3.5:9b`
through local Ollama, and on 2026-12-09 with Claude Haiku 5.5 (`claude-haiku-5-5`) through the
Anthropic API, both with `--record` to save the model's answers. The snapshot and both sets of
answers are committed, so anyone can replay either run offline and get the same counts:

```bash
uv run lead-hunter run -c examples/site-contractor.yaml --from-snapshot snapshots/2026-12-08
uv run lead-hunter run -c examples/video-studio.yaml --from-snapshot snapshots/2026-12-08
# the local-model run, for comparison
uv run lead-hunter run -c examples/site-contractor.yaml --from-snapshot snapshots/2026-12-08 --answers qwen3.5-9b
```

CI runs both Claude replays on every push. The workbooks are in `samples/` (Claude) and
`samples/qwen/`; the boards are in `docs/demo/` and `docs/demo/qwen/`.

| | [Site contractor](../examples/site-contractor.yaml) | [Video studio](../examples/video-studio.yaml) |
| --- | ---: | ---: |
| Sources | SAM.gov (CA, site-work NAICS), LA RAMP | SAM.gov (video, design, advertising NAICS), Grants.gov arts and humanities, NYC City Record, LA RAMP |
| Collected | 34 | 32 |
| Closed per source (dropped before the model) | 3 | 11 |
| Re-posts folded into the newest notice | 19 | 5 |
| Sent to the model | 12 | 16 |
| Kept, Claude Haiku 5.5 | 8 | 6 |
| Kept, qwen3.5:9b | 9 | 5 |
| Rows on Filtered out (Claude) | 133 | 317 |

Most Filtered out rows are items that didn't match a source's keywords: LA RAMP lists about 200
open bids, and only a handful are site work or media.

## Claude Haiku 5.5 against qwen3.5:9b

Same 28 items, same prompt, same code. Only the model changed.

| | Claude Haiku 5.5 | qwen3.5:9b (local) |
| --- | --- | --- |
| Tokens, site contractor | 14,086 in / 6,210 out (2 calls) | 8,290 in / 4,644 out |
| Tokens, video studio | 15,333 in / 5,593 out (2 calls) | 8,907 in / 5,103 out |
| Cost per run | $0.0045 and $0.0043 | $0 (local) |
| Run time, site contractor | 25 s | 80 s |
| Run time, video studio | 22 s | 86 s |

Claude's cost is at $0.10 per million input and $0.50 per million output tokens; no prompt
caching was used, so there were no cache tokens. The two runs together cost $0.0088. The qwen
tokens and times are from unrecorded reruns on 2026-12-09 of the same items on my laptop
(they kept 9 and 5 again, the same counts as the recorded run); Ollama counts tokens with
its own tokenizer, so the token columns are not like for like.

The two models agreed on 22 of 28 items. The six they split on:

- **Riverside National Cemetery grounds maintenance:** Claude turned it down because the notice
  is set aside for service-disabled veteran-owned businesses; qwen kept it. Claude's reason is a
  real catch, though whether it matters depends on whether this contractor qualifies.
- **Brush clearance RFQ (LA County Fire):** Claude kept it, qwen turned it down. Claude is right;
  this is the one clear miss in the qwen run.
- **Baldwin Vista Green Streets task order:** Claude turned it down as probably consultant work
  (60% confidence); qwen kept it. Debatable either way.
- **Video studio, three items:** Claude kept the VA's "Veteran Outreach Advertising Service" even
  though its own reason says the work is billboard placement, kept NEH "Public Humanities
  Projects" while noting that for-profit eligibility isn't stated, and turned down the Port of
  Long Beach media consulting RFQ because it was due that day. qwen did the opposite on each.

Both kept the NEA Jazz Masters concert grant although it is open only to nonprofits; both
reasons say so. Beyond the counts, the difference I noticed is that qwen scored most items
95% while Claude's confidence ran from 60% to 90% and its reasons pointed at facts in the notice
(set-aside, eligibility, due date). Haiku's single wrong keep (billboards) contradicts its own
reason, so a model that explains itself still needs the Filtered out check.

## Hand check

I read every kept lead and every lead each model turned down, using the workbook's title, summary
and why columns and the notice text in the snapshot.

**Site contractor, Claude: 8 of 8 kept leads are on target.** Brush clearance (LA County Fire,
Dec 8), Sidewalk Repair Package 88 (Dec 9), Humboldt Pacific Crest Trail bridge replacement
(Dec 11), ANF Suppression Damage Chantry road and picnic-area repair (Dec 15), NWS Hanford
landscaping (Dec 15), Stanislaus building decommissioning (Jan 4), and the two LA County
qualifications lists, landscape and grounds and street sweeping (May 14). It turned down 4: the
Coast Guard marine work and the school seismic project (both right), Riverside (set-aside,
defensible) and Baldwin Vista (debatable).

**Site contractor, qwen3.5:9b: 9 of 9 kept leads are on target,** including Riverside and
Baldwin Vista, and it wrongly turned down the brush-clearance RFQ, filed as "you may not be
eligible" because it was a pre-qualification bid. In an earlier run on the same items that I
didn't record, qwen kept 11, so a 9B model's answers can vary between runs.

**Video studio, Claude: 2 of 6 are what the profile asks for, 4 are a stretch.** Worth a look:
the Housing Authority of LA's communications and marketing RFQ and the NEH Media Projects
forecast. The stretches: Ginnie Mae strategic communications (a HUD sources-sought notice for
corporate communications and public affairs; the listing never mentions video or media, and
Claude's reason says so), the NEA Jazz Masters grant (nonprofits only), NEH Public Humanities
Projects (eligibility unstated) and the VA billboard ad buy.

**Video studio, qwen3.5:9b: 2 of 5 are what the profile asks for, 3 are a stretch** (the NEA
grant, Port of Long Beach crisis-communications consulting, which is PR more than production, and
Ginnie Mae). qwen's Ginnie Mae reason says the notice "explicitly mentions video/media"; it does
not. The snapshot row has neither word, so qwen invented that mention.

Of the 11 it turned down, I'd question the VA outreach advertising rejection as billboards only,
which Claude kept for the same reason it should have rejected. Federal video work is thin: the one
clear federal video lead, DTRA DOCUSERIES, was posted three times and closed Dec 4, so the code
dropped it before the model saw it.

Publishers behind the kept leads: SAM.gov (federal agencies), LA RAMP (City and County of Los
Angeles, Port of Long Beach, HACLA) and Grants.gov. NYC City Record contributed items but no kept
lead.

## Earlier live runs (counts only)

Before the snapshot tooling existed I ran the other example configs on live feeds on 2026-12-08
with `--ollama qwen3.5:9b`. Their raw posts and workbooks were not kept, so only the counts are
here and they can't be replayed.

| Config | Sources | Collected | Model found | Kept | Time |
| --- | --- | ---: | ---: | ---: | ---: |
| `journalism.yaml` | JournalismJobs, 2 Substack roundups, 3 Mastodon hashtags | 29 | 39 | 12 | ~7.5 min |
| `agency-leads.yaml` | 2 Grants.gov searches, 2 HN hiring-thread searches | 23 | 16 | 10 | ~4.5 min |
| `freelance-dev.yaml` | 2 We Work Remotely feeds, HN, 2 Mastodon hashtags | 120 | 21 | 3 | ~8.5 min |
| `town-bids.yaml` | Griffith, Indiana bids and RFPs feed | 2 | 1 | 0 | ~1 min |

- The journalism count rises at the model step because newsletter roundups are split and each
  call for pitches becomes its own lead.
- In the agency run I judged 8 of 10 on target. The 2 misses were commission-only sales roles that
  slipped through a rule I was testing; I tightened the rule and added both to the tests.
- The town feed carries a title and a link per bid, nothing else. The tool read each posting page,
  found the bike-trail bid's August due date and dropped it, and the model rejected the
  refuse-collection bid as the wrong trade. Zero was the right answer that day.
- HN search counts swing between runs with no config change (20, 14 and 4 comments for the same
  query on one day), so live counts won't match this table exactly.

## What a run costs

A local model costs nothing per run. The two recorded Claude Haiku 5.5 runs above cost about
$0.0045 each (12 and 16 items, two calls apiece) at $0.10 per million input and $0.50 per million
output tokens; that is roughly 1,300 to 1,700 tokens per item, input and output together, so a daily run of 100
new items would be a few cents. Claude's tokenizer counted about 1.7 times qwen's input tokens for
the same text. Check current prices before budgeting. `llm.max_items_per_run` caps how many posts
one run sends to the model, and the per-call token counts are in the recorded answers files.
