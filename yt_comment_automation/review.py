"""Codex 内容审核队列。

生产管线只负责抓取、生成候选和落盘；歌单文本由 Codex 审核并通过本模块
显式应用到 WDC。审核文件保留原始来源与审核元数据，确保只有 Codex 批准内容进入
发布接口。
"""
from __future__ import annotations

import contextlib
import fcntl
import html
import json
import os
import re
import time
from pathlib import Path
from typing import Any

from . import bili_comment, clean, config, notify

NON_REQUEUE_STATUSES = frozenset(
    {
        "approved",
        "applying",
        "applied",
        "applied_unverified",
        "rejected",
        "deleted",
        "user_owned",
    }
)
PERSISTED_PENDING_FIELDS = ("review_checks", "last_review_check")


def review_dir(data_dir: Path | None = None) -> Path:
    path = (data_dir or config.data_dir()) / "codex_review"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _load(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"审核文件必须是 JSON object: {path}")
    return payload


def queue_comment(payload: dict[str, Any], data_dir: Path | None = None) -> Path:
    """写入或更新一个待审核歌单；已审核/已应用的文件不被 cron 覆盖。"""
    bvid = str(payload.get("bvid") or "").strip()
    if not bvid:
        raise ValueError("审核队列缺少 bvid")
    path = review_dir(data_dir) / f"{bvid}.json"
    current: dict[str, Any] = {}
    if path.exists():
        try:
            current = _load(path)
        except (OSError, ValueError):
            current = {}
        if current.get("status") in NON_REQUEUE_STATUSES:
            return path
    now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    payload = dict(payload)
    payload.update({"bvid": bvid, "status": "pending", "queued_at": now, "updated_at": now})
    if current.get("status") == "pending" and current.get("queued_at"):
        # Pending refreshes are not new work. Preserve the first queue time so
        # an overdue item cannot look newly queued every 20 minutes.
        payload["queued_at"] = current["queued_at"]
        for field in PERSISTED_PENDING_FIELDS:
            if field in current:
                payload[field] = current[field]
    _write_json(path, payload)
    return path


def load_comment(bvid: str, data_dir: Path | None = None) -> dict[str, Any]:
    path = review_dir(data_dir) / f"{bvid}.json"
    if not path.is_file():
        raise FileNotFoundError(f"没有该视频的审核文件: {path}")
    return _load(path)


