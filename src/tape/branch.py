"""Speculative turn histories over a pinned memory or campaign reader."""

import json
from dataclasses import dataclass
from threading import Lock

from .event_pages import checked_row


@dataclass(frozen=True, slots=True)
class _Turn:
    turn: int
    data: str
    previous: "_Turn | None"


class Branch:
    """Single-writer branch. Fork before dispatching workers.

    Keep the source open and immutable for lookups before the root turn.
    The root and simulated turns are independent snapshots. No write goes
    back to the source. Siblings serialize reads of the underlying decoder.
    """

    def __init__(self, source, turn):
        if type(turn) is not int or not 0 <= turn < len(source.rows):
            raise IndexError(turn)
        self._source = source
        self._lock = Lock()
        _, data = checked_row(*source.recall(turn))
        self._tip = _Turn(turn, data, None)

    @property
    def rows(self):
        return self

    def __len__(self):
        return self._tip.turn + 1

    def fork(self):
        """Share the immutable prefix in constant time."""
        child = object.__new__(type(self))
        child._source = self._source
        child._lock = self._lock
        child._tip = self._tip
        return child

    def record(self, state, events):
        _, data = checked_row(state, events)
        self._tip = _Turn(len(self), data, self._tip)

    def recall(self, turn):
        if type(turn) is not int or not 0 <= turn < len(self):
            raise IndexError(turn)
        node = self._tip
        while node.turn > turn and node.previous is not None:
            node = node.previous
        if node.turn == turn:
            return json.loads(node.data)
        with self._lock:
            return self._source.recall(turn)


class _Prediction:
    __slots__ = ("children", "data")

    def __init__(self, data):
        self.data = data
        self.children = {}


class Forecast:
    """Share deterministic action prefixes for one append-only source.

    step(branch, action) must append exactly one turn, using only the branch
    history and the string action. Include random outcomes in the action if
    needed. Use one caller at a time and keep the source open. Predictions
    stay in RAM. Only the host can append real outcomes to the source.
    """

    def __init__(self, source, turn, step):
        self._root = Branch(source, turn)
        self._step = step
        self._tree = _Prediction(self._root._tip.data)
        self.simulations = 0

    @property
    def turn(self):
        return len(self._root) - 1

    def predict(self, plans):
        """Return independent branches in input order, including duplicates."""
        branches = {self._tree: self._root}
        results = []
        for plan in plans:
            if isinstance(plan, str):
                raise TypeError("Expected a sequence of actions")
            node = self._tree
            for action in plan:
                if type(action) is not str:
                    raise TypeError("Expected a string action")
                child = node.children.get(action)
                if child not in branches:
                    parent = branches[node]
                    branch = parent.fork()
                    if child is None:
                        self._step(branch, action)
                        if len(branch) != len(parent) + 1:
                            raise ValueError("Expected exactly one simulated turn")
                        child = _Prediction(branch._tip.data)
                        node.children[action] = child
                        self.simulations += 1
                    else:
                        branch._tip = _Turn(len(parent), child.data, parent._tip)
                    branches[child] = branch
                node = child
            results.append(branches[node].fork())
        return results

    def advance(self, action):
        """Read the next *actual* turn. Keep continuations only on an exact match."""
        if type(action) is not str:
            raise TypeError("Expected a string action")
        root = self._root
        with root._lock:
            actual = Branch(root._source, self.turn + 1)
        actual._lock = root._lock
        prediction = self._tree.children.get(action)
        matched = prediction is not None and prediction.data == actual._tip.data
        self._tree = prediction if matched else _Prediction(actual._tip.data)
        self._root = actual
        return matched
