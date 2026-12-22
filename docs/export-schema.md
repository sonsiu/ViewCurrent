# `out/export.json` — contract v3

Approved 2026-12-04. v2 (2026-12-04): off-market channel filter added to `filters`. v3 (2026-12-10): niche ids are stable per seed instead of list positions. Read by `report.html`, `export.md` and the M3 AI pipeline. Nothing else reads the DB for reporting.

## Rules
- `null` = insufficient data. Never 0, never interpolated.
- `views` is YouTube's number as fetched, unchanged.
- Shorts (`kinds.short`) and long-form (`kinds.long`) are never mixed.
- Videos with `lang_match = 1` and `lang_match IS NULL` are included; NULL ones carry `lang_unverified: true`. `lang_match = 0` is excluded.
- Off-market filter: in a market with a non-empty `exclude_channel_countries`, videos are excluded when the channel's `snippet.country` is in that list, or when the country is unset and the title contains Indic script (U+0900–U+0DFF).
- `videos` / `channels` per market hold only items referenced by an id elsewhere in that market.
- Window keys are always `"24h"`, `"7d"`, `"30d"`.
- Per market × kind: `niches` and `keywords` hold the top 100 by rank; `formats` and `topics` are complete. A niche needs ≥ 3 channels; smaller clusters leave their videos with `niche_id: null`.
- Any change to keys or meaning bumps `schema_version`.

## Top level
```jsonc
{
  "schema_version": 3,
  "generated_at": "2026-12-04T03:00:00Z",            // UTC ISO 8601
  "filters": { "lang_match": [1, null],
               "exclude_channel_countries": { "US": ["IN", "PK", "BD", "NP", "LK"], "VN": [] },
               "exclude_indic_titles_when_country_unknown": true },
  "definitions": { "views_gained": "…", "breakout": "…", "shape": "…", "durability": "…", "coverage": "…",
                   "labels": { "Measured": "…", "Candidate": "…", "Not measured": "…" } },
  "view_count_changes": [ { "date": "2025-03-31", "note": "Shorts count every start/replay" },
                          { "date": "2026-08-27", "note": "All formats count from first frame" },
                          { "date": "2026-11-16", "note": "Co-views included" } ],
  "health": { … },
  "markets": [ { … } ]
}
```

## `health`
```jsonc
{
  "last_successful_run_at": "…",                      // finished_at of last run with errors NULL; null if none
  "runs": [ { "id": 20, "started_at": "…", "finished_at": "…", "quota_day": "2026-12-03",
              "units": 285, "search_calls": 0, "gaps_note": "…", "errors": "…", "search_exhausted": false,
              "purge": { "snapshots": 0, "videos": 0, "channels": 0, "out": 0, "evidence": 0 } } ],  // last 30 days, newest first; purge null if not recorded
  "quota_days": [ { "quota_day": "…", "units": 3000, "unit_budget": 6000, "search_calls": 100, "search_budget": 100 } ],
  "gaps": [ { "from": "…", "to": "…", "hours": 9.3 } ]      // consecutive run starts > 6 h apart
}
```

## `markets[]`
```jsonc
{
  "id": "US", "language": "en",
  "coverage": { "channels": 914, "videos": 25821, "good_snapshot_pct": 0.93, "low": false,
                "reasons": [] },                       // e.g. "channels < 20", "videos < 100", "good snapshots < 80%"
  "windows": {
    "7d": { "target_hours": 168, "tolerance_hours": 12, "available": false,   // available = videos_measured > 0
            "span_hours": { "min": null, "median": null, "max": null },     // actual spans used
            "videos_measured": 4120, "videos_insufficient": 21701,
            "crosses_change": "2026-11-16" }           // view_count_changes date inside the window, else null
  },
  "kinds": {
    "short": { "niches": [], "formats": [], "topics": [], "keywords": [] },
    "long":  { "niches": [], "formats": [], "topics": [], "keywords": [] }
  },
  "videos": [],
  "channels": []
}
```

## Metric fields (shared by niche, format, topic, keyword)
```jsonc
{
  "videos": 84, "channels": 31,
  "gain": { "24h": 1200000, "7d": null, "30d": null },   // sum of measured video gains; null if none measured
  "growth_wow": null,                  // (this week gain − previous week gain) / previous week gain, same videos tracked ≥14 d
  "breakouts": 9, "breakout_channels": 6, "new_entrant_breakouts": 2,
  "top_video_share": 0.41,             // top video's 7d gain / group 7d gain
  "shape": "Broad",                    // Broad | Mixed | Spike | null
  "durability": null,                  // median views gained days 8–30 after publish
  "top_video_ids": ["abc123"]          // ≤ 10, by 7d gain (24h while 7d unavailable)
}
```
Lists are ranked by `gain["7d"]`, falling back to `gain["24h"]` while 7d is unavailable.

### niche (adds)
```jsonc
{ "id": "US-long-3f9a2c1e", "label": "Science · black holes / space facts",
  "phrases": ["black holes", "space facts"], "topics": ["Science"],
  "daily": [ { "date": "2026-12-02", "gain": 350000, "videos": 70 } ] }   // UTC date; only videos with a snapshot on both D-1 and D (last of each day)
```
`id` = `{market}-{kind}-{h8}`, `h8` = first 8 hex chars of SHA-1 over UTF-8 `topic + "\x1f" + phrase` of the niche's seed (`topic` is `""` when the seed has none). The same seed gives the same id in every export; an id disappears when its seed no longer forms a niche.
### format (adds)
`{ "id": "how_to", "type": "duration|title_pattern|live", "label": "How to" }`
Duration ids (long only): `"<8m"`, `"8-20m"`, `">20m"`. Title patterns: `"vs"`, `"how_to"`, `"top_n"`, `"explained"`. Live: `"live"`, `"premiere"`.
### topic (adds)
`{ "topic": "Science" }` — from `topicDetails`.
### keyword (adds)
`{ "phrase": "black holes", "label": "Candidate" }`

## video
```jsonc
{ "id": "abc123", "channel_id": "UC…", "title": "…", "published_at": "…", "duration_s": 512,
  "inferred_short": false, "lang_unverified": false, "niche_id": "US-long-3f9a2c1e", "formats": ["8-20m", "explained"],
  "views": 1840221, "views_at": "…",
  "gain": { "24h": 90210, "7d": null, "30d": null },
  "span_hours": { "24h": 23.1, "7d": null, "30d": null },
  "age_band": "2-7d",                  // "0-2d" | "2-7d" | "7-30d"
  "sub_band": "100k-1M",               // "<10k" | "10k-100k" | "100k-1M" | ">1M" | null (hidden)
  "breakout": true, "new_entrant": false }
```

## channel
```jsonc
{ "id": "UC…", "title": "…", "subscribers": 412000, "sub_band": "100k-1M", "videos": 12, "breakouts": 2 }
```
