"""Replay a scrubbed Atlas tool trace. Never run code or commands from a log."""

import argparse
import asyncio
import json
import shutil
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen

from codex_session import TARGET, incident, record
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from tape import Branch, Memory
from tape.campaign import dump

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
FIXTURE = ROOT / "results/codex-session.jsonl"
QUESTION = (
    "How many tests were in the previous report immediately before the first failed test report? "
    "How many were in the failing report itself? What was the status after the latest report? How many tests were in the second report overall? "
    "Return only a JSON array [previous_count,failing_count,status,second_count]."
)
NAMES = ("previous_count", "failing_count", "status", "second_count")
REQUESTS = [
    {
        "action": "test",
        "field": "tests",
        "occurrence": 1,
        "success": False,
        "side": "before",
    },
    {
        "action": "test",
        "field": "tests",
        "occurrence": 1,
        "success": False,
        "side": "after",
    },
    {"action": "test", "field": "status", "side": "after"},
    {"action": "test", "field": "tests", "occurrence": 2},
]


async def handoff(path):
    """Launch an independent stdio server. Its only input is the archive path."""
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(HERE / "shared_mcp.py"), "--archive", str(path)],
    )
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()

        async def call(name, args):
            result = await client.call_tool(name, args)
            if result.isError:
                raise RuntimeError(result.content[0].text)
            return result.structuredContent

        answers = await call(
            "handoff", {"queries": dict(zip(NAMES, REQUESTS, strict=True))}
        )
        facts = [answers[name] for name in NAMES]
        failing = await call("turn", {"number": facts[0]["turn"]})
        return facts, failing


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


# Reintroduce the observed dispatch bug in the current reviewed source. Never
# apply any text from a log. Each variant runs in its own disposable source tree.
LINE = "            plan = self._relative_plan(selector)\n"
BAD = r"""            if re.match(r"I\s+", selector, re.IGNORECASE):
                if re.search(r"\b(?:first|second|last|latest|again|previous|most recent)\b", selector, re.IGNORECASE):
                    return stop()
                selector = "the first time " + selector
"""
FIXES = {
    "disable_unranked": """            if re.match(r"I\\s+", selector, re.IGNORECASE) and not re.match(r"I\\s+(first|last) ", selector, re.IGNORECASE):
                return stop()
""",
    "delegate_to_reader": "",
    "normalize_rank": """            selector = re.sub(r"^I (first|last) ", r"the \\1 time I ", selector, flags=re.IGNORECASE)
""",
}


def run_tests(folder, replacement):
    shutil.copytree(
        ROOT / "src/tape",
        folder / "src/tape",
        ignore=shutil.ignore_patterns("__pycache__", "*.dylib"),
    )
    shutil.copy(HERE / "replay_checks.py", folder)
    source = folder / "src/tape/recall.py"
    original = source.read_text()
    if original.count(LINE) != 1:
        raise RuntimeError("Reproduction no longer matches the checkout")
    broken = original.replace(LINE, BAD + LINE)
    source.write_text(broken)
    if replacement is not None:
        source.write_text(broken.replace(BAD + LINE, replacement + LINE))
    command = [
        sys.executable,
        "-I",
        "-c",
        "import sys,unittest; sys.path[:0]=['src','.']; unittest.main(module='replay_checks')",
    ]
    result = subprocess.run(
        command, check=False, cwd=folder, capture_output=True, text=True, timeout=60
    )
    if "Ran 2 tests" not in result.stderr or "ERROR:" in result.stderr:
        raise RuntimeError(result.stderr)
    return {
        "passed": result.returncode == 0,
        "failures": [
            line.split()[1]
            for line in result.stderr.splitlines()
            if line.startswith("FAIL: ")
        ],
    }


def futures(path, turn):
    before = digest(path)
    with Memory(path, read_only=True) as source, TemporaryDirectory() as temp:
        root = Branch(source, turn)
        if root.recall(turn)[0]["failure"] != TARGET:
            raise ValueError("Unexpected failure")
        baseline = run_tests(Path(temp) / "broken", None)
        if baseline["failures"] != [TARGET]:
            raise RuntimeError(baseline)
        runs = []
        for name, patch in FIXES.items():
            fork = root.fork()
            state = fork.recall(turn)[0]
            result = run_tests(Path(temp) / name, patch)
            state.update(
                status="passed" if result["passed"] else "failed",
                tests=2,
                edits=state["edits"] + 1,
                failure=next(iter(result["failures"]), None),
            )
            fork.record(state, [{"patch": name, **result}])
            runs.append(fork.recall(turn + 1)[1][0])
        if root.recall(turn) != source.recall(turn) or len(root) != turn + 1:
            raise RuntimeError("Root mutated")
    if digest(path) != before:
        raise RuntimeError("Factual archive changed")
    return {
        "archive_sha256": before,
        "unchanged": True,
        "reproduced": baseline,
        "branches": runs,
    }


