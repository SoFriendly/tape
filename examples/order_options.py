"""Offline order decisions with synthetic data. No payment or shipping APIs."""

from tape.branch import Forecast
from tape.campaign import Campaign, dump


def step(branch, action):
    state, _ = branch.recall(len(branch) - 1)
    if action == "check":
        state["checked"] = True
    elif action == "refund":
        state["proposal"] = "refund" if state["checked"] and state["paid"] else "review"
    elif action == "replace":
        state["proposal"] = (
            "replace" if state["checked"] and state["stock"] > 0 else "review"
        )
    else:
        raise ValueError(action)
    branch.record(state, [{"action": action}])


def main():
    history = Campaign()
    history.record({"stock": 1, "paid": True, "checked": False}, [])
    tree = Forecast(history, 0, step)
    actions = ("refund", "replace")
    before = tree.predict([("check", a) for a in actions])
    # The real inventory check finds that the last unit has been sold.
    history.record({"stock": 0, "paid": True, "checked": True}, [{"action": "check"}])
    reused = tree.advance("check")
    after = tree.predict([(a,) for a in actions])
    proposals = [
        [b.recall(2)[0]["proposal"] for b in batch] for batch in (before, after)
    ]
    if (
        reused
        or proposals != [["refund", "replace"], ["refund", "review"]]
        or len(history.rows) != 2
    ):
        raise ValueError("Stale or committed prediction")
    print(
        dump(
            {
                "original": proposals[0],
                "after_stock_update": proposals[1],
                "committed_actions": history.recall(1)[1],
            }
        )
    )


if __name__ == "__main__":
    main()
