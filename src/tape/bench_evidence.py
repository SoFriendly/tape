"""Read-only, locally curated experiment findings and their supporting citations."""

import json
import re
from hashlib import file_digest
from pathlib import Path

from .inclusion import commit
from .memory import Memory
from .personal import _identity

REVISION_LIMIT = "This evidence does not establish that the requested SDK revision was tested. The commit is a provenance link only. "


def _present(row):
    """Derive evidence strength from validated links, never from stored display fields."""
    link = row["sdk_link"]
    prefix = (row["sdk_commit"] or "")[:8]
    verdict = {
        "tested": f"SDK {prefix} verified on this device and controller.",
        "landed": f"The change landed in {prefix}. The exact SDK build used on the device is unproven.",
        "base": f"Base revision only. Testing stock SDK {prefix} is unproven.",
        "related": f"Related code only. Testing SDK {prefix} is unproven.",
        "unknown": "Tested SDK unknown.",
    }[link]
    return {
        "tested_sdk_commit": row["sdk_commit"] if link == "tested" else None,
        "sdk_verdict": verdict,
    } | {k: v for k, v in row.items() if k not in ("tested_sdk_commit", "sdk_verdict")}


def _revision_limit(revision, rows):
    if (
        revision
        and rows
        and all(r["sdk_link"] in ("landed", "base", "related") for r in rows)
    ):
        return REVISION_LIMIT
    return ""


