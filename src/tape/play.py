"""The Bell Below, a persistent tabletop demo for TAPE."""
import argparse
import builtins
import json
import re
from copy import deepcopy
from pathlib import Path

from .campaign import Campaign, dump
from .deltas import changes, field_changes
from .dm import qwen
from .recall import Reader, is_count_question

START = {
    "player": {"location": "inn", "hp": 6, "max_hp": 10, "gold": 8},
    "inventory": {"potion": 1},
    "world": {"inn": ["key"], "well": ["coin"], "vault": ["bell"]},
    "vault_open": False, "oath": None, "bell_rung": False,
}
INVENTORY_ITEMS = ("potion", "key", "coin", "bell")
ACTIONS = ("go inn", "go well", "go vault", "take key", "take coin", "take bell",
           "drop key", "drop coin", "drop bell", "drink", "buy potion", "unlock",
           "promise", "decline", "ring", "look", "unknown")


COMMAND_GUIDE = (
    "ring means ring the bell, unlock means open the vault lock, drink means use a potion, "
    "look means look around, promise and decline refer to the oath. "
    "Entering a place means go, and picking up an item means take."
)


def history_field(description):
    """Select one player-visible field without sending game data to Qwen."""
    fields = {
        *("player." + key for key in START["player"]),
        *("inventory." + key for key in INVENTORY_ITEMS),
        *("world." + key for key in START["world"]),
        "vault_open", "oath", "bell_rung",
    }
    if description in fields:
        return description, 0
    if not description or ("." in description.rstrip(".?!") and " " not in description):
        return None, 0
    prompt = (
        "Select one field to trace over time. Return only its exact name or UNKNOWN "
        "if ambiguous, multiple or unavailable. Inventory means carried items. "
        "The coin is a collectible item. Gold is spendable currency. "
        "World means objects lying in a room.\nFields " + dump(sorted(fields))
        + "\nDescription " + dump(description)
    )
    raw, tokens = qwen(prompt, limit=1024)
    field = raw.strip().strip('"')
    return (field if field in fields else None), tokens


def _resolve(before, action):
    """Apply only legal transitions. Store failures as events too."""
    state = deepcopy(before)
    p, bag = state["player"], state["inventory"]
    place = p["location"]
    here = state["world"][place]
    verb, _, target = action.partition(" ")
    if action not in ACTIONS or action == "unknown":
        return state, False, "I couldn't identify that action."
    if verb == "go":
        if target == "vault" and not state["vault_open"]:
            return state, False, "The vault is locked. Its entrance is at the well."
        p["location"] = target
        return state, True, f"You are at the {target}."
    if verb == "take" and target in here:
        here.remove(target)
        bag[target] = 1
        return state, True, f"You pick up the {target}."
    if verb == "drop" and bag.get(target):
        del bag[target]
        here.append(target)
        return state, True, f"You leave the {target} at the {place}."
    if action == "drink" and bag.get("potion") and p["hp"] < p["max_hp"]:
        bag["potion"] -= 1
        p["hp"] = min(p["hp"] + 4, p["max_hp"])
        return state, True, f"You drink a potion. HP is now {p['hp']}."
    if action == "buy potion" and place == "inn" and p["gold"] >= 4:
        p["gold"] -= 4
        bag["potion"] += 1
        return state, True, "You pay four gold for a potion."
    if (
        action == "unlock"
        and place == "well"
        and bag.get("key")
        and not state["vault_open"]
    ):
        del bag["key"]
        state["vault_open"] = True
        return state, True, "The vault opens. The key dissolves."
    if action in ("promise", "decline") and state["oath"] is None and place == "inn":
        state["oath"] = action
        return (
            state,
            True,
            (
                "You swear never to ring the bell."
                if action == "promise"
                else "You decline the oath of silence."
            ),
        )
    if action == "ring" and bag.get("bell") and not state["bell_rung"]:
        state["bell_rung"] = True
        return (
            state,
            True,
            (
                "The bell sounds. Your oath is broken."
                if state["oath"] == "promise"
                else "The bell sounds beneath the well."
            ),
        )
    if action == "look":
        return (
            state,
            True,
            f"At the {place} you see " + (", ".join(here) or "no loose items") + ".",
        )
    return state, False, f"Cannot do that now ({action})."


def resolve(before, action):
    state, _, outcome = _resolve(before, action)
    return state, outcome


