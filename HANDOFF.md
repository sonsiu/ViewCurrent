# HANDOFF — M4 → next

Updated: 2026-12-10. Read `PLAN.md` first (design, constraints, milestones), then this file (current state + next steps). This file is overwritten at the end of every milestone.

## Where things stand

- **M0–M4 done.** M4 done 2026-12-10 (commit pending at handoff time). All planned milestones are complete; next work comes from PLAN §6 "Later" and the open issues below.
- Collector: scheduled task "ViewCurrent Collector" (3-hourly after sign-in) or `run.bat [--no-search]`.
- AI pipeline: `plan.bat niches | build <niche> [--only …] | replan "<note>"`, `--cli claude|codex`.

## M4 results

| Item | Result |
|---|---|
| Own channel | Not created yet → `config.json` `"own_channel": null`. When it exists set `{"channel": "@handle" or "UC…", "market": "US"}`. |
| Live `plan.bat replan` (Claude, 2026-12-10) | `runs/2026-12-10/10-replan.md`: launch slipped a week, idea 1 moved, 3/week request refused by the ramp rule, `## Ramp facts` = `not_configured`. |
| Live `build US-long-1059 --only 7` (open issue 1 from M3) | **Not run**: niche IDs change with every export, so the ID is gone from today's export (see issue 1). |
| Tests | 83 offline: `python -m unittest discover -s tests` (one unexplained error in 1 of 10 runs, not reproduced) |

How replan works:
- **Plan in force:** the newest `runs/<date>/10-replan.md` or `08-content-plan.md`; on the same date the replan wins.
- **Niche ID and market:** read from the `10-replan.json` / `08-content-plan.json` sidecars.
- **Sidecars:** `runs/2026-12-08/08-content-plan.json` was written by hand for the legacy build (US-long-1059). New builds write it themselves.
- **`own-channel.json`:** built by `collector/own_channel.py`. It covers local Mon–Sun weeks; long-form means `is_short = 0`, and `is_short` NULL counts as neither. `consecutive_weeks_at_2plus` counts back from the last complete week; eligible means 3 or more.

## Open issues

1. **Niche IDs are not stable across exports** (index-based in `analyze.niche_groups`/`analyze_kind`). `build <id>` only works against the export from its niche run's day, so `--only 7` (stale `07-setup.md` from M3) cannot be re-run without `plan.bat niches` again. Options: stable IDs from the seed (topic + phrase), or store `niche.json` in the run folder at build time.
2. Own-channel flag sticks: setting `own_channel` back to null leaves `channel.own = 1` (still excluded from exports).
3. Replan was only checked live with no own channel; gains/ramp with real uploads are covered by offline tests only. Re-check after the channel's first 3 weeks.
4. Claude CLI is now 2.1.341 (M0 verified `--safe-mode` on 2.1.332); re-verify that global rules stay excluded. The CLI login expired once in M4 — `claude auth status` must show `loggedIn: true` before live runs.
5. Subscription cost of scripted `claude -p` still unverified.
6. Visual progress monitor for `plan.bat` (PLAN §6): `runs/<date>/progress.json` (Codex) + stepper page (Claude).
7. From M2: VN sample thin; `quota_days.unit_budget` shows today's value for past days; purge counts only from M2 on.

## Repo map

| Path | What |
|---|---|
| `collector/yt.py`, `db.py`, `collect.py`, `purge.py` | Collector; `channel.own` (M4), own-channel handle resolution |
| `collector/scope.py` | Shared lang + off-market SQL filter; own channel bypasses it |
| `collector/analyze.py`, `report.py`, `report_template.html` | Export v2 + offline report (own channel excluded) |
| `collector/plan.py` | AI runner: niches / build / replan, checks + retry, evidence split, handle check, label check |
| `collector/own_channel.py` | `own-channel.json` + `## Ramp facts` (M4) |
| `ai/prompts/_rules.md`, `NN-*.md`, `02-niches.schema.json` (v2) | Prompt contract (Claude owns); `10-replan.md` (M4) |
| `ai/AGENTS.md`, `.claude/skills/viewcurrent-analyze/SKILL.md` | Codex rules, interactive skill |
| `docs/export-schema.md` | `export.json` contract v2 |
| `run.bat`, `task.bat`, `plan.bat` | Entry points |
| `tests/` | collector, analyze, report, run batch, plan, own channel |

## Suggested next scope (user to choose)

- Issue 1 (stable niche IDs): Codex. Claude defines the ID rule first.
- Issue 4 re-check of `--safe-mode` on the current CLI (read-only test, like M0).
- Progress monitor (issue 6): Codex writes `progress.json`; Claude builds the page.

## Working rules (from the user's global instructions)

- Analyze and read freely; **no changes without explicit approval**; approval covers only the agreed scope.
- Claude: UI/UX, frontend, prompts, schemas. Codex (`codex:codex-rescue` agent): backend/logic. Claude reviews every Codex diff and reports before continuing.
- Never invoke a skill without user approval.
- Ask before any live `plan.bat` run (uses the user's subscription). Run batch files from PowerShell as `& ".\plan.bat" …`.
- Never print the API key. Never commit `.env`, `data/`, `out/`, `runs/`.
- Live API calls cost quota: search 100/day (resets midnight PT = 15:00 Vietnam time); use `run.bat --no-search` for manual runs.
- User commits themselves; give a short commit message when work is done.
- At the end of a milestone: overwrite this file and give the user a handoff prompt (PLAN.md → Working convention).
