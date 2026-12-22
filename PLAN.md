# ViewCurrent — Implementation Plan

Personal tool that (A) summarizes what is trending on YouTube in other creators' public videos and (B) uses a local AI CLI to turn that evidence into a launch plan for a new channel.

- **User:** personal use only (no distribution).
- **Markets:** US (English) first, Vietnam (Vietnamese) collected for later.
- **Target channel:** faceless, ElevenLabs AI voice, visuals made in code (three.js, HyperFrames, Remotion). Creator edits every script.
- **Not in scope:** own-channel analytics (use YouTube Studio), predictions/probabilities, machine-scan tool routing (deferred), distribution to other users.

Facts verified against official documentation on 2026-12-01. **[unverified]** = could not be confirmed; checked in M0 or labelled in the app.

---

## 1. Verified constraints

### YouTube Data API v3
| Item | Fact |
|---|---|
| Quota | 10,000 units/day (general). `search.list`: own bucket, 100 calls/day (since 2026-06). `videos.batchGetStats`: own bucket, 10,000 units/day. |
| Costs | `videos.list`, `channels.list`, `playlistItems.list` = 1 unit; ≤50 IDs per `videos.list`. Invalid requests still cost ≥1. |
| Charts | `chart=mostPopular` only returns Trending Music/Movies/Gaming since 2025-07-21 → useless for general niche discovery. |
| Search | ≤50 results/page; `publishedAfter`, `regionCode`, `relevanceLanguage`, `videoCategoryId`, `order=viewCount`. Non-relevance sorts with date filters may be incomplete. Use `playlistItems.list` for a channel's latest uploads. |
| Public stats | views, likes, comments, duration, live status. **No Shorts flag, no watch time, no retention, no demographics.** |
| View-count changes | 2025-03-31 Shorts count every start/replay; 2026-08-27 all formats count from first frame; 2026-11-16 co-views included. Windows crossing these dates are marked. |

### YouTube API policies (accepted risk for personal use)
- API data stored ≤ 30 days, then deleted or refreshed.
- Allowed: simple math (sums, differences, averages, sort by views). Prohibited: ranking/tracking views between channels as gamification, custom channel scores from ratios, estimating watch time/satisfaction/demographics, showing a view count different from YouTube's, merging with other data unlabelled.
- One Google Cloud project, one key. No scraping, no undocumented endpoints.
- **Decision:** no compliance audit (default quota is enough). Accepted risks: derived niche metrics/scores and sending summarized API data to Claude/Codex **[unverified whether allowed]**. Worst case: key restricted/revoked. Revisit before ever sharing the tool.

### YouTube monetization/content policies (drive stage 9)
- **Inauthentic content** (renamed 2025-07-15): not monetizable — "AI-generated content made with generic or unoriginal templates giving the impression of mass production". Allowed — "using AI to visualize a unique character and narrative you invented". (support.google.com/youtube/answer/1311392)
- **Reused content:** others' content with minimal changes is not original.
- **AI disclosure:** required for realistic synthetic content (real people, real events, realistic scenes). Not required for non-realistic content or AI-assisted scripts/titles/thumbnails. (answer/14328491)
- **Copyright:** generally protects human creations; use Audio Library / licensed assets. (answer/2797466)

### Google Trends
- Trends API is alpha (limited testers); YouTube Search support **[unverified]**. No scraping (Google ToS). → Not used in MVP; keywords are "Candidate" only.

