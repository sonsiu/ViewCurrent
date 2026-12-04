import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


@unittest.skipUnless(os.name == "nt", "requires Windows batch and PowerShell")
class RunBatchTest(unittest.TestCase):
    def test_runner_with_offline_stages(self):
        runner = (Path(__file__).resolve().parents[1] / "run.bat").read_text(encoding="utf-8")
        # Observe the browser branch without launching a browser.
        launch = 'start "" "out\\report.html"'
        self.assertIn(launch, runner)
        runner = runner.replace(launch, "echo browser>browser.txt")
        cases = (
            ([], {}, 0, True, ["collect", "analyze", "report"], []),
            (["--no-search"], {"collect": 3}, 3, True, ["collect", "analyze", "report"],
             ["ViewCurrent collection failed|collect stderr"]),
            (["--scheduled", "--no-search"], {}, 0, False, ["collect", "analyze", "report"], []),
            (["--scheduled", "--no-search"], {"analyze": 4}, 4, False, ["collect", "analyze"],
             ["ViewCurrent report failed|analyze stderr"]),
            ([], {"report": 5}, 5, False, ["collect", "analyze", "report"],
             ["ViewCurrent report failed|report stderr"]),
            (["--scheduled"], {"collect": 3, "report": 5}, 3, False, ["collect", "analyze", "report"],
             ["ViewCurrent collection failed|collect stderr", "ViewCurrent report failed|report stderr"]),
        )
        for args, failures, code, browser, stages, toasts in cases:
            with self.subTest(args=args, failures=failures), TemporaryDirectory(prefix="runner test ! ") as folder:
                root = Path(folder)
                (root / "run.bat").write_text(runner, encoding="utf-8")
                (root / "notify.ps1").write_text(
                    "param($Title, $Message)\n"
                    "Add-Content -LiteralPath 'toasts.txt' -Encoding UTF8 -Value ($Title + '|' + $Message.Trim())\n",
                    encoding="utf-8",
                )
                (root / "collector").mkdir()
                (root / "collector" / "__init__.py").touch()
                for stage in ("collect", "analyze", "report"):
                    (root / "collector" / f"{stage}.py").write_text(
                        "import json, sys\n"
                        "from pathlib import Path\n"
                        "with Path('stages.jsonl').open('a', encoding='utf-8') as trace:\n"
                        f"    print(json.dumps([{stage!r}, sys.argv[1:]]), file=trace)\n"
                        f"print({stage + ' stderr'!r}, file=sys.stderr, end='')\n"
                        f"sys.exit({failures.get(stage, 0)})\n",
                        encoding="utf-8",
                    )

                env = dict(os.environ, PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"])
                result = subprocess.run(
                    [os.environ["ComSpec"], "/d", "/c", r".\run.bat", *args],
                    cwd=root, env=env, capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(result.returncode, code, result.stderr)
                trace = (root / "stages.jsonl").read_text(encoding="utf-8").splitlines()
                forwarded = args[1:] if args[:1] == ["--scheduled"] else args
                self.assertEqual([json.loads(line) for line in trace],
                                 [[stage, forwarded if stage == "collect" else []] for stage in stages])
                self.assertEqual((root / "browser.txt").exists(), browser)
                toast_log = root / "toasts.txt"
                actual_toasts = toast_log.read_text(encoding="utf-8-sig").splitlines() if toast_log.exists() else []
                self.assertEqual(actual_toasts, toasts)
                self.assertEqual((root / "out" / "last_run.log").read_text(encoding="utf-8"),
                                 "".join(f"{stage} stderr" for stage in stages))
                self.assertEqual(result.stderr.splitlines(), [f"{stage} stderr" for stage in stages])
