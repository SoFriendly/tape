"""Room observations and direct event replay for The Bell Below."""

import numpy as np

from .grid_journal import GridJournal
from .sightings import event_context

ROOMS = ("inn", "well", "vault")
ITEMS = ("key", "coin", "bell")
SIDE = 64


def observe(turn, state, events):
    """Camera follows the player. Only the well and vault show the door."""
    room = state["player"]["location"]
    i = ROOMS.index(room)
    image = np.zeros((SIDE, SIDE), dtype=np.uint8)
    image[2:-2, 2:-2] = i + 1
    image[30:34, 30:34] = 4
    for j, item in enumerate(ITEMS):
        if item in state["world"][room]:
            x = 12 + 16 * j
            image[12:16, x : x + 4] = 5 + j
    if room != "inn":
        image[28:36, 60:64] = 9 if state["vault_open"] else 8
    return image, [[(SIDE * i, 0)]]


class BellGrid(GridJournal):
    _record_interval = 128

    def _capture(self, state, events):
        # The built-in camera only reads the state. Isolate any replacement callback.
        if self.observe is observe:
            return observe(self.size, state, events)
        return super()._capture(state, events)

    def _initialize(self):
        super()._initialize()
        self.db.execute("CREATE TABLE bell_camera(version INTEGER PRIMARY KEY)")
        self.db.execute("INSERT INTO bell_camera VALUES(2)")
        self.db.execute("DROP INDEX grid_digests")
        self.db.execute(
            "CREATE INDEX grid_digests ON grid_blocks(digest,n) WHERE digest IS NOT NULL"
        )

    def __init__(self, path, *, codec="observed-motion"):
        super().__init__(path, (SIDE, SIDE), codec=codec, observe=observe)
        try:
            if not self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='bell_camera'"
            ).fetchone():
                raise ValueError("Expected a Bell Below grid campaign")
            version = self.db.execute("SELECT version FROM bell_camera").fetchall()
            if version not in ([(1,)], [(2,)]):
                raise ValueError("Unsupported Bell Below camera version")
            self._compact_refs = version == [(2,)]
            if self._compact_refs and codec in ("observed-motion", "observed-zstd"):
                self.grid._source_cache = {}
        except BaseException:
            self.close()
            raise


def replay(reader, question, *, choose=None):
    """Return verified source facts. Qwen only sees the action selection request."""
    grid = reader.game.grid
    result = event_context(
        reader, grid, question, 0, 0, choose=choose, include_event=True
    )
    if result["status"] != "ok":
        return result
    record = result["record"]
    t, state = record["turn"], record["state"]
    expected, origin = observe(t, state, [record["event"]])
    x = origin[0][0][0]
    frame = grid.recall(t)
    guards = None
    if "track_ids" in state:
        from .guards import positions

        guards = positions(grid, t)
        frame = frame[:SIDE]
    if (
        grid.observed_at(x, 0, t) != (t, 0)
        or grid.observed_at(x + SIDE - 1, SIDE - 1, t) != (t, 0)
        or not np.array_equal(frame, expected)
    ):
        raise ValueError("Recorded camera disagrees with the dungeon state")
    del record["player_text"]  # Already present in the original event.
    record["observation"] = {
        "room": ROOMS[int(frame[4, 4]) - 1],
        "visible_items": [
            item for j, item in enumerate(ITEMS) if frame[12, 12 + 16 * j] == 5 + j
        ],
        "door": {8: "locked", 9: "open"}.get(int(frame[32, 62])),
    }
    if guards is not None:
        record["observation"]["visible_guards"] = [
            name
            for name, post in guards.items()
            if post == record["observation"]["room"]
        ]
    return result
