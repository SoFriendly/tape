"""Optional browser replay of the redacted log. No desktop capture or network."""

import sqlite3
from contextlib import closing
from html import escape
from io import BytesIO
from pathlib import Path
from statistics import median
from time import perf_counter

from PIL import Image
from playwright.sync_api import sync_playwright

from tape import VisualTrack
from tape.live import VIEW


def screens(events):
    with sync_playwright() as engine:
        browser = engine.chromium.launch()
        page = browser.new_page(viewport={"width": VIEW[0], "height": VIEW[1]})
        page.set_content("""<style>body{background:#101823;color:#cedbeb;font:18px monospace;padding:24px}
        h2{color:#96eac5}div{line-height:32px}b{color:#ff998d}</style>
        <h2>Atlas / Codex · tool history</h2><main></main>""")
        rows = []
        for i, e in enumerate(events):
            label = e["operation"] + "  " + ", ".join(e["files_referenced"])
            if "tests" in e:
                label = f"{e['tests']} tests · " + (
                    "passed" if e["passed"] else "FAILED " + e.get("regression", "")
                )
            text = f"{i:04d}   {escape(label)}"
            if e.get("passed") is False:
                text = f"<b>{text}</b>"
            rows.append(f"<div>{text}</div>")
            page.locator("main").evaluate(
                "(el,html)=>el.innerHTML=html", "".join(rows[-12:])
            )
            yield Image.open(BytesIO(page.screenshot())).convert("RGB")
        browser.close()


def capture(path, events, turn):
    archive = Path(str(path) + ".visual.db")
    track = VisualTrack(path, archive)
    control = []

    def frames():
        for frame in screens(events):
            buf = BytesIO()
            frame.save(buf, "JPEG", quality=85)
            control.append(buf.getvalue())
            yield frame

    track.write(frames())
    with closing(
        sqlite3.connect(archive.resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        payload = db.execute("SELECT sum(length(data)) FROM clips").fetchone()[0]
    times = {"hevc": [], "jpeg": []}
    for _ in range(15):
        start = perf_counter()
        image = track.picture(turn)
        times["hevc"].append(1000 * (perf_counter() - start))
        start = perf_counter()
        other = Image.open(BytesIO(control[turn])).convert("RGB")
        times["jpeg"].append(1000 * (perf_counter() - start))
        if image.size != other.size:
            raise ValueError("Frame size mismatch")
    image.save(str(path) + ".failure.png")
    return {
        "source": "Chromium replay of sanitized session",
        "frames": len(control),
        "turn": turn,
        "hevc_db_bytes": archive.stat().st_size,
        "hevc_payload_bytes": payload,
        "jpeg_q85_payload_bytes": sum(map(len, control)),
        "hevc_seek_ms": median(times["hevc"]),
        "jpeg_memory_decode_ms": median(times["jpeg"]),
    }
