"""Create a fresh TAPE Drive snapshot from reviewed local artifacts."""

from hashlib import sha256

from .auto_recall import words
from .ci import save
from .review import Findings, _canonical, archive_bytes


def _keys(pairs):
    keys = set()
    for subject, field in pairs:
        if (subject, field) in keys:
            raise ValueError("Repeated edit")
        keys.add((subject, field))
    return keys


def preview(base, audience, *, include=(), replace=(), remove=()):
    """Keep existing order. Changes require explicit exact subject/field pairs."""
    replace, remove = _keys(replace), _keys(remove)
    if replace & remove:
        raise ValueError("Cannot replace and remove the same field")
    original = Findings.load(base, audience)
    current = {(r["subject"], r["field"]): r for r in original.rows}
    if len(current) != len(original.rows):
        raise ValueError("Duplicate field in base snapshot")
    if (replace | remove) - current.keys():
        raise ValueError("Requested edit is absent from the base snapshot")
    updates = {}
    inputs = []
    for path in include:
        source = Findings.load(path, audience)
        inputs.append(source.digest)
        for row in source.rows:
            key = row["subject"], row["field"]
            if key in updates:
                raise ValueError("Multiple proposed values for a field")
            updates[key] = row
        if len(updates) > 64:
            raise ValueError("Too many proposed fields")
    if current.keys() & updates.keys() != replace:
        raise ValueError("Use --replace for each and only each existing field supplied")
    if not updates and not remove:
        raise ValueError("No edits selected")
    previous = [row for k, row in current.items() if k in replace | remove]
    for key in remove:
        del current[key]
    current.update(updates)
    rows = list(current.values())
    if not 1 <= len(rows) <= 64:
        raise ValueError(
            "Keep 1 to 64 findings. For full withdrawal use sign --withdraw"
        )
    # Exact keys may still tokenize identically in natural-language lookup.
    if len({(tuple(words(s)), tuple(words(f))) for s, f in current}) != len(rows):
        raise ValueError("Conflicting subject or field spellings")
    card = {
        "audience": audience,
        "base_sha256": original.digest,
        "included_sha256": inputs,
        "removed": sorted(remove),
        "replaced": sorted(replace),
        "added": sorted(updates.keys() - replace),
        "previous": previous,
        "findings": rows,
    }
    return {**card, "approval": sha256(_canonical(card)).hexdigest()}


def export(base, audience, *, approval, output, **edits):
    card = preview(base, audience, **edits)
    if card["approval"] != approval:
        raise ValueError("Inputs or edits changed. Review the complete snapshot again")
    raw = archive_bytes(card["findings"], audience)
    save(output, raw)
    return sha256(raw).hexdigest()
