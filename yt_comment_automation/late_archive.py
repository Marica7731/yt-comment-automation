"""Track new/changed archive sections independently of the processed-comment ledger.

Only newly observed archive bytes can trigger correction; bootstrap records baseline
without rewriting historical comments. A previously verified, single own comment
may be corrected using the existing guarded replacement workflow. No AI or YT fetch.
"""
from __future__ import annotations
import hashlib
import json
from pathlib import Path
from . import bili_comment, config, review, songlist_archive


def fingerprints(root, sections=None):
    # Direct audit reads fresh bytes; the scheduler passes its single, already built index.
    index, errors = sections if sections is not None else songlist_archive.archive_sections.__wrapped__(root)
    if errors:
        raise RuntimeError(f"archive index unreadable: {errors} files")
    found = {}
    for yt, matches in index.items():
        for _, section in matches:
            idx = songlist_archive.extract_index(section)
            if idx:
                digest = hashlib.sha256("\n".join(idx[1]).encode()).hexdigest()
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
        try:
            item = review.load_comment(v.bvid, data_dir)
        except FileNotFoundError:
            state["reasons"][key] = "no_review_record"; continue
        if item.get("status") != "applied" or (item.get("verification") or {}).get("ok") is not True:
            state["reasons"][key] = "unverified_review_state"; continue
        # Canonical text already equals the archived index: no external action.
        prelim = songlist_archive.auto_draft(root, key, 999999)
        if not prelim:
            state["reasons"][key] = songlist_archive.auto_draft_diagnostic(root,key,999999)[1]; continue
        old = item.get("approved_messages") or []
        if old == prelim.messages:
            state["pending"].remove(key); state["reasons"].pop(key,None); save(path, state); continue
        # Never automatically touch unverified, multi-comment, upgrade, or manual-owned history.
        if len(item.get("rpids") or []) != 1 or len(old) != 1 or item.get("upgrade_mode") or item.get("user_approval") or v.bvid in config.ignore_bvids():
            state["held"][key] = state["seen"][key]; state["pending"].remove(key); state["reasons"][key]="protected_existing_state"; save(path, state)
            logger.warning("late archive %s %s: existing state preserved", v.bvid, key)
            continue
        try:
            cookies = bili_comment.load_cookie_map(); owner = str(config.owner_mid())
            if str(cookies.get("DedeUserID")) != owner or str(bili_comment.get_video_owner_mid(v.bvid, cookies)) != owner:
                state["reasons"][key] = "owner_mismatch"; continue
            yt, _, pages = fetch_info(v.bvid, cookies)
            if yt != key or not pages or not all(int(p.get("duration") or 0)>0 for p in pages):
                state["reasons"][key] = "desc_url_mismatch" if yt != key else "duration_missing"; continue
            draft = songlist_archive.auto_draft(root, key, sum(int(p["duration"]) for p in pages))
            if not draft:
                state["reasons"][key] = songlist_archive.auto_draft_diagnostic(root,key,sum(int(p["duration"]) for p in pages))[1]; continue
            messages = review._group_messages_by_pages(draft.messages, pages)
            if messages == old:
                state["pending"].remove(key); state["reasons"].pop(key,None); save(path, state); continue
            own = bili_comment.find_own_comments(v.bvid, cookies)
            if [str(c.rpid) for c in own] != [str(item["rpids"][0])]:
                state["reasons"][key] = "own_rpid_mismatch"; continue
            recorded = bili_comment.find_comment_by_rpid(v.bvid, str(item["rpids"][0]), cookies)
            if (recorded.get("exists") is not True or str(recorded.get("mid")) != owner
                    or recorded.get("like") != 0 or recorded.get("reply_count") != 0
                    or review._normalize_comment_for_compare(recorded.get("message", "")) != review._normalize_comment_for_compare(old[0])):
                state["held"][key] = state["seen"][key]; state["pending"].remove(key)
                state["reasons"][key] = "interaction_or_count_unknown" if recorded.get("like") != 0 or recorded.get("reply_count") != 0 else "content_or_owner_mismatch"
                save(path, state)
                logger.warning("late archive %s %s: interaction or ownership/content unverified; preserve", v.bvid, key)
                continue
            if review._normalize_publish_batches(v.bvid, messages, cookies) != messages:
                state["reasons"][key] = "publish_batch_mismatch"; continue
            # Sticky before the write: ambiguous response or crash must not retry automatically.
            state["held"][key] = state["seen"][key]; state["pending"].remove(key); state["reasons"][key]="correction_attempted"; save(path, state)
            result = review.republish_corrected(v.bvid, messages, data_dir=data_dir, reviewer="archive-auto-correction", note="Owner-authorized late exact archive; no AI; verified owned previous comment.")
            if result.get("status") == "applied" and (result.get("verification") or {}).get("ok") is True:
                result["source"] = draft.source
                result["archive_label"] = draft.label
                review._write_json(review.review_dir(data_dir) / f"{v.bvid}.json", result)
                state["reasons"][key]="corrected"; save(path,state)
                logger.info("late archive %s %s: archive_auto_corrected %s songs; verification=True", v.bvid, key, draft.song_count)
            else:
                logger.warning("late archive %s %s: correction attempted; verify before retry", v.bvid, key)
        except Exception as exc:
            if key in state["pending"]: state["reasons"][key]="retryable_exception"
            logger.warning("late archive %s %s: %s", v.bvid, key, exc)
    save(path, state)
    from collections import Counter
    logger.info("archive index: %s sources, %s pending late bindings, reasons=%s", len(state["seen"]), len(state["pending"]), dict(Counter(state["reasons"].get(key,"unknown") for key in state["pending"])))
