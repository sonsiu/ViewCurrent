"""Run the ViewCurrent launch-planning stages from local exports."""

import argparse
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from . import db, own_channel, yt
from .analyze import atomic_write


NICHES = "02-niches"
BUILD_STAGES = (
    "09-policy", "03-competitors", "04-keywords", "05-branding", "06-visual", "07-setup",
    "08-content-plan",
)
KINDS = ("short", "long")
SCORES = ("demand", "breadth", "competition", "production_fit", "policy_risk", "monetization_potential")
EVIDENCE_NOTE = "_Evidence: evidence.md (deleted after 30 days)._"
HANDLE = re.compile(r"- (@[A-Za-z0-9._-]{3,30}) — .+? — .+")


class PlanError(RuntimeError):
    """The pipeline cannot complete a stage."""


def read(path):
    return path.read_text(encoding="utf-8")


def json_text(value):
    return json.dumps(value, ensure_ascii=False, indent=2)


def prompt_block(prompt, name):
    match = re.search(rf"^```{name}\n(.*?)^```$", prompt, re.MULTILINE | re.DOTALL)
    if not match:
        raise PlanError(f"Stage prompt is missing its {name} block")
    return match[1].strip().splitlines()


def assemble_prompt(rules, prompt, load_input):
    blocks = [rules.rstrip(), prompt.rstrip()]
    for name in prompt_block(prompt, "inputs"):
        content = load_input(name)
        separator = "" if content.endswith("\n") else "\n"
        blocks.append(f"=== FILE: {name} ===\n{content}{separator}=== END FILE ===")
    return "\n\n".join(blocks) + "\n"


def export_market(export, market):
    for entry in export["markets"]:
        if entry["id"] == market:
            return entry
    raise PlanError(f"Market {market} is missing from export.json. Run run.bat first.")


def rank_video(video):
    gain = video["gain"]["7d"]
    if gain is None:
        gain = video["gain"]["24h"]
    return (gain is None, -gain if gain is not None else 0, video["id"])


def niche_videos(market):
    videos = defaultdict(list)
    for video in market["videos"]:
        videos[video["niche_id"]].append(video)
    return videos


def make_digest(export, market):
    market = export_market(export, market)
    videos = niche_videos(market)
    bands = {channel["id"]: channel["sub_band"] for channel in market["channels"]}
    kinds = {}
    for kind in KINDS:
        niches = []
        for niche in market["kinds"][kind]["niches"][:30]:
            members = videos[niche["id"]]
            channels = sorted({video["channel_id"] for video in members})
            top = sorted(members, key=rank_video)[:3]
            entry = {key: value for key, value in niche.items() if key != "daily"}
            entry["channel_sub_bands"] = dict(Counter(bands[channel] or "unknown" for channel in channels))
            entry["top_videos"] = [
                {key: video[key] for key in ("id", "title", "gain", "sub_band")} for video in top
            ]
            niches.append(entry)
        kinds[kind] = {"niches": niches}
    return {"generated_at": export["generated_at"], "coverage": market["coverage"],
            "windows": market["windows"], "kinds": kinds}


def make_niche(export, selection):
    market = export_market(export, selection["market"])
    niche_id = selection["niche_id"]
    niche = next((item for item in market["kinds"][selection["kind"]]["niches"]
                  if item["id"] == niche_id), None)
    if niche is None:
        raise PlanError(f"Niche {niche_id} is missing from the current export. Run niches again.")
    videos = sorted(niche_videos(market)[niche_id], key=rank_video)[:20]
    channel_ids = {video["channel_id"] for video in videos}
    return {"selection": selection, "niche": niche, "videos": videos,
            "channels": [channel for channel in market["channels"] if channel["id"] in channel_ids]}


