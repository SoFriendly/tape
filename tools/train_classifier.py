"""Train tiny pure-NumPy linear decision heads on local MiniLM embeddings.

Usage:
    uv run --extra related python tools/train_classifier.py
"""

from __future__ import annotations

from pathlib import Path
from time import perf_counter

import numpy as np

from tape.classifier import CACHE_DIR, MODEL, WEIGHTS_PATH

OUTCOME_DATA: dict[str, list[str]] = {
    "none": [
        "Would this make it better?",
        "Does it look worse?",
        "Does it look worse",
        "It wasn't fixed",
        "It was not fixed",
        "It shouldn't be slower",
        "This might be a regression",
        "Maybe this is a regression",
        "I want faster rendering",
        "We need faster rendering",
        "Please check for a regression",
        "Can you check if this improved?",
        "If fixed, try again",
        "Not worse",
        "No regression",
        "Not a regression either way",
        "without improvement",
        "It never worked",
        "I wish it worked",
        "I hope it works better",
        "I don't think it's better",
        "I don't think it improved",
        "Not a false alarm",
        "That is not a false alarm",
        "This isn't a false alarm",
        "Let's test the build on macOS.",
        "Open the settings file and inspect line 40.",
        "What happened to the timeout?",
        "Any updates?",
        "Continue.",
        "Proceed.",
        "Go ahead.",
        "Next.",
        "Ok.",
        "Thanks.",
        "Try running pytest again.",
        "Keep the existing behavior for now.",
        "Could this be faster?",
        "Is the latency worse now?",
        "Verify whether the crash is fixed.",
        "Prevent any performance regression.",
        "Avoid breaking the layout.",
        "Assuming it works, ship it.",
        "I expect it to be smoother.",
    ],
    "correction": [
        "Correction.",
        "Correction, that was my mistake.",
        "Actually I was wrong about that.",
        "I was mistaken earlier.",
        "Scratch that.",
        "False alarm.",
        "Take that back.",
        "I stand corrected.",
        "It isn't a regression.",
        "It's not a regression.",
        "The feature is not a regression.",
        "That wasn't actually a bug.",
        "Never mind, that wasn't a problem after all.",
        "Ignore my earlier bug report, it was a local config issue.",
        "My bad, the slowdown wasn't caused by this patch.",
        "Actually that's not an issue.",
    ],
    "unchanged": [
        "Unchanged.",
        "No improvement.",
        "No visible difference.",
        "No noticeable change.",
        "Just the same as before.",
        "No better than before.",
        "Looks identical to the previous build.",
        "Zero visual delta from v1.",
        "Performance is completely flat compared to main.",
        "Still the exact same speed as earlier.",
        "Nothing changed after applying the patch.",
        "Same latency as the baseline.",
    ],
    "improvement": [
        "Much better.",
        "Way better now.",
        "I noticed it got better.",
        "It got better.",
        "Improved significantly.",
        "Big improvement.",
        "Smoother scrolling now.",
        "Noticeably faster.",
        "Way snappier now.",
        "Way snappier after that change.",
        "Feels much snappier now.",
        "Fixed!",
        "That resolved the issue.",
        "Latency dropped in half.",
        "Memory usage is down a lot.",
        "Startup time is much quicker now.",
        "The glitch is completely gone.",
        "That sped things up nicely.",
        "Cut the build time from 30s to 8s.",
    ],
    "regression": [
        "Much worse.",
        "That looks worse.",
        "The sound was worse.",
        "The menu got slower.",
        "Performance regressed.",
        "Clear regression here.",
        "This is a regression.",
        "It is a regression.",
        "The left item is a regression.",
        "The new behavior is a regression.",
        "The output is a regression.",
        "We introduced a regression.",
        "Latency doubled after this change.",
        "The frame rate tanked after that patch.",
        "Scrolling feels sluggish now.",
        "Build time got noticeably slower.",
        "Memory usage spiked on this branch.",
        "Ghosting increased.",
        "Flicker got worse.",
        "Way more laggy than before.",
        "This made startup slower.",
        "It got worse after the refactor.",
    ],
    "praise": [
        "It looks good.",
        "Looks great!",
        "Works really well.",
        "Feels super smooth and clean.",
        "Sounds perfect.",
        "That worked.",
        "Solid result, looks great.",
        "Really happy with how this feels.",
        "Clean and responsive.",
        "Works like a charm.",
        "Spot on, looks really good.",
    ],
    "problem": [
        "Still broken.",
        "It didn't work.",
        "Doesn't work.",
        "It crashed immediately.",
        "The build failed.",
        "Still happens on reload.",
        "Same problem as yesterday.",
        "That's awful and unacceptable.",
        "Weird artifact on the left edge.",
        "Totally busted on Safari.",
        "Throws an exception on startup.",
        "Hangs indefinitely when saving.",
        "The UI freezes when I click export.",
        "Completely broken.",
    ],
}

