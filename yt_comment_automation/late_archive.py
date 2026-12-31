"""Track new/changed archive sections without replacing an existing comment.

The scheduler's first-time archive lane owns publication. A late archive can
never delete or repost an existing author comment, regardless of its content.
"""
from __future__ import annotations
import hashlib
import json
from pathlib import Path
from . import config, songlist_archive


def fingerprints(root, sections=None):
    # Direct audit reads fresh bytes; the scheduler passes its single, already built index.
    index, errors = sections if sections is not None else songlist_archive.archive_sections.__wrapped__(root)
    if errors:
        raise RuntimeError(f"archive index unreadable: {errors} files")
    found = {}
    for yt, matches in index.items():
        for _, section in matches:
            text = songlist_archive.index_fingerprint_text(section)
            if text is not None:
                digest = hashlib.sha256(text.encode()).hexdigest()
                found.setdefault(yt, set()).add(digest)
    return {key: ",".join(sorted(values)) for key, values in found.items()}


def track(state_path, current):
    if state_path.exists():
        previous = json.loads(state_path.read_text(encoding="utf-8"))
        pending = set(previous["pending"]) | {key for key, value in current.items() if previous["seen"].get(key) != value}
        held = dict(previous.get("held", {}))
        reasons = dict(previous.get("reasons", {}))
        pending = {key for key in pending if key in current and held.get(key) != current[key]}
    else:
        pending, held, reasons = set(), {}, {}
    return {"seen": current, "pending": sorted(pending), "held": held, "reasons": {k:v for k,v in reasons.items() if k in pending or held.get(k)==current.get(k)}}


def save(path, state):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def reconcile(root, data_dir, videos, posted, fetch_info, *, logger):
    path = Path(data_dir) / "archive-late-state.json"
    state = track(path, fingerprints(root, songlist_archive.archive_sections(root)))
    # Persist new pending work before any external effect.
    save(path, state)
    by_id = {}
    for v in videos:
        if v.yt_id:
            by_id.setdefault(v.yt_id, []).append(v)
    for key in list(state["pending"]):
        candidates = by_id.get(key, [])
        if len(candidates) != 1:
            state["reasons"][key] = "no_bvid" if not candidates else "ambiguous_bvid"
            continue  # never infer BV
        v = candidates[0]
        if not config.in_codex_scope(v.bvid, part_date=v.part_date):
            state["reasons"][key] = "out_of_scope_or_missing_date"; continue
        if v.bvid not in posted:
            state["reasons"][key] = "awaiting_first_publish"; continue
        state["held"][key] = state["seen"][key]
        state["pending"].remove(key)
        state["reasons"][key] = "existing_comment_preserved"
        logger.info("late archive %s %s: existing comment preserved", v.bvid, key)
    save(path, state)
    from collections import Counter
    logger.info("archive index: %s sources, %s pending late bindings, reasons=%s", len(state["seen"]), len(state["pending"]), dict(Counter(state["reasons"].get(key,"unknown") for key in state["pending"])))
