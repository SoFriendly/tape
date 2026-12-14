"""The Bell Below with persistent guard posts and an unchanged room camera."""

import re
from secrets import randbelow

import numpy as np

from . import tracks
from .bell_grid import ROOMS, SIDE, observe
from .grid_journal import GridJournal
from .sightings import track_context

IDS = {"Mira": 0, "Orin": 1}
SHAPE = (SIDE + tracks.SHAPE[0], SIDE)
POSTS = [(i * SIDE + 16, 44, 4) for i in range(len(ROOMS))]


def positions(grid, turn):
    image = grid.recall(turn)
    if image.shape != SHAPE:
        raise ValueError("Expected guarded room recording")
    rows = image[SIDE:].reshape(3, -1).T
    if np.any(rows[len(IDS) :]):
        raise ValueError("Unexpected guard slot")
    result = {}
    for name, i in IDS.items():
        entry = tuple(map(int, rows[i]))
        if entry == (0, 0, 0):
            result[name] = None
        elif entry in POSTS:
            result[name] = ROOMS[POSTS.index(entry)]
        else:
            raise ValueError("Invalid guard post")
    return result


class GuardGrid(GridJournal):
    """The camera and both identities commit atomically with each action."""

    _record_interval = 128
    _new_page_size = 2048
    _compact_refs = True

    def _initialize(self):
        super()._initialize()
        self.db.execute("CREATE TABLE bell_guards(version INTEGER PRIMARY KEY)")
        self.db.execute("INSERT INTO bell_guards VALUES(2)")

    def __init__(self, path, *, codec="motion", page_size=None):
        super().__init__(
            path,
            SHAPE,
            codec=codec,
            observe=self._observe,
            group_refs=True,
            page_size=page_size,
        )
        try:
            self.grid.cache_single_frames(32)
            marker = self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='bell_guards'"
            ).fetchone()
            version = (
                self.db.execute("SELECT version FROM bell_guards").fetchall()
                if marker
                else []
            )
            if version not in ([(1,)], [(2,)]):
                raise ValueError("Expected a guarded Bell Below campaign")
            self._group_refs = version == [(2,)]
        except BaseException:
            self.close()
            raise

    def append(self, rows, frames, origins):
        raise ValueError("GuardGrid generates its own frames. Use record.")

    def record(self, state, events):
        super().record({**state, "track_ids": IDS.copy()}, events)

    def _capture(self, state, events):
        # The built-in guard simulation reads its inputs. Keep custom callbacks isolated.
        if self.observe == self._observe:
            return self._observe(self.size, state, events)
        return super()._capture(state, events)

    def _observe(self, turn, state, events):
        camera, origin = observe(turn, state, events)
        if turn == 0:
            posts = list(ROOMS[:2])
            if randbelow(2):
                posts.reverse()
        else:
            previous = positions(self.grid, turn - 1)
            posts = [previous[name] for name in IDS]
            for event in events:
                if not event["succeeded"]:
                    continue
                action = event["action"]
                if action == "take coin" and None not in posts:
                    posts.reverse()
                elif action == "unlock" and "well" in posts:
                    posts[posts.index("well")] = "vault"
                elif action == "ring":
                    posts[IDS["Mira"]] = None
        labels = [POSTS[ROOMS.index(room)] if room else (0, 0, 0) for room in posts]
        return np.vstack((camera, tracks.frame(labels))), origin

    def visible(self):
        turn = len(self) - 1
        room = self.recall(turn)[0]["player"]["location"]
        return [
            name for name, post in positions(self.grid, turn).items() if post == room
        ]


def patrol(game, name, after, through):
    """Return guard post changes in (after, through], with the original event."""
    if (
        name not in IDS
        or type(after) is not int
        or type(through) is not int
        or not -1 <= after <= through < len(game)
    ):
        raise ValueError("Expected Mira or Orin and a recorded interval")
    start = max(0, after)
    path = tracks.trajectory(game.grid, [IDS[name]], start, through + 1, offset=SIDE)[
        :, 0
    ]
    changed = np.ones(len(path), bool)
    changed[1:] = np.any(path[1:] != path[:-1], axis=1)
    previous = None
    for i in np.flatnonzero(changed):
        turn = start + int(i)
        entry = tuple(map(int, path[i]))
        room = None if entry == (0, 0, 0) else ROOMS[POSTS.index(entry)]
        if turn > after:
            state, events = game.recall(turn)
            if state.get("track_ids") != IDS:
                raise ValueError("Unexpected guard registry")
            yield {
                "name": name,
                "turn": turn,
                "before": previous,
                "room": room,
                "events": events,
            }
        previous = room


def locate(reader, question, *, choose=None):
    """Return the recorded post, including absence, without inventing a location."""
    question = " ".join(question.split())
    current = re.fullmatch(r"where is ([\w-]+)[?.!]?", question, re.IGNORECASE)
    if current:
        question = f"Where was {current[1]} on turn {len(reader.game) - 1}?"
    result = track_context(reader, question, choose=choose, track_offset=SIDE)
    if result["status"] == "ok":
        record = result["record"]
        if record["state"]["track_ids"] != IDS:
            raise ValueError("Unexpected guard registry")
        room = positions(reader.game.grid, record["turn"])[record["name"]]
        record["room"] = room
        record["visible"] = room == record["state"]["player"]["location"]
    return result
