"""Exercise cross-provider transfer with a disposable archive and two fresh MCP clients."""

import asyncio
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from tape import transcripts as tr
from tape.citations import EvidenceTrail


def manifest(db):
    return {
        (agent, sid, i): checksum
        for agent, sid, i, checksum in db.execute(
            "SELECT agent, session_id,turn_index,sha256 FROM turns"
        )
    }


def prepare(destination):
    with TemporaryDirectory() as tmp:
        home = Path(tmp).resolve()
        scans = {
            a: tr.scan(
                home,
                {},
                agent=a,
                logs=Path.home().resolve() / tr.JSON_ROOTS[a],
                all_history=True,
            )
            for a in ("codex", "claude")
        }
        if any(s["errors"] for s in scans.values()):
            raise ValueError("incomplete scan")
        with tr.connect(tr.archive_path(home)) as db:
            original = manifest(db)
            # Use the largest project containing dated user turns from both providers.
            row = db.execute("""SELECT project FROM turns t JOIN turn_times d ON t.id=d.turn_id
                WHERE project<>'' AND d.role='user' AND d.observed IS NOT NULL
                GROUP BY project HAVING count(DISTINCT agent)=2 ORDER BY count(*) DESC,project LIMIT 1""").fetchone()
            if not row:
                raise ValueError("Need a project with both providers")
            root = row[0]
            expected = dict(
                db.execute(
                    """SELECT agent,sha256 FROM (
              SELECT agent,sha256,row_number() OVER (PARTITION BY agent ORDER BY observed DESC,session_id DESC,turn_index DESC) AS ordinal
              FROM turns t JOIN turn_times d ON t.id=d.turn_id WHERE project=? AND role='user' AND observed IS NOT NULL
            ) WHERE ordinal=1""",
                    (root,),
                )
            )
        tr.backup(home, destination)
    return root, original, expected, scans


async def exchange(archive, root, expected, write, log):
    with TemporaryDirectory() as tmp:
        params = StdioServerParameters(
            command=sys.executable,
            args=[
                "-I",
                "-m",
                "tape.mcp_server",
                "--archive",
                str(archive),
                "--personal-project",
                root,
                *(["--writer", "handoff"] if write else []),
            ],
            env={"HOME": tmp, "PATH": os.environ["PATH"]},
            cwd=tmp,
        )
        async with (
            stdio_client(params, errlog=log) as streams,
            ClientSession(*streams) as session,
        ):
            await session.initialize()
            if (
                "personal_append"
                in {t.name for t in (await session.list_tools()).tools}
            ) != write:
                raise ValueError("unexpected access")
            trail = EvidenceTrail(session)
            for agent, page in expected.items():
                if write:
                    result = await trail.call_tool(
                        "personal_seek",
                        {
                            "scope": "project",
                            "role": "user",
                            "agent": agent,
                            "before": 0,
                            "after": 0,
                        },
                    )
                    if result.structuredContent["anchor"]["page_id"] != page:
                        raise ValueError("incorrect anchor")
                    request = {
                        "key": agent,
                        "text": "Handoff reference for " + agent,
                        "evidence": page,
                    }
                    for new in (True, False):
                        saved = await session.call_tool("personal_append", request)
                        if saved.structuredContent["created"] != new:
                            raise ValueError("retry conflict")
                else:
                    hit = await trail.call_tool(
                        "personal_search",
                        {
                            "scope": "project",
                            "role": "note",
                            "query": "Handoff reference for " + agent,
                        },
                    )
                    (note,) = hit.structuredContent["hits"]
                    if (
                        note["evidence_page_id"] != page
                        or note["agent"] != "note/handoff"
                    ):
                        raise ValueError("lost citation")
                    read = await trail.call_tool(
                        "page_read",
                        {
                            "scope": "project",
                            "page_id": note["evidence_page_id"],
                            "max_chars": 1,
                        },
                    )
                    if (
                        read.structuredContent["agent"] != agent
                        or not read.structuredContent["redaction"]
                    ):
                        raise ValueError("wrong source or policy")
            results = await trail.recheck()
            if len(results) != (2 if write else 4) or any(
                r["status"] != "matched" for r in results
            ):
                raise ValueError("invalid citation")
            return len(results)


def run():
    with TemporaryDirectory() as tmp:
        archive = Path(tmp).resolve() / "copy.cart"
        root, original, expected, scans = prepare(archive)
        with open(os.devnull, "w") as log:
            counts = [asyncio.run(exchange(archive, root, expected, write, log)) for write in (True, False)]
        with tr.connect(archive) as db:
            current = manifest(db)
            if (
                len(current) != len(original) + 2
                or not original.items() <= current.items()
            ):
                raise ValueError("history changed")
            for row in db.execute("SELECT * FROM turns"):
                tr.checked(row)
        return {
            "imports": scans,
            "original_pages_preserved": len(original),
            "verified_after": len(current),
            "notes": 2,
            "duplicate_retries": 2,
            "matched_citations": counts,
            "profiles": 2,
        }


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
