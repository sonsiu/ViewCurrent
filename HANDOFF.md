# HANDOFF — M2 → M3

Updated: 2026-12-04. Read `PLAN.md` first (design, constraints, milestones), then this file (current state + next steps). This file is overwritten at the end of every milestone.

## Where things stand

- **M0 done** (`961a1a3`), **M1 code-complete** (`027d5f1`; 7-day data run check ~2026-12-08).
- **M2 done** (commit pending at handoff time): `collector/analyze.py` → `out/export.json` + `out/export.md`; `collector/report.py` + `report_template.html` → `out/report.html`; `run.bat` builds all three after every collection.
- Scheduled task **"ViewCurrent Collector"** re-registered 2026-12-04 with `run.bat --scheduled` (silent; failure-only toast). Its 3-hourly repetition restarts at the next Windows sign-in.

## Data and output facts (2026-12-04)

| Item | Value |
|---|---|
| In-scope videos (lang_match 1 or NULL) | US 25,862 · VN 1,128 |
| Exported | top 100 niches + top 100 keywords per market × kind; US 100/100 niches (Shorts/long), VN 5/10 |
| `export.json` | ~1.8 MB; `export.md` ~14.9k chars (lists trimmed to fit 15k) |
| `analyze` runtime | ~5 s |
| Unit budget | `daily_unit_budget` 6,000 (was 3,000) |
| Tests | 44 offline: `python -m unittest discover -s tests` |

Window maturity: 24h measured now. 7d/30d are "available" but, by the agreed rule, videos newer than the window count all their views — almost all videos are < 10 days old, so 7d/30d ≈ views since publish until older snapshots exist (7d from ~2026-12-08, 30d from ~2026-12-31). Week-over-week growth null until ~2026-12-15; durability null until videos reach day 30.

## Open issues carried into M3

1. **US market contains much Indian content** (e.g. "dangal tv", "lok sabha", Hindi songs) whose channels declare English, so `lang_match = 1`. Top US niches are skewed. Options for the user: exclude by channel country (`channels.list snippet.country`, 1 unit/50 channels), or by script detection in titles. Decide before stage 2 relies on US niches.
2. **VN sample thin** (1,128 videos, 15 niches). Acceptable (US first).
3. `health.quota_days.unit_budget` shows today's config value for past days (old days ran at 3,000).
4. Daily view-gain lines use last-snapshot-per-UTC-day; spans vary with snapshot timing. The report drops the current incomplete UTC day.
5. Purge counts are stored per run from M2 on; older runs show "insufficient data".

## Repo map

| Path | What |
|---|---|
| `collector/yt.py`, `db.py`, `collect.py`, `purge.py` | M1 collector (see code); `collection_run.purge_json` added in M2; snapshots skip `lang_match = 0` |
| `collector/analyze.py` | Niches (phrase + topic clusters, ≥3 channels), formats, windows, breakouts, shape, coverage, health → `out/export.json`, `out/export.md` |
| `collector/report.py`, `collector/report_template.html` | Embeds export into a single offline HTML (inline SVG charts, light/dark) |
| `docs/export-schema.md` | **`export.json` contract v1** — the AI pipeline's input |
| `run.bat [--no-search]` | Collect → analyze → report; manual run opens the report |
| `task.bat on\|off\|status` | Scheduled task (`run.bat --scheduled`) |
| `tests/` | `test_collector.py`, `test_analyze.py`, `test_report.py`, `test_run_batch.py` |

## M3 scope (from PLAN.md §3)

AI pipeline: `ai/prompts/_rules.md`, `ai/prompts/NN-stage.md` (stages 2, 9, 3–8), runner + output checks, Claude/Codex CLI switch (`config.json` `ai_cli`), `plan.bat niches|build <niche>`, `ai/AGENTS.md`, skill `.claude/skills/viewcurrent-analyze/SKILL.md`.

**Acceptance:** stage 2 returns valid JSON for 3–5 niches; `build` runs 9, 3–8 in order; missing heading → one retry; no transcripts saved; Codex switch works; skill passes `skill-inspector`, then inventory + AGENTS.md updated (PLAN.md "Tied changes").

**Agreed order and owners:**
1. **Claude** — stage-2 JSON schema (contract) + `_rules.md` evidence/heading rules. Get user approval.
2. **Claude** — prompt files per stage (input: latest `out/export.md`/`export.json` + earlier stage outputs; output headings; Measured/Candidate/Not measured tags; evidence to `runs/<date>/evidence.md`).
3. **Codex** — runner (`claude -p --safe-mode --tools "WebSearch,WebFetch" --disallowedTools "mcp__*" --no-session-persistence`, stage 2 with `--output-format json --json-schema`; Codex `exec --ephemeral --sandbox read-only --skip-git-repo-check -o`), heading checks + one retry, `runs/<date>/NN-stage.md`, `plan.bat`. Offline tests with a stub CLI.
4. **Claude** — `ai/AGENTS.md`, skill file; user runs `skill-inspector`; after approval, update `installed-skills.md` and `~/.agents/AGENTS.md` §7.
5. Live check: one `plan.bat niches` run (uses the user's subscription — ask first).

## Working rules (from the user's global instructions)

- Analyze and read freely; **no changes without explicit approval**; approval covers only the agreed scope.
- Claude: UI/UX, frontend, prompts, schemas. Codex (`codex:codex-rescue` agent): backend/logic. Claude reviews every Codex diff and reports before continuing.
- Never invoke a skill without user approval.
- Never print the API key. Never commit `.env`, `data/`, `out/`, `runs/`.
- Live API calls cost quota: search has 100/day (resets midnight PT = 15:00 Vietnam time); use `run.bat --no-search` for manual snapshot runs.
- User commits themselves; give a short commit message when work is done.
- At the end of M3: overwrite this file for M4 and give the user a handoff prompt (see PLAN.md → Working convention).