def interpret(text, state):
    prompt = ("You are the dungeon master of The Bell Below. Translate the player's request "
              "to exactly one action from the list, even if illegal. Use unknown for ambiguous, "
              "multiple or unrelated requests. The oath is to never ring the bell. "
              "Reply with just the exact action.\nActions: " + dump(ACTIONS) +
              "\nState: " + dump(state) + "\nPlayer: " + dump(text))
    reply, _ = qwen(prompt)
    return reply if reply in ACTIONS else "unknown"


_CONDITIONAL = re.compile(
    r"\b(?:if|unless|provided|providing|assuming|since|as long as|so long as|"
    r"on (?:the )?condition|only (?:after|while|when|once)|contingent on|"
    r"depending on|but only|in case|without ever|supposing)\b",
    re.IGNORECASE,
)


def propose(text, state, reader):
    """Resolve a single action without playing it. The caller confirms the proposal."""
    request = " ".join(text.casefold().split()).rstrip(".!?")
    unknown = {"action": "unknown"}
    if _CONDITIONAL.search(request):
        # Conditional actions must retain their history rule through execution.
        return unknown
    if re.match(r"^(?:please )?(?:repeat|redo|do (?:what|that))\b", request):
        match = re.fullmatch(
            r"(?:please )?(?:repeat|redo|do) "
            r"(?:(?:(?:the|my) )?(?:action|command|move)(?: i (?:took|made|typed))? |what i did )?"
            r"(?:(?:on|from|at) )?(?:turn|tick) #?([0-9]{1,18}|[0-9]{1,3}(?:,[0-9]{3}){1,5})(?: again)?",
            request,
        )
        if not match:
            return unknown
        turn = int(match[1].replace(",", ""))
        if turn >= len(reader.game.rows):
            return unknown
        events = reader.game.recall(turn)[1]
        if len(events) != 1 or not isinstance(events[0], dict):
            return unknown
        if "condition" in events[0]:
            # Replaying only the action would discard its historical condition.
            return unknown
        action = events[0].get("action")
        if action not in ACTIONS[:-1]:
            return unknown
        return {
            "action": action,
            "source_turn": turn,
            "source_event": 0,
            "source_action": action,
            "tokens": 0,
        }

    move = re.fullmatch(
        r"(?:please )?(?:go|head|return|travel|walk)(?: back)? (?:to )?"
        r"(?:the (?:place|spot|location) )?where i (.+)",
        request,
    )
    if move:
        clause = move[1]
        if re.search(
            r"\b(?:and|or|then|not|never|before|after|since|when|turn|tick|while|instead)\b|n't|[\d;,.!?]",
            clause,
        ):
            return unknown
        selectors = re.findall(r"\b(?:first|second|last|latest|most recent)\b", clause)
        if len(selectors) > 1:
            return unknown
        which = selectors[0] if selectors else "unique"
        if which in ("most recent", "latest"):
            which = "last"
        if re.search(
            r"\b(?:third|fourth|previous|attempted|tried|failed|unsuccessfully)\b",
            clause,
        ):
            return unknown
        prompt = (
            "Select the one past command described by the player. The player is asking about an event that already occurred. "
            "Return only an exact command from the list, or UNKNOWN if unclear or unsupported.\nCommands "
            + dump(ACTIONS[:-1])
            + "\nPast event "
            + dump("I " + clause)
        )
        raw, tokens = qwen(prompt)
        command = raw.strip().strip('"')
        if command not in ACTIONS[:-1]:
            return dict(unknown, tokens=tokens)
        # Explicit item transfers give an independent check on the proposed command.
        transfer = re.search(
            r"\b(dropped|took|picked up) (?:the |my |a )?(\w+)\b", clause
        )
        if transfer:
            verb = "drop" if transfer[1] == "dropped" else "take"
            if command != verb + " " + transfer[2]:
                return dict(unknown, tokens=tokens)
        hit = reader.lookup(
            {
                "field": "state.player.location",
                "which": which,
                "terms": [command],
                "succeeded": True,
                "offset": 0,
            }
        )
        if (
            hit.status != "ok"
            or not isinstance(hit.value, str)
            or "go " + hit.value not in ACTIONS
        ):
            return dict(unknown, tokens=tokens)
        # Check the event at the indexed position before offering the destination.
        events = reader.game.recall(hit.turn)[1]
        if hit.event is None or not 0 <= hit.event < len(events):
            return dict(unknown, tokens=tokens)
        event = events[hit.event]
        if (
            not isinstance(event, dict)
            or event.get("action") != command
            or event.get("succeeded") is not True
        ):
            return dict(unknown, tokens=tokens)
        return {
            "action": "go " + hit.value,
            "source_turn": hit.turn,
            "source_event": hit.event,
            "source_action": command,
            "tokens": tokens,
        }

    if re.search(r"\b(?:where i|turn #?\d+|tick #?\d+|repeat|redo)\b", request):
        return unknown
    return {"action": interpret(text, state)}


