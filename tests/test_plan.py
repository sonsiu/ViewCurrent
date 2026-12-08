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

from collector import db, plan, yt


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
                niche_id = f"{market}-long-{index}"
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
            "schema_version": 1, "export_generated_at": self.export["generated_at"], "niches": [],
            "data_caveats": ["Low coverage"], "evidence": [],
        }
        for index in range(3):
            niche_id = f"US-long-{index}"
            evidence_id = f"E{index + 1}"
            self.result["niches"].append({
                "market": "US", "kind": "long", "niche_id": niche_id, "label": f"Niche {index}",
                "scores": {name: {"score": 3, "reason": f"Because [{evidence_id}]", "label": label}
                           for name, label in zip(plan.SCORES, ["Measured"] * 3 + ["Not measured"] * 3)},
                "persona": {"text": "Curious viewers", "label": "Not measured"}, "evidence_ids": [evidence_id],
            })
            self.result["evidence"].append({"id": evidence_id, "niche_id": niche_id, "label": "Measured",
                                            "claim": "Measured gain", "value": f"{index} over 7d",
                                            "video_ids": [f"US{index:09d}"]})
        self.directory = self.root / "runs" / date.today().isoformat()
        self.selection_id = "US-long-0"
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
                self.assertIn("US-long-0 | Niche 0 | 3 | 3 | 3 | 3 | 3 | 3", self.stdout.getvalue())

    def test_bad_niche_is_retried_once_then_fails(self):
        self.result["niches"][0]["niche_id"] = "US-long-99"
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


