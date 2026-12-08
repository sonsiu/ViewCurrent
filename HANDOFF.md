# HANDOFF — M3 → M4

Updated: 2026-12-08. Read `PLAN.md` first (design, constraints, milestones), then this file (current state + next steps). This file is overwritten at the end of every milestone.

## Where things stand

- **M0–M2 done.** **M3 done** 2026-12-08 (commit pending at handoff time).
- Collector runs via the scheduled task "ViewCurrent Collector" (3-hourly after sign-in) or `run.bat [--no-search]`.
- AI pipeline works live with Claude (default) and Codex (`--cli codex`).

## M3 results (live, 2026-12-08)

| Item | Result |
|---|---|
| `plan.bat niches` (Claude) | 5 US niches → `runs/2026-12-08/02-niches.json` |
| `plan.bat niches --cli codex` | 3 niches, valid; output kept only in the session scratchpad (not in `runs/`) |
| `plan.bat build US-long-1059` | All 7 stages, ~16 min, headings first try; stages 9 and 6 re-run with web (`--only 9,6`) |
| Transcripts | none (Claude `--no-session-persistence`; Codex session count unchanged) |
| Handle check (stage 5) | 6/10 "No channel found"; stage 7 recommends `@SandToServer` |
| Tests | 60 offline: `python -m unittest discover -s tests` |

Off-market filter: 6,708/8,061 channels have a country; 1,207 IN channels excluded from US. A Punjabi-music niche (diaspora channels) remains; stage 2 skips music anyway.

## Open issues carried into M4

1. `07-setup.md` for US-long-1059 was built before stages 9/6 were re-run with web; re-run `--only 7` if the setup checklist should reflect the fetched policy/licence pages.
2. Stage 2 rewrites niche labels to its own angle (IDs stay correct). Tighten the prompt if export labels should be kept.
3. Subscription cost of scripted `claude -p` still unverified (one small call reported ~$0.08 `total_cost_usd`; a full build is ~8 calls).
4. Visual progress monitor for `plan.bat` agreed for later (PLAN §6): `runs/<date>/progress.json` (Codex) + stepper page (Claude).
5. From M2: VN sample thin; `quota_days.unit_budget` shows today's value for past days; purge counts only from M2 on.

## Repo map

| Path | What |
|---|---|
| `collector/yt.py`, `db.py`, `collect.py`, `purge.py` | Collector; `channel.country` (M3) |
| `collector/scope.py` | Shared lang + off-market SQL filter (M3) |
| `collector/analyze.py`, `report.py`, `report_template.html` | Export v2 + offline report |
| `collector/plan.py` | AI runner: prompt assembly, CLI calls, checks + retry, evidence split, handle check, `--only`, `--cli` |
| `ai/prompts/_rules.md`, `NN-*.md`, `02-niches.schema.json` | Prompt contract (Claude owns); `inputs`/`headings` blocks are read by the runner |
| `ai/AGENTS.md` | Rules for Codex runs in `ai/` |
| `.claude/skills/viewcurrent-analyze/SKILL.md` | Interactive skill (read-only by default) |
| `docs/export-schema.md` | `export.json` contract **v2** |
| `run.bat`, `task.bat`, `plan.bat` | Entry points |
| `tests/` | `test_collector.py`, `test_analyze.py`, `test_report.py`, `test_run_batch.py`, `test_plan.py` |

## M4 scope (from PLAN.md §3, §5)

Own-channel tracking + `plan.bat replan "<note>"`.

**Acceptance:** new schedule reflects own-channel view gains and the note; 2→3/week ramp rule applied.

**Suggested order and owners:**
1. **Claude** — ask the user for the own channel (ID/handle; channel may not exist yet → define behaviour). Propose the replan contract: inputs (`08-content-plan.md`, own-channel gains, note, upload history), output headings, ramp-rule check. Get approval.
2. **Codex** — own channel added as a tracked channel (public stats only, no OAuth), own-channel slice for the runner, `replan` command (`runs/<date>/10-replan.md` or agreed name), ramp-rule facts computed in code (weeks held at 2/week) rather than by the AI. Offline tests with stub CLI.
3. **Claude** — `ai/prompts/10-replan.md`; review Codex diff.
4. Live check: one `plan.bat replan` run (ask first — uses subscription).

## Working rules (from the user's global instructions)

- Analyze and read freely; **no changes without explicit approval**; approval covers only the agreed scope.
- Claude: UI/UX, frontend, prompts, schemas. Codex (`codex:codex-rescue` agent): backend/logic. Claude reviews every Codex diff and reports before continuing.
- Never invoke a skill without user approval.
- Ask before any live `plan.bat` run (uses the user's subscription). Run batch files from PowerShell as `& ".\plan.bat" …`.
- Never print the API key. Never commit `.env`, `data/`, `out/`, `runs/`.
- Live API calls cost quota: search 100/day (resets midnight PT = 15:00 Vietnam time); use `run.bat --no-search` for manual runs.
- User commits themselves; give a short commit message when work is done.
- At the end of M4: overwrite this file and give the user a handoff prompt (PLAN.md → Working convention).
