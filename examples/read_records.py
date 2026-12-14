"""Read a single reviewed collection from a trusted local TAPE Studio launcher."""

import argparse
import asyncio
import json
import math
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from tape.collection_watch import watch_collection
from tape.record_pages import read_collection


async def read(args):
    server = StdioServerParameters(
        command=str(args.launcher.resolve(strict=True)), args=["serve", "reader"]
    )
    async with stdio_client(server) as streams, ClientSession(*streams) as session:
        await session.initialize()
        tool = args.collection + "_recall"
        options = {
            "scope": args.scope,
            "as_of": args.as_of,
            "max_records": args.max_records,
        }
        if args.follow:
            try:
                async for event in watch_collection(
                    session, tool, interval=args.interval, **options
                ):
                    print(
                        json.dumps(event, allow_nan=False, separators=(",", ":")),
                        flush=True,
                    )
            except Exception:
                print('{"type":"invalidate"}', flush=True)
                raise
        else:
            data = await read_collection(session, tool, **options)
            for line in lines(data):
                sys.stdout.write(line + "\n")


def lines(data):
    for row, ref in zip(data["records"], data["citations"], strict=True):
        result = {"record": row, "citation": ref, "snapshot": data["snapshot"]}
        if data["tool"] == "bench_recall":
            for key in ("speaker_sources", "media_sources"):
                result[key] = data[key].get(row["id"], {})
        yield json.dumps(result, allow_nan=False, separators=(",", ":"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("collection", choices=["approved", "drive", "bench"])
    parser.add_argument(
        "--launcher",
        type=Path,
        required=True,
        help="Trusted installed Studio run script",
    )
    parser.add_argument("--scope", default="", help="Required for approved and drive")
    parser.add_argument("--as-of", default="", help="Approved quotes only")
    parser.add_argument("--max-records", type=int, default=256)
    parser.add_argument(
        "--follow",
        action="store_true",
        help="Emit a snapshot, then changes until disconnected",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=30,
        help="Seconds between follow polls (default 30)",
    )
    args = parser.parse_args()
    if not math.isfinite(args.interval) or args.interval <= 0:
        parser.error("Supply a positive, finite poll interval")
    if bool(args.scope) != (args.collection != "bench"):
        parser.error("Use --scope for approved or drive only")
    if args.as_of and args.collection != "approved":
        parser.error("--as-of requires approved")
    if args.max_records < 1:
        parser.error("Supply a positive record limit")
    asyncio.run(read(args))


if __name__ == "__main__":
    main()