### Local AI CLIs
- `claude -p`: new session per call; `--no-session-persistence` saves no transcript; `--tools "WebSearch,WebFetch"` + `--disallowedTools "mcp__*"` limits tools; `--json-schema` + `--output-format json` validates output.
- **M0 verified (Claude Code 2.1.332):** `--safe-mode` disables CLAUDE.md, skills, plugins, hooks, MCP servers and output styles while keeping subscription login. A test showed global rules present without it and absent with it; `--no-session-persistence` saved no transcript. **Re-verified 2026-12-10 on 2.1.341:** without it the global CLAUDE.md, AGENTS.md and memory load; with it none.
- **M3 verified (live, 2026-12-08):** `--json-schema` rejects a `"$schema"` draft-2020-12 line (removed from the stage-2 schema); the answer comes back in the envelope's `structured_output`. Headless web tools need `--allowedTools "WebSearch,WebFetch"` as well as `--tools`. No transcript saved with `--no-session-persistence`. A small call showed `total_cost_usd` ~$0.08.
- Whether scripted `claude -p` counts against subscription limits: **[unverified]**.
- **M0 verified (codex-cli 0.172.0):** `codex exec --ephemeral --sandbox read-only --skip-git-repo-check -o <file>` saved no session file. Global `~/.codex/AGENTS.md` still loads (also with `--ignore-user-config`), but output-only prompts are answered directly — accepted. Avoid `--trust` (persists even with `--ephemeral`). Web search flag for `exec` **[unverified]**. M3: `--output-schema` works for stage 2; a live run created no session file.

---

## 2. Part A — Trend collector

### Runs
- Python (stdlib `sqlite3`, `urllib`, `json`), SQLite (WAL).
- Triggers: Windows Task Scheduler at logon + every 3 h while logged on; manual `run.bat`.
- `task.bat on|off` enables/disables the scheduled task (`schtasks /Change /ENABLE|/DISABLE`).
- Manual run: collect → rebuild report/exports → open `report.html`. Scheduled runs are silent.
- Every run snapshots **all** tracked videos (~600 units, ~6% quota). Laptop off = gap, never filled with guesses.

### Discovery (niches emerge, not user-defined)
- 100 searches/day split **70 US / 30 VN** (config). Queries per YouTube category × market, `publishedAfter = now − 7d`.
- Markets: US = `regionCode=US`, `relevanceLanguage=en`; VN = `regionCode=VN`, `relevanceLanguage=vi`.
- Channels recurring in results are tracked; their uploads checked daily via `playlistItems.list`.
- Own channel added as a tracked channel (public stats only, no OAuth).
- Known bias: search favours big channels → shown as a coverage label.
- Off-market filter (M3): per market `exclude_channel_countries` (US: IN, PK, BD, NP, LK) on channel `snippet.country`; when country is unset, titles with Indic script (U+0900–U+0DFF) are excluded. Channels with no country and a recent video are re-requested once a day.

### Grouping
- **Niche:** clusters of shared title/tag phrases (2–3 words; 2–4 syllables for Vietnamese) + YouTube `topicDetails`. Auto-label: top phrases + topic, e.g. "Science · black holes / space facts".
- **Format:** rule-based — Short, <8 min, 8–20 min, >20 min; title patterns ("vs", "how to", "top N", "explained"); live/premiere.
- **Shorts:** duration ≤ 180 s **and** player `embedHeight ≥ embedWidth` (`videos.list part=player&maxHeight=720`, no extra quota — fetch with the snapshot call). Labelled "inferred Short". Always a separate list. M0: duration alone 90% (10 short horizontal videos misread); with aspect check 100/100.

### Metrics
- **Views gained** = current views − views at window start. Windows: ~24 h (±6 h tolerance), 7 d (±12 h), ~30 d (oldest snapshot ≤30 d). Actual span always shown.
- Videos newer than the window: gain = current views (exact). Older videos with one snapshot: "insufficient data".
- **Breakout:** top 10% of its bucket (niche × format × age band 0–2 d / 2–7 d / 7–30 d × subscriber band <10k / 10k–100k / 100k–1M / >1M) by 7-day gain.
- **Popular** = total 7-day gain. **Growing** = this week vs previous week on the same videos (tracked ≥14 d). New-entrant breakouts reported separately.
- **Broad** = ≥4 channels with breakouts and top video <50% of topic gain. **Spike** = top video ≥70%. **Mixed** = between.
- **Coverage:** channels, videos, % good snapshots; "Low coverage" if <20 channels, <100 videos or <80%.
- **Durability** (indirect, not retention): views gained days 8–30 after publish.