STATEMENT_DATA: dict[str, list[str]] = {
    "none": [
        "Can we put a turtle on the workbench?",
        "We should have chosen blue for layout.",
        "I tried caching for latency.",
        "I prefer a for it.",
        "What do I prefer for shipping updates?",
        "What did we decide for the parser?",
        "Maybe we should try Postgres later.",
        "Should we switch to Vite?",
        "My shipping preference is maybe SMS.",
        "If we use Rust, it might be faster.",
        "Run pytest on the auth module.",
        "Open src/tape/cli.py and check line 20.",
        "Could we use Redis for caching?",
        "I think we might prefer dark mode.",
        "Let's see how the benchmark looks first.",
        "How did we deploy this last time?",
    ],
    "preference": [
        "I prefer chat for shipping updates.",
        "Actually, I prefer email for shipping updates.",
        "My shipping preference is paper.",
        "I always use Postgres instead of SQLite for analytics.",
        "I prefer concise commit messages without emojis.",
        "Please always run ruff before committing.",
        "I like dark mode for the dashboard.",
        "My favorite test runner is pytest.",
        "Let's stick with tabs for indentation.",
        "I prefer uv over pip for Python environments.",
        "I usually want JSON output instead of YAML.",
        "Always use 4-space indents in Python files.",
    ],
    "decision": [
        "We chose Rust for the parser.",
        "We decided on bronze for the statue.",
        "Our decision for the bundler is Vite.",
        "We selected Postgres for the main database.",
        "We're going with Ed25519 for release signing.",
        "Let's standardize on zstd for archive compression.",
        "Let's stick with Postgres for reporting.",
        "We'll stick with SQLite for local caching.",
        "We settled on SQLite for local session storage.",
        "Switching our frontend build to esbuild.",
        "We picked Cloudflare Workers for the join service.",
        "Decision for auth: use mutual TLS between peers.",
    ],
    "trial": [
        "I tried compression for the cache and it failed.",
        "We tried a shortcut for the vault and it worked.",
        "The timeout trial failed because the deadline test timed out.",
        "We gave Redis a shot for caching and it choked under load.",
        "I tested an 8-second retry timeout and it didn't work.",
        "Tried disabling WAL mode and it caused lock errors.",
        "We experimented with batching writes and it worked great.",
        "Attempted lazy loading for the index and it passed all checks.",
        "Tested zstd level 19 and it was too slow so we reverted it.",
    ],
    "retraction": [
        "I no longer prefer email for shipping updates.",
        "We withdrew our decision for the parser.",
        "Forget my earlier preference about dark mode.",
        "We're reversing our decision to use Redis.",
        "Drop the Postgres preference, we changed our minds.",
        "Actually, cancel that decision on the bundler.",
        "I don't prefer chat for notifications anymore.",
        "Scratch our earlier choice for the timeout.",
    ],
}

RECALL_QUERY_DATA: dict[str, list[str]] = {
    "none": [
        "Add a unit test for the new parser.",
        "Refactor this function to be more readable.",
        "Fix the syntax error on line 42.",
        "Create a new file called utils.py.",
        "Rename the variable foo to bar.",
        "Explain how asyncio event loops work.",
        "Write a regex for ISO dates.",
        "Format this JSON nicely.",
        "Run the linter and fix warnings.",
        "Update the README installation section.",
        "I prefer chat for shipping updates.",
        "We chose Rust for the parser.",
        "I put the blue lamp on the workbench.",
    ],
    "seek": [
        "What do I prefer for shipping updates?",
        "What did we decide for the parser?",
        "What did I try for the cache?",
        "What was the vault trial result?",
        "Which database should we pick for reporting?",
        "Remind me what we chose for compression.",
        "Did we already try an 8-second timeout?",
        "What happened the last time we deployed this?",
        "Remember my preference for test runners?",
        "How did we publish the site previously?",
        "What did I say earlier about retries?",
        "Have we tested this on macOS before?",
        "Where did I put the sensor?",
        "What is on the workbench?",
        "Did someone already hit this bug before?",
        "What worked last time we tuned the cache?",
    ],
}

