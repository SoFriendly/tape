"""Positive signals from bounded tool results. Never retain arbitrary benchmark text."""

import re
from decimal import Decimal

_NUMBER = r"(?:0|[1-9][0-9]{0,5})(?:\.[0-9]{1,6})?"
_METRIC = r"sync|latency|startup|load|build|render|import|export"
_TIMING = re.compile(rf"({_METRIC})(?: time)?[:=] *({_NUMBER}) *(ms|s)", re.IGNORECASE)
_BENCH = re.compile(
    r"(?:uv run )?python3? (?:[\w-]+/)*(?:bench(?:mark)?(?:_[\w-]+)?|[\w-]+_bench)\.py"
    r"|(?:npm run|make|cargo) bench(?:mark)?"
)
_PYTEST = re.compile(r"(?:uv run )?(?:python3? -m )?pytest(?: [\w./:-]+)*")
_PASS = re.compile(r"(?:=+ )?([1-9][0-9]{0,5}) passed in [0-9.]+s(?: =+)?")
_FEATURE = re.compile(
    r"Enabled (delta_cache|cache|compression|batching|prefetch|streaming|parallel) in "
)


def output_lines(out):
    # Codex can prepend execution metadata before the command's actual output.
    lines = out.strip().splitlines()
    if (
        lines
        and lines[0] in ("Exit code: 0", "Process exited with code 0")
        and "Output:" in lines[:6]
    ):
        lines = lines[lines.index("Output:") + 1 :]
    return lines


def passed(cmd, out):
    if not _PYTEST.fullmatch(cmd):
        return
    lines = output_lines(out)
    if (
        lines
        and (m := _PASS.fullmatch(lines[-1]))
        and all(re.fullmatch(r"[. ]+\[[ 0-9]+%\]", line) for line in lines[:-1])
    ):
        return m[1]


def timing(cmd, out):
    if not _BENCH.fullmatch(cmd):
        return
    lines = output_lines(out)
    if len(lines) == 1 and (m := _TIMING.fullmatch(lines[0])) and Decimal(m[2]) > 0:
        return m[1].lower(), m[2], m[3].lower()


def improvement(fields):
    """Validate local and remote values before rendering a numeric claim."""
    metric, before, after, unit = (
        fields.get(k, "") for k in ("metric", "before", "after", "unit")
    )
    if (
        not all(isinstance(x, str) for x in (metric, before, after, unit))
        or not re.fullmatch(_METRIC, metric)
        or unit not in ("s", "ms")
        or not all(re.fullmatch(_NUMBER, n) for n in (before, after))
        or not Decimal(before) > Decimal(after) > 0
    ):
        return
    feature = fields.get("feature")
    change = ""
    if isinstance(feature, str) and _FEATURE.fullmatch(f"Enabled {feature} in "):
        change = " after enabling " + feature.replace("_", " ")
    return f"{metric} {before}{unit} → {after}{unit}{change}"


def requested_metric(text):
    match = re.fullmatch(
        rf"(?i)\s*(?:(?:can|could|how can) (?:we|you|i) |please )?"
        rf"(?:speed up|optimize|improve|reduce) (?:the )?({_METRIC})(?: time)?[?.! ]*",
        text,
    )
    return match[1].lower() if match else None


def observe(trace, cmd, out, ok):
    """Compare only adjacent successful runs of the same command around one edit."""
    prior = trace.baseline
    trace.baseline = None
    if ok is not True or not trace.ts or len(out) > 8192:
        return
    cmd = cmd.strip()
    if trace.files:
        if len(trace.files) != 1:
            return
        file, (edit, _, title, _) = next(iter(trace.files.items()))
        edited = trace.edit_times[file]
        if edit >= trace.turn or not edited or not 0 <= trace.ts - edited <= 1800:
            return
    if trace.files and (count := passed(cmd, out)):
        trace.record("passed_check", trace.files, "check", f"{count} passed")
        trace.cards[-1]["result"] = {"passed": count}
        return
    reading = timing(cmd, out)
    if not reading:
        return
    metric, value, unit = reading
    if not trace.files:
        trace.baseline = (cmd, metric, unit, value, trace.turn, trace.ts)
        return
    if not prior or prior[:3] != (cmd, metric, unit):
        return
    if prior[4] >= edit or prior[5] > edited or trace.ts - prior[5] > 1800:
        return
    result = {"metric": metric, "before": prior[3], "after": value, "unit": unit}
    if feature := _FEATURE.fullmatch(title):
        result["feature"] = feature[1]
    if summary := improvement(result):
        trace.record("improved", trace.files, "benchmark", summary)
        card = trace.cards[-1]
        card["result"] = result
        card["evidence"].update(baseline_turn=prior[4], baseline_time=prior[5])