def _sha256(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def validate(data):
    refs = data["sources"]
    if not isinstance(data["aliases"], dict) or not set(data["aliases"]) <= {
        "device",
        "topic",
        "controller",
    }:
        raise ValueError
    names = set()
    for name in refs:
        _identity(name)
        if "build" in refs[name]:
            from .build_receipt import source

            if refs[name] != source(refs[name]["build"]):
                raise ValueError("Inconsistent build reference")
        if any(
            key in refs[name] and not _sha256(refs[name][key])
            for key in ("sha256", "firmware_sha256")
        ):
            raise ValueError("Invalid SHA-256")
        if not refs[name].get("sha256") and not any(
            commit(refs[name].get(k)) for k in ("sdk", "consumer")
        ):
            raise ValueError("Missing source digest")
    for card in data["findings"]:
        name = _identity(card["id"])
        if name in names:
            raise ValueError("Duplicate finding")
        names.add(name)
        for field in (
            "device",
            "controller",
            "topic",
            "observation",
            "limits",
            "feedback",
        ):
            if not isinstance(card[field], str) or len(card[field]) > 900:
                raise ValueError
        if not card["sources"] or not set(card["sources"]) <= refs.keys():
            raise ValueError("Unknown citation")
        if card["sdk_link"] not in ("tested", "landed", "base", "related", "unknown"):
            raise ValueError
        sha = card["sdk_commit"]
        if card["sdk_link"] == "unknown":
            if sha is not None:
                raise ValueError
        elif not commit(sha) or not any(
            refs[k].get("sdk") == sha for k in card["sources"]
        ):
            raise ValueError("Unverified revision")
        if card["sdk_link"] == "tested" and not any(
            refs[k].get("sdk") == sha
            and _sha256(refs[k].get("firmware_sha256"))
            and refs[k].get("device") == card["device"]
            and refs[k].get("controller") == card["controller"]
            and refs[k].get("verified_on_device") is True
            for k in card["sources"]
        ):
            raise ValueError("Missing linked firmware verification")
        if card["feedback"] and not any(
            refs[k].get("speaker") == "user" for k in card["sources"]
        ):
            raise ValueError("Missing user citation")
    return data


def write(path, data):
    validate(data)
    path = Path(path)
    if path.exists():
        raise FileExistsError(path)
    with Memory(path) as mem:
        for kind, rows in (
            ("aliases", [data.get("aliases", {})]),
            ("finding", data["findings"]),
            ("source", [{"key": k, "ref": v} for k, v in data["sources"].items()]),
        ):
            for i in range(0, len(rows), 64):
                mem.record_many(
                    [
                        (kind, {"kind": kind, "record": r}, None, True)
                        for r in rows[i : i + 64]
                    ]
                )
    if read(path) != data:
        raise ValueError("Round trip mismatch")


def read(path):
    data = {"findings": [], "sources": {}}
    with Memory(path, read_only=True) as mem:
        for i in range(len(mem)):
            state = mem[i][0]
            r = state["record"]
            if state["kind"] == "source":
                data["sources"][r["key"]] = r["ref"]
            elif state["kind"] == "finding":
                data["findings"].append(r)
            elif state["kind"] == "aliases":
                data["aliases"] = r
            else:
                raise ValueError
    return validate(data)


def load(home):
    config = json.loads((home / "bench.json").read_bytes())
    path = home / "bench.cart"
    if path.is_symlink():
        raise ValueError
    with path.open("rb") as f:
        if file_digest(f, "sha256").hexdigest() != config["sha256"]:
            raise ValueError("Snapshot mismatch")
    return read(path)


def norm(value):
    return " ".join(re.findall(r"\w+", value.casefold()))


def _standalone(data):
    refs = data["sources"]
    paired = {
        r["directory"] + ".json"
        for r in refs.values()
        if isinstance(r.get("directory"), str)
    }
    return sorted(
        key
        for key, ref in refs.items()
        if isinstance(ref.get("file"), str)
        and ref["file"].endswith(".json")
        and ref["file"] not in paired
        and _sha256(ref.get("sha256"))
    )


def recall(
    data,
    device="",
    controller="",
    sdk_commit="",
    topic="",
    finding="",
    source="",
    offset=0,
):
    if (
        any(
            not isinstance(v, str) or len(v) > 100
            for v in (device, controller, sdk_commit, topic, finding, source)
        )
        or type(offset) is not int
        or offset < 0
    ):
        raise ValueError
    if source:
        if any((device, controller, sdk_commit, topic, finding, offset)):
            raise ValueError
        return {"source": source, "evidence": data["sources"].get(source)}
    rows = data["findings"]
    if sdk_commit:
        if not re.fullmatch("[a-fA-F0-9]{7,64}", sdk_commit):
            raise ValueError
        rows = [
            r for r in rows if (r["sdk_commit"] or "").startswith(sdk_commit.lower())
        ]
        if len({r["sdk_commit"] for r in rows}) > 1:
            return {"status": "ambiguous revision"}
    for k, q in (("device", device), ("controller", controller), ("topic", topic)):
        if not q:
            continue
        allowed = {
            n
            for n, aliases in data["aliases"].get(k, {}).items()
            if norm(q) in {norm(a) for a in aliases}
        }
        rows = [r for r in rows if r[k] in allowed or norm(q) == norm(r[k])]
    if finding:
        rows = [r for r in rows if r["id"] == finding]
    if any((device, controller, sdk_commit, topic, finding)):
        return record_page(data | {"findings": rows}, offset, sdk_commit)
    result = _summary(rows, sdk_commit)
    standalone = _standalone(data)
    result["standalone_total"] = len(standalone)
    result["standalone_json"] = standalone[offset : offset + 20]
    result["catalog"] = [
        {
            k: r[k]
            for k in (
                "id",
                "device",
                "controller",
                "topic",
                "sdk_link",
                "sdk_commit",
                "tested_sdk_commit",
                "sdk_verdict",
            )
        }
        for r in map(_present, rows[offset : offset + 20])
    ]
    result["aliases"] = catalog_labels(data, result["catalog"])
    return result


def catalog_labels(data, rows):
    """Return only alternate labels for reviewed subjects on this page."""
    labels = {}
    for field in ("device", "controller", "topic"):
        options = data["aliases"].get(field, {})
        if not isinstance(options, dict):
            continue
        for row in rows:
            name = row[field]
            alts = options.get(name)
            if (
                isinstance(alts, list)
                and alts
                and all(
                    isinstance(a, str) and 0 < len(a) <= 100 and a.isprintable()
                    for a in alts
                )
            ):
                labels.setdefault(field, {})[name] = alts
    return labels


def _summary(rows, sdk_commit):
    return {
        "total": len(rows),
        "limits": _revision_limit(sdk_commit, rows)
        + "Curated observations. Only tested means an exact tested SDK revision. Landed, base and related are provenance only. Missing evidence is unknown. Cite finding and source IDs.",
    }


def record_page(data, offset, sdk_commit=""):
    """Unranked reviewed findings, preserving the archive order and evidence limits."""
    rows = data["findings"]
    return _summary(rows, sdk_commit) | {
        "findings": [_present(row) for row in rows[offset : offset + 4]]
    }


def speaker_sources(data, row):
    """Partition direct references by recorded speaker, never by paraphrase or ID."""
    groups = {}
    for key in row["sources"]:
        role = data["sources"][key].get("speaker")
        if role not in ("user", "assistant", "tool"):
            role = "other"
        groups.setdefault(role, []).append(key)
    return groups