def infer(prompt, limit):
    """A fresh local request. Never include raw Codex messages or tool output."""
    body = {
        "model": "qwen4",
        "temperature": 0,
        "reasoning_effort": "low",
        "max_tokens": limit,
        "messages": [{"role": "user", "content": prompt}],
    }
    req = Request(
        "http://127.0.0.1:11435/v1/chat/completions",
        dump(body).encode(),
        {"Content-Type": "application/json"},
    )
    with urlopen(req, timeout=180) as response:
        reply = json.load(response)
    return reply["choices"][0]["message"].get("content"), {
        k: reply["usage"][k]
        for k in ("prompt_tokens", "completion_tokens", "total_tokens")
    }


def measure(events, facts, failure, runs):
    reports = [event for event in events if event["operation"] == "test"]
    index = next(i for i, event in enumerate(reports) if not event["passed"])
    expected = [
        reports[index - 1]["tests"],
        reports[index]["tests"],
        "passed" if reports[-1]["passed"] else "failed",
        reports[1]["tests"],
    ]
    if [f["value"] for f in facts] != expected:
        raise RuntimeError("MCP answers disagree with the session")
    projected = dict(zip(NAMES, facts, strict=True))
    answers = {}
    for mode, context in [("seek", projected), ("full", events)]:
        text, usage = infer(
            QUESTION
            + "\nEvidence (test reports are completed test events, not test requests):\n"
            + dump(context),
            1536,
        )
        try:
            answer = json.loads(
                (text or "").strip().removeprefix("```json").removesuffix("```")
            )
        except ValueError:
            answer = None
        answers[mode] = {**usage, "answer": answer, "correct": answer == expected}
    # Count the actual input to an independent review of each executed patch.
    # One output token only. This measures prompt cost, not reviewer quality.
    reviews = []
    for run in runs:
        event = run["patch"]
        change = {"remove": BAD, "insert": FIXES[event], "check": run}
        counts = {}
        for mode, prefix in [
            ("full", events[: failure["turn"] + 1]),
            ("delta", failure),
        ]:
            prompt = (
                "Review the candidate change against the recorded failure. Does it pass the reproduction tests?\n"
                + dump(prefix)
                + "\n"
                + dump(change)
            )
            _, usage = infer(prompt, 1)
            counts[mode] = usage["prompt_tokens"]
        reviews.append({"patch": event, **counts})
    return {"model": "qwen4", "model_answers": answers, "review_prompt_tokens": reviews}


def replay(path, events, *, model=False, visual=False):
    if path.exists():
        raise FileExistsError(path)
    count = record(path, events)
    initial = digest(path)
    facts, failure = asyncio.run(handoff(path))
    with Memory(path, read_only=True) as source:
        if [source.recall(i)[1][0]["outcome"] for i in range(count)] != events:
            raise RuntimeError("Imported records differ")
    report = {
        "records": count,
        "bytes": path.stat().st_size,
        "turn": failure["turn"],
        "handoff": facts,
        **futures(path, failure["turn"]),
    }
    if model:
        report.update(measure(events, facts, failure, report["branches"]))
    if visual:
        from replay_visual import capture

        report["visual"] = capture(path, events, failure["turn"])
    if digest(path) != initial:
        raise RuntimeError("Factual archive changed")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument(
        "--session",
        type=Path,
        help="Re-extract the published incident from its Atlas Codex JSONL",
    )
    parser.add_argument("--qwen", action="store_true")
    parser.add_argument("--visual", action="store_true")
    args = parser.parse_args()
    events = (
        incident(args.session)
        if args.session
        else list(map(json.loads, FIXTURE.read_text().splitlines()))
    )
    print(dump(replay(args.archive, events, model=args.qwen, visual=args.visual)))
