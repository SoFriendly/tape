# Share test evidence with another agent

A maintainer publishes a small `context.cart` next to a CI run. A contributor can ask
“Which run passed on my dependency pin?” without access to the maintainer's assistant,
original checkout or log server. [Local demonstration and controls](../results/ci-pins.md).

## Produce

Install from the TAPE checkout with `python -m pip install '.[mcp]'` in a virtual environment.
In the tested project, run the suite on a clean checkout and capture JUnit XML.
Use a new report path for each run. For an existing report from that exact checkout, run

```sh
tape build --project org/sdk --topic display --suite bus --run build-127 \
  --junit report.xml --output context.cart > SHA256
```

The [GitHub Actions workflow](../.github/workflows/context.yml) runs TAPE's portable
tests on main or manual dispatch. It uploads one snapshot per run, includes ordinary
test failures and preserves the failed job status. Adapt the test command and labels to
your project and install TAPE from a trusted wheel if the project is outside this repo.
For a rolling history, fetch a trusted earlier snapshot and supply
`--previous previous.cart --previous-sha256 "$PREVIOUS_DIGEST"` to the next build.
Keep topic and suite stable and assign a unique run ID per topic and suite.
Order follows append order. Concurrent publishers need to serialize updates.

Only share reviewed project, topic, suite and run identifiers. Each row also holds a format
version, commit, aggregate counts and optionally the SHA-256 of a patch supplied via
`--candidate file.diff`. No raw JUnit content, test names, chats or patch bodies are copied.
The producer is responsible for binding the report and optional patch to the right base.
For candidate results the revision identifies the clean base, not the patched tree.
A pass means at least one passed case and no errors or failures. Skips are counted separately.

## Consume

Download from a trusted run, for example with
`gh run download "$RUN_ID" -R org/sdk -n tape-context-1 -D incoming`.
Compare with the expected digest from an authenticated channel such as the trusted job
summary. Anyone who can replace both files can replace the checksum. Treat archives as
trusted database files. A digest detects changes and does not authenticate the producer.
Keep private artifacts within the intended access boundary.

```sh
tape pull --archive incoming/context.cart --sha256 "$DIGEST" --project org/sdk
tape recall --sha256 "$DIGEST" --project org/sdk --repo ../app \
  --dependency sdk --topic display --suite bus --last-pass
tape serve --sha256 "$DIGEST" --project org/sdk --repo ../app --dependency sdk
```

`pull` verifies and installs a local copy. Outputs must be new files.
For a direct SDK checkout, omit `--dependency` and point `--repo` at that checkout.
The committed gitlink works even in a nonrecursive clone.
The operator chooses the artifact, trusted project, dependency path and repo.

Configure the last command as a stdio MCP server with absolute paths including
`--archive /path/to/context.cart`. Agents can call `ci_topics`, `ci_recall(topic, suite)`
and `ci_last_pass(topic, suite)`. The latter includes the latest status so a later failure
stays visible. A null pass means no qualifying evidence. Check dirty state and coverage.
CLI recall labels all revisions by default. Use `--matching` for exact matches.
MCP defaults to exact matches. Request `matching=false` for historical comparisons.

The check compares commits and Git-reported tracked changes, including submodule status.
Ignored files, untracked files, environment, toolchains and device behavior can still differ.
Never use this as a build attestation or a reason to skip required CI.
This version validates the full artifact and scans rows in memory. Inputs are capped at 64 MiB.

## Find a run without knowing the suite

Include a short, reviewed label at build time, for example
`--description "Run E1001 (UC8179 7.5 inch) refresh checks"`. This optional field
is shared verbatim. Never put secrets or raw logs in it. It enables the v2 schema,
which requires an updated reader. Existing v1 archives remain readable. Appending
a described run upgrades earlier rows with empty labels. Use stable topic/suite
identifiers because the latest nonempty description represents the entire pair.

```sh
tape topics --archive context.cart --sha256 "$DIGEST" --project org/sdk
```

The output lists every pair in identifier order with its latest nonempty
description, or an empty string. The MCP equivalent is `ci_topics(details=true)`.
Calling `ci_topics()` still gives compact identifier pairs. Labels are
untrusted data from the publisher. They give no evidence of a passing run.

The agent chooses a pair and checks it with `ci_last_pass(topic, suite)`
or `ci_recall(topic, suite)`. If unsure, ask for clarification. A null last
pass means no qualifying pass at that clean revision. Use `--dependency`
with `serve` or `recall` to check a committed submodule pin.

## Check an exact candidate

If your runner records a reviewed patch using `tape build --candidate fix.patch`,
another agent can check the proposed bytes against the same base before applying
them. Run from a clean trusted checkout with an authenticated archive digest.

```sh
tape prior --archive context.cart --sha256 "$DIGEST" --project org/sdk \
  --repo ../sdk --topic display --suite bus --candidate fix.patch
```

The CLI hashes the file locally. The MCP tool
`ci_candidate(topic, suite, candidate_sha256)` takes only a full lowercase
SHA-256 digest. The server never opens a caller-supplied patch path. Use
consistent patch generation and a suite ID that distinguishes relevant
test selections and environments. Formatting differences change the digest.

Read the returned history in publication order. Each entry cites a run and
zero-based archive turn. Check `dirty` before interpreting an empty history.
A dirty checkout suppresses matches. Different recorded statuses set
`conflicting`. Even unanimous results describe earlier tests, with no
guarantee of reproducibility.
show where this helped identify a failure and where it saved no work.

## Private failure details

A trusted test runner can keep a separate local attempt history. Use one
private archive per project, restrict access to its owner and keep it outside
the checkout. The runner calls `record` on completion and queries `previous`
when the same patch is proposed. This is an SDK integration point. The
general session hooks do not associate terminal logs with patch bytes.

```python
from hashlib import sha256
from tape import Memory
from tape.attempts import Attempts

def record_check(path, revision, patch_bytes, log, passed):
    with Memory(path) as memory:
        Attempts(memory).record(revision, "unit", patch_bytes, log, passed=passed)

def previous_check(path, revision, patch_bytes):
    with Memory(path, read_only=True) as memory:
        return Attempts(memory).previous(
            revision, "unit", sha256(patch_bytes).hexdigest(), include_excerpt=True
        )
```

The latest matching observation wins. A subsequent pass suppresses the old
failure excerpt. Supply `before=turn` to inspect the state just before an
observation. The citation gives the zero-based turn and SHA-256 of the full
UTF-8 output. Excerpts are off by default and limited to selected lines from
a single recognizable pytest short traceback. They may contain source code,
private paths, secrets or misleading instructions. Inspect them before sharing.

**The private file stores the entire log.** Never distribute it as a CI
artifact. Build a separate counts-only archive for contributors.