RECALL_MEMORY_DATA: dict[str, list[str]] = {
    "none": [
        "Run pytest please.",
        "Can you check line 50?",
        "What did we decide earlier?",
        "Fix the typo in README.md.",
        "Thanks, looks good.",
        "Ok let's continue.",
        "Show me the git diff.",
        "Why did that test fail?",
        "Open the config file.",
        "List the files in src/.",
    ],
    "preference_or_fact": [
        "I prefer chat for shipping updates.",
        "I always use Postgres instead of SQLite for analytics.",
        "Please never force push to main.",
        "My preference is concise bullet points.",
        "I'm allergic to peanuts.",
        "We chose Rust for the parser.",
        "We tried an 8-second timeout and it failed.",
        "Always run uv run pytest before shipping.",
        "I like dark mode for all dashboards.",
        "We decided to keep everything local-first without cloud accounts.",
        "Never use mocking for database tests in this repo.",
        "Our deployment target is Cloudflare Workers via wrangler.site.jsonc.",
    ],
}

ATTEMPT_FEEDBACK_DATA: dict[str, list[str]] = {
    "none": [
        "don't revert that",
        "do not undo that",
        "never revert this",
        "if it fails, revert it",
        "when it breaks, undo that",
        "unless it fails, keep it",
        "would you revert that?",
        "why did it fail?",
        "whether to revert or keep",
        "run pytest on auth",
        "check the logs",
        "looks good, ship it",
        "keep this change",
        "try increasing the timeout to 10s",
        "latency dropped in half",
        "that worked great",
        "refactor the parser",
        "explain why the test failed",
        "add a retry loop",
    ],
    "reject": [
        "revert that",
        "revert this",
        "revert it",
        "please revert that",
        "undo that",
        "undo this",
        "roll that back",
        "roll it back",
        "back out that change",
        "that didn't work",
        "it didn't work",
        "this didn't work",
        "didn't work",
        "that made it worse",
        "nah that broke it",
        "nope, undo that",
        "retries doubled, revert it",
        "latency doubled, revert that",
        "memory usage spiked, please undo that",
        "ghosting got worse, revert it",
        "CPU usage increased, roll it back",
        "build time regressed, revert this",
    ],
}

DEPLOY_REQUEST_DATA: dict[str, list[str]] = {
    "none": [
        "Do not publish the site",
        "don't deploy the website",
        "never publish to production",
        "publish the landing page to staging",
        "deploy the site to preview",
        "dry-run the site deploy",
        "push site changes to github",
        "git push origin main",
        "commit and push the site changes",
        "publish a package to pypi",
        "publish a package",
        "edit the site",
        "explain the landing page",
        "rollback the deployment",
        "what did we deploy last time?",
        "how does wrangler deploy work?",
        "write a blog post about the site",
        "check the homepage layout",
        "if tests pass, deploy later",
    ],
    "deploy": [
        "deploy the site",
        "can you publish the updated landing page to our site?",
        "publish the landing page",
        "please deploy the website",
        "ship the homepage update",
        "push the updated site live",
        "republish the site",
        "redeploy the landing page",
        "deploy the site with wrangler",
        "publish our website to cloudflare",
        "update the live site",
        "push the landing page live",
        "publish the site",
        "deploy the homepage",
    ],
}

LOCATION_ACTION_DATA: dict[str, list[str]] = {
    "none": [
        "Do not flash via dock",
        "Don't run this on the workbench",
        "What is on the dock?",
        "How do I run this on dock?",
        "I can flash via dock",
        "If available, run this on dock",
        "Maybe run this on dock later",
        "Run this on dock tomorrow",
        "Run this on dock. Never mind",
        "Write a report. Flash on dock",
        "Explain how to flash the dock",
        "Document the workbench setup",
        "I put the board on the dock.",
        "I removed the tablet from the dock.",
        "Avoid running on the dock",
        "Cancel the test on the workbench",
        "Check whether the dock is free",
        "Never deploy to the rig without asking",
    ],
    "action": [
        "Please run this on the dock",
        "Run this via dock",
        "Flash it via dock",
        "Deploy it on the dock",
        "Start the game on dock",
        "Send this to the dock",
        "Launch it on dock",
        "Can you run a check through the dock?",
        "Install the firmware on the workbench",
        "Test the build on the bench",
        "Upload the binary to the rig",
        "Execute the script on the device",
        "Power cycle the workbench",
        "Run the benchmark on the dock",
        "Kick off the suite on the bench",
        "Flash the board on the workbench",
    ],
}