### Outputs
- `report.html` — single offline file, data embedded, charts drawn as inline SVG (no chart library; M2 decision). Per market: top niches/topics/formats per window, view-gain lines per niche, Broad-vs-Spike scatter (channels × top-video share), sortable tables linking to videos, data-health panel (runs, gaps, quota, purge log, view-count change markers).
- `export.md` — metric definitions + labels, top niches/topics/formats/keywords per market and window, top supporting videos. Small enough to paste into a chat.
- `export.json` — contract in `docs/export-schema.md` (v3); top 100 niches/keywords per market × kind, ~2 MB. Niche ids are stable per seed: `{market}-{kind}-{first 8 hex of SHA-1(topic \x1f phrase)}`.

### Storage model
- `niche`, `channel`, `video` (each with `fetched_at`), `snapshot(video_id, ts, views, likes, comments)`, `video_niche(method)`, `phrase(source)`, `metric_change_event`, `collection_run(units, gaps, errors)`.
- **Purge (every run):** API data, snapshots, exports and `evidence.md` files older than 30 days are deleted; still-tracked videos/channels are refreshed instead.

---

## 3. Part B — AI launch pipeline

### Commands
- `plan.bat niches` → stage 2 → **you pick one niche**.
- `plan.bat build <niche>` → stages in order: **9 → 3 → 4 → 5 → 6 → 7 → 8**. `--only 9,6` re-runs chosen stages (same order). `--cli codex` switches CLI for one run.
- `plan.bat replan "<note>"` → rebuilds the schedule from the plan in force (newest `10-replan.md` or `08-content-plan.md`), own-channel view gains (computed in code) and your note. The note can slow the cadence but not skip the ramp rule.

Each stage = **one fresh CLI call**. Inputs are files (latest `export.md`, earlier stage outputs), never chat history. Outputs go to `runs/<date>/NN-stage.md`.

### Stages
| # | Stage | Output |
|---|---|---|
| 2 | Niche selection | 3–5 niches, each scored 1–5 with a one-line reason on: Demand (views gained), Breadth (Broad/Mixed/Spike), Competition (channel count/size), Production fit (code-animated visuals + AI voice + schedule), Policy risk, Monetization potential (Not measured). No weighted total. Audience persona written by AI, labelled "Not measured". Returned as validated JSON. |
| 9 | Policy check | Inauthentic/reused content risk for the chosen niche + format, AI-disclosure needs, copyright/music/assets, license notes. Links to official policies. |
| 3 | Competitors | 5–10 channels, formulas that work, gaps. |
| 4 | Keywords | Pillar and long-tail (Candidate, from titles/tags); seasonal topics (Not measured, from AI knowledge/web). |
| 5 | Branding | 10 name options with handle availability checked (`channels.list forHandle`, 1 unit each), description, channel tags, tone of voice. |
| 6 | Visual system | Palette, typography, motion rules, reusable scene components, one reusable character component/3D model; library licenses (three.js, HyperFrames, Remotion) with "checked on" date. |
| 7 | Channel setup | Settings checklist + paste-ready text. |
| 8 | Content plan | 30 ideas; 8–12-week schedule starting at **2 long-form/week** (Mon/Thu) with Shorts in between; step to **3/week** (Mon/Wed/Fri, ~48 h apart) after holding 2/week for 3 weeks. Every video includes time for you to edit the script and add your own angle. |
| 10 | Replan | What changed, own-channel results, next 8 weeks, ramp rule; runner appends `## Ramp facts` (code-computed). |
| 1 | Machine scan + tool routing | **Deferred.** |

### Evidence and output contract (`ai/prompts/_rules.md`)
- Every claim tagged **Measured** (YouTube API numbers), **Candidate** (title/tag phrases) or **Not measured** (AI judgment, web).
- Supporting videos cited by ID. No predictions or probabilities.
- Required headings per stage; the runner rejects output missing any and retries once.
- Measured numbers and video IDs go to `runs/<date>/evidence.md` (purged at 30 days). Stage files keep conclusions only and reference the evidence file. Re-running a stage rebuilds evidence from fresh data.

