"""Track new/changed archive sections independently of the processed-comment ledger.

Only newly observed archive bytes can trigger correction; bootstrap records baseline
without rewriting historical comments. A previously verified, single own comment
may be corrected using the existing guarded replacement workflow. No AI or YT fetch.
"""
from __future__ import annotations
import hashlib
import json
import re
from pathlib import Path
from . import bili_comment, config, review, songlist_archive


def fingerprints(root):
    found = {}
    for path in sorted((Path(root) / "songlists").glob("*/*.md")):
        for section in songlist_archive._split_sections(path.read_text(encoding="utf-8").splitlines()):
            if not section or not section[0].startswith("文件名："):
                continue
            ids = re.findall(r"\[([A-Za-z0-9_-]{11})\]", section[0])
            if len(ids) != 1:
                continue
            index = songlist_archive.extract_index(section)
            if index:
                digest = hashlib.sha256("\n".join(index[1]).encode()).hexdigest()
                found.setdefault(ids[0], set()).add(digest)
    return {key: ",".join(sorted(values)) for key, values in found.items()}


def track(state_path, current):
    if state_path.exists():
        previous = json.loads(state_path.read_text(encoding="utf-8"))
        pending = set(previous["pending"]) | {key for key, value in current.items() if previous["seen"].get(key) != value}
        held = dict(previous.get("held", {}))
        pending = {key for key in pending if key in current and held.get(key) != current[key]}
    else:
        pending, held = set(), {}
    return {"seen": current, "pending": sorted(pending), "held": held}


def save(path, state):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def reconcile(root, data_dir, videos, posted, fetch_info, *, logger):
    path = Path(data_dir) / "archive-late-state.json"
    state = track(path, fingerprints(root))
    # Persist new pending work before any external effect.
    save(path, state)
    by_id = {}
    for v in videos:
        if v.yt_id and v.bvid in posted and config.in_codex_scope(v.bvid, part_date=v.part_date):
            by_id.setdefault(v.yt_id, []).append(v)
    for key in list(state["pending"]):
        candidates = by_id.get(key, [])
        if len(candidates) != 1:
            continue  # absent or ambiguous target; never infer BV
        v = candidates[0]
        try:
            item = review.load_comment(v.bvid, data_dir)
        except FileNotFoundError:
            continue
        if item.get("status") != "applied" or (item.get("verification") or {}).get("ok") is not True:
            continue
        # Canonical text already equals the archived index: no external action.
        prelim = songlist_archive.auto_draft(root, key, 999999)
        if not prelim:
            continue
        old = item.get("approved_messages") or []
        if old == prelim.messages:
            state["pending"].remove(key); save(path, state); continue
        # Never automatically touch unverified, multi-comment, upgrade, or manual-owned history.
        if len(item.get("rpids") or []) != 1 or len(old) != 1 or item.get("upgrade_mode") or item.get("user_approval") or v.bvid in config.ignore_bvids():
            state["held"][key] = state["seen"][key]; state["pending"].remove(key); save(path, state)
            logger.warning("late archive %s %s: existing state preserved", v.bvid, key)
            continue
        try:
            cookies = bili_comment.load_cookie_map(); owner = str(config.owner_mid())
            if str(cookies.get("DedeUserID")) != owner or str(bili_comment.get_video_owner_mid(v.bvid, cookies)) != owner:
                continue
            yt, _, pages = fetch_info(v.bvid, cookies)
            if yt != key or not pages or not all(int(p.get("duration") or 0)>0 for p in pages):
                continue
            draft = songlist_archive.auto_draft(root, key, sum(int(p["duration"]) for p in pages))
            if not draft:
                continue
            messages = review._group_messages_by_pages(draft.messages, pages)
            if messages == old:
                state["pending"].remove(key); save(path, state); continue
            own = bili_comment.find_own_comments(v.bvid, cookies)
            if [str(c.rpid) for c in own] != [str(item["rpids"][0])]:
                continue
            recorded = bili_comment.find_comment_by_rpid(v.bvid, str(item["rpids"][0]), cookies)
            if (recorded.get("exists") is not True or str(recorded.get("mid")) != owner
                    or recorded.get("like") != 0 or recorded.get("reply_count") != 0
                    or review._normalize_comment_for_compare(recorded.get("message", "")) != review._normalize_comment_for_compare(old[0])):
                state["held"][key] = state["seen"][key]; state["pending"].remove(key); save(path, state)
                logger.warning("late archive %s %s: interaction or ownership/content unverified; preserve", v.bvid, key)
                continue
            if review._normalize_publish_batches(v.bvid, messages, cookies) != messages:
                continue
            # Sticky before the write: ambiguous response or crash must not retry automatically.
            state["held"][key] = state["seen"][key]; state["pending"].remove(key); save(path, state)
            result = review.republish_corrected(v.bvid, messages, data_dir=data_dir, reviewer="archive-auto-correction", note="Owner-authorized late exact archive; no AI; verified owned previous comment.")
            if result.get("status") == "applied" and (result.get("verification") or {}).get("ok") is True:
                result["source"] = draft.source
                result["archive_label"] = draft.label
                review._write_json(review.review_dir(data_dir) / f"{v.bvid}.json", result)
                logger.info("late archive %s %s: archive_auto_corrected %s songs; verification=True", v.bvid, key, draft.song_count)
            else:
                logger.warning("late archive %s %s: correction attempted; verify before retry", v.bvid, key)
        except Exception as exc:
            logger.warning("late archive %s %s: %s", v.bvid, key, exc)
    logger.info("archive index: %s sources, %s pending late bindings", len(state["seen"]), len(state["pending"]))