def play(campaign, text, action, *, source=None):
    state, succeeded, outcome = _resolve(
        campaign.recall(len(campaign.rows) - 1)[0], action
    )
    event = {
        "player": text,
        "action": action,
        "outcome": outcome,
        "succeeded": succeeded,
    }
    if source is not None:
        turn, pos = source
        if (
            type(turn) is not int
            or type(pos) is not int
            or not 0 <= turn < len(campaign.rows)
            or not 0 <= pos < len(campaign.recall(turn)[1])
        ):
            raise ValueError("Invalid source event")
        event.update(source_turn=turn, source_event=pos)
    campaign.record(state, [event])
    return outcome


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("path", nargs="?", type=Path)
    storage = parser.add_mutually_exclusive_group()
    parser.add_argument("--nibbles", action="store_true", help="Split short automatic game pages across four-bit luma planes")
    parser.add_argument("--centered", action="store_true", help="Use centered Main10 samples for compact automatic game pages")
    parser.add_argument("--word-index", action="store_true", help="Index dialogue in video or event pages for faster searches on reopen")
    parser.add_argument("--full-batches", action="store_true", help="Publish complete batches and on close (default 128 turns)")
    parser.add_argument("--batch-groups", type=int, help="Groups of 64 turns per full batch (1–31, default 2)")
    parser.add_argument("--batch-ms", type=int, default=0, help="Collect background turns for up to 1–1000 ms per batch, also applies to the transcript when positive (default 0 starts game saves immediately)")
    storage.add_argument("--video-background", action="store_true", help="Log each turn immediately and publish indexed HEVC in the background")
    storage.add_argument("--video-auto", action="store_true", help="Automatically persist each played turn in indexed HEVC")
    storage.add_argument("--video-staged", action="store_true", help="Defer HEVC encoding for up to 64 recent turns in RAM until /save or the next group")
    storage.add_argument("--video-buffer", action="store_true", help="Keep HEVC in RAM until /save")
    storage.add_argument("--video-shared", action="store_true", help="Share the first HEVC picture's dictionary across turns")
    storage.add_argument("--video-columns", action="store_true", help="Pack up to 64 turns into one standalone HEVC picture")
    storage.add_argument("--video", action="store_true", help="Save all state and events in a standalone HEVC video")
    storage.add_argument("--guards", action="store_true", help="Record the room camera and named guard posts")
    storage.add_argument("--grid", action="store_true", help="Record a hardware-backed room camera with each action")
    storage.add_argument("--visual", action="store_true", help="Record each turn with a visual reference card")
    storage.add_argument("--event-pages", choices=("seek", "zstd", "splice"), help="Persist every turn and seal batches into compressed event pages")
    storage.add_argument("--journal", action="store_true", help="Use a separate indexed SQLite campaign file")
    parser.add_argument("--page-size", type=int, choices=[1 << n for n in range(9, 17)], help="SQLite page size in bytes for a new journal")
    parser.add_argument("--share-blocks", action="store_true", help="Reuse identical blocks in a new journal")
    parser.add_argument("--warm-events", action="store_true", help="Index recorded event positions in RAM for repeated lookups")
    parser.add_argument("--warm-snapshots", action="store_true", help="Cache verified snapshot fragments in RAM")
    parser.add_argument("--read-only", action="store_true", help="Inspect an existing visual campaign without starting the writer")
    parser.add_argument("--follow", action="store_true", help="Read the latest committed turns before each command")
    parser.add_argument("--through", type=int, help="Start a read-only session at this inclusive turn")
    parser.add_argument("--transcript", action="store_true", help="Record visible session input and output in a companion .chat.hevc file")
    args = parser.parse_args()
    if args.transcript and not (args.video_auto or args.video_background):
        parser.error("--transcript requires --video-auto or --video-background")
    if (args.centered or args.nibbles) and not (args.video_auto or args.video_background):
        parser.error("--centered and --nibbles require --video-auto or --video-background")
    if args.batch_groups is not None and (not args.full_batches or not 1 <= args.batch_groups <= 31):
        parser.error("--batch-groups requires --full-batches and a value from 1 to 31")
    if args.full_batches and (not args.video_background or args.batch_ms):
        parser.error("--full-batches requires --video-background without --batch-ms")
    if args.word_index and not (args.video_auto or args.video_background or args.event_pages):
        parser.error("--word-index requires --video-auto, --video-background or --event-pages")
    if not 0 <= args.batch_ms <= 1000 or (args.batch_ms and not args.video_background):
        parser.error("--batch-ms requires --video-background and a value from 0 to 1000")
    if args.guards:
        args.grid = True
    if args.follow and args.through is not None:
        parser.error("Choose either --follow or --through")
    if args.follow or args.through is not None:
        args.read_only = True
    if args.read_only and not args.visual:
        parser.error("--read-only requires --visual")
    if args.warm_snapshots and not (args.journal or args.grid):
        parser.error("--warm-snapshots requires --journal or --grid")
    if args.warm_events and not (args.journal or args.grid):
        parser.error("--warm-events requires --journal or --grid")
    if args.page_size is not None and not args.journal:
        parser.error("--page-size requires --journal")
    if args.share_blocks and not args.journal:
        parser.error("--share-blocks requires --journal")
    if args.event_pages:
        from .bell_pages import BellPages, BellReader

        with BellPages(args.path or Path("bell-pages.db"), codec=args.event_pages, word_index=args.word_index) as game:
            if not len(game):
                game.record(START, [])
            session(game, BellReader(
                game, ACTIONS[:-1], inventory_items=INVENTORY_ITEMS,
                command_guide=COMMAND_GUIDE, locations=START["world"],
            ))
        return
    buffered = args.video_buffer or args.video_staged
    if args.video or args.video_columns or args.video_shared or args.video_auto or args.video_background or buffered:
        from .video_events import VideoReader
        from .video_memory import VideoBuffer, VideoJournal

        path = args.path or Path("bell.hevc")
        from .video_background import BackgroundVideo, pending_logs

        if not args.video_background and pending_logs(path):
            parser.error("Pending turns found. Reopen with --video-background to recover them.")
        if args.video_background:

            journal = BackgroundVideo(
                path, batch_ms=args.batch_ms, word_index=args.word_index,
                centered=args.centered, nibbles=args.nibbles, full_batches=args.full_batches, batch_groups=args.batch_groups or 2,
            )
            print("Recording in the background. Keep temporary .pending files with the video until clean exit.")
        elif buffered:
            journal = VideoBuffer(path, staged=args.video_staged)
        else:
            journal = VideoJournal(
                path, columns=args.video_columns, shared=args.video_shared, indexed=args.video_auto, word_index=args.word_index,
                centered=args.centered, nibbles=args.nibbles,
            )
        with journal as game:
            if not len(game):
                game.record(START, [])
            reader = VideoReader(
                game, ACTIONS[:-1], inventory_items=INVENTORY_ITEMS,
                command_guide=COMMAND_GUIDE, locations=START["world"],
            )
            if args.transcript:
                from .transcript import Transcript

                chat = path.with_name(path.name + ".chat.hevc")
                print(f"Recording console input and output to {chat}")
                with BackgroundVideo(chat, batch_ms=args.batch_ms or 10) as log:
                    session(game, reader, transcript=Transcript(game, log))
            else:
                session(game, reader, buffered=buffered)
        return
    if args.grid:
        from .bell_grid import BellGrid
        from .guards import GuardGrid
        from .journal import JournalReader

        campaign = GuardGrid if args.guards else BellGrid
        default_path = "bell-guards.db" if args.guards else "bell-grid.db"
        with campaign(args.path or Path(default_path)) as game:
            if not len(game):
                game.record(START, [])
            reader = JournalReader(
                game, ACTIONS[:-1], inventory_items=INVENTORY_ITEMS,
                command_guide=COMMAND_GUIDE, locations=START["world"],
            )
            if args.warm_snapshots:
                if args.warm_events:
                    reader.warm_history()
                else:
                    game.warm_snapshots()
                try:
                    game.grid.warm_frames()
                except MemoryError:
                    print("Room cache exceeded its budget. Reading frames on demand.")
            elif args.warm_events:
                reader.warm_events()
            session(game, reader)
        return
    if args.visual:
        import sqlite3
        from contextlib import ExitStack

        from .visual_game import visual_game

        with ExitStack() as stack:
            try:
                game = stack.enter_context(visual_game(
                    args.path or Path("bell-visual.db"),
                    read_only=args.read_only, through=args.through,
                ))
            except IndexError:
                parser.error("Starting turn is outside the recorded history")
            except (sqlite3.Error, ValueError) as exc:
                parser.error(str(exc))
            if args.read_only and not len(game):
                parser.error("No recorded turns")
            if not len(game):
                game.record(START, [])
            session(game, game.reader, follow=args.follow)
        return
    if args.path is None:
        args.path = Path("bell.db" if args.journal else "bell.cart")
    if args.journal:
        from .journal import Journal, JournalReader

        with Journal(args.path, share_blocks=args.share_blocks, page_size=args.page_size) as game:
            if not len(game):
                game.record(START, [])
            reader = JournalReader(
                game, ACTIONS[:-1], inventory_items=INVENTORY_ITEMS,
                command_guide=COMMAND_GUIDE, locations=START["world"],
            )
            if args.warm_events and args.warm_snapshots:
                reader.warm_history()
            elif args.warm_snapshots:
                game.warm_snapshots()
            elif args.warm_events:
                reader.warm_events()
            session(game, reader)
        return
    if args.path.exists():
        game = Campaign.load(args.path)
    else:
        game = Campaign()
        game.record(START, [])
    session(
        game,
        Reader(
            game, ACTIONS[:-1], inventory_items=INVENTORY_ITEMS,
            command_guide=COMMAND_GUIDE, locations=START["world"],
        ),
        args.path,
    )