### CLI runner
- Default **Claude**: `claude -p --safe-mode --tools "WebSearch,WebFetch" --allowedTools "WebSearch,WebFetch" --disallowedTools "mcp__*" --no-session-persistence`, run from `ai/`, prompt on stdin (rules + stage + input files inlined). Stage 2 adds `--output-format json --json-schema`.
- Switch to **Codex** in config: `codex exec --ephemeral --sandbox read-only --skip-git-repo-check -o <file>`.
- The CLI only prints; the runner writes files.
- Fallback if `--safe-mode` still loads global rules: `--bare` with an API key.

### One standard, three wrappers
- **Source of truth:** `ai/prompts/NN-stage.md` + `ai/prompts/_rules.md`.
- **Headless:** runner passes the prompt files to the CLI.
- **Interactive Claude:** project skill `.claude/skills/viewcurrent-analyze/SKILL.md` — points to the prompt files and latest export.
- **Codex:** `ai/AGENTS.md` — same rules by reference.
- Skill is inspected with NVIDIA `skill-inspector` and approved before install.

---

## 4. Project layout

```
ViewCurrent/
  PLAN.md
  run.bat  task.bat  plan.bat
  collector/            # Python: collect, analyze (metrics + exports), report, purge
  docs/export-schema.md # export.json contract
  ai/
    AGENTS.md
    prompts/_rules.md
    prompts/NN-stage.md
  .claude/skills/viewcurrent-analyze/SKILL.md
  data/                 # SQLite            (gitignored)
  out/                  # report + exports  (gitignored)
  runs/                 # stage outputs     (gitignored)
  config.json           # markets, split, CLI choice
  .env / key file       # API key           (gitignored)
```

---

## 5. Milestones

| Milestone | Work | Acceptance criteria |
|---|---|---|
| **M0** (2–3 days) | Checks | ✅ `claude -p --safe-mode` excludes global CLAUDE.md. ✅ `codex exec --ephemeral` writes no session file. ✅ `.gitignore`. ✅ API key works. ✅ Shorts rule (duration + aspect) 100% on 100 hand-labelled videos. **M0 done.** |
| **M1** (1–2 wk) | Collector, SQLite, purge, `run.bat`, `task.bat on/off` | ⏳ 7 days of US + VN data (day 1: 2026-12-01). ✅ quota <30% (1,654/3,000 on day 1). ✅ purge unit-tested. ✅ task toggles and runs hidden. Fixes during M1: search pagination per category × duration, oldest-first snapshots with 2 h minimum interval, language filter (`lang_match`), HTTP 429 → stop discovery only, per-item API errors skipped (>10 stops run), retries for transient network errors, failure-only Windows toast (`notify.ps1`, stderr in `out\last_run.log`), task time limit 1 h with killed-run detection (exit 3), task runs via `conhost.exe --headless` (no window; Windows Terminal ignores hidden windows). |
| **M2** (1–2 wk) | Niche discovery, windows, `report.html`, `export.md`/`.json` | ✅ Numbers match hand calculation (fixture tests + 900/900 real window gains). ✅ Broad/Mixed/Spike labels. ✅ Shorts separate. ✅ `export.md` ≤15k chars. ✅ Data-health panel; "insufficient data" for unmeasured values. Changes during M2: `daily_unit_budget` 3,000 → 6,000 (quota target now <60%); snapshots skip `lang_match = 0`; niche needs ≥3 channels; `purge_json` per run; scheduled task passes `--scheduled` (silent), manual `run.bat` opens the report. **M2 done 2026-12-04.** |
| **M3** (1–2 wk) | AI pipeline: prompts, `_rules.md`, runner, output checks, CLI switch, skill, `ai/AGENTS.md`, `plan.bat niches/build` | ✅ Stage 2 valid JSON live: Claude 5 niches, Codex 3. ✅ Live `build US-long-1059` ran 9, 3–8 in order, all headings first try; retry covered by offline tests. ✅ No transcripts (Claude and Codex checked). ✅ Codex switch (`--cli codex`). ✅ Skill APPROVE (SkillSpector 0/100), installed; inventory + AGENTS.md §7 updated. Changes during M3: off-market filter (issue 1), export schema v2, `$schema` line dropped from stage-2 schema, `--allowedTools` for web, `build --only`, CLI error text in failures, 60 offline tests. **M3 done 2026-12-08.** |
| **M4** (3–5 days) | Own channel tracking, `plan.bat replan` | ✅ Live replan (Claude, no own channel yet): note applied, 3/week request refused by ramp rule, code-built `## Ramp facts` appended. ✅ Own-channel gains + ramp counting covered by offline tests (83 total). Changes during M4: `config.own_channel` (`{channel, market}` or null), `channel.own` flag (bypasses cap/off-market/lang filters, excluded from exports/report), handle resolved each run (1 unit), `own-channel.json` computed in code (local Mon–Sun weeks, ramp eligibility), `10-replan.md` + `10-replan.json` sidecar, stage 8 writes `08-content-plan.json` (niche ID), replan needs no export; stage-2 schema v2 (`angle`, label verbatim and checked). **M4 done 2026-12-10.** |
| **M5** (1 day) | Stable niche IDs, `--safe-mode` re-check | ✅ `--safe-mode` re-verified on 2.1.341. ✅ Niche ids from the seed hash (export schema v3, stage-2 `niche_id` pattern `[0-9a-f]{8}`); same seed → same id across exports, Vietnamese seeds covered; 84 offline tests. ⏳ First live run with the new ids (needs `run.bat` export + `plan.bat niches`). A progress monitor was built and then removed at the user's request (back in §6). **M5 done 2026-12-10.** |

