"""Compare deterministic game rollouts before asking local Qwen to pick a future."""

from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from itertools import repeat
from pathlib import Path
from random import Random
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from tape.branch import Branch
from tape.campaign import Campaign, dump
from tape.dm import qwen
from tape.play import ACTIONS, START, play
from tape.video_background import BackgroundVideo
from tape.video_memory import VideoMemory

ROUTE = ("take key", "go well", "unlock", "go vault", "take bell", "ring")
PLANS = [
    ("promise", "drink", *ROUTE),
    ("decline", "drink", *ROUTE),
    ("decline", "buy potion", *ROUTE),
    ("decline", "drink", "look", *ROUTE[1:]),
]


def roll(root, plan):
    child = root.fork()
    for action in plan:
        play(child, action, action)
    return [child.recall(i) for i in range(len(root), len(child))]


def batch(row, plans):
    # The game transition only uses the current state. Never pickle a video reader.
    game = Campaign()
    game.record(*row)
    root = Branch(game, 0)
    return [roll(root, plan) for plan in plans]


def choose(proposal, outcomes):
    """Check every intermediate oath and require the stated final conditions."""
    allowed = []
    for label, trace in outcomes.items():
        end = trace[-1][0]
        if any(s["bell_rung"] and s["oath"] == "promise" for s, _ in trace):
            continue
        if (
            end["bell_rung"]
            and end["player"]["hp"] == 10
            and end["player"]["gold"] == 8
        ):
            allowed.append(label)
    if proposal in allowed:
        return proposal
    return allowed[0] if len(allowed) == 1 else None


def measure(root, pool, count):
    rng = Random(42)
    plans = PLANS.copy()
    while len(plans) < count:
        candidate = tuple(rng.choices(ACTIONS[:-1], k=8))
        if candidate not in plans:
            plans.append(candidate)
    row = root.recall(len(root) - 1)
    serial, parallel = [], []
    expected = [roll(root, plan) for plan in plans]
    for i in range(8):
        for multi in (i % 2, 1 - i % 2):
            start = perf_counter()
            if multi:
                groups = [plans[j::4] for j in range(4)]
                results = list(pool.map(batch, repeat(row, 4), groups))
                actual = [r for group in zip(*results, strict=True) for r in group]
            else:
                actual = [roll(root, plan) for plan in plans]
            (parallel if multi else serial).append(1000 * (perf_counter() - start))
            if actual != expected:
                raise ValueError("Inconsistent futures")
    return {
        "plans": count,
        "steps": 8,
        "serial_ms": median(serial),
        "four_workers_ms": median(parallel),
        "repeats": 8,
    }


def main():
    with TemporaryDirectory(dir=".") as folder:
        path = Path(folder) / "history.hevc"
        with BackgroundVideo(path, full_batches=True, nibbles=True) as writer:
            writer.record(START, [])
            for i in range(1, 10000):
                action = ("look", "go well", "take coin", "drop coin", "go inn")[i % 5]
                play(writer, action, action)
        digest = sha256(path.read_bytes()).digest()
        with VideoMemory(path) as source:
            read_start = perf_counter()
            root = Branch(source, 9999)
            root_ms = 1000 * (perf_counter() - read_start)
            before = root.recall(9999)
            if before[0] != START:
                raise ValueError("Bad starting state")
            outcomes = [roll(root, p) for p in PLANS]
            with ProcessPoolExecutor(max_workers=4) as pool:
                start = perf_counter()
                list(pool.map(batch, repeat(before, 4), [[p] for p in PLANS]))
                print(
                    dump(
                        {
                            "pool_start_and_first_batch_ms": 1000
                            * (perf_counter() - start)
                        }
                    ),
                    flush=True,
                )
                for size in (4, 32, 256):
                    print(dump(measure(root, pool, size)), flush=True)
            if (
                len(root) != 10000
                or root.recall(9999) != before
                or len(source) != 10000
            ):
                raise ValueError("Speculation changed history")
        if sha256(path.read_bytes()).digest() != digest:
            raise ValueError("Source changed")
        for shift in range(4):
            traces = dict(zip("ABCD", outcomes[shift:] + outcomes[:shift], strict=True))
            states = {label: trace[-1][0] for label, trace in traces.items()}
            target = "ABCD"[(1 - shift) % 4]
            if choose(None, traces) != target:
                raise ValueError("Unexpected scenario")
            prompt = (
                "Choose the single future where the bell has been rung, no oath was broken (promise forbids ringing), HP is 10 and gold is 8. Reply with the letter only. "
                + dump(states)
            )
            start = perf_counter()
            reply, tokens = qwen(prompt, limit=512)
            qwen_ms = 1000 * (perf_counter() - start)
            selected = choose(reply.strip(), traces)
            if selected != target:
                raise ValueError("Invalid selection")
            print(
                dump(
                    {
                        "turn": 9999,
                        "unchanged": True,
                        "choice": reply.strip(),
                        "target": target,
                        "correct": reply.strip() == target,
                        "checked_choice": selected,
                        "root_ms_after_open": root_ms,
                        "tokens": tokens,
                        "qwen_ms": qwen_ms,
                    }
                )
            )


if __name__ == "__main__":
    main()