def find_selection(runs, niche_id):
    for path in sorted(runs.glob("*/02-niches.json"), reverse=True):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", path.parent.name):
            continue
        for entry in json.loads(read(path))["niches"]:
            if entry["niche_id"] == niche_id:
                return path.parent, entry
    raise PlanError(f"No saved niche selection contains {niche_id}. Run niches first.")


def run_cli(cli, executable, ai_dir, stage, prompt):
    schema = ai_dir / "prompts" / f"{NICHES}.schema.json"
    options = dict(input=prompt, cwd=ai_dir, capture_output=True, encoding="utf-8", timeout=900)
    try:
        if cli == "claude":
            argv = [executable, "-p", "--safe-mode", "--tools", "WebSearch,WebFetch",
                    "--allowedTools", "WebSearch,WebFetch",
                    "--disallowedTools", "mcp__*", "--no-session-persistence"]
            if stage == NICHES:
                argv += ["--output-format", "json", "--json-schema", read(schema)]
            result = subprocess.run(argv, check=True, **options)
            return result.stdout

        with TemporaryDirectory() as directory:
            answer = Path(directory) / "answer.txt"
            argv = [executable, "exec", "--ephemeral", "--sandbox", "read-only",
                    "--skip-git-repo-check", "-o", str(answer)]
            if stage == NICHES:
                argv += ["--output-schema", str(schema)]
            subprocess.run([*argv, "-"], check=True, **options)
            return read(answer)
    except subprocess.TimeoutExpired:
        raise PlanError(f"{cli} timed out after 900 seconds in {stage}") from None
    except subprocess.CalledProcessError as error:
        detail = " ".join((error.stderr or error.stdout or "")[-500:].split())
        message = f"{cli} exited with code {error.returncode} in {stage}"
        if detail:
            message += f": {detail}"
        raise PlanError(message) from None


def validate_schema(value, schema, definitions, path="$"):
    """Validate the keywords used by the stage 2 schema."""
    if "$ref" in schema:
        schema = definitions[schema["$ref"].removeprefix("#/$defs/")]
    types = {"object": dict, "array": list, "integer": int, "string": str}
    if "type" in schema and type(value) is not types[schema["type"]]:
        raise ValueError(f"{path} must be {schema['type']}")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"{path} must be one of {schema['enum']}")
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        missing = set(schema.get("required", ())) - value.keys()
        if missing:
            raise ValueError(f"{path} is missing {', '.join(sorted(missing))}")
        if schema.get("additionalProperties") is False and value.keys() - properties.keys():
            raise ValueError(f"{path} contains unexpected properties")
        for name in value.keys() & properties.keys():
            validate_schema(value[name], properties[name], definitions, f"{path}.{name}")
    elif isinstance(value, list):
        if not schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", len(value)):
            raise ValueError(f"{path} has the wrong number of items")
        if "items" in schema:
            for index, item in enumerate(value):
                validate_schema(item, schema["items"], definitions, f"{path}[{index}]")
    elif isinstance(value, str):
        if len(value) > schema.get("maxLength", len(value)):
            raise ValueError(f"{path} is too long")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            raise ValueError(f"{path} does not match {schema['pattern']}")
    elif type(value) is int and not schema.get("minimum", value) <= value <= schema.get("maximum", value):
        raise ValueError(f"{path} is out of range")


