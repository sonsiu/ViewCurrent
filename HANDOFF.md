# HANDOFF — M5 → next

Updated: 2026-12-10. Read `PLAN.md` first (design, constraints, milestones), then this file (current state + next steps). This file is overwritten at the end of every milestone.

## Where things stand

- **M0–M5 done.** M5 (2026-12-10, commit pending at handoff): stable niche IDs, `--safe-mode` re-check. A progress monitor was built, then removed at the user's request (not in the repo).
- Collector: scheduled task "ViewCurrent Collector" (3-hourly after sign-in) or `run.bat [--no-search]`.
- AI pipeline: `plan.bat niches | build <niche> [--only …] | replan "<note>"`, `--cli claude|codex`.

## M5 results

| Item | Result |
|---|---|
| `--safe-mode` (CLI 2.1.341) | Re-verified: without it the global CLAUDE.md, AGENTS.md and memory load; with it none. Login valid until 2027-01-08. |
| Stable niche IDs | `{market}-{kind}-{h8}`, h8 = first 8 hex of SHA-1(`topic \x1f phrase`) of the seed. Export `schema_version` 3; stage-2 `niche_id` pattern `^(US|VN)-(short|long)-[0-9a-f]{8}$` (stage-2 `schema_version` stays 2). An id lasts as long as its seed still forms a niche (≥3 channels). |
| Progress monitor | Built and removed at the user's request; back in PLAN §6 "Later". |
| Tests | 84 offline: `python -m unittest discover -s tests` |
| Live checks | None for the new IDs (no live run approved this milestone). |

## Open issues

1. **Old niche IDs are invalid now.** `runs/*/02-niches.json` selections (e.g. `US-long-1059`) no longer match the schema/export. Next live step: `run.bat --no-search` (export v3) → `plan.bat niches` → `plan.bat build <new id> --only 7` (the stale M3 `07-setup.md`) — ask first, uses the subscription.
2. ID stability across days is untested on real data: seeds can stop forming a niche; then `build` says "missing from the current export, run niches again". Check after a few days of exports how many of yesterday's ids survive.
3. Own-channel flag sticks: setting `own_channel` back to null leaves `channel.own = 1` (still excluded from exports).
4. Replan only checked live with no own channel; re-check after the channel's first 3 weeks.
5. Subscription cost of scripted `claude -p` still unverified. Re-check `--safe-mode` after each Claude CLI update.
6. From M2: VN sample thin; `quota_days.unit_budget` shows today's value for past days; purge counts only from M2 on.

## Repo map

| Path | What |
|---|---|
| `collector/yt.py`, `db.py`, `collect.py`, `purge.py` | Collector; `channel.own`, own-channel handle resolution |
| `collector/scope.py` | Shared lang + off-market SQL filter; own channel bypasses it |
| `collector/analyze.py`, `report.py`, `report_template.html` | Export v3 (stable niche ids) + offline report |
| `collector/plan.py` | AI runner: niches / build / replan, checks + retry, evidence split, handle check, label check |
| `collector/own_channel.py` | `own-channel.json` + `## Ramp facts` |
| `ai/prompts/_rules.md`, `NN-*.md`, `02-niches.schema.json` | Prompt contract (Claude owns) |
| `ai/AGENTS.md`, `.claude/skills/viewcurrent-analyze/SKILL.md` | Codex rules, interactive skill |
| `docs/export-schema.md` | `export.json` contract v3 |
| `run.bat`, `task.bat`, `plan.bat` | Entry points |
| `tests/` | collector, analyze, report, run batch, plan, own channel |

## Suggested next scope (user to choose)

- Live check of M5 (issue 1): export → niches → `build <id> --only 7`. Needs approval + `claude auth status`.
- ID stability check (issue 2): read-only comparison of niche ids across a few days' exports.
- Own-channel flag fix (issue 3): Codex, small.
- PLAN §6 Later: stage 1 machine scan, post-collection alerts.

## Working rules (from the user's global instructions)

- Analyze and read freely; **no changes without explicit approval**; approval covers only the agreed scope.
- Claude: UI/UX, frontend, prompts, schemas. Codex (`codex:codex-rescue` agent): backend/logic. Claude reviews every Codex diff and reports before continuing. Codex's sandbox may not find `python`; re-run the tests yourself.
- Never invoke a skill without user approval.
- Ask before any live `plan.bat` run (uses the user's subscription); check `claude auth status` first. Run batch files from PowerShell as `& ".\plan.bat" …`.
- Never print the API key. Never commit `.env`, `data/`, `out/`, `runs/`.
- Live API calls cost quota: search 100/day (resets midnight PT = 15:00 Vietnam time); use `run.bat --no-search` for manual runs.
- User commits themselves; give a short commit message when work is done.
- At the end of a milestone: overwrite this file and give the user a handoff prompt (PLAN.md → Working convention).