def session(game, reader, save_path=None, *, follow=False, buffered=False, transcript=None):
    console = transcript or builtins
    input, print = console.input, console.print
    if buffered:
        print(f"In memory. Type /save to write {game.path}. Unsaved turns disappear on exit.")
    print("The Bell Below • At the inn you may swear never to ring the bell hidden beneath the well.")
    read_only = getattr(getattr(game, "tape", None), "read_only", False)
    if read_only:
        print("Following new turns before each command" if follow else "Use /sync [turn] to advance this reader")
        print("Read-only through turn", len(game)-1, "• /ask question, /state [turn ...], /events [word], /changes after through [field], /quit")
    else:
        print("Speak to Qwen or type an action. /ask question, /state [turn ...], /events [word], /changes after through [field], /actions, /quit")
    print("Trace a field with /history 0 10 inventory.coin or /history 0 10 my gold")
    print("Ask directly, for example, How often did I try to unlock without a key?")
    if hasattr(game, "grid"):
        print("Inspect a past action with /replay my first failed attempt to unlock the vault")
    guarded = hasattr(game, "visible") and hasattr(game, "grid")
    if guarded:
        print("While both guards are present, taking the coin swaps their posts. Unlocking sends the well guard to the vault. Ringing the bell sends Mira away.")
        print("Ask Where is Mira? or Where was Orin when I first picked up the coin?")
        print("Trace guard movements with /patrol Mira 0 10")
        print("Guards here", ", ".join(game.visible()) or "none")
    from .video_recall import (
        description_reference,
        record_reference,
        reference as statement_reference,
        revise_description,
    )

    video_trace = getattr(reader, "trace", None)
    if video_trace:
        print("Try this command. Unlock the vault only if I've held the key continuously since I first picked it up.")
        print("Find possible matches by meaning with /remember I handed a physician the antidote")
        print('Search player dialogue with /ask Where was I when I first mentioned "the old chapel"?')
        print("Trace a recorded change with /trace When did I first run out of potions?")
        print("Find an interval with /held Was I carrying potions on turn 3? or /span How long was my HP unchanged around turn 3?")
    reference = getattr(game, "reference", None)
    if reference:
        print("Read a visual card with /reference 0 or /reference the second time I looked around")
        print("Filter by outcome with /reference the first failed attempt to take the key")
        print("Save a card with /card 0 filename.png")
        if not read_only:
            print("Condition an action with /if held bell 20 50 then ring")
        print("Count attempts with /count How many times did I try to unlock without the key?")
        print("Trace possession with /held Was I carrying any potions on turn 3?")
        print("Check a duration with /span How long was my location unchanged around turn 3?")
        print("Trace a change with /trace When did my key count first decrease?")
    while True:
        turn = len(game.rows)-1
        try:
            original = input(f"{turn} > ")
            text = original.strip()
        except EOFError:
            break
        if buffered and text == "/save":
            try:
                game.save()
                print(f"Saved through turn {turn} to {game.path}")
            except OSError as exc:
                print("Save failed. Turns remain in memory.", exc)
            continue
        if text == "/quit":
            break
        if read_only and text.split()[:1] == ["/sync"]:
            parts = text.split()
            try:
                if len(parts) > 2:
                    raise ValueError()
                added = game.advance(int(parts[1]) if len(parts) == 2 else None)
            except (ValueError, IndexError):
                print("Use /sync or /sync N with a recorded turn at or after the current turn.")
                continue
            print(f"Through turn {len(game)-1} • {added} new")
            continue
        if follow and text:
            added = game.advance()
            turn = len(game)-1
            if added:
                print(f"Through turn {turn} • {added} new")
        if reference and text.startswith("/count ") and is_count_question(text[7:]):
            # Use the same local constraints for explicit and direct count questions.
            text = text[7:]
        question = text.removeprefix("/ask ").strip()
        if guarded and re.match(r"where\s+(?:is|was)\s+(?:Mira|Orin)\b", question, re.IGNORECASE):
            from .guards import locate

            try:
                result = locate(reader, question)
            except OSError as exc:
                print("Could not retrieve guard.", exc)
                continue
            if result["status"] == "ok":
                record = result["record"]
                room = record["room"]
                location = f"at the {room}" if room else "absent"
                print(f"Turn {record['turn']} • {record['name']} was {location}.")
            else:
                print("Guard lookup", result["status"], "• Try Where was Mira on turn 0?")
            continue
        if video_trace and not read_only and statement_reference(text):
            outcome = record_reference(game, original)
            print(outcome or "Specify an earlier player statement by turn and event. No turn added.")
        elif video_trace and not read_only and description_reference(text):
            try:
                change = revise_description(reader, original, input)
            except EOFError:
                break
            if change["status"] == "ok":
                print(change["outcome"])
            else:
                print("Statement revision", change["status"], "• No turn added.")
                if change["status"] == "ambiguous":
                    print("Specify the turn and event from", dump(change["targets"]))
        elif text == "/actions":
            print(", ".join(ACTIONS[:-1]))
        elif text.split()[:1] == ["/remember"]:
            description = text[len("/remember"):].strip()
            if not video_trace or not description:
                print("Use /remember with a description of something you said in a video campaign.")
                continue
            try:
                result = reader.remember(description)
            except OSError as exc:
                print("Could not reach local Qwen.", exc)
                continue
            print("Dialogue search", result["status"], "• messages reviewed", result["reviewed"], "of", result["candidates"])
            for hit in result.get("withdrawn", []):
                print(f"Withdrawn statement at turn {hit['turn']}, event {hit['position']}", dump(hit["event"]))
                print("Later statements", dump(hit["revisions"]))
            for hit in result["matches"]:
                if "revisions" in hit:
                    print("Later statements", dump(hit["revisions"]))
                if "review_span" in hit:
                    spans = hit.get("review_spans", [hit["review_span"]])
                    print("Qwen reviewed these excerpts", dump([hit["event"]["player"][a:b] for a, b in spans]))
                print(f"Possible match at turn {hit['turn']}, event {hit['position']}", dump(hit["event"]))
                print("Recorded state", dump(hit["state"]))
        elif text.split()[:1] == ["/patrol"]:
            from .guards import patrol

            try:
                if not guarded:
                    raise ValueError
                _, name, after, through = text.split()
                found = False
                for move in patrol(game, name.title(), int(after), int(through)):
                    found = True
                    print(dump(move))
                if not found:
                    print("No guard movements in that interval.")
            except (OSError, RuntimeError, ValueError) as exc:
                print("Use /patrol Mira 0 10 with recorded turns in a --guards campaign.", exc)
        elif text.split()[:1] == ["/replay"]:
            from .bell_grid import replay

            if not hasattr(game, "grid") or len(text.split()) < 2:
                print("Use /replay followed by one event description in a --grid campaign.")
                continue
            try:
                result = replay(reader, text.split(maxsplit=1)[1])
            except OSError as exc:
                print("Could not retrieve event.", exc)
                continue
            print(json.dumps(result, indent=2, ensure_ascii=False))
        elif text.split()[:1] == ["/card"]:
            if reference is None:
                print("Visual cards require a --visual campaign.")
                continue
            try:
                _, number, filename = text.split(maxsplit=2)
                path = Path(filename)
                if path.suffix.lower() != ".png":
                    raise ValueError()
                game.save_card(int(number), path)
                print("Saved", path)
            except (ValueError, IndexError):
                print("Use /card turn filename.png with a recorded turn.")
            except OSError as exc:
                print("Could not save card.", exc)
        elif text.split()[:1] == ["/reference"]:
            if reference is None:
                print("Visual cards require a --visual campaign.")
                continue
            answer = reference(text[len("/reference"):].strip(), ACTIONS[:-1])
            if "turn" in answer:
                print(f"Turn {answer['turn']} • {answer['action']}")
            if answer["status"] == "verified":
                print("Verified reference", answer["reference"])
            else:
                print("Reference", answer["status"])
        elif text.split()[:1] == ["/count"]:
            question = text.partition(" ")[2].strip()
            if reference is None or not question:
                print("Use /count with a question about attempts with or without an item in a --visual campaign.")
                continue
            from .fact_client import select_attempts

            try:
                plan, _ = select_attempts(question)
            except OSError as exc:
                print("Could not reach local Qwen.", exc)
                continue
            if plan is None:
                print("Unknown filter. Specify one action and one item.")
                continue
            answer = reader.fact(**plan)
            print("Search", dump(plan))
            if answer["status"] == "ok":
                noun = "attempt" if answer["value"] == 1 else "attempts"
                print(f"Turns {answer['since']}–{answer['through']} • {answer['value']} matching {noun}")
            else:
                print("Unknown interval or outcome.")
        elif text.split()[:1] in (["/trace"], ["/span"], ["/held"]):
            command, _, question = text.partition(" ")
            trace_video = video_trace is not None
            if (reference is None and not trace_video) or not question.strip():
                print(f"Use {command} followed by a question." if trace_video else f"Use {command} followed by a question in a --visual campaign.")
                continue
            from .fact_client import trace_change

            try:
                mode = "possession" if command == "/held" else command == "/span"
                answer, plan, _ = video_trace(question.strip(), span=mode) if trace_video else trace_change(reader, question.strip(), span=mode)
            except OSError as exc:
                print("Could not reach local Qwen.", exc)
                continue
            if "span" in answer:
                span = answer["span"]
                suffix = " • still true at the latest visible turn" if span["ongoing"] else ""
                value = dump(answer["value"])
                if "held" in span:
                    value = "held" if span["held"] else "absent"
                print(
                    f"Turns {span['start']}–{span['end']} • {span['turns']} turns • "
                    f"{answer['field']} = {value}{suffix}"
                )
                for key in ("entered", "exited"):
                    if span.get(key):
                        event = span[key]
                        print(f"Turn {event['turn']} • {event['before']} → {event['value']}", dump(event["events"]))
            elif answer["status"] == "ok":
                print(
                    f"Turn {answer['turn']} • {answer['field']} "
                    f"{dump(answer['before'])} → {dump(answer['value'])}"
                )
                print("Events", dump(answer["events"]))
            else:
                print("Lookup", answer["status"])
            print("Search", dump(plan))
        elif text.startswith("/ask ") or is_count_question(text):
            try:
                response = reader.ask(text.removeprefix("/ask "))
            except OSError as exc:
                print("Could not reach local Qwen.", exc)
                continue
            answer = response["answer"]
            if answer["status"] == "ok" and not text.startswith("/ask ") and "count" in (response["plan"] or {}):
                plan = response["plan"]["count"]
                noun = "message" if "player_phrase" in response["plan"] else "attempt"
                if answer["value"] != 1:
                    noun += "s"
                print(
                    f"Turns {plan['since']}–{plan['through']} • "
                    f"{answer['value']} matching {noun}"
                )
            elif answer["status"] == "ok" and answer["field"] == "event.count" and answer["turn"] is None:
                noun = "event" if answer["value"] == 1 else "events"
                print(f"{answer['value']} matching {noun}")
            elif answer["status"] == "ok" and answer["field"] == "turns":
                for record in answer["value"]:
                    print(dump(record))
            elif answer["status"] == "ok":
                print(
                    f"Turn {answer['turn']} • {answer['field']} = {dump(answer['value'])}"
                )
            else:
                print(
                    f"Lookup {answer['status']}. Try a more specific event or /events."
                )
            print("Search", dump(response["plan"]))
        elif text.split()[:1] == ["/state"]:
            try:
                selected = [int(part) for part in text.split()[1:]] or [turn]
                if any(not 0 <= idx <= turn for idx in selected):
                    raise IndexError
            except (ValueError, IndexError):
                print("Unknown turn.")
                continue
            try:
                if len(selected) == 1:
                    result = game.recall(selected[0])
                else:
                    result = []
                    batch = getattr(game, "recall_many", None)
                    rows = batch(selected) if batch else map(game.recall, selected)
                    for idx, (state, events) in zip(selected, rows, strict=True):
                        result.append({"turn": idx, "state": state, "events": events})
                print(json.dumps(result, ensure_ascii=False, indent=2))
            except (ValueError, IndexError, OSError) as exc:
                print("Could not retrieve state.", exc)
        elif text.split()[:1] == ["/history"]:
            try:
                _, first, last, description = text.split(maxsplit=3)
                after, through = int(first), int(last)
                if not -1 <= after <= through <= turn:
                    raise ValueError
            except ValueError:
                print("Use /history after through field with -1 <= after <= through <= current turn.")
                continue
            try:
                field, _ = history_field(description)
                if field is None:
                    print("Choose one field, for example inventory.coin or player.gold.")
                    continue
                print("Changes to", field)
                found = False
                for evidence in field_changes(game, field.split("."), after, through):
                    found = True
                    print(dump(evidence))
                if not found:
                    print("No changes in that interval.")
            except (OSError, ValueError) as exc:
                print("Could not retrieve history.", exc)
        elif text.split()[:1] == ["/changes"]:
            parts = text.split()
            try:
                if len(parts) not in (3, 4):
                    raise ValueError
                after, through = map(int, parts[1:3])
                if not -1 <= after <= through <= turn:
                    raise ValueError
            except ValueError:
                print(
                    "Use /changes after through [field] with -1 <= after <= through <= current turn."
                )
                continue
            selected = parts[3:] or None
            if selected and selected[0] not in START:
                print("Choose one of", ", ".join(START))
                continue
            found = False
            for tick, updated, removed, events in changes(
                game, after, through, fields=selected, include_events=not selected
            ):
                found = True
                print(tick, dump({"set": updated, "remove": removed, "events": events}))
            if not found:
                print("No changes in that interval.")
        elif text.split()[:1] == ["/events"]:
            search = text.partition(" ")[2].casefold()
            for i, _, _, events in changes(game,fields=[]):
                for event in events:
                    if search in dump(event).casefold():
                        print(i, dump(event))
        elif text.casefold().split()[:1] == ["/if"] or (
            video_trace and _CONDITIONAL.search(text)
        ):
            from .conditions import ConditionSyntaxError, conditional_play, natural_request

            if (reference is None and not video_trace) or read_only:
                print("Conditional play requires a writable visual or video campaign.")
                continue
            try:
                if text.casefold().split()[:1] != ["/if"]:
                    request = natural_request(text)
                    if input(request.confirmation()).lower() != "y":
                        continue
                command = original if video_trace else text
                result = conditional_play(game, command, reader=reader)
            except ConditionSyntaxError as exc:
                print(exc)
                continue
            except OSError as exc:
                print("Could not reach local Qwen.", exc)
                continue
            if result["status"] == "unknown":
                print("Could not verify the requested history. No turn added.")
                continue
            audit = result["event"]["condition"]
            print(f"Condition {audit['decision']} • Qwen {audit['model']}")
            print(result["event"]["outcome"])
        elif text and read_only:
            print("Read-only campaign. Use /ask or /state to inspect recorded turns.")
        elif text and reference and _CONDITIONAL.search(text):
            from .conditions import USAGE

            print(USAGE)
        elif text:
            action = text
            source = None
            if text not in ACTIONS:
                proposal = propose(text, game.recall(turn)[0], reader)
                action = proposal["action"]
                if "source_turn" in proposal:
                    source = (proposal["source_turn"], proposal["source_event"])
                    print(
                        f"Turn {proposal['source_turn']} • {proposal['source_action']}"
                    )
                if action == "unknown":
                    print("Please choose an action from /actions.")
                    continue
                if input(f"Play '{action}'? [y/N] ").lower() != "y":
                    continue
            command = original if hasattr(game, "grid") or getattr(game, "verbatim", False) else text
            outcome = play(game, command, action, source=source)
            if save_path is not None:
                game.save(save_path)
            print(outcome)
            if guarded:
                print("Guards here", ", ".join(game.visible()) or "none")


if __name__ == "__main__":
    main()