def niche_result(raw, cli, schema, market, digest, export):
    result = json.loads(raw)
    if cli == "claude" and isinstance(result, dict) and "niches" not in result:
        if result.get("is_error"):
            raise ValueError("Claude returned an error envelope")
        envelope = result
        result = envelope.get("structured_output")
        if result is None:
            result = envelope.get("result")
        if isinstance(result, str):
            result = json.loads(result)
    validate_schema(result, schema, schema["$defs"])
    labels = {item["id"]: item["label"] for kind in KINDS for item in digest["kinds"][kind]["niches"]}
    allowed = {kind: {item["id"] for item in digest["kinds"][kind]["niches"]} for kind in KINDS}
    niche_ids = set().union(*allowed.values())
    evidence_ids = {item["id"] for item in result["evidence"]}
    video_ids = {video["id"] for entry in export["markets"] for video in entry["videos"]}
    for niche in result["niches"]:
        if niche["market"] != market or niche["niche_id"] not in allowed[niche["kind"]]:
            raise ValueError("Every niche_id must belong to the selected market and kind in the digest")
        if niche["label"] != labels[niche["niche_id"]]:
            raise ValueError(f"label for {niche['niche_id']} must be copied verbatim from the digest")
        references = set(niche["evidence_ids"])
        for score in niche["scores"].values():
            references.update(re.findall(r"\bE[0-9]+\b", score["reason"]))
        if references - evidence_ids:
            raise ValueError("Every evidence_id must exist in evidence")
    for item in result["evidence"]:
        if item["niche_id"] not in niche_ids:
            raise ValueError("Every evidence niche_id must exist in the digest")
        if set(item["video_ids"]) - video_ids:
            raise ValueError("Every evidence video_id must exist in export.json")
    return result


def markdown_result(raw, headings):
    lines = raw.splitlines()
    found = [line for line in lines if line.startswith("## ")]
    if found != headings:
        missing = [heading for heading in headings if heading not in found]
        repeated = [heading for heading in headings if found.count(heading) > 1]
        unexpected = [heading for heading in found if heading not in headings]
        problems = [f"{label} {', '.join(items)}" for label, items in (
            ("Missing", missing), ("Repeated", repeated), ("Unexpected", unexpected),
        ) if items]
        if not problems:
            problems.append("Misordered " + ", ".join(headings))
        raise ValueError(". ".join(problems) + ". Use this exact heading order: " + ", ".join(headings))
    split = lines.index("## Evidence")
    return "\n".join(lines[:split]).strip(), "\n".join(lines[split + 1:]).strip()


def checked_output(invoke, prompt, validate, failed=None):
    for attempt in range(2):
        raw = invoke(prompt)
        try:
            return validate(raw)
        except ValueError as error:
            if attempt:
                if failed is not None:
                    atomic_write(failed, raw)
                raise PlanError(str(error)) from None
            prompt += f"\nCorrection: {error}\n"


def write_evidence(directory, stage, evidence):
    path = directory / "evidence.md"
    heading = f"## {stage}"
    block = f"{heading}\n\n{evidence}".rstrip()
    current = read(path).rstrip() if path.exists() else ""
    sections = re.split(r"(?=^## )", current, flags=re.MULTILINE)
    for index, section in enumerate(sections):
        if section.partition("\n")[0] == heading:
            sections[index] = block
            break
    else:
        sections.append(block)
    atomic_write(path, "\n\n".join(section.rstrip() for section in sections if section.strip()) + "\n")


def evidence_lines(items):
    lines = []
    for item in items:
        claim = " ".join(item["claim"].splitlines())
        value = " ".join(item["value"].splitlines())
        videos = ", ".join(item["video_ids"]) or "—"
        lines.append(f"- {item['id']} · {item['label']} · {claim} · {value} · {videos}")
    return "\n".join(lines)


def handle_check(body):
    lines = ["## Handle check", "", "Taken and No channel found are [Measured] YouTube API results.",
             "", "| Handle | Result | Checked at |", "| --- | --- | --- |"]
    in_options = False
    for line in body.splitlines():
        if line.startswith("## "):
            in_options = line == "## Name options"
        match = HANDLE.fullmatch(line) if in_options else None
        if match is None:
            continue
        handle = match[1]
        try:
            response = yt.api_get("channels", {"part": "id", "forHandle": handle},
                                  before_retry=lambda: False)
            result = "Taken" if response.get("items") else "No channel found"
        except (yt.APIError, ValueError) as error:
            detail = " ".join(str(error).split()).replace("|", r"\|")
            result = f"Not checked: {detail}"
        checked_at = datetime.now(UTC).isoformat(timespec="seconds")
        lines.append(f"| {handle} | {result} | {checked_at} |")
    return "\n".join(lines)