Total ≈ 5–7 weeks.

### Work split
- **Codex:** collector, database, metrics, purge, pipeline runner, output checks, batch scripts.
- **Claude:** `report.html` design and charts, prompt files, `_rules.md`, skill, `ai/AGENTS.md`.
- **Contract first:** Claude defines `export.json` and stage-2 JSON schemas; Codex implements.

### Tied changes (done in M3, after skill approval) ✅ 2026-12-08
- `C:/Users/SonSiu/Documents/AI Skills/installed-skills.md`: split into **Global skills** (`Skill | Purpose | Apps`, current rows) and **Project skills** (`Skill | Purpose | Project | Apps`), first row `viewcurrent-analyze | Run ViewCurrent niche/launch analysis with fixed evidence rules. | ViewCurrent | Claude Code`.
- `C:/Users/SonSiu/.agents/AGENTS.md` §7 replaced with the agreed two-table wording.

---

### Working convention — one session per milestone
- Each milestone runs in its own Claude Code session to keep context small.
- A new session starts by reading `PLAN.md`, then `HANDOFF.md`.
- When a milestone is done: update its row above, **overwrite `HANDOFF.md`** (current state, data facts, open issues, repo map, next milestone's scope, owners and acceptance criteria, working rules), give the user a commit message, then give a ready-to-paste **handoff prompt** for the next milestone's session.

## 6. Later
- Visual progress monitor for `plan.bat`: runner writes `runs/<date>/progress.json` per stage (state, attempt, times, error); a stepper page (or future app UI) reads it. Codex: progress file; Claude: page. (Built in M5, removed at the user's request.)
- Stage 1: hardware scan + free-tier tool routing (AI web-searches current tiers, "checked on" date).
- Alerts after each collection run (e.g. "niche turns Broad").
- Trends API if alpha access covers YouTube Search.

## 7. Open risks
- `--safe-mode` may not exclude global rules on a future CLI → re-check after CLI updates; fallback `--bare` needs a paid API key.
- Scripted `claude -p` may consume subscription limits quickly.
- Policy permission to send API data to AI services is unconfirmed.
- Search bias toward big channels may hide small-creator niches.
- Code-template visuals + AI voice sit close to the inauthentic-content line; per-video script editing and varied visuals are mandatory.
