# Real runs and a hand check

Everything here comes from public government data. Sources, licenses and retrieval dates are in
[SOURCES.md](../SOURCES.md).

## The 2026-12-08 snapshot runs

On 2026-12-08 I downloaded the sources for two trade configs with `scripts/fetch_snapshot.py`
(retrieved 22:41 UTC). Then I ran both configs on that snapshot with `qwen3.5:9b` through local
Ollama, using `--record` to save the model's answers. The snapshot and the answers are committed,
so anyone can replay the runs offline and get the same counts:

```bash
uv run lead-hunter run -c examples/site-contractor.yaml --from-snapshot snapshots/2026-12-08
uv run lead-hunter run -c examples/video-studio.yaml --from-snapshot snapshots/2026-12-08
```

CI runs both commands on every push. The workbooks are in `samples/`.

| | [Site contractor](../examples/site-contractor.yaml) | [Video studio](../examples/video-studio.yaml) |
| --- | ---: | ---: |
| Sources | SAM.gov (CA, site-work NAICS), LA RAMP | SAM.gov (video, design, advertising NAICS), Grants.gov arts and humanities, NYC City Record, LA RAMP |
| Collected | 34 | 32 |
| Closed per source (dropped before the model) | 3 | 11 |
| Re-posts folded into the newest notice | 19 | 5 |
| Sent to the model | 12 | 16 |
| Kept | 9 | 5 |
| Rows on Filtered out | 132 | 318 |
| Workbook | [site-contractor-2026-12-08.xlsx](../samples/site-contractor-2026-12-08.xlsx) | [video-studio-2026-12-08.xlsx](../samples/video-studio-2026-12-08.xlsx) |

Most Filtered out rows are items that didn't match a source's keywords: LA RAMP lists about 200
open bids, and only a handful are site work or media.

## Hand check

I read every kept lead and every lead the model turned down, using the workbook's title, summary
and why columns and the notice text in the snapshot.

**Site contractor: 9 of 9 kept leads are on target.** In sort order:

1. Grounds maintenance services for Riverside National Cemetery (VA, due Dec 9)
2. Sidewalk Repair Program, Package No. 88 (LA Public Works, Dec 9)
3. Humboldt Pacific Crest Trail bridge replacement (Forest Service, Bridgeport CA, Dec 11)
4. ANF Suppression Damage Chantry: road and picnic-area repair in Angeles National Forest (Dec 15)
5. NWS Weather Forecast Office Hanford landscaping (NOAA, Dec 15)
6. Forest-wide building decommissioning, Stanislaus National Forest (Jan 4)
7. Baldwin Vista Green Streets task order (LA Public Works, Jan 5)
8. Landscape and grounds maintenance qualifications list (LA County, May 14)
9. Street sweeping qualifications list (LA County, May 14)

It turned down 3. Two were right: Coast Guard navigation-aid repair (marine work) and a
design-build school seismic project. One was wrong: LA County Fire's "Brush Clearance, Weed and
Refuse Abatement" RFQ, filed as "you may not be eligible" because it was a pre-qualification bid.
Brush clearance is exactly this contractor's work. In an earlier run on the same items that I
didn't record, the model kept 11, so a 9B model's answers vary from run to run.

**Video studio: 3 of 5 are what the profile asks for, 2 are a stretch.** Worth a look: Ginnie
Mae strategic communications (HUD sources-sought notice that names video and media work), the
Housing Authority of LA's communications and marketing RFQ, and the NEH Media Projects forecast
(the profile says joining as the production partner counts). The stretches: Port of Long Beach
"Strategic Media Consulting and Crisis Communication" is PR consulting more than production, and
the NEA Jazz Masters concert grant is open only to nonprofits. The model's why column says so for
the NEA grant, but it kept it anyway.

Of the 11 it turned down, I'd question one: the VA's "Veteran Outreach Advertising Service",
rejected as billboards only. Federal video work is thin: the one clear federal video lead, DTRA
DOCUSERIES, was posted three times and closed Dec 4, so the code dropped it before the model saw
it.

Publishers behind the kept leads: SAM.gov (federal agencies), LA RAMP (City and County of Los
Angeles, Port of Long Beach, HACLA) and Grants.gov. NYC City Record contributed items but no kept
lead; its one media item left after the filters was an outreach contract the model rejected.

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

A local model costs nothing per run. For Claude, the agency run above used about 16,000 input and
9,000 output tokens on qwen (Claude's tokenizer counts differently); multiply by the current
per-token price of the model you pick. `llm.max_items_per_run` caps how many posts one run sends
to the model.