def print_scores(niches):
    headers = ("niche_id", "label", *SCORES)
    print(" | ".join(headers))
    print(" | ".join("-" * len(header) for header in headers))
    for niche in niches:
        scores = (str(niche["scores"][name]["score"]) for name in SCORES)
        print(" | ".join((niche["niche_id"], niche["label"], *scores)))


def plan_in_force(runs):
    """Choose by folder date, preferring stage 10 on ties.

    Stage 10 stores niche_id, market and based_on in 10-replan.json next to
    its Markdown. Build writes into its selection's date folder, which can
    contain multiple candidates. A stage-8 sidecar records the chosen niche ID;
    market comes from that folder's 02-niches.json. Legacy builds without this
    sidecar must have one unambiguous candidate; never assume the first entry.
    """
    candidates = [path for name in ("08-content-plan.md", "10-replan.md")
                  for path in runs.glob(f"*/{name}")
                  if re.fullmatch(r"\d{4}-\d{2}-\d{2}", path.parent.name)]
    if not candidates:
        raise PlanError("No content plan found. Run build first.")
    path = max(candidates, key=lambda path: (path.parent.name, path.name))
    try:
        if path.stem == "10-replan":
            selection = json.loads(read(path.with_suffix(".json")))
            if not all(selection.get(key) for key in ("niche_id", "market", "based_on")):
                raise ValueError("incomplete replan sidecar")
        else:
            niches = json.loads(read(path.parent / "02-niches.json"))["niches"]
            sidecar = path.with_suffix(".json")
            if sidecar.exists():
                niche_id = json.loads(read(sidecar))["niche_id"]
                niches = [entry for entry in niches if entry["niche_id"] == niche_id]
            if len(niches) != 1:
                raise ValueError("folder selection does not identify one niche; rebuild stage 8")
            selection = niches[0]
        if not selection.get("niche_id") or not selection.get("market"):
            raise ValueError("missing niche_id or market")
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise PlanError(f"Cannot determine niche_id/market for {path}: {error}") from None
    return path, selection