def record_review_check(
    bvid: str,
    *,
    sources: list[str],
    result: str,
    detail: str = "",
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """Record a bounded source check without changing the pending state."""
    item = load_comment(bvid, data_dir)
    if item.get("status") != "pending":
        raise RuntimeError(f"{bvid} 当前状态 {item.get('status')} 不允许记录待审核检查")
    checked_sources = list(
        dict.fromkeys(
            str(source).strip() for source in sources if str(source).strip()
        )
    )
    clean_result = str(result).strip()
    if not checked_sources or not clean_result:
        raise ValueError("审核检查至少需要一个来源和一个结果")
    now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    check = {
        "checked_at": now,
        "sources": checked_sources,
        "result": clean_result,
        "detail": str(detail).strip(),
    }
    history = [entry for entry in item.get("review_checks") or [] if isinstance(entry, dict)]
    item["review_checks"] = [*history, check][-50:]
    item["last_review_check"] = check
    item["updated_at"] = now
    _write_json(review_dir(data_dir) / f"{bvid}.json", item)
    return item

def _count_song_lines(messages: list[str]) -> int:
    return sum(
        1
        for message in messages
        for line in str(message).splitlines()
        if line.strip() and clean.extract_first_timestamp_info(line).get("seconds") is not None
    )


def notify_apply_failure(
    bvid: str,
    reason: str,
    data_dir: Path | None = None,
) -> tuple[bool, str]:
    """为 apply 异常生成并发送详细失败报告；通知失败不覆盖原始异常。"""
    try:
        item = load_comment(bvid, data_dir=data_dir)
    except Exception as load_err:  # noqa: BLE001
        item = {"bvid": bvid, "title": "", "collection": ""}
        reason = f"{reason}；读取审核文件失败: {load_err}"

    failures = [str(x) for x in item.get("failures") or [] if str(x).strip()]
    if reason not in failures:
        failures.append(reason)
    approved = [str(x) for x in item.get("approved_messages") or []]
    try:
        segments = int(item.get("segments") or 0)
    except (TypeError, ValueError):
        segments = 0
    status = str(item.get("status") or "failed")
    brief = notify.build_failure_brief(
        bvid=bvid,
        reason=reason,
        title=str(item.get("title") or ""),
        collection=str(item.get("collection") or ""),
        yt_link=f"https://youtu.be/{item.get('yt_id', '')}" if item.get("yt_id") else "",
        channel=notify.channel_label(item.get("desc_profile", "")),
        source_text=str(item.get("source_text") or ""),
        source_lines=str(item.get("source_lines") or ""),
        draft_messages=item.get("draft_messages", []),
        approved_messages=approved,
        note=str(item.get("note") or ""),
        verification=item.get("verification"),
        rpids=item.get("rpids") or [],
        segments=segments,
        failures=failures,
        status=status,
        commit=notify.git_summary(),
        files=[
            "yt_comment_automation/review.py",
            "yt_comment_automation/review_cli.py",
            "yt_comment_automation/bili_comment.py",
            f"data/codex_review/{bvid}.json",
        ],
        tests=[
            f"review_cli apply --bvid {bvid} → exception: {reason}",
            f"status={status}",
        ],
    )
    try:
        return notify.send_feishu_message(brief)
    except Exception as notify_err:  # noqa: BLE001
        return False, f"失败报告发送异常: {notify_err}"


def list_comments(data_dir: Path | None = None, status: str | None = None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for path in sorted(review_dir(data_dir).glob("*.json")):
        try:
            item = _load(path)
        except (OSError, ValueError):
            continue
        if status is None or item.get("status") == status:
            if status == "pending" and not config.in_codex_scope(
                str(item.get("bvid") or ""),
                part_date=str(item.get("part_date") or ""),
                queued_at=str(item.get("queued_at") or ""),
            ):
                continue
            out.append(item)
    return out


def deleted_bvids(data_dir: Path | None = None) -> set[str]:
    return {
        str(item.get("bvid") or "")
        for item in list_comments(data_dir=data_dir, status="deleted")
        if str(item.get("bvid") or "")
    }


def approve_comment(
    bvid: str,
    messages: list[str],
    data_dir: Path | None = None,
    reviewer: str = "codex",
    note: str = "",
    *,
    normalize_aliases: bool = True,
) -> dict[str, Any]:
    """保存已授权评论内容；自动归档分支仅保留原始文字，不做别名重写。"""
    cleaned = [clean.normalize_approved_song_title_aliases(m.strip()) if normalize_aliases else m.strip()
               for m in messages if m and m.strip()]
    if not cleaned:
        raise ValueError("审核通过的评论内容为空")
    item = load_comment(bvid, data_dir)
    if item.get("status") == "deleted":
        raise RuntimeError(f"{bvid} 已按用户要求删除，deleted 是终态，禁止重新审核发布")
    if item.get("status") in {"applied", "applied_unverified"}:
        raise RuntimeError(f"{bvid} 已经发布，不能重复审核")
    now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    item.update(
        {
            "status": "approved",
            "approved_messages": cleaned,
            "song_count": _count_song_lines(cleaned),
            "reviewer": reviewer,
            "note": note,
            "reviewed_at": now,
            "updated_at": now,
        }
    )
    _write_json(review_dir(data_dir) / f"{bvid}.json", item)
    return item


def reject_comment(
    bvid: str,
    reason: str,
    data_dir: Path | None = None,
    reviewer: str = "codex",
    user_approval: str = "",
) -> dict[str, Any]:
    """Close a candidate that must not be published, with an audited reason."""
    item = load_comment(bvid, data_dir)
    if item.get("status") in {"applied", "applied_unverified", "deleted"}:
        raise RuntimeError(f"{bvid} 已进入发布终态，禁止改为 rejected")
    reason = reason.strip()
    if not reason:
        raise ValueError("rejected 必须提供具体原因")
    approval = user_approval.strip()
    if not approval:
        raise RuntimeError(
            f"{bvid} 未经用户明确同意，禁止标记为 rejected；未发布候选应保持 pending"
        )
    now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    item.update(
        {
            "status": "rejected",
            "rejection_reason": reason,
            "user_approval": approval,
            "user_approved_at": now,
            "reviewer": reviewer,
            "reviewed_at": now,
            "updated_at": now,
        }
    )
    _write_json(review_dir(data_dir) / f"{bvid}.json", item)
    return item


def reopen_rejected(
    bvid: str,
    reason: str,
    data_dir: Path | None = None,
    reviewer: str = "codex",
) -> dict[str, Any]:
    """Reopen a rejection that was recorded without explicit user approval."""
    item = load_comment(bvid, data_dir)
    if item.get("status") != "rejected":
        raise RuntimeError(f"{bvid} 当前状态 {item.get('status')} 不是 rejected")
    if str(item.get("user_approval") or "").strip():
        raise RuntimeError(f"{bvid} 的拒绝记录包含用户明确同意，禁止自动恢复")
    reason = reason.strip()
    if not reason:
        raise ValueError("恢复拒绝项必须提供具体原因")
    now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    history = list(item.get("rejection_history") or [])
    history.append(
        {
            "rejection_reason": item.get("rejection_reason"),
            "reviewed_at": item.get("reviewed_at"),
            "reviewer": item.get("reviewer"),
        }
    )
    item.update(
        {
            "status": "pending",
            "reopen_reason": reason,
            "reopened_at": now,
            "reopened_by": reviewer,
            "rejection_history": history,
            "updated_at": now,
        }
    )
    item.pop("rejection_reason", None)
    item.pop("reviewed_at", None)
    _write_json(review_dir(data_dir) / f"{bvid}.json", item)
    return item


def mark_user_owned(
    bvid: str,
    reason: str,
    data_dir: Path | None = None,
    reviewer: str = "codex",
    user_approval: str = "",
) -> dict[str, Any]:
    """Remove an item from automated review because the user owns its handling."""
    item = load_comment(bvid, data_dir)
    if item.get("status") in {"applying", "applied", "applied_unverified", "deleted"}:
        raise RuntimeError(f"{bvid} 已进入发布/删除终态，不能标为人工接管")
    reason = reason.strip()
    if not reason:
        raise ValueError("人工接管必须提供原因")
    approval = user_approval.strip()
    if not approval:
        raise RuntimeError(
            f"{bvid} 未经用户明确同意，禁止标记为人工接管或忽略"
        )
    now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    item.update(
        {
            "status": "user_owned",
            "user_owned_reason": reason,
            "user_approval": approval,
            "user_approved_at": now,
            "reviewer": reviewer,
            "reviewed_at": now,
            "updated_at": now,
        }
    )
    item.pop("rejection_reason", None)
    _write_json(review_dir(data_dir) / f"{bvid}.json", item)
    return item


@contextlib.contextmanager
def _processed_write_lock(data_dir: Path):
    """跨进程独占锁：与 pipeline.save_processed 共用同一锁文件，串行化 processed.json 改写。"""
    data_dir.mkdir(parents=True, exist_ok=True)
    lock_path = data_dir / ".processed.lock"
    fh = open(lock_path, "w")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        finally:
            fh.close()


def _atomic_write_json(path: Path, payload: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _mark_processed(data_dir: Path, bvid: str) -> None:
    path = data_dir / "processed.json"
    with _processed_write_lock(data_dir):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            payload = {}
        posted = set(payload.get("posted") or [])
        posted.add(bvid)
        payload = {"updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "posted": sorted(posted)}
        _atomic_write_json(path, payload)


def _fetch_video_pages(bvid: str, cookies: dict[str, str]) -> list[dict[str, Any]]:
    """读取 B 站分 P 和时长；多条主评论发布前必须有可验证的批次依据。"""
    data = bili_comment._request_json(
        f"{bili_comment.VIEW_API}?bvid={bvid}",
        cookies,
        f"https://www.bilibili.com/video/{bvid}",
    )
    if data.get("code") != 0:
        raise RuntimeError(f"读取视频时长失败: {data.get('message')}")
    body = data.get("data") or {}
    pages = [
        {"page": p.get("page"), "duration": int(p.get("duration") or 0)}
        for p in (body.get("pages") or [])
        if isinstance(p, dict)
    ]
    if not pages and int(body.get("duration") or 0) > 0:
        pages = [{"page": 1, "duration": int(body["duration"])}]
    return pages


def _group_messages_by_pages(messages: list[str], pages: list[dict[str, Any]]) -> list[str]:
    """单 P 合并成一条；多 P 按页面时长边界切分，禁止按歌曲条数拆顶层评论。"""
    lines = [line.strip() for message in messages for line in str(message).splitlines() if line.strip()]
    if not lines:
        raise ValueError("待发布评论为空")
    if len(pages) <= 1:
        return [chr(10).join(lines)]

    if len(messages) == len(pages):
        first_lines = [str(message).splitlines()[0].strip() for message in messages if str(message).splitlines()]
        if all(re.fullmatch(r"P\d+", line or "") for line in first_lines):
            return [chr(10).join(str(message).splitlines()) for message in messages]

    durations = [max(0, int(page.get("duration") or 0)) for page in pages]
    if not durations or sum(durations) <= 0:
        raise RuntimeError("视频分 P 时长无效，拒绝猜测发布批次")
    bounds = [0]
    for duration in durations:
        bounds.append(bounds[-1] + duration)
    page_lines: list[list[str]] = [[] for _ in durations]
    for line in lines:
        timestamp = clean.extract_first_timestamp_info(line)
        seconds = timestamp.get("seconds")
        if seconds is None:
            raise RuntimeError(f"多 P 歌单缺少可解析时间戳，拒绝发布: {line}")
        page_index = len(durations) - 1
        for index in range(len(durations)):
            if bounds[index] <= int(seconds) < bounds[index + 1]:
                page_index = index
                break
        page_lines[page_index].append(line)
    grouped = []
    for index, group in enumerate(page_lines, 1):
        if group:
            grouped.append(f"P{index}{chr(10)}{chr(10).join(group)}")
    if not grouped:
        raise RuntimeError("按视频时长切分后没有可发布内容")
    return grouped


def _normalize_publish_batches(
    bvid: str, messages: list[str], cookies: dict[str, str]
) -> list[str]:
    cleaned = [str(message).strip() for message in messages if str(message).strip()]
    if len(cleaned) <= 1:
        return cleaned
    pages = _fetch_video_pages(bvid, cookies)
    if not pages:
        raise RuntimeError("无法读取视频分 P/时长，拒绝发布多条主评论")
    return _group_messages_by_pages(cleaned, pages)


def verify_own_comments(bvid: str, messages: list[str], cookies: dict[str, str]) -> tuple[bool, str]:
    """回读评论区，确认每个已审核主评论的第一段确实可见。"""
    try:
        own = bili_comment.find_own_comments(bvid, cookies)
        actual = [_normalize_comment_for_compare(cm.message) for cm in own]
        expected = []
        for message in messages:
            segments = bili_comment.split_message_by_lines(message)
            if segments:
                expected.append(segments[0])
        expected = [_normalize_comment_for_compare(text) for text in expected]
        missing = [text for text in expected if text not in actual]
        if missing:
            return False, f"回读缺失 {len(missing)}/{len(expected)} 条: {missing[0][:80]}"
        if len(own) != len(expected):
            return False, f"回读顶层评论数 {len(own)} != 预期 {len(expected)}"
        return True, f"回读通过 {len(expected)} 条顶层评论"
    except Exception as err:  # noqa: BLE001
        return False, f"评论区回读失败: {err}"


def _send_apply_feishu_notification(
    item: dict[str, Any], data_path: Path, brief: str
) -> dict[str, Any]:
    """Send the apply notice once and persist its result without retrying ambiguity."""
    attempted_at = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    item["feishu_notification"] = {"status": "sending", "attempted_at": attempted_at}
    try:
        _write_json(data_path, item)
    except Exception as err:  # noqa: BLE001
        item["feishu_notification"]["pre_send_receipt_error"] = str(err)[:300]

    try:
        sent, detail = notify.send_feishu_message(brief)
    except Exception as err:  # noqa: BLE001
        receipt = {
            "status": "unknown",
            "attempted_at": attempted_at,
            "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "detail": str(err)[:500],
        }
    else:
        receipt = {
            "status": "sent" if sent else "failed",
            "attempted_at": attempted_at,
            "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "detail": str(detail)[:500],
        }
    item["feishu_notification"] = receipt
    try:
        _write_json(data_path, item)
    except Exception as err:  # noqa: BLE001
        receipt["receipt_write_error"] = str(err)[:300]
    if item.get("status") == "applied":
        terminal_brief = notify.build_comment_success_terminal_brief(
            bvid=str(item.get("bvid") or ""),
            yt_link=(
                f"https://youtu.be/{item.get('yt_id', '')}"
                if item.get("yt_id")
                else ""
            ),
            approved_messages=item.get("approved_messages") or [],
            rpids=item.get("rpids") or [],
            channel=notify.channel_label(item.get("desc_profile", "")),
        )
        _send_terminal_success_feishu_notification(
            item, data_path, terminal_brief
        )
    return receipt


def _send_terminal_success_feishu_notification(
    item: dict[str, Any], data_path: Path, brief: str
) -> dict[str, Any]:
    """Send the verified success terminal separately and persist its receipt."""
    attempted_at = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    key = "terminal_success_feishu_notification"
    item[key] = {"status": "sending", "attempted_at": attempted_at}
    try:
        _write_json(data_path, item)
    except Exception as err:  # noqa: BLE001
        item[key]["pre_send_receipt_error"] = str(err)[:300]

    try:
        sent, detail = notify.send_terminal_success_message(brief)
    except Exception as err:  # noqa: BLE001
        terminal_receipt = {
            "status": "unknown",
            "attempted_at": attempted_at,
            "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "detail": str(err)[:500],
        }
    else:
        terminal_receipt = {
            "status": "sent" if sent else "failed",
            "attempted_at": attempted_at,
            "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "detail": str(detail)[:500],
        }
    item[key] = terminal_receipt
    try:
        _write_json(data_path, item)
    except Exception as err:  # noqa: BLE001
        terminal_receipt["receipt_write_error"] = str(err)[:300]
    return terminal_receipt


def _check_recorded_rpids(
    bvid: str, rpids: list[str], cookies: dict[str, str]
) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    for raw_rpid in rpids:
        rpid = str(raw_rpid or "").strip()
        if not rpid:
            continue
        try:
            checks.append(bili_comment.find_comment_by_rpid(bvid, rpid, cookies))
        except Exception as err:  # noqa: BLE001
            checks.append({"rpid": rpid, "exists": None, "error": str(err)})
    return checks


def _build_verification(
    bvid: str,
    verified: bool,
    detail: str,
    rpids: list[str],
    cookies: dict[str, str],
) -> dict[str, Any]:
    checks = [] if verified else _check_recorded_rpids(bvid, rpids, cookies)
    if checks:
        parts = []
        for check in checks:
            rpid = check.get("rpid", "")
            if check.get("exists"):
                parts.append(f"{rpid}=存在")
            elif check.get("code") is not None:
                parts.append(f"{rpid}=code {check.get('code')} {check.get('message', '')}")
            else:
                parts.append(f"{rpid}={check.get('error', '查询失败')}")
        detail = f"{detail}；记录 rpid 查询: " + ", ".join(parts)

    payload: dict[str, Any] = {
        "ok": verified,
        "detail": detail,
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    if not verified:
        if checks and all(check.get("exists") is False and check.get("code") == 12006 for check in checks):
            failure_kind = "recorded_rpid_missing"
        elif any(check.get("exists") for check in checks):
            failure_kind = "recorded_rpid_not_in_readback"
        elif checks:
            failure_kind = "rpid_lookup_error"
        else:
            failure_kind = "readback_missing"
        payload["failure_kind"] = failure_kind
        payload["rpid_checks"] = checks
    return payload


def reverify_applied(bvid: str, data_dir: Path | None = None) -> dict[str, Any]:
    """只回读已发布评论，不再次发布；用于修复 applied_unverified。"""
    item = load_comment(bvid, data_dir)
    if item.get("status") not in {"applied", "applied_unverified"}:
        raise RuntimeError(f"{bvid} 当前状态 {item.get('status')} 不允许回读验收")
    messages = [str(m) for m in item.get("approved_messages") or [] if str(m).strip()]
    if not messages:
        raise RuntimeError(f"{bvid} 缺少已审核内容，无法回读验收")
    cookies = bili_comment.load_cookie_map()
    verified, detail = verify_own_comments(bvid, messages, cookies)
    now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    verification = _build_verification(bvid, verified, detail, item.get("rpids") or [], cookies)
    item.update(
        {
            "status": "applied" if verified else "applied_unverified",
            "verification": verification,
            "updated_at": now,
        }
    )
    _write_json(review_dir(data_dir) / f"{bvid}.json", item)
    return item


def recover_missing_comment(bvid: str, data_dir: Path | None = None) -> dict[str, Any]:
    """仅在接口确认账号自有评论不存在时，把已审核内容补发一次。"""
    item = load_comment(bvid, data_dir)
    if item.get("status") != "applied_unverified":
        raise RuntimeError(f"{bvid} 当前状态 {item.get('status')} 不允许补发缺失评论")
    messages = [str(m) for m in item.get("approved_messages") or [] if str(m).strip()]
    if not messages:
        raise RuntimeError(f"{bvid} 缺少已审核内容，无法补发")
    cookies = bili_comment.load_cookie_map()
    own = bili_comment.find_own_comments(bvid, cookies)
    if own:
        verified, detail = verify_own_comments(bvid, messages, cookies)
        now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        item.update(
            {
                "status": "applied" if verified else "applied_unverified",
                "verification": {"ok": verified, "detail": detail, "checked_at": now},
                "updated_at": now,
            }
        )
        _write_json(review_dir(data_dir) / f"{bvid}.json", item)
        return item

    if item.get("rpids"):
        now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        item.update(
            {
                "status": "applied_unverified",
                "error": "已有 rpid 但顶层回读为空，疑似 B 站隐藏或审核中；不重复发布",
                "verification": {
                    "ok": False,
                    "detail": "已有 rpid，顶层回读为空；拒绝重复发布",
                    "checked_at": now,
                },
                "updated_at": now,
            }
        )
        _write_json(review_dir(data_dir) / f"{bvid}.json", item)
        return item

    item["status"] = "approved"
    item["error"] = "原评论回读不存在，已确认后补发"
    item["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    _write_json(review_dir(data_dir) / f"{bvid}.json", item)
    return apply_comment(bvid, data_dir=data_dir)


def _strip_artist_suffix(message: str) -> str:
    lines = []
    for line in str(message).splitlines():
        left, sep, _artist = line.rpartition(" - ")
        lines.append(left if sep else line)
    return "\n".join(lines)


def reapprove_rejected(
    bvid: str,
    messages: list[str],
    data_dir: Path | None = None,
    reviewer: str = "codex",
    note: str = "",
) -> dict[str, Any]:
    """One-shot repost after a top-level-invisible comment is treated as rejected."""
    item = load_comment(bvid, data_dir)
    if item.get("status") != "applied_unverified":
        raise RuntimeError(f"{bvid} 当前状态 {item.get('status')} 不允许按驳回重发")
    verification = item.get("verification") or {}
    if verification.get("failure_kind") != "recorded_rpid_not_in_readback":
        raise RuntimeError(f"{bvid} 不是已有 rpid 但顶层不可见的驳回状态")
    if item.get("rejected_reapproved"):
        raise RuntimeError(f"{bvid} 已执行过驳回修正重发，不重复执行")
    old_messages = [str(m) for m in item.get("approved_messages") or [] if str(m).strip()]
    corrected = [str(m).strip() for m in messages if str(m).strip()]
    if not corrected or corrected == old_messages:
        raise RuntimeError(f"{bvid} 缺少与原发布内容不同的修正文案")

    rejected = list(
        dict.fromkeys(
            [str(x) for x in item.get("rejected_rpids") or [] if x]
            + [str(x) for x in item.get("rpids") or [] if x]
        )
    )
    previous = list(
        dict.fromkeys(
            [str(x) for x in item.get("previous_rpids") or [] if x]
            + rejected
        )
    )
    now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    item.pop("verification", None)
    item.update(
        {
            "status": "approved",
            "approved_messages": corrected,
            "song_count": _count_song_lines(corrected),
            "reviewer": reviewer,
            "note": note or "顶层不可见按驳回处理，移除敏感关键词后重发",
            "reviewed_at": now,
            "updated_at": now,
            "rpids": [],
            "previous_rpids": previous,
            "rejected_rpids": rejected,
            "rejected_reapproved": True,
            "rejection_reason": "top_level_invisible_treated_as_rejected",
        }
    )
    _write_json(review_dir(data_dir) / f"{bvid}.json", item)
    return apply_comment(bvid, data_dir=data_dir)


def retry_with_artist(bvid: str, data_dir: Path | None = None) -> dict[str, Any]:
    """对带歌手原文做一次独立重试；已有历史 rpid 会保留审计。"""
    item = load_comment(bvid, data_dir)
    if item.get("status") != "applied_unverified":
        raise RuntimeError(f"{bvid} 当前状态 {item.get('status')} 不允许带歌手重试")
    if not item.get("rpids"):
        raise RuntimeError(f"{bvid} 没有历史 rpid，不能执行带歌手重试")
    if item.get("artist_retried"):
        raise RuntimeError(f"{bvid} 已执行过带歌手重试，不重复尝试")
    messages = [str(m) for m in item.get("approved_messages") or [] if str(m).strip()]
    if not messages:
        raise RuntimeError(f"{bvid} 缺少已审核内容")
    item.update(
        {
            "status": "approved",
            "approved_messages": messages,
            "previous_rpids": list(item.get("rpids") or []),
            "artist_retried": True,
            "retry_reason": "带 cookie 自有评论回读为空，按未发出处理，带歌手原文重试一次",
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }
    )
    _write_json(review_dir(data_dir) / f"{bvid}.json", item)
    return apply_comment(bvid, data_dir=data_dir)


def retry_without_artist(bvid: str, data_dir: Path | None = None) -> dict[str, Any]:
    """对已发布但被隐藏的单条歌单做一次去歌手变体重试。"""
    item = load_comment(bvid, data_dir)
    if item.get("status") != "applied_unverified":
        raise RuntimeError(f"{bvid} 当前状态 {item.get('status')} 不允许去歌手重试")
    if not item.get("rpids"):
        raise RuntimeError(f"{bvid} 没有历史 rpid，不能执行去歌手重试")
    if item.get("without_artist_retried"):
        raise RuntimeError(f"{bvid} 已执行过去歌手重试，不重复尝试")
    messages = [str(m) for m in item.get("approved_messages") or [] if str(m).strip()]
    stripped = [_strip_artist_suffix(message) for message in messages]
    if not stripped or stripped == messages:
        raise RuntimeError(f"{bvid} 没有可去除的歌手后缀")

    item.update(
        {
            "status": "approved",
            "approved_messages": stripped,
            "song_count": _count_song_lines(stripped),
            "previous_rpids": list(item.get("rpids") or []),
            "without_artist_retried": True,
            "retry_reason": "关键词过滤疑似命中，去歌手后重试一次",
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }
    )
    _write_json(review_dir(data_dir) / f"{bvid}.json", item)
    return apply_comment(bvid, data_dir=data_dir)


def _delete_applied_comment_only(bvid: str, data_dir: Path | None = None) -> dict[str, Any]:
    """Delete the recorded comment only; never republish after deletion."""
    item = load_comment(bvid, data_dir)
    if item.get("status") not in {"applied", "applied_unverified"}:
        raise RuntimeError(f"{bvid} 当前状态 {item.get('status')} 不允许删除")
    rpids = list(dict.fromkeys(str(x) for x in item.get("rpids") or [] if str(x).strip()))
    if not rpids:
        raise RuntimeError("没有可删除的 rpid")

    cookies = bili_comment.load_cookie_map()
    owner_mid = str(config.owner_mid()).strip()
    if not str(cookies.get("bili_jct") or "").strip():
        raise RuntimeError("cookie 缺少 bili_jct，拒绝删除")
    if str(cookies.get("DedeUserID") or "").strip() != owner_mid:
        raise RuntimeError("cookie DedeUserID 与 OWNER_MID 不一致，拒绝删除")
    aid = bili_comment.get_aid(bvid, cookies)
    if not isinstance(aid, int) or aid <= 0:
        raise RuntimeError(f"非法视频 aid，拒绝删除: {aid!r}")
    own_ids = {
        str(cm.rpid)
        for cm in bili_comment.list_comments(bvid, cookies, max_pages=5)
        if str(cm.mid) == owner_mid
    }
    segments = bili_comment.split_message_by_lines(str((item.get("approved_messages") or [""])[0]))
    expected = _normalize_comment_for_compare(segments[0]) if segments else ""
    if not expected:
        raise RuntimeError("缺少已审核内容，无法确认删除目标")

    for rpid in rpids:
        if not re.fullmatch(r"[1-9][0-9]*", rpid) or rpid not in own_ids:
            raise RuntimeError(f"目标 rpid={rpid} 不属于本账号，拒绝删除")
        check = bili_comment.find_comment_by_rpid(bvid, rpid, cookies)
        if not check.get("exists") or str(check.get("mid") or "") != owner_mid:
            raise RuntimeError(f"目标 rpid={rpid} 归属回读失败，拒绝删除")
        if _normalize_comment_for_compare(str(check.get("message") or "")) != expected:
            raise RuntimeError(f"目标 rpid={rpid} 内容与审核记录不一致，拒绝删除")

    deleted: list[str] = []
    results: list[dict[str, Any]] = []
    failures: list[str] = []
    for rpid in rpids:
        response = bili_comment.delete_comment(bvid, rpid, cookies)
        results.append({"rpid": rpid, "response": response})
        if response.get("code") != 0:
            failures.append(f"{rpid}: code={response.get('code')} msg={response.get('message')}")
            continue
        if bili_comment.find_comment_by_rpid(bvid, rpid, cookies).get("exists"):
            failures.append(f"{rpid}: 删除后仍可回读")
        else:
            deleted.append(rpid)

    now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    if failures:
        item.update({
            "status": "applied_unverified",
            "rpids": [rpid for rpid in rpids if rpid not in deleted],
            "deleted_rpids": deleted,
            "cleanup_failures": failures,
            "delete_results": results,
            "updated_at": now,
        })
        _write_json(review_dir(data_dir) / f"{bvid}.json", item)
        raise RuntimeError("删除失败: " + "; ".join(failures))

    item.update({
        "status": "deleted",
        "rpids": [],
        "previous_rpids": rpids,
        "deleted_rpids": deleted,
        "cleanup_failures": [],
        "delete_results": results,
        "verification": {
            "ok": True,
            "detail": "删除后回读确认目标不存在",
            "checked_at": now,
        },
        "cleanup_note": "按用户要求删除，未重发",
        "updated_at": now,
    })
    _write_json(review_dir(data_dir) / f"{bvid}.json", item)
    return item


def _prepare_replacement(
    bvid: str, item: dict[str, Any], messages: list[str], rpids: list[str]
) -> tuple[dict[str, str], dict[str, str]]:
    """Read-only preflight for explicit delete-and-republish, never for delete-only."""
    if item.get("replacement_delete_uncertain") or item.get("replacement_requires_reconcile"):
        raise RuntimeError(f"{bvid} 先前删除状态不确定或替换待核对，必须核对回执，不得自动重试")
    if not rpids or any(not re.fullmatch(r"[1-9][0-9]*", rpid) for rpid in rpids):
        raise RuntimeError(f"{bvid} 缺少可确认的顶层删除目标")
    old = [str(m) for m in item.get("approved_messages") or [] if str(m).strip()]
    if not old or not messages:
        raise RuntimeError(f"{bvid} 缺少已审核内容或修正文案")
    cookies = bili_comment.load_cookie_map()
    owner = str(config.owner_mid()).strip()
    if not owner or str(cookies.get("DedeUserID") or "").strip() != owner or not str(cookies.get("bili_jct") or "").strip():
        raise RuntimeError(f"{bvid} 删除账号校验失败，保留原样")
    normalized = _normalize_publish_batches(bvid, messages, cookies)
    if not normalized or not _count_song_lines(normalized):
        raise RuntimeError(f"{bvid} 规范化后缺少可发布歌曲，保留原样")
    if [_normalize_comment_for_compare(m) for m in normalized] == [_normalize_comment_for_compare(m) for m in old]:
        raise RuntimeError(f"{bvid} 规范化后与原发布内容相同，拒绝重发")
    if any(not bili_comment.split_message_by_lines(m) or any(len(seg) > bili_comment.COMMENT_LENGTH_LIMIT for seg in bili_comment.split_message_by_lines(m)) for m in normalized):
        raise RuntimeError(f"{bvid} 规范化后评论分段无效，保留原样")
    expected = {
        _normalize_comment_for_compare(segments[0])
        for m in old if (segments := bili_comment.split_message_by_lines(m))
    }
    if not expected or "" in expected:
        raise RuntimeError(f"{bvid} 缺少可核验的旧评论内容")
    actual: dict[str, str] = {}
    for rpid in rpids:
        check = bili_comment.find_comment_by_rpid(bvid, rpid, cookies)
        text = _normalize_comment_for_compare(str(check.get("message") or ""))
        if not check.get("exists") or check.get("code") != 0 or str(check.get("mid") or "") != owner or text not in expected:
            raise RuntimeError(f"{bvid} 目标 rpid={rpid} 归属或内容不一致，保留原样")
        actual[rpid] = text
    if set(actual.values()) != expected:
        raise RuntimeError(f"{bvid} 已审核主评论未全部匹配，保留原样")
    bili_comment.ensure_exact_own_comments_for_replacement(bvid, cookies, set(rpids))
    return cookies, actual


def _delete_replacement_targets(
    bvid: str, item: dict[str, Any], messages: list[str], rpids: list[str], data_dir: Path | None
) -> list[str]:
    """Only explicit replacement: persist uncertainty before any delete and fail closed."""
    cookies, expected = _prepare_replacement(bvid, item, messages, rpids)
    data_path = review_dir(data_dir) / f"{bvid}.json"
    deleted: list[str] = []
    results: list[dict[str, Any]] = []
    failures: list[str] = []
    history = [str(x) for x in item.get("deleted_rpids") or [] if str(x).strip()]

    def save(uncertain: bool) -> None:
        item.update({
            "status": "applied_unverified" if uncertain else "deleted",
            "rpids": [rpid for rpid in rpids if rpid not in deleted],
            "deleted_rpids": list(dict.fromkeys(history + deleted)),
            "cleanup_failures": failures.copy(), "delete_results": results.copy(),
            "replacement_delete_uncertain": uncertain,
            "replacement_delete_verified": not uncertain,
            "verification": {
                "ok": False,
                "detail": "替换期间旧发布验收失效；删除状态待核对" if uncertain else "旧评论删除已确认，新评论尚未发布",
                "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            },
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        })
        _write_json(data_path, item)

    item.update({
        "replacement_requires_reconcile": True,
        "replacement_old_messages": list(item.get("approved_messages") or []),
        "replacement_requested_messages": list(messages),
        "replacement_publish_state": "deleting",
        "replacement_post_attempted": False,
        "replacement_post_receipts": [],
    })
    save(True)  # process loss during deletion is not an invitation to retry
    for rpid in rpids:
        receipt: dict[str, Any] = {"rpid": rpid}
        results.append(receipt)
        try:
            if deleted:
                # Re-check remaining exact targets if a prior delete changed the list.
                bili_comment.ensure_exact_own_comments_for_replacement(bvid, cookies, set(rpids) - set(deleted))
                check = bili_comment.find_comment_by_rpid(bvid, rpid, cookies)
                if not check.get("exists") or check.get("code") != 0 or str(check.get("mid") or "") != str(config.owner_mid()) or _normalize_comment_for_compare(str(check.get("message") or "")) != expected[rpid]:
                    raise RuntimeError("剩余目标归属或内容发生变化")
            response = bili_comment.delete_comment(bvid, rpid, cookies)
            receipt["response"] = response
            if response.get("code") != 0:
                raise RuntimeError(f"删除接口 code={response.get('code')}")
            check = bili_comment.find_comment_by_rpid(bvid, rpid, cookies)
            receipt["post_delete"] = {"exists": check.get("exists"), "code": check.get("code")}
            if check.get("exists") is not False or check.get("code") != 12006:
                raise RuntimeError("删除后未得到明确不存在回执(code=12006)")
            deleted.append(rpid)
            save(True)
        except Exception as err:  # noqa: BLE001
            failures.append(f"{rpid}: {err}")
            save(True)
            raise RuntimeError("替换删除结果待核对，拒绝重发: " + "; ".join(failures)) from err
    item["replacement_publish_state"] = "pending"
    save(False)
    return deleted


def _apply_confirmed_replacement(bvid: str, data_dir: Path | None) -> dict[str, Any]:
    """One explicit post attempt after deletion; failures require reconciliation."""
    data_path = review_dir(data_dir) / f"{bvid}.json"
    try:
        result = apply_comment(bvid, data_dir=data_dir, _replacement_attempt=True)
    except Exception as err:  # noqa: BLE001
        result = load_comment(bvid, data_dir)
        result.update({
            "status": "applied_unverified",
            "replacement_requires_reconcile": True,
            "replacement_publish_state": "post_attempted_unverified" if result.get("replacement_post_attempted") else "blocked_before_post",
            "replacement_publish_failure": str(err),
            "verification": {"ok": False, "detail": str(err), "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")},
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        })
        _write_json(data_path, result)
        raise
    verified = result.get("status") == "applied" and (result.get("verification") or {}).get("ok") is True
    result.update({
        "replacement_requires_reconcile": not verified,
        "replacement_publish_state": "verified" if verified else "post_attempted_unverified",
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    })
    if not verified:
        result["status"] = "applied_unverified"
        result["replacement_publish_failure"] = str((result.get("verification") or {}).get("detail") or "新评论尚未验收")
    _write_json(data_path, result)
    return result


def cleanup_duplicates_and_retry_without_artist(
    bvid: str, data_dir: Path | None = None, delete_only: bool = False
) -> dict[str, Any]:
    """删除已知重复评论后，只保留一条去歌手版本。"""
    item = load_comment(bvid, data_dir)
    if delete_only:
        return _delete_applied_comment_only(bvid, data_dir=data_dir)
    if (
        item.get("status") == "applied_unverified"
        and item.get("rejected_reapproved")
        and item.get("rejected_rpids")
        and item.get("rpids")
    ):
        return _cleanup_rejected_duplicate(bvid, data_dir=data_dir)
    if item.get("status") != "applied_unverified":
        raise RuntimeError(f"{bvid} 当前状态 {item.get('status')} 不允许清理后重试")
    rpids = list(dict.fromkeys([str(x) for x in (item.get("rpids") or []) + (item.get("previous_rpids") or []) if x]))
    if not rpids:
        raise RuntimeError(f"{bvid} 没有可清理的 rpid")
    messages = [str(m) for m in item.get("approved_messages") or [] if str(m).strip()]
    stripped = [_strip_artist_suffix(message) for message in messages]
    if not stripped or stripped == messages:
        raise RuntimeError(f"{bvid} 没有可去除的歌手后缀")
    deleted = _delete_replacement_targets(bvid, item, stripped, rpids, data_dir)
    item.update(
        {
            "status": "approved",
            "approved_messages": stripped,
            "song_count": _count_song_lines(stripped),
            "rpids": [],
            "previous_rpids": rpids,
            "deleted_rpids": list(dict.fromkeys([str(x) for x in item.get("deleted_rpids") or []] + deleted)),
            "cleanup_failures": [],
            "without_artist_retried": True,
            "retry_reason": "清理带歌手重复评论后，发布一条不带歌手版本",
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }
    )
    _write_json(review_dir(data_dir) / f"{bvid}.json", item)
    return _apply_confirmed_replacement(bvid, data_dir)


def republish_corrected(
    bvid: str,
    messages: list[str],
    data_dir: Path | None = None,
    reviewer: str = "codex",
    note: str = "",
) -> dict[str, Any]:
    """修正已发布文案：先按完整归属门禁删除旧评论，再用修正文案重发一条。

    与 cleanup-retry-without-artist 的区别：那条路径只接受「去歌手」这一种修正，
    且要求 applied_unverified；本路径用于内容本身写错（如时间戳格式选错）时，
    用重新拟定的文案替换已发布评论。删除前须预检规范化、完整顶层列表、
    账号及目标内容；删除结果不确定则保留回执，禁止重发。
    """
    if reviewer in {"archive-auto", "archive-auto-correction"}:
        raise RuntimeError("自动归档不得删除或替换已有评论")
    item = load_comment(bvid, data_dir)
    if item.get("status") not in {"applied", "applied_unverified"}:
        raise RuntimeError(f"{bvid} 当前状态 {item.get('status')} 不允许修正重发")
    old_messages = [str(m) for m in item.get("approved_messages") or [] if str(m).strip()]
    corrected = [str(m).strip() for m in messages if str(m).strip()]
    if not corrected:
        raise RuntimeError(f"{bvid} 缺少修正文案")
    if corrected == old_messages:
        raise RuntimeError(f"{bvid} 修正文案与原发布内容相同，拒绝重发")

    rpids = list(dict.fromkeys(str(x) for x in item.get("rpids") or [] if str(x).strip()))
    deleted = _delete_replacement_targets(bvid, item, corrected, rpids, data_dir)
    item = load_comment(bvid, data_dir)
    now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    item.pop("verification", None)
    item.pop("existing_rpid", None)
    item["upgrade_mode"] = False
    correction_count = int(item.get("correction_count") or 0) + 1
    previous_history = list(dict.fromkeys(
        [str(x) for x in item.get("previous_rpids") or [] if str(x).strip()] + deleted
    ))
    deleted_history = list(dict.fromkeys(
        [str(x) for x in item.get("deleted_rpids") or [] if str(x).strip()] + deleted
    ))
    item.update(
        {
            "status": "approved",
            "approved_messages": corrected,
            "song_count": _count_song_lines(corrected),
            "reviewer": reviewer,
            "note": note or "修正已发布文案后重发（先按门禁删除旧评论）",
            "reviewed_at": now,
            "updated_at": now,
            "rpids": [],
            "previous_rpids": previous_history,
            "deleted_rpids": deleted_history,
            "corrected_republish": True,
            "correction_count": correction_count,
            "correction_reason": "published_content_corrected",
        }
    )
    _write_json(review_dir(data_dir) / f"{bvid}.json", item)
    return _apply_confirmed_replacement(bvid, data_dir)


def apply_comment(
    bvid: str,
    data_dir: Path | None = None,
    dry_run: bool = False,
    *, _replacement_attempt: bool = False,
) -> dict[str, Any]:
    """把已审核歌单交给 WDC 的 B 站接口发布，回读评论区并记录结果。"""
    item = load_comment(bvid, data_dir)
    if item.get("replacement_requires_reconcile") and not _replacement_attempt:
        raise RuntimeError(f"{bvid} 先前删除状态不确定或替换待核对，必须核对回执，不得自动重试")
    if _replacement_attempt and not (item.get("replacement_requires_reconcile") and item.get("replacement_delete_verified") and item.get("replacement_publish_state") == "pending"):
        raise RuntimeError(f"{bvid} 未完成本次替换删除验收，拒绝重发")
    messages = [str(m) for m in item.get("approved_messages") or [] if str(m).strip()]
    if item.get("status") != "approved" or not messages:
        raise RuntimeError(f"{bvid} 尚未通过审核或没有已审核内容")
    if item.get("upgrade_mode") or item.get("existing_rpid"):
        raise RuntimeError(f"{bvid} 已有评论，保留原样；旧的升级草稿不可发布")
    if item.get("replacement_delete_uncertain"):
        raise RuntimeError(f"{bvid} 先前删除状态不确定，必须核对回执，不得自动重试")
    if dry_run:
        return {"bvid": bvid, "status": "dry_run", "messages": messages}

    data_path = review_dir(data_dir) / f"{bvid}.json"
    cookies = bili_comment.load_cookie_map()
    try:
        messages = _normalize_publish_batches(bvid, messages, cookies)
    except Exception as err:  # noqa: BLE001
        error = f"发布批次校验失败: {err}"
        item.update({"status": "approved", "error": error, "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")})
        _write_json(data_path, item)
        raise RuntimeError(error) from err
    try:
        bili_comment.ensure_no_own_comment_for_publish(bvid, cookies)
    except Exception as err:  # noqa: BLE001
        error = f"发布前评论保留门禁: {err}"
        item.update({"status": "approved", "error": error, "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")})
        _write_json(data_path, item)
        raise RuntimeError(error) from err
    item["approved_messages"] = messages
    item["song_count"] = _count_song_lines(messages)
    item["status"] = "applying"
    if _replacement_attempt:
        item["replacement_post_attempted"] = True
        item["replacement_publish_state"] = "post_attempted_unverified"
    item["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    _write_json(data_path, item)

    rpids: list[str] = []
    failures: list[str] = []
    segments = 0
    for idx, message in enumerate(messages, 1):
        responses = bili_comment.post_comment_with_replies(bvid, message, cookies)
        if _replacement_attempt:
            item["replacement_post_receipts"].append({"part": idx, "responses": [
                {"code": r.get("code"), "rpid": str((r.get("data") or {}).get("rpid") or "")}
                for r in responses or [] if isinstance(r, dict)
            ]})
            _write_json(data_path, item)
        if not responses:
            failures.append(f"P{idx}:无响应")
            continue
        main = responses[0]
        if main.get("code") != 0:
            failures.append(f"P{idx}:code={main.get('code')} msg={main.get('message')}")
            continue
        rpids.extend(str(r.get("data", {}).get("rpid", "")) for r in responses if r.get("data"))
        segments += len(responses)
        bad = next((r for r in responses[1:] if r.get("code") != 0), None)
        if bad:
            failures.append(f"P{idx}楼中楼:code={bad.get('code')}")

    if not rpids:
        error = "评论发布失败: " + ("; ".join(failures) or "无响应")
        item.update({"status": "approved", "error": error, "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")})
        _write_json(data_path, item)
        raise RuntimeError(error)

    verified, verify_detail = verify_own_comments(bvid, messages, cookies)
    verification = _build_verification(bvid, verified, verify_detail, rpids, cookies)
    item.update(
        {
            "status": "applied" if verified else "applied_unverified",
            "rpids": rpids,
            "segments": segments,
            "failures": failures,
            "verification": verification,
            "applied_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }
    )
    item.pop("error", None)
    _write_json(data_path, item)
    _mark_processed(Path(data_dir or config.data_dir()), bvid)
    stored_verify_detail = str((item.get("verification") or {}).get("detail") or verify_detail)

    try:
        commit = notify.git_summary()
        if verified:
            brief = notify.build_success_brief(
                files=[
                    "yt_comment_automation/review.py",
                    "yt_comment_automation/bili_comment.py",
                    f"data/review/{bvid}.json",
                ],
                tests=[
                    f"review_cli apply --bvid {bvid} → status={item.get('status', '')}",
                    f"verification → {verify_detail}",
                ],
                bvid=bvid,
                yt_link=f"https://youtu.be/{item.get('yt_id', '')}" if item.get("yt_id") else "",
                posted_at=notify.beijing_now(),
                song_count=int(item.get("song_count") or 0),
                profile=item.get("desc_profile", ""),
                source_lines=item.get("source_lines", ""),
                final_message="\n---\n".join(messages),
                source_text=item.get("source_text", ""),
                draft_messages=item.get("draft_messages", []),
                approved_messages=messages,
                note=item.get("note", ""),
                verification=item.get("verification"),
                rpids=rpids,
                segments=segments,
                failures=failures,
                status=item.get("status", ""),
                commit=commit,
                title=item.get("title", ""),
                collection=item.get("collection", ""),
                channel=notify.channel_label(item.get("desc_profile", "")),
            )
        else:
            brief = notify.build_failure_brief(
                bvid=bvid,
                reason=f"评论已发布但回读验收失败：{stored_verify_detail}",
                title=item.get("title", ""),
                collection=item.get("collection", ""),
                channel=notify.channel_label(item.get("desc_profile", "")),
                files=[
                    "yt_comment_automation/review.py",
                    "yt_comment_automation/bili_comment.py",
                    f"data/review/{bvid}.json",
                ],
                tests=[
                    f"review_cli apply --bvid {bvid} → status={item.get('status', '')}",
                    f"verification → {stored_verify_detail}",
                ],
                yt_link=f"https://youtu.be/{item.get('yt_id', '')}" if item.get("yt_id") else "",
                source_text=item.get("source_text", ""),
                source_lines=item.get("source_lines", ""),
                draft_messages=item.get("draft_messages", []),
                approved_messages=messages,
                note=item.get("note", ""),
                verification=item.get("verification"),
                rpids=rpids,
                segments=segments,
                failures=failures,
                status=item.get("status", ""),
                commit=commit,
            )
        _send_apply_feishu_notification(item, data_path, brief)
    except Exception as err:  # noqa: BLE001
        item["feishu_notification"] = {
            "status": "not_attempted",
            "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "detail": str(err)[:500],
        }
        try:
            _write_json(data_path, item)
        except Exception:  # noqa: BLE001
            pass
    return item
def _normalize_comment_for_compare(text: str) -> str:
    """Normalize Bilibili render changes before exact comparison."""
    normalized = html.unescape(text or "").replace("\r\n", "\n").replace("\r", "\n")
    return normalized.translate(
        str.maketrans(
            {
                "【": "[",
                "】": "]",
                "［": "[",
                "］": "]",
            }
        )
    ).strip()


def _cleanup_rejected_duplicate(
    bvid: str,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    item = load_comment(bvid, data_dir)
    if item.get("status") != "applied_unverified" or not item.get("rejected_reapproved"):
        raise RuntimeError(f"{bvid} 不是已完成一次驳回重发的状态，拒绝清理")
    old_rpids = [str(x) for x in item.get("rejected_rpids") or [] if str(x).strip()]
    new_rpids = [str(x) for x in item.get("rpids") or [] if str(x).strip()]
    if len(old_rpids) != 1 or len(new_rpids) != 1 or old_rpids[0] == new_rpids[0]:
        raise RuntimeError(f"{bvid} 缺少唯一旧/新 rpid 对，拒绝清理")
    cookies = bili_comment.load_cookie_map()
    owner_mid = str(config.owner_mid()).strip()
    if not str(cookies.get("bili_jct") or "").strip():
        raise RuntimeError("cookie 缺少 bili_jct，拒绝删除")
    if str(cookies.get("DedeUserID") or "").strip() != owner_mid:
        raise RuntimeError("cookie DedeUserID 与 OWNER_MID 不一致，拒绝删除")
    aid = bili_comment.get_aid(bvid, cookies)
    if not isinstance(aid, int) or aid <= 0:
        raise RuntimeError(f"非法视频 aid，拒绝删除: {aid!r}")
    own = bili_comment.list_comments(bvid, cookies, max_pages=5)
    own_ids = {str(cm.rpid) for cm in own if str(cm.mid) == owner_mid}
    if old_rpids[0] not in own_ids or new_rpids[0] not in own_ids:
        raise RuntimeError("旧/新 rpid 不同时属于本账号，拒绝删除")
    old_check = bili_comment.find_comment_by_rpid(bvid, old_rpids[0], cookies)
    new_check = bili_comment.find_comment_by_rpid(bvid, new_rpids[0], cookies)
    old_message = html.unescape(str(old_check.get("message") or ""))
    new_message = html.unescape(str(new_check.get("message") or ""))
    if not old_check.get("exists") or str(old_check.get("mid")) != owner_mid:
        raise RuntimeError("旧 rpid 归属回读失败，拒绝删除")
    if not new_check.get("exists") or str(new_check.get("mid")) != owner_mid:
        raise RuntimeError("新 rpid 归属回读失败，拒绝删除")
    if "鹿乃子のこ" not in old_message or "潘めぐみ, 藤田咲" not in new_message:
        raise RuntimeError("无法确认旧评论含角色名且新评论为修正版，拒绝删除")
    response = bili_comment.delete_comment(bvid, old_rpids[0], cookies)
    if response.get("code") != 0:
        raise RuntimeError(f"旧重复评论删除失败: {response}")
    item = reverify_applied(bvid, data_dir=data_dir)
    item.update(
        {
            "deleted_rpids": [old_rpids[0]],
            "cleanup_failures": [],
            "cleanup_note": "已删除带角色名旧评论，保留修正版",
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }
    )
    _write_json(review_dir(data_dir) / f"{bvid}.json", item)
    return item


def mark_raw_fetch_invalid(
    bvid: str,
    reason: str,
    data_dir: Path | None = None,
    started_at: str = "",
    finished_at: str = "",
) -> dict[str, Any]:
    """将未发布候选标记为本次强制抓取无效，禁止进入审核或发布。"""
    item = load_comment(bvid, data_dir)
    status = str(item.get("status") or "")
    if status not in {"pending", "failed"}:
        raise RuntimeError(f"{bvid} 当前状态 {status} 不允许标记 raw_fetch_invalid")
    failures = [str(x) for x in item.get("failures") or [] if str(x).strip()]
    if reason not in failures:
        failures.append(reason)
    now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    item.update(
        {
            "status": "pending",
            "result": "raw_fetch_invalid",
            "error": reason,
            "failures": failures,
            "raw_fetch": {
                "started_at": started_at,
                "finished_at": finished_at,
                "cache_used": False,
                "force": True,
            },
            "updated_at": now,
        }
    )
    _write_json(review_dir(data_dir) / f"{bvid}.json", item)
    return item


def reconcile_published_comment(
    bvid: str,
    rpid: str,
    data_dir: Path | None = None,
    reviewer: str = "codex",
    note: str = "",
) -> dict[str, Any]:
    """Restore a misclassified item from a live own-comment readback.

    This is audit repair, not publishing. It only accepts a positive rpid whose live
    Bilibili record belongs to OWNER_MID and contains timestamped song lines.
    """
    try:
        item = load_comment(bvid, data_dir)
    except FileNotFoundError:
        # A legacy or interrupted publish can exist in processed.json without a
        # review ledger file. Recreate the missing audit record from the live
        # owner-only readback instead of failing reconciliation.
        item = {"bvid": bvid}
    if item.get("status") in {"applying", "deleted"}:
        raise RuntimeError(f"{bvid} 当前状态 {item.get('status')} 不允许恢复为已发布")
    clean_rpid = str(rpid or "").strip()
    if not re.fullmatch(r"[1-9][0-9]*", clean_rpid):
        raise ValueError(f"非法 rpid，拒绝恢复: {rpid!r}")

    cookies = bili_comment.load_cookie_map()
    check = bili_comment.find_comment_by_rpid(bvid, clean_rpid, cookies)
    if not check.get("exists"):
        raise RuntimeError(
            f"B站回读不到 rpid={clean_rpid}: code={check.get('code')} {check.get('message')}"
        )
    owner_mid = str(config.owner_mid()).strip()
    live_mid = str(check.get("mid") or "").strip()
    if not owner_mid or live_mid != owner_mid:
        raise RuntimeError(
            f"rpid={clean_rpid} 归属 mid={live_mid or '缺失'} 与 OWNER_MID={owner_mid} 不一致"
        )

    message = html.unescape(str(check.get("message") or "")).strip()
    song_count = _count_song_lines([message])
    if song_count <= 0:
        raise RuntimeError(f"rpid={clean_rpid} 没有可解析的时间戳歌单行，拒绝恢复")

    now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    item.update(
        {
            "status": "applied",
            "approved_messages": [message],
            "song_count": song_count,
            "existing_rpid": clean_rpid,
            "rpids": [clean_rpid],
            "verification": {
                "ok": True,
                "detail": f"B站实时回读通过: rpid={clean_rpid}, mid={owner_mid}, {song_count} 首",
                "checked_at": now,
                "evidence": "live_rpid_ownership_and_content_readback",
            },
            "reviewer": reviewer,
            "note": note or "按 B 站真实回读恢复误判的已发布终态，未重发",
            "reconciled_at": now,
            "updated_at": now,
        }
    )
    item.pop("rejection_reason", None)
    item.pop("error", None)
    _write_json(review_dir(data_dir) / f"{bvid}.json", item)
    _mark_processed(Path(data_dir or config.data_dir()), bvid)
    return item
