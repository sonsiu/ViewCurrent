"""Run the planning pipeline with local exports and stubbed CLI/API calls."""

from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, date, datetime, timedelta
from io import StringIO
import json
from pathlib import Path
import shutil
from subprocess import CalledProcessError, CompletedProcess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import ANY, call, patch

from collector import db, own_channel, plan, yt


class PlanTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / "out"
        self.out.mkdir()
        self.prompts = self.root / "ai" / "prompts"
        shutil.copytree(db.REPO_ROOT / "ai" / "prompts", self.prompts)
        self.write_json(self.root / "config.json", {"markets": [{"id": "US"}, {"id": "VN"}]})
        (self.out / "export.md").write_text("Shared export\n", encoding="utf-8")
        self.export = {"generated_at": datetime.now(UTC).isoformat(), "markets": []}
        for market in ("US", "VN"):
            kinds = {kind: {"niches": []} for kind in plan.KINDS}
            entry = {"id": market, "coverage": {"channels": 1}, "windows": {"7d": {}},
                     "kinds": kinds, "videos": [], "channels": []}
            for index in range(3):
                niche_id = f"{market}-long-{index:08x}"
                video_id = f"{market}{index:09d}"
                gain = {"7d": index, "24h": None, "30d": None}
                kinds["long"]["niches"].append({"id": niche_id, "label": niche_id, "phrases": [], "topics": [],
                                                "gain": gain, "top_video_ids": [video_id], "daily": []})
                entry["videos"].append({"id": video_id, "niche_id": niche_id, "channel_id": market,
                                        "title": f"{market} video", "sub_band": "<10k", "gain": gain})
            entry["channels"].append({"id": market, "sub_band": "<10k"})
            self.export["markets"].append(entry)
        self.write_json(self.out / "export.json", self.export)
        self.result = {
            "schema_version": 2, "export_generated_at": self.export["generated_at"], "niches": [],
            "data_caveats": ["Low coverage"], "evidence": [],
        }
        for index in range(3):
            niche_id = f"US-long-{index:08x}"
            evidence_id = f"E{index + 1}"
            self.result["niches"].append({
                "market": "US", "kind": "long", "niche_id": niche_id, "label": niche_id, "angle": "Original explainers",
                "scores": {name: {"score": 3, "reason": f"Because [{evidence_id}]", "label": label}
                           for name, label in zip(plan.SCORES, ["Measured"] * 3 + ["Not measured"] * 3)},
                "persona": {"text": "Curious viewers", "label": "Not measured"}, "evidence_ids": [evidence_id],
            })
            self.result["evidence"].append({"id": evidence_id, "niche_id": niche_id, "label": "Measured",
                                            "claim": "Measured gain", "value": f"{index} over 7d",
                                            "video_ids": [f"US{index:09d}"]})
        self.directory = self.root / "runs" / date.today().isoformat()
        self.selection_id = "US-long-00000000"
        self.stdout, self.stderr = StringIO(), StringIO()
        self.enterContext(redirect_stdout(self.stdout))
        self.enterContext(redirect_stderr(self.stderr))
        self.which = self.enterContext(patch.object(plan.shutil, "which", side_effect=lambda name: f"stub-{name}"))
        self.cli = self.enterContext(patch.object(plan.subprocess, "run", side_effect=AssertionError("Live CLI call")))
        self.api = self.enterContext(patch.object(yt, "api_get", side_effect=AssertionError("Live API call")))

    def write_json(self, path, data):
        path.write_text(json.dumps(data), encoding="utf-8")

    def start(self, *args):
        return plan.main(args, root=self.root)

    def claude_result(self, field="structured_output"):
        output = self.result if field == "structured_output" else json.dumps(self.result)
        return CompletedProcess([], 0, stdout=json.dumps({field: output}))

    def save_selection(self, directory=None, niches=None):
        directory = directory or self.directory
        directory.mkdir(parents=True, exist_ok=True)
        self.write_json(directory / "02-niches.json", {"niches": niches or self.result["niches"]})

    def stage_markdown(self, stage):
        prompt = (self.prompts / f"{stage}.md").read_text(encoding="utf-8")
        return "\n\n".join(plan.prompt_block(prompt, "headings")) + "\n\nEvidence line\n"

    def replan_input(self, name):
        prompt = self.cli.call_args.kwargs["input"]
        return prompt.split(f"=== FILE: {name} ===\n")[1].split("\n=== END FILE ===")[0]

    def save_plan(self, directory=None):
        directory = directory or self.directory
        self.save_selection(directory)
        (directory / "08-content-plan.md").write_text("Current plan", encoding="utf-8")
        self.write_json(directory / "08-content-plan.json", {"niche_id": self.selection_id})
        self.write_json(directory / "08-content-plan.json", {"niche_id": self.selection_id})

    def test_replan_without_own_channel_or_export_retries_and_splits_evidence(self):
        self.save_plan()
        for name in ("export.json", "export.md"):
            (self.out / name).unlink()
        output = self.stage_markdown("10-replan")
        self.cli.side_effect = [CompletedProcess([], 0, stdout="Invalid"), CompletedProcess([], 0, stdout=output)]
        note = "  Keep Thursdays free.\nUse Mondays.  "
        self.assertEqual(self.start("replan", note), 0, self.stderr.getvalue())
        self.assertEqual(self.cli.call_count, 2)
        self.assertEqual(self.replan_input("note.md"), note)
        self.assertEqual(self.replan_input("current-plan.md"), "Current plan")
        own = json.loads(self.replan_input("own-channel.json"))
        self.assertEqual(own["status"], "not_configured")
        self.assertIsNone(own["channel"])
        self.assertEqual(own["weeks"], [])
        self.assertEqual(own["videos"], [])
        self.assertFalse(own["ramp"]["eligible"])
        context = json.loads(self.replan_input("run.json"))
        self.assertEqual(context, {"date": self.directory.name, "market": "US", "niche_id": self.selection_id,
                                   "stage": 10, "based_on": f"runs/{self.directory.name}/08-content-plan.md"})
        saved = (self.directory / "10-replan.md").read_text(encoding="utf-8")
        self.assertIn("## Ramp facts\n\nValues are [Measured] and computed by the runner.\n\nnot_configured", saved)
        self.assertNotIn("Evidence line", saved)
        self.assertTrue(saved.endswith(plan.EVIDENCE_NOTE + "\n"))
        self.assertIn("## 10-replan\n\nEvidence line", (self.directory / "evidence.md").read_text(encoding="utf-8"))
        sidecar = json.loads((self.directory / "10-replan.json").read_text(encoding="utf-8"))
        self.assertEqual(sidecar, {key: context[key] for key in ("niche_id", "market", "based_on")})
        self.api.assert_not_called()

    def test_replan_no_plan_or_empty_note_never_calls_cli(self):
        self.assertEqual(self.start("replan", "Slow down"), 1)
        self.assertIn("No content plan found. Run build first.", self.stderr.getvalue())
        self.save_plan()
        self.assertEqual(self.start("replan", " \n "), 1)
        self.assertIn("note must not be empty", self.stderr.getvalue())
        self.which.assert_not_called()
        self.cli.assert_not_called()

    def test_plan_in_force_uses_folder_date_then_replan_and_sidecar(self):
        older = self.root / "runs" / "2026-01-01"
        newer = self.root / "runs" / "2026-01-02"
        self.save_plan(older)
        (older / "10-replan.md").write_text("Revised", encoding="utf-8")
        selection = {"niche_id": "VN-short-00000008", "market": "VN", "based_on": "older"}
        self.write_json(older / "10-replan.json", selection)
        path, chosen = plan.plan_in_force(self.root / "runs")
        self.assertEqual(path, older / "10-replan.md")
        self.assertEqual(chosen, selection)
        self.cli.side_effect = None
        self.cli.return_value = CompletedProcess([], 0, stdout=self.stage_markdown("10-replan"))
        self.assertEqual(self.start("replan", "Slow down", "--cli", "claude"), 0)
        self.assertEqual(json.loads(self.replan_input("run.json"))["niche_id"], "VN-short-00000008")
        # Remove today's output so the next assertion compares just the fixtures.
        (self.directory / "10-replan.md").unlink()
        self.save_plan(newer)
        self.assertEqual(plan.plan_in_force(self.root / "runs")[0], newer / "08-content-plan.md")

    def test_label_mismatch_is_retried_then_fails(self):
        self.result["niches"][0]["label"] = "Renamed"
        self.cli.side_effect = [self.claude_result(), self.claude_result()]
        self.assertEqual(self.start("niches"), 1)
        self.assertEqual(self.cli.call_count, 2)
        self.assertIn("Correction: label for US-long-00000000 must be copied verbatim from the digest",
                      self.cli.call_args.kwargs["input"])

    def test_replan_with_own_data_appends_measured_facts(self):
        self.save_plan()
        self.write_json(self.root / "config.json", {"own_channel": {"channel": "UCown", "market": "US"}})
        connection = db.connect(self.root / "data" / "viewcurrent.sqlite")
        connection.execute("INSERT INTO channel (id, market, first_seen, fetched_at, own) VALUES ('UCown', 'US', ?, ?, 1)",
                           (db.timestamp(datetime.now(UTC)),) * 2)
        connection.commit()
        connection.close()
        self.cli.side_effect = None
        self.cli.return_value = CompletedProcess([], 0, stdout=self.stage_markdown("10-replan"))
        self.assertEqual(self.start("replan", "Keep the cadence"), 0, self.stderr.getvalue())
        saved = (self.directory / "10-replan.md").read_text(encoding="utf-8")
        self.assertIn("| Week start | Complete | Long-form | Shorts |", saved)
        self.assertIn("consecutive_weeks_at_2plus: 0\neligible: false", saved)

    def test_build_records_selected_niche_for_replan(self):
        self.save_selection()
        for stage in plan.BUILD_STAGES[:-1]:
            (self.directory / f"{stage}.md").write_text("Saved stage", encoding="utf-8")
        self.cli.side_effect = None
        self.cli.return_value = CompletedProcess([], 0, stdout=self.stage_markdown("08-content-plan"))
        self.assertEqual(self.start("build", "US-long-00000002", "--only", "8"), 0, self.stderr.getvalue())
        self.assertEqual(plan.plan_in_force(self.root / "runs")[1]["niche_id"], "US-long-00000002")

    def test_replan_codex_with_configured_but_missing_channel(self):
        self.save_plan()
        self.write_json(self.root / "config.json", {"ai_cli": "claude", "own_channel": {"channel": "@own", "market": "US"}})

        def respond(argv, **kwargs):
            self.assertEqual(argv[0], "stub-codex")
            self.assertNotIn("--output-schema", argv)
            Path(argv[7]).write_text(self.stage_markdown("10-replan"), encoding="utf-8")
            self.assertIn('"status": "not_found"', kwargs["input"])
            return CompletedProcess(argv, 0)

        self.cli.side_effect = respond
        self.assertEqual(self.start("replan", "Slow down", "--cli", "codex"), 0, self.stderr.getvalue())
        self.api.assert_not_called()

    def test_replan_three_and_two_complete_weeks(self):
        self.save_plan()
        self.write_json(self.root / "config.json", {"own_channel": {"channel": "UCown", "market": "US"}})
        now = datetime.now(UTC)
        local = now.astimezone()
        monday = (local - timedelta(days=local.weekday())).replace(hour=12, minute=0, second=0, microsecond=0)
        connection = db.connect(self.root / "data" / "viewcurrent.sqlite")
        self.addCleanup(connection.close)
        connection.execute("INSERT INTO channel (id, market, first_seen, fetched_at, own) VALUES ('UCown', 'US', ?, ?, 1)",
                           (db.timestamp(now), db.timestamp(now)))
        for week in range(1, 4):
            for day in (0, 3):
                published = monday - timedelta(weeks=week) + timedelta(days=day)
                connection.execute("INSERT INTO video (id, channel_id, market, published_at, fetched_at, is_short) "
                                   "VALUES (?, 'UCown', 'US', ?, ?, 0)",
                                   (f'w{week}-{day}', db.timestamp(published), db.timestamp(now)))
        connection.commit()
        self.cli.side_effect = None
        self.cli.return_value = CompletedProcess([], 0, stdout=self.stage_markdown("10-replan"))
        self.assertEqual(self.start("replan", "Keep the cadence"), 0, self.stderr.getvalue())
        self.assertTrue(json.loads(self.replan_input("own-channel.json"))["ramp"]["eligible"])
        self.assertIn("eligible: true", (self.directory / "10-replan.md").read_text(encoding="utf-8"))
        connection.execute("UPDATE video SET is_short = 1 WHERE id = 'w3-0'")
        connection.execute("UPDATE video SET is_short = NULL WHERE id = 'w3-3'")
        connection.commit()
        self.assertEqual(self.start("replan", "Keep the cadence"), 0, self.stderr.getvalue())
        result = json.loads(self.replan_input("own-channel.json"))
        self.assertFalse(result["ramp"]["eligible"])
        self.assertEqual(result["ramp"]["consecutive_weeks_at_2plus"], 2)
        self.assertEqual(result["weeks"][0]["long_uploads"], 0)
        self.assertEqual(result["weeks"][0]["short_uploads"], 1)

    def test_niches_runs_claude_validates_and_splits_evidence(self):
        for field in ("structured_output", "result"):
            with self.subTest(field=field):
                self.cli.reset_mock(side_effect=True)
                self.cli.return_value = self.claude_result(field)
                self.assertEqual(self.start("niches"), 0, self.stderr.getvalue())
                self.cli.assert_called_once()
                argv = self.cli.call_args.args[0]
                self.assertEqual(argv[:12], ["stub-claude", "-p", "--safe-mode", "--tools", "WebSearch,WebFetch",
                                             "--allowedTools", "WebSearch,WebFetch",
                                             "--disallowedTools", "mcp__*", "--no-session-persistence",
                                             "--output-format", "json"])
                self.assertEqual(argv[12], "--json-schema")
                self.assertEqual(json.loads(argv[13])["type"], "object")
                self.assertEqual(self.cli.call_args.kwargs["cwd"], self.root / "ai")
                self.assertEqual(self.cli.call_args.kwargs["timeout"], 900)
                prompt = self.cli.call_args.kwargs["input"]
                self.assertTrue(prompt.startswith("# ViewCurrent"))
                files = ["run.json", "niche-digest.json", "export.md"]
                self.assertEqual([line for line in prompt.splitlines() if line.startswith("=== FILE:")],
                                 [f"=== FILE: {name} ===" for name in files])
                self.assertEqual(prompt.count("\n=== END FILE ==="), len(files))
                self.assertIn("=== FILE: export.md ===\nShared export\n=== END FILE ===", prompt)
                context = prompt.split("=== FILE: run.json ===\n")[1].split("\n=== END FILE ===")[0]
                self.assertEqual(json.loads(context), {"date": self.directory.name, "market": "US",
                                                       "niche_id": None, "stage": 2})
                digest_text = prompt.split("=== FILE: niche-digest.json ===\n")[1].split("\n=== END FILE ===")[0]
                digest = json.loads(digest_text)
                self.assertNotIn("VN", digest_text)
                niche = digest["kinds"]["long"]["niches"][0]
                self.assertEqual(niche["channel_sub_bands"], {"<10k": 1})
                self.assertEqual(niche["top_videos"][0]["id"], "US000000000")
                saved = json.loads((self.directory / "02-niches.json").read_text(encoding="utf-8"))
                self.assertEqual(saved, {key: value for key, value in self.result.items() if key != "evidence"})
                evidence = (self.directory / "evidence.md").read_text(encoding="utf-8")
                self.assertEqual(evidence.count("## 02-niches"), 1)
                self.assertIn("- E1 · Measured · Measured gain · 0 over 7d · US000000000", evidence)
                self.assertIn("US-long-00000000 | US-long-00000000 | 3 | 3 | 3 | 3 | 3 | 3", self.stdout.getvalue())

    def test_bad_niche_is_retried_once_then_fails(self):
        self.result["niches"][0]["niche_id"] = "US-long-00000063"
        first = self.claude_result()
        second = self.claude_result("result")
        self.cli.side_effect = [first, second]
        self.assertEqual(self.start("niches"), 1)
        self.assertEqual(self.cli.call_count, 2)
        retry = self.cli.call_args.kwargs["input"]
        self.assertIn("Correction: Every niche_id", retry)
        self.assertFalse((self.directory / "02-niches.json").exists())
        failed = self.directory / "02-niches.failed.json"
        self.assertEqual(failed.read_text(encoding="utf-8"), second.stdout)

        self.result["niches"][0]["niche_id"] = self.selection_id
        self.cli.side_effect = [self.claude_result()]
        self.assertEqual(self.start("niches"), 0)
        self.assertFalse(failed.exists())

    def test_label_mismatch_retried_then_fails(self):
        self.result["niches"][0]["label"] = "Invented label"
        self.cli.side_effect = [self.claude_result(), self.claude_result()]
        self.assertEqual(self.start("niches"), 1)
        self.assertEqual(self.cli.call_count, 2)
        self.assertIn("label for US-long-00000000 must be copied verbatim from the digest",
                      self.cli.call_args.kwargs["input"])

    def test_replan_without_own_channel_or_export_and_retry(self):
        self.save_selection(niches=[self.result["niches"][1]])
        (self.directory / "08-content-plan.md").write_text("Original plan", encoding="utf-8")
        for path in self.out.iterdir():
            path.unlink()
        self.cli.side_effect = [CompletedProcess([], 0, stdout="invalid"),
                               CompletedProcess([], 0, stdout=self.stage_markdown("10-replan"))]
        note = "  Move Thursday\nkeep the angle  "
        self.assertEqual(self.start("replan", note), 0, self.stderr.getvalue())
        self.assertEqual(self.cli.call_count, 2)
        prompt = self.cli.call_args.kwargs["input"]
        self.assertIn(f"=== FILE: note.md ===\n{note}\n=== END FILE ===", prompt)
        self.assertIn('"status": "not_configured"', prompt)
        self.assertIn('"niche_id": "US-long-00000001"', prompt)
        output = (self.directory / "10-replan.md").read_text(encoding="utf-8")
        self.assertIn("## Ramp facts\n\nValues are [Measured]", output)
        self.assertIn("not_configured", output)
        self.assertNotIn("Evidence line", output)
        self.assertTrue(output.endswith(plan.EVIDENCE_NOTE + "\n"))
        self.assertIn("## 10-replan\n\nEvidence line", (self.directory / "evidence.md").read_text(encoding="utf-8"))
        metadata = json.loads((self.directory / "10-replan.json").read_text(encoding="utf-8"))
        self.assertEqual(metadata, {"niche_id": "US-long-00000001", "market": "US",
                                   "based_on": f"runs/{self.directory.name}/08-content-plan.md"})

    def test_replan_requires_plan_and_nonempty_note_without_cli(self):
        self.assertEqual(self.start("replan", "Change schedule"), 1)
        self.assertIn("No content plan found. Run build first.", self.stderr.getvalue())
        self.assertEqual(self.start("replan", " \n "), 1)
        self.assertIn("note must not be empty", self.stderr.getvalue())
        self.which.assert_not_called()
        self.cli.assert_not_called()

    def test_plan_in_force_order_and_ambiguous_selection(self):
        self.save_selection()
        content = self.directory / "08-content-plan.md"
        content.write_text("Plan", encoding="utf-8")
        with self.assertRaisesRegex(plan.PlanError, "Cannot determine niche_id/market"):
            plan.plan_in_force(self.root / "runs")
        self.write_json(content.with_suffix(".json"), {"niche_id": "US-long-00000002"})
        path, selection = plan.plan_in_force(self.root / "runs")
        self.assertEqual(path, content)
        self.assertEqual(selection["niche_id"], "US-long-00000002")
        replan = self.directory / "10-replan.md"
        replan.write_text("Replan", encoding="utf-8")
        self.write_json(replan.with_suffix(".json"), {"niche_id": "VN-long-00000001", "market": "VN", "based_on": "prior"})
        self.assertEqual(plan.plan_in_force(self.root / "runs")[0], replan)
        newer = self.directory.parent / (date.today() + timedelta(days=1)).isoformat()
        self.save_selection(newer, [self.result["niches"][1]])
        newest = newer / content.name
        newest.write_text("Newest", encoding="utf-8")
        self.assertEqual(plan.plan_in_force(self.root / "runs")[0], newest)

    def test_markdown_retry_and_evidence_replacement(self):
        self.save_selection()
        stages = []

        def respond(argv, *, input, **kwargs):
            stage = self.stage_from_prompt(input)
            stages.append(stage)
            result = self.stage_markdown(stage)
            if len(stages) == 1:
                result = result.replace("## Summary\n", "")
            elif len(stages) == 2:
                self.assertIn("Correction: Missing ## Summary", input.splitlines()[-1])
                result = result.replace("Evidence line", "Replacement evidence")
            return CompletedProcess(argv, 0, stdout=result)

        (self.directory / "evidence.md").write_text("## 02-niches\n\nOriginal niche evidence\n\n"
                                                    "## 09-policy\n\nOld evidence\n", encoding="utf-8")
        self.cli.side_effect = respond
        self.assertEqual(self.start("build", self.selection_id), 0, self.stderr.getvalue())
        self.assertEqual(stages, ["09-policy", *plan.BUILD_STAGES])
        evidence = (self.directory / "evidence.md").read_text(encoding="utf-8")
        self.assertEqual(evidence.count("## 09-policy"), 1)
        self.assertIn("Original niche evidence", evidence)
        self.assertIn("Replacement evidence", evidence)
        self.assertNotIn("Old evidence", evidence)

    def stage_from_prompt(self, prompt):
        context = prompt.split("=== FILE: run.json ===\n")[1].split("\n=== END FILE ===")[0]
        stage = json.loads(context)["stage"]
        return next(name for name in plan.BUILD_STAGES if int(name[:2]) == stage)

    def test_build_only_runs_selected_stages_in_build_order(self):
        prior = self.root / "runs" / (date.today() - timedelta(days=1)).isoformat()
        self.save_selection(prior)
        for only in ("9,6", "6,9", "09,06", "06,09"):
            with self.subTest(only=only):
                original = {}
                for stage in plan.BUILD_STAGES:
                    path = prior / f"{stage}.md"
                    path.write_text(f"Saved {stage}\n", encoding="utf-8")
                    original[stage] = path.read_bytes()
                selection = (prior / "02-niches.json").read_bytes()
                (prior / "evidence.md").write_text(
                    "## 02-niches\n\nOriginal niche evidence\n\n" + "\n\n".join(
                        f"## {stage}\n\nOld {stage} evidence" for stage in plan.BUILD_STAGES
                    ) + "\n", encoding="utf-8",
                )
                stages = []

                def respond(argv, *, input, **kwargs):
                    stage = self.stage_from_prompt(input)
                    stages.append(stage)
                    if stage == "06-visual":
                        self.assertIn("=== FILE: 03-competitors.md ===\nSaved 03-competitors\n", input)
                        self.assertIn("=== FILE: 05-branding.md ===\nSaved 05-branding\n", input)
                        self.assertIn("=== FILE: 09-policy.md ===\n## Summary", input)
                    return CompletedProcess(argv, 0, stdout=self.stage_markdown(stage))

                self.cli.reset_mock()
                self.cli.side_effect = respond
                self.assertEqual(self.start("build", self.selection_id, "--only", only), 0,
                                 self.stderr.getvalue())
                self.assertEqual(stages, ["09-policy", "06-visual"])
                self.assertEqual(self.cli.call_count, 2)
                self.api.assert_not_called()
                self.assertFalse(self.directory.exists())
                self.assertEqual((prior / "02-niches.json").read_bytes(), selection)
                evidence = (prior / "evidence.md").read_text(encoding="utf-8")
                self.assertIn("Original niche evidence", evidence)
                for stage in plan.BUILD_STAGES:
                    path = prior / f"{stage}.md"
                    self.assertEqual(evidence.count(f"## {stage}"), 1)
                    if stage in stages:
                        body, _ = plan.markdown_result(
                            self.stage_markdown(stage),
                            plan.prompt_block((self.prompts / f"{stage}.md").read_text(encoding="utf-8"),
                                              "headings"),
                        )
                        self.assertEqual(path.read_text(encoding="utf-8"),
                                         f"{body}\n\n{plan.EVIDENCE_NOTE}\n")
                        self.assertNotIn(f"Old {stage} evidence", evidence)
                    else:
                        self.assertEqual(path.read_bytes(), original[stage])
                        self.assertIn(f"## {stage}\n\nOld {stage} evidence", evidence)
                self.assertEqual(evidence.count("Evidence line"), 2)

    def test_build_only_rejects_invalid_numbers_before_cli_calls(self):
        for only in ("2", "10", "9,2", "6,10", "009", "six", "", "9,"):
            with self.subTest(only=only):
                self.stderr.seek(0)
                self.stderr.truncate()
                with self.assertRaises(SystemExit) as raised:
                    self.start("build", self.selection_id, "--only", only)
                self.assertEqual(raised.exception.code, 2)
                self.assertIn("--only must be comma-separated stage numbers from 3 to 9",
                              self.stderr.getvalue())
                self.which.assert_not_called()
                self.cli.assert_not_called()
                self.api.assert_not_called()
                self.assertFalse(self.directory.exists())

    def test_build_only_missing_stage_input_errors_before_cli_call(self):
        self.save_selection()
        self.assertEqual(self.start("build", self.selection_id, "--only", "06"), 1)
        self.assertIn("06-visual:", self.stderr.getvalue())
        self.assertIn("09-policy.md", self.stderr.getvalue())
        self.cli.assert_not_called()
        self.api.assert_not_called()
        self.assertFalse((self.directory / "06-visual.md").exists())

    def test_build_uses_newest_matching_selection_and_stops_on_failed_stage(self):
        self.save_selection(niches=self.result["niches"][1:])
        prior = self.root / "runs" / (date.today() - timedelta(days=1)).isoformat()
        older = self.root / "runs" / (date.today() - timedelta(days=2)).isoformat()
        self.save_selection(prior)
        self.save_selection(older)
        stages = []

        def respond(argv, *, input, **kwargs):
            stage = self.stage_from_prompt(input)
            stages.append(stage)
            output = self.stage_markdown(stage) if stage != "04-keywords" else "Unvalidated response\n"
            return CompletedProcess(argv, 0, stdout=output)

        self.cli.side_effect = respond
        self.assertEqual(self.start("build", self.selection_id), 1)
        self.assertEqual(stages, ["09-policy", "03-competitors", "04-keywords", "04-keywords"])
        self.assertEqual((prior / "04-keywords.failed.md").read_text(encoding="utf-8"), "Unvalidated response\n")
        self.assertTrue((prior / "03-competitors.md").exists())
        self.assertFalse((prior / "04-keywords.md").exists())
        self.assertFalse((self.directory / "09-policy.md").exists())
        self.assertFalse((older / "09-policy.md").exists())

    def test_codex_uses_output_file_and_schema(self):
        answers = []

        def respond(argv, **kwargs):
            self.assertEqual(argv[:8], ["stub-codex", "exec", "--ephemeral", "--sandbox", "read-only",
                                        "--skip-git-repo-check", "-o", argv[7]])
            self.assertNotIn("--trust", argv)
            self.assertEqual(argv[8:], ["--output-schema", str(self.prompts / "02-niches.schema.json"), "-"])
            answer = Path(argv[7])
            answers.append(answer)
            self.write_json(answer, self.result)
            return CompletedProcess(argv, 0, stdout="unused stdout")

        self.cli.side_effect = respond
        self.assertEqual(self.start("niches", "--cli", "codex"), 0, self.stderr.getvalue())
        self.which.assert_called_once_with("codex")
        self.assertEqual(len(answers), 1)
        self.assertFalse(answers[0].exists())

    def test_cli_failure_includes_output_tail(self):
        error_text = "--json-schema is not a valid JSON Schema"
        for cli in ("claude", "codex"):
            for stderr in ("discarded prefix" + "x" * 500 + "\n  " + error_text + "\t details\n", "", None):
                with self.subTest(cli=cli, stderr=stderr):
                    self.cli.side_effect = CalledProcessError(
                        1, [f"stub-{cli}"], output="stdout\n  fallback", stderr=stderr,
                    )
                    with self.assertRaises(plan.PlanError) as raised:
                        plan.run_cli(cli, f"stub-{cli}", self.root / "ai", plan.NICHES, "prompt")
                    message = str(raised.exception)
                    prefix = f"{cli} exited with code 1 in {plan.NICHES}: "
                    self.assertTrue(message.startswith(prefix))
                    detail = message[len(prefix):]
                    if stderr:
                        self.assertIn(error_text + " details", detail)
                        self.assertNotIn("discarded prefix", detail)
                        self.assertNotIn("stdout", detail)
                    else:
                        self.assertEqual(detail, "stdout fallback")
                    self.assertLessEqual(len(detail), 500)
                    self.assertEqual(detail, " ".join(detail.split()))

    def test_build_checks_handles_and_passes_branding_table_to_setup(self):
        self.save_selection()

        def respond(argv, *, input, **kwargs):
            stage = self.stage_from_prompt(input)
            output = self.stage_markdown(stage)
            if stage == "05-branding":
                output = output.replace("## Name options\n", "## Name options\n\n"
                                        "- @taken — Taken — reason\n- @free — Free — reason\n"
                                        "- @error — Error — reason\n")
                output += "- @ignored — Ignored — outside options\n"
            if stage == "07-setup":
                self.assertIn("| @free | No channel found |", input)
            return CompletedProcess(argv, 0, stdout=output)

        self.cli.side_effect = respond
        self.api.side_effect = [{"items": [{"id": "test"}]}, {"items": []}, yt.APIError("Network error")]
        self.assertEqual(self.start("build", self.selection_id), 0, self.stderr.getvalue())
        self.assertEqual(self.api.call_args_list, [call("channels", {"part": "id", "forHandle": handle},
                                                        before_retry=ANY)
                                                   for handle in ("@taken", "@free", "@error")])
        branding = (self.directory / "05-branding.md").read_text(encoding="utf-8")
        self.assertIn("| @taken | Taken |", branding)
        self.assertIn("| @error | Not checked: Network error |", branding)
        self.assertNotIn("Evidence line", branding)
        self.assertTrue(branding.endswith(plan.EVIDENCE_NOTE + "\n"))

    def test_missing_export_errors_and_old_export_only_warns(self):
        export_md = self.out / "export.md"
        export_md.unlink()
        self.assertEqual(self.start("niches"), 1)
        self.assertIn("run run.bat first", self.stderr.getvalue())
        self.cli.assert_not_called()
        export_md.write_text("Export", encoding="utf-8")
        self.export["generated_at"] = (datetime.now(UTC) - timedelta(hours=25)).isoformat()
        self.write_json(self.out / "export.json", self.export)
        self.cli.reset_mock(side_effect=True)
        self.cli.return_value = self.claude_result()
        self.assertEqual(self.start("niches"), 0)
        self.assertIn("Warning: export is older than 24 hours", self.stderr.getvalue())


