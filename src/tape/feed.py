"""Line-oriented client for a local or SSH-forwarded TAPE service."""

import argparse
import json
import os
import sqlite3
import sys
import time
from contextlib import ExitStack, closing
from http.client import IncompleteRead
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def connect(port, token, operation, body):
    request = Request(
        f"http://127.0.0.1:{port}/v1/{operation}",
        json.dumps(body, allow_nan=False).encode(),
        headers={
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
        },
    )
    return build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=15)


def save(path, cursor):
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        json.dump(cursor, f)
    Path(f.name).replace(path)


def follow(port, token, concept, checkpoint):
    body = {"concept": concept}
    if checkpoint and checkpoint.exists():
        cursor = json.loads(checkpoint.read_text())
        if cursor["concept"] != concept:
            raise SystemExit("Use a separate cursor file for each subscription")
        body = {"cursor": cursor}
    delay = 1
    while True:
        try:
            response = connect(port, token, "stream", body)
        except HTTPError as error:
            raise SystemExit(f"Subscription rejected (HTTP {error.code})") from None
        except OSError:
            response = None
        if response is not None:
            with response:
                while True:
                    try:
                        line = response.readline()
                    except (OSError, IncompleteRead):
                        break
                    if not line.endswith(b"\n"):
                        break
                    page = json.loads(line)
                    if page["status"] != "ok" or page["truncated"]:
                        raise SystemExit(
                            "History gap. Restore a trusted checkpoint before resuming."
                        )
                    for record in page["records"]:
                        print(json.dumps(record), flush=True)
                    if checkpoint and body.get("cursor") != page["cursor"]:
                        save(checkpoint, page["cursor"])
                    body = {"cursor": page["cursor"]}
                    delay = 1
        print(f"Disconnected. Retrying in {delay}s.", file=sys.stderr)
        time.sleep(delay)
        delay = min(delay * 2, 30)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=os.getenv("TAPE_PORT", "8765"))
    commands = parser.add_subparsers(dest="command", required=True)
    write = commands.add_parser("publish")
    write.add_argument("concept", nargs="+")
    read = commands.add_parser("follow")
    read.add_argument("concept", nargs="?")
    read.add_argument("--cursor", type=Path)
    ask = commands.add_parser(
        "ask-tick", help="Use local Qwen to select one field at an explicit tick"
    )
    ask.add_argument("concept")
    ask.add_argument("question")
    ask.add_argument("--fields", nargs="+", required=True)
    ask.add_argument("--author", required=True)
    event = commands.add_parser(
        "ask-event", help="Recall a field before or after an event occurrence"
    )
    event.add_argument("concept")
    event.add_argument("question")
    event.add_argument("--fields", nargs="+", required=True)
    event.add_argument("--actions", nargs="+", required=True)
    event.add_argument("--author", required=True)
    event.add_argument(
        "--archive",
        type=Path,
        help="Read a local EventPages database instead of the HTTP service",
    )
    args = parser.parse_args()
    token = os.environ.get("TAPE_TOKEN")
    if not token and not getattr(args, "archive", None):
        parser.error("Set TAPE_TOKEN for this agent")
    try:
        if args.command == "ask-event":
            from .event_feed import ask_event

            try:
                with ExitStack() as stack:
                    if args.archive is not None:
                        from .event_pages import EventPages

                        reader = stack.enter_context(
                            closing(
                                EventPages(args.archive, read_only=True, cache_pages=4)
                            )
                        )
                    else:
                        reader = Reader(args.port, token)
                    record, tokens = ask_event(
                        reader,
                        args.concept,
                        args.author,
                        args.question,
                        fields=args.fields,
                        actions=args.actions,
                    )
            except sqlite3.Error:
                raise SystemExit("Cannot open or read the EventPages archive") from None
            except (KeyError, ValueError, TypeError):
                raise SystemExit(
                    "Cannot resolve this event from the specified author and schema"
                ) from None
            print(json.dumps({"record": record, "planner_tokens": tokens}))
        elif args.command == "ask-tick":
            from .dm import read_tick

            try:
                record, tokens = read_tick(
                    Reader(args.port, token),
                    args.question,
                    concept=args.concept,
                    fields=args.fields,
                )
            except ValueError as error:
                raise SystemExit(str(error)) from None
            if record is None or record["agent"] != args.author:
                raise SystemExit(
                    "No matching record from the specified author at that tick"
                )
            print(json.dumps({"record": record, "planner_tokens": tokens}))
        elif args.command == "follow":
            follow(args.port, token, args.concept, args.cursor)
        else:
            for line in sys.stdin:
                body = {"concepts": args.concept, "value": json.loads(line)}
                with connect(args.port, token, "remember", body) as response:
                    print(json.dumps(json.load(response)), flush=True)
    except KeyboardInterrupt:
        return
    except HTTPError as error:
        raise SystemExit(f"Server rejected request (HTTP {error.code})") from None
    except (OSError, ValueError, IncompleteRead):
        raise SystemExit(
            "Check JSON input, cursor, and connection. Verify any unacknowledged write before retrying."
        ) from None


class Reader:
    """Use an authenticated shared timeline with read_tick or other recall clients."""

    def __init__(self, port, token):
        self.port = port
        self.token = token

    def recall(self, **query):
        return self._get("recall", query)

    def recall_event(self, **query):
        return self._get("event", query)

    def _get(self, operation, query):
        try:
            with connect(self.port, self.token, operation, query) as response:
                return json.load(response)
        except HTTPError as error:
            error.close()
            if error.code == 400 and operation == "event":
                raise ValueError(
                    "Invalid event request or incomplete history"
                ) from None
            if error.code == 404:
                raise KeyError("Missing memory") from None
            raise


if __name__ == "__main__":
    main()