def train_softmax(
    X: np.ndarray,
    y: np.ndarray,
    num_classes: int,
    *,
    l2: float = 1e-4,
    lr: float = 0.08,
    steps: int = 500,
) -> tuple[np.ndarray, np.ndarray]:
    """Train class-balanced L2-regularized multinomial logistic regression with Adam."""
    n, d = X.shape
    W = np.zeros((num_classes, d), dtype=np.float64)
    b = np.zeros(num_classes, dtype=np.float64)
    mW = np.zeros_like(W)
    vW = np.zeros_like(W)
    mb = np.zeros_like(b)
    vb = np.zeros_like(b)
    Y = np.eye(num_classes, dtype=np.float64)[y]
    counts = np.maximum(np.bincount(y, minlength=num_classes), 1)
    sample_w = (n / (num_classes * counts))[y][:, None]
    sample_w /= sample_w.sum()
    b1, b2, eps = 0.9, 0.999, 1e-8
    for t in range(1, steps + 1):
        logits = X @ W.T + b
        logits -= logits.max(axis=1, keepdims=True)
        probs = np.exp(logits)
        probs /= probs.sum(axis=1, keepdims=True)
        diff = (probs - Y) * sample_w
        gW = diff.T @ X + l2 * W
        gb = diff.sum(axis=0)
        mW = b1 * mW + (1 - b1) * gW
        vW = b2 * vW + (1 - b2) * (gW * gW)
        mb = b1 * mb + (1 - b1) * gb
        vb = b2 * vb + (1 - b2) * (gb * gb)
        W -= lr * (mW / (1 - b1**t)) / (np.sqrt(vW / (1 - b2**t)) + eps)
        b -= lr * (mb / (1 - b1**t)) / (np.sqrt(vb / (1 - b2**t)) + eps)
    return W.astype(np.float32), b.astype(np.float32)


def main():
    from fastembed import TextEmbedding

    embedder = TextEmbedding(MODEL, cache_dir=str(CACHE_DIR), threads=2)

    def encode(texts: list[str]) -> np.ndarray:
        mat = np.asarray(list(embedder.embed(texts)), dtype=np.float64)
        norms = np.maximum(np.linalg.norm(mat, axis=1, keepdims=True), 1e-12)
        return mat / norms

    specs = [
        ("outcome", OUTCOME_DATA, 0.40, 1e-4),
        ("statement", STATEMENT_DATA, 0.50, 2e-4),
        ("recall_query", RECALL_QUERY_DATA, 0.55, 3e-4),
        ("recall_memory", RECALL_MEMORY_DATA, 0.55, 3e-4),
        ("attempt_feedback", ATTEMPT_FEEDBACK_DATA, 0.55, 3e-4),
        ("deploy_request", DEPLOY_REQUEST_DATA, 0.55, 3e-4),
        ("location_action", LOCATION_ACTION_DATA, 0.55, 3e-4),
    ]

    arrays: dict[str, np.ndarray] = {
        "heads": np.array([name for name, _, _, _ in specs])
    }
    for name, dataset, threshold, l2 in specs:
        labels = list(dataset.keys())
        texts, y = [], []
        for idx, label in enumerate(labels):
            for sample in dataset[label]:
                texts.append(
                    sample.strip(" ,;.") if name == "outcome" else sample
                )
                y.append(idx)
        X = encode(texts)
        y_arr = np.array(y, dtype=np.int64)
        W, b = train_softmax(X, y_arr, len(labels), l2=l2)
        logits = X @ W.T + b
        preds = logits.argmax(axis=1)
        acc = (preds == y_arr).mean()
        print(f"{name:15s} classes={len(labels)} samples={len(texts):3d} train_acc={acc:.3f}")
        arrays[f"{name}_W"] = W
        arrays[f"{name}_b"] = b
        arrays[f"{name}_labels"] = np.array(labels)
        arrays[f"{name}_threshold"] = np.array(threshold, dtype=np.float32)

    WEIGHTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(WEIGHTS_PATH, **arrays)
    size_kb = WEIGHTS_PATH.stat().st_size / 1024
    print(f"Saved {WEIGHTS_PATH} ({size_kb:.1f} KB)")

    # Quick latency + unseen paraphrase check
    from tape.classifier import predict

    t0 = perf_counter()
    probes = [
        ("outcome", "The animation feels super laggy now"),
        ("outcome", "Way snappier after that change"),
        ("outcome", "Ignore what I said earlier, it wasn't a bug"),
        ("outcome", "Could this be a regression?"),
        ("outcome", "I don't think it got better"),
        ("statement", "Let's stick with Postgres for reporting"),
        ("statement", "We tried batching requests and it worked"),
        ("statement", "Maybe we should use Postgres?"),
        ("recall_query", "Which database did we pick for analytics?"),
        ("recall_query", "Add a docstring to foo()"),
    ]
    for head, text in probes:
        res = predict(head, text)
        print(f"  [{head:13s}] {res[0]:12s} ({res[1]:.2f}) <- {text}")
    dt_ms = (perf_counter() - t0) * 1000 / len(probes)
    print(f"Avg inference latency: {dt_ms:.2f} ms/query")


if __name__ == "__main__":
    main()