def run_pipeline(args, root):
    config = json.loads(read(root / "config.json"))
    cli = args.cli or config.get("ai_cli", "claude")
    if cli not in ("claude", "codex"):
        raise PlanError(f"Unknown AI CLI {cli!r}. Choose claude or codex.")
    export_json, export_md = (root / "out" / name for name in ("export.json", "export.md"))
    if args.command != "replan":
        if not export_json.is_file() or not export_md.is_file():
            raise PlanError("Missing out/export.json or out/export.md. Please run run.bat first.")
        export = json.loads(read(export_json))
        generated_at = datetime.fromisoformat(export["generated_at"])
        if datetime.now(UTC) - generated_at > timedelta(hours=24):
            print("Warning: export is older than 24 hours.", file=sys.stderr)

    today = date.today().isoformat()
    runs = root / "runs"
    if args.command == "replan":
        if not args.note.strip():
            raise PlanError("Replan note must not be empty.")
        current, selection = plan_in_force(runs)
        based_on = current.relative_to(root).as_posix()
        niche_id, market = selection["niche_id"], selection["market"]
        directory, stages = runs / today, ("10-replan",)
        own = own_channel.results(root / "data" / "viewcurrent.sqlite", config)
        inputs = {"note.md": args.note, "current-plan.md": read(current),
                  "own-channel.json": json_text(own)}
    elif args.command == "niches":
        market = args.market or config["markets"][0]["id"]
        directory, stages, niche_id = runs / today, (NICHES,), None
        digest = make_digest(export, market)
        inputs = {"niche-digest.json": json_text(digest)}
    else:
        niche_id = args.niche_id
        directory, selection = find_selection(runs, niche_id)
        market, stages = selection["market"], args.only or BUILD_STAGES
        inputs = {"niche.json": json_text(make_niche(export, selection))}

    executable = shutil.which(cli)
    if executable is None:
        raise PlanError(f"Could not find {cli} on PATH")
    ai = root / "ai"
    prompts = ai / "prompts"
    rules = read(prompts / "_rules.md")
    if args.command != "replan":
        inputs["export.md"] = read(export_md)
    directory.mkdir(parents=True, exist_ok=True)

    def load_input(name):
        if name in inputs:
            return inputs[name]
        if re.fullmatch(r"\d\d-[a-z-]+\.md", name):
            return read(directory / name)
        raise PlanError(f"Unknown prompt input {name}")

    for stage in stages:
        try:
            inputs["run.json"] = json_text({"date": today, "market": market, "niche_id": niche_id,
                                             "stage": int(stage[:2])})
            if stage == "10-replan":
                inputs["run.json"] = json_text({"date": today, "market": market, "niche_id": niche_id,
                                                "stage": 10, "based_on": based_on})
            template = read(prompts / f"{stage}.md")
            prompt = assemble_prompt(rules, template, load_input)

            def invoke(text):
                return run_cli(cli, executable, ai, stage, text)

            if stage == NICHES:
                schema = json.loads(read(prompts / f"{stage}.schema.json"))
                failed = directory / f"{stage}.failed.json"
                result = checked_output(prompt=prompt, invoke=invoke, validate=lambda raw: niche_result(
                    raw, cli, schema, market, digest, export
                ), failed=failed)
                write_evidence(directory, stage, evidence_lines(result.pop("evidence")))
                atomic_write(directory / f"{stage}.json", json_text(result) + "\n")
                failed.unlink(missing_ok=True)
                print_scores(result["niches"])
            else:
                headings = prompt_block(template, "headings")
                body, evidence = checked_output(invoke, prompt, lambda raw: markdown_result(raw, headings),
                                                directory / f"{stage}.failed.md")
                if stage == "05-branding":
                    body += "\n\n" + handle_check(body)
                if stage == "10-replan":
                    body += "\n\n" + own_channel.ramp_facts(own)
                write_evidence(directory, stage, evidence)
                atomic_write(directory / f"{stage}.md", f"{body}\n\n{EVIDENCE_NOTE}\n")
                if stage == "08-content-plan":
                    atomic_write(directory / f"{stage}.json", json_text({"niche_id": niche_id}) + "\n")
                if stage == "10-replan":
                    atomic_write(directory / "10-replan.json", json_text({
                        "niche_id": niche_id, "market": market, "based_on": based_on,
                    }) + "\n")
                (directory / f"{stage}.failed.md").unlink(missing_ok=True)
        except (PlanError, OSError, UnicodeError) as error:
            raise PlanError(f"{stage}: {error}") from None


def parse_only(value):
    numbers = value.split(",")
    if any(not re.fullmatch(r"0?[3-9]", number) for number in numbers):
        raise argparse.ArgumentTypeError(
            "--only must be comma-separated stage numbers from 3 to 9 (leading zero optional)"
        )
    selected = {int(number) for number in numbers}
    return tuple(stage for stage in BUILD_STAGES if int(stage[:2]) in selected)


def main(argv=None, *, root=db.REPO_ROOT):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", choices=("claude", "codex"))
    commands = parser.add_subparsers(dest="command", required=True)
    niches = commands.add_parser("niches")
    niches.add_argument("--market", choices=("US", "VN"))
    build = commands.add_parser("build")
    build.add_argument("niche_id")
    build.add_argument("--only", type=parse_only, help="Run only these comma-separated stages (3-9)")
    replan = commands.add_parser("replan")
    replan.add_argument("note")
    for command in (niches, build, replan):
        command.add_argument("--cli", choices=("claude", "codex"), default=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        run_pipeline(args, root)
    except (PlanError, OSError, ValueError, KeyError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
