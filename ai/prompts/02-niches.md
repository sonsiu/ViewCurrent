# Stage 2 — Niche selection

Pick 3–5 niches this channel could launch in and score each one. The creator chooses one niche afterwards, so you only compare; you do not choose.

```inputs
run.json
niche-digest.json
export.md
```

- `run.json` — today's date and the market to use.
- `niche-digest.json` — candidate niches with `id`, metrics, shape, channel sizes and top videos. Only these IDs are valid.
- `export.md` — definitions, data health and context across all niches.

## How to choose
- Use only niches from the market in `run.json`. Prefer long-form niches, because the channel publishes long-form with Shorts in between. Include a Shorts niche only if it clearly suits the production style.
- Skip niches that depend on real people's faces, live events, gameplay capture, music videos, or re-cut film and TV. Faceless, code-animated, AI-voiced explainer-style videos cannot make those originally.
- Skip niches that are one-off news spikes unless they sit in a lasting topic.

## Scores (1–5, 5 = most favourable; no total, no ranking between niches)
| Key | Label | What 5 means |
|---|---|---|
| `demand` | Measured | Large views gained in the most mature window available. |
| `breadth` | Measured | Shape Broad (4–5); Mixed is 2–3, Spike 1–2, null shape 1 with "insufficient data". |
| `competition` | Measured | Breakouts come from small and mid-size channels, not only channels with over 1M subscribers. |
| `production_fit` | Not measured | Works as code-animated visuals + AI voice on a 2–3 videos/week schedule. |
| `policy_risk` | Not measured | Low risk of inauthentic/reused content, little realistic synthetic footage, few copyright traps. |
| `monetization_potential` | Not measured | Advertiser-friendly topic and audience, from general knowledge only. |

Each `reason` is one line, has no numbers or video IDs, and cites evidence IDs.

## Persona
Two or three sentences on who probably watches, labelled `Not measured`.

## Output
Return JSON only, matching `02-niches.schema.json`:
- Copy `export_generated_at` from the digest.
- Copy each niche's `label` verbatim from the digest; the runner rejects any other text. Put your own framing in `angle`: one line, no numbers or video IDs, Not measured.
- List the caveats that limit these conclusions in `data_caveats` (window maturity, coverage, view-count changes, search bias).
- Put every number and video ID you rely on in `evidence`, with values copied exactly and the window named.
