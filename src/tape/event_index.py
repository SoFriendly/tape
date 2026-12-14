"""Optional derived event positions for agents asking repeated history questions."""

from array import array
from bisect import bisect_left, bisect_right
from sys import getsizeof


class EventIndex:
    """Append in (turn, event position) order. Values remain in the original store."""

    def __init__(self):
        self._turns = {}
        self._positions = {}
        self._unlabelled = set()

    def add(self, turn, pos, action, status):
        if not isinstance(action, str):
            return
        labels = (None, status) if type(status) is bool else (None,)
        if len(labels) == 1:
            self._unlabelled.add(action)
        for label in labels:
            key = (action, label)
            turns = self._turns.get(key)
            if turns is None:
                turns = self._turns[key] = array("Q")
            if pos:
                self._positions.setdefault(key, {})[len(turns)] = pos
            turns.append(turn)

    def count(self, action, status, lo, hi):
        if status is not None and action in self._unlabelled:
            return None
        turns = self._turns.get((action, status), ())
        return bisect_right(turns, hi) - bisect_left(turns, lo)

    def occurrence(self, action, number, status=None):
        if status is not None and action in self._unlabelled:
            return None
        key = (action, status)
        turns = self._turns.get(key, ())
        if not 1 <= number <= len(turns):
            return None
        i = number - 1
        return turns[i], self._positions.get(key, {}).get(i, 0)

    def size_bytes(self):
        """Approximate retained Python object size, counting shared objects once."""
        seen = set()

        def visit(value):
            if id(value) in seen:
                return 0
            seen.add(id(value))
            size = getsizeof(value)
            if isinstance(value, dict):
                return size + sum(visit(k) + visit(v) for k, v in value.items())
            if isinstance(value, (tuple, set)):
                return size + sum(visit(v) for v in value)
            return size

        return getsizeof(self) + visit(vars(self))
