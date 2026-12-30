"""Codex 审核队列的持久化、批准和执行测试。"""
import json
from pathlib import Path
from datetime import datetime, timedelta, timezone

import pytest

from yt_comment_automation import like_review, review, review_cli
from yt_comment_automation import pipeline


def test_like_review_merge_preserves_approval(tmp_path: Path):
    path = tmp_path / "like_review.json"
    like_review.merge_candidates(
        [{"oid": 1, "rpid": 10, "content": "hello"}, {"oid": 1, "rpid": 11, "content": "world"}],
        path,
    )
    like_review.approve(["10"], path, note="ok")
    like_review.merge_candidates([{"oid": 1, "rpid": 10, "content": "hello updated"}, {"oid": 1, "rpid": 12}], path)

    payload = like_review.load_review(path)
    by_rpid = {str(item["rpid"]): item for item in payload["candidates"]}
    assert by_rpid["10"]["status"] == "approved"
    assert by_rpid["10"]["content"] == "hello updated"
    assert by_rpid["11"]["status"] == "pending"
    assert by_rpid["12"]["status"] == "pending"


def test_like_review_requeues_unavailable_candidate_when_fresh_scan_sees_it(tmp_path: Path):
    path = tmp_path / "like_review.json"
    like_review.save_review(
        {
            "candidates": [
                {
                    "oid": 7,
                    "rpid": 79,
                    "content": "old reply",
                    "status": "failed",
                    "result": "verify_unavailable",
                    "error": "reply not found in live sources",
                    "queued_at": "2026-10-07T09:55:59+0000",
                }
            ]
        },
        path,
    )

    like_review.merge_candidates(
        [{"oid": 7, "rpid": 79, "content": "reply observed again"}],
        path,
    )

    item = like_review.load_review(path)["candidates"][0]
    assert item["status"] == "pending"
    assert "result" not in item
    assert "error" not in item
    assert item["content"] == "reply observed again"


def test_like_review_mutations_refresh_updated_at(tmp_path: Path):
    path = tmp_path / "like_review.json"
    like_review.save_review(
        {"candidates": [{"oid": 1, "rpid": 10, "content": "hello"}]},
        path,
    )
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["updated_at"] = "2000-01-01T00:00:00+0000"
    path.write_text(json.dumps(payload), encoding="utf-8")

    like_review.approve(["10"], path)

    refreshed = like_review.load_review(path)
    assert refreshed["updated_at"] != "2000-01-01T00:00:00+0000"
    assert like_review._parse_timestamp(refreshed["updated_at"]) >= like_review._parse_timestamp(
        refreshed["candidates"][0]["reviewed_at"]
    )


def test_like_review_reject_requires_user_approval(tmp_path: Path):
    path = tmp_path / "like_review.json"
    like_review.merge_candidates([{"oid": 1, "rpid": 10, "content": "hello"}], path)

    with pytest.raises(RuntimeError, match="未经用户明确同意"):
        like_review.reject(["10"], path, reviewer="codex", note="looks irrelevant")

    assert like_review.load_review(path)["candidates"][0]["status"] == "pending"


def test_like_review_reject_records_user_approval(tmp_path: Path):
    path = tmp_path / "like_review.json"
    like_review.merge_candidates([{"oid": 1, "rpid": 10, "content": "hello"}], path)

    like_review.reject(
        ["10"],
        path,
        reviewer="user",
        note="用户确认忽略",
        user_approval="这条不用点赞",
    )

    item = like_review.load_review(path)["candidates"][0]
    assert item["status"] == "rejected"
    assert item["user_approval"] == "这条不用点赞"
    assert item["user_approved_at"]


def test_like_review_reopen_rejected_restores_unapproved_item(tmp_path: Path):
    path = tmp_path / "like_review.json"
    like_review.save_review(
        {
            "candidates": [
                {
                    "oid": 117370903335259,
                    "rpid": 316357126465,
                    "content": "全集动态自娶",
                    "status": "rejected",
                    "reviewer": "codex",
                    "note": "明显垃圾/无明确语义的自娶类内容，非可识别粉丝互动",
                    "reviewed_at": "2026-10-07T09:58:16+0000",
                }
            ]
        },
        path,
    )

    like_review.reopen_rejected(
        ["316357126465"],
        "旧拒绝没有用户明确同意",
        path,
    )

    item = like_review.load_review(path)["candidates"][0]
    assert item["status"] == "pending"
    assert item["reopen_reason"] == "旧拒绝没有用户明确同意"
    assert "reviewer" not in item
    assert item["rejection_history"][-1] == {
        "reviewer": "codex",
        "note": "明显垃圾/无明确语义的自娶类内容，非可识别粉丝互动",
        "reviewed_at": "2026-10-07T09:58:16+0000",
    }


def test_like_review_reopen_rejected_refuses_user_approved_item(tmp_path: Path):
    path = tmp_path / "like_review.json"
    like_review.save_review(
        {
            "candidates": [
                {
                    "oid": 1,
                    "rpid": 10,
                    "status": "rejected",
                    "user_approval": "用户确认忽略这条",
                }
            ]
        },
        path,
    )

    with pytest.raises(RuntimeError, match="包含用户明确同意"):
        like_review.reopen_rejected(["10"], "尝试恢复", path)

    assert like_review.load_review(path)["candidates"][0]["status"] == "rejected"


def test_like_review_reopen_applied_unliked_keeps_reconciliation_history(tmp_path: Path):
    path = tmp_path / "like_review.json"
    like_review.save_review(
        {
            "candidates": [
                {
                    "oid": 7,
                    "rpid": 71,
                    "status": "applied",
                    "result": "liked",
                    "executed_at": "2026-11-01T01:02:03+0000",
                    "executor": "auto",
                    "content": "reply",
                }
            ]
        },
        path,
    )

    like_review.reopen_applied_unliked([71], "实时复核确认未赞", path)

    item = like_review.load_review(path)["candidates"][0]
    assert item["status"] == "pending"
    assert item["result"] == "reopened_unliked"
    assert item["revalidated_like_state"] == "not_liked"
    assert item["reconciliation_history"][-1]["result"] == "liked"
    assert item["reconciliation_history"][-1]["executed_at"] == "2026-11-01T01:02:03+0000"


def test_like_review_reopen_applied_unliked_refuses_rejected_item(tmp_path: Path):
    path = tmp_path / "like_review.json"
    like_review.save_review(
        {
            "candidates": [
                {
                    "oid": 7,
                    "rpid": 72,
                    "status": "rejected",
                    "result": "user_rejected",
                    "user_approval": "这条不用点赞",
                }
            ]
        },
        path,
    )

    with pytest.raises(RuntimeError, match="不是 applied"):
        like_review.reopen_applied_unliked([72], "实时复核确认未赞", path)

    assert like_review.load_review(path)["candidates"][0]["status"] == "rejected"


def test_like_review_apply_checks_state_before_action(tmp_path: Path):
    path = tmp_path / "like_review.json"
    liked: set[str] = set()
    saved: list[int] = []
    sent: list[tuple[int, int]] = []

    like_review.merge_candidates([{"oid": 7, "rpid": 77, "content": "ok"}], path)
    like_review.approve(["77"], path)

    result = like_review.apply_approved(
        lambda oid, rpid: False,
        lambda oid, rpid: (sent.append((oid, rpid)) or {"code": 0}),
        path,
        liked_set=liked,
        save_liked_set=lambda: saved.append(len(liked)),
        sleep=lambda _: None,
    )

    assert result["liked"] == 1
    assert result["failed"] == 0
    assert sent == [(7, 77)]
    assert liked == {"77"}
    assert saved == [1]
    assert like_review.load_review(path)["candidates"][0]["status"] == "applied"


def test_like_review_unavailable_state_never_posts(tmp_path: Path):
    path = tmp_path / "like_review.json"
    sent = []

    like_review.merge_candidates([{"oid": 7, "rpid": 78, "content": "ok"}], path)
    like_review.approve(["78"], path)
    result = like_review.apply_approved(
        lambda oid, rpid: None,
        lambda oid, rpid: sent.append((oid, rpid)) or {"code": 0},
        path,
        sleep=lambda _: None,
    )

    assert result["failed"] == 1
    assert sent == []
    assert like_review.load_review(path)["candidates"][0]["status"] == "failed"


def test_like_apply_revalidates_stale_list_before_action(tmp_path: Path):
    path = tmp_path / "like_review.json"
    stale_at = (datetime.now(timezone.utc) - timedelta(seconds=181)).strftime("%Y-%m-%dT%H:%M:%S%z")
    like_review.merge_candidates(
        [{"oid": 9, "rpid": 90, "content": "fresh?", "queued_at": stale_at}], path
    )
    like_review.approve(["90"], path)
    sent = []
    resolved = []

    result = like_review.apply_approved(
        lambda oid, rpid: (resolved.append(rpid) or False),
        lambda oid, rpid: (sent.append(rpid) or {"code": 0}),
        path,
        sleep=lambda _: None,
    )

    assert result["liked"] == 1
    assert result["failed"] == 0
    assert result["stale"] == []
    assert resolved == [90]
    assert sent == [90]
    item = like_review.load_review(path)["candidates"][0]
    assert item["status"] == "applied"
    assert item["result"] == "liked"
    assert item["revalidated_like_state"] == "not_liked"


def test_like_apply_does_not_post_when_stale_live_state_is_unavailable(tmp_path: Path):
    path = tmp_path / "like_review.json"
    stale_at = (datetime.now(timezone.utc) - timedelta(seconds=181)).strftime("%Y-%m-%dT%H:%M:%S%z")
    like_review.merge_candidates(
        [{"oid": 9, "rpid": 91, "content": "unknown", "queued_at": stale_at}], path
    )
    like_review.approve(["91"], path)
    sent = []

    result = like_review.apply_approved(
        lambda oid, rpid: None,
        lambda oid, rpid: (sent.append(rpid) or {"code": 0}),
        path,
        sleep=lambda _: None,
    )

    assert result["failed"] == 1
    assert result["stale"] == ["91"]
    assert sent == []
    item = like_review.load_review(path)["candidates"][0]
    assert item["status"] == "failed"
    assert item["result"] == "verify_unavailable"
    assert "实时复核不可用" not in item["error"]
    assert "复核不到当前真实点赞状态" in item["error"]


def test_like_apply_rechecks_freshness_between_actions(tmp_path: Path):
    path = tmp_path / "like_review.json"
    base = datetime.now(timezone.utc)
    fetched_at = (base - timedelta(seconds=170)).strftime("%Y-%m-%dT%H:%M:%S%z")
    like_review.merge_candidates(
        [
            {"oid": 1, "rpid": 91, "content": "a", "queued_at": fetched_at},
            {"oid": 2, "rpid": 92, "content": "b", "queued_at": fetched_at},
        ],
        path,
    )
    like_review.approve(["91", "92"], path)
    clock = [base]
    sent = []

    def fake_sleep(seconds: float) -> None:
        clock[0] += timedelta(seconds=seconds)

    def resolve(oid, rpid) -> bool:
        if rpid == 92:
            clock[0] += timedelta(seconds=174)
        return False

    result = like_review.apply_approved(
        resolve,
        lambda oid, rpid: (sent.append(rpid) or {"code": 0}),
        path,
        sleep=fake_sleep,
        now=lambda: clock[0],
    )

    assert result["liked"] == 2
    assert result["failed"] == 0
    assert result["stale"] == []
    assert sent == [91, 92]
    items = {str(item["rpid"]): item for item in like_review.load_review(path)["candidates"]}
    assert items["91"]["status"] == "applied"
    assert items["92"]["status"] == "applied"
    assert items["92"]["result"] == "liked"


def test_like_apply_rechecks_freshness_immediately_before_action(tmp_path: Path):
    path = tmp_path / "like_review.json"
    base = datetime.now(timezone.utc)
    fetched_at = (base - timedelta(seconds=170)).strftime("%Y-%m-%dT%H:%M:%S%z")
    like_review.merge_candidates(
        [{"oid": 3, "rpid": 93, "content": "c", "queued_at": fetched_at}],
        path,
    )
    like_review.approve(["93"], path)
    clock = [base]
    sent = []

    def resolve(oid, rpid) -> bool:
        clock[0] += timedelta(seconds=15)
        return False

    result = like_review.apply_approved(
        resolve,
        lambda oid, rpid: (sent.append(rpid) or {"code": 0}),
        path,
        sleep=lambda _: None,
        now=lambda: clock[0],
    )

    assert result["liked"] == 1
    assert result["failed"] == 0
    assert result["stale"] == []
    assert sent == [93]
    assert like_review.load_review(path)["candidates"][0]["result"] == "liked"


def test_like_approval_refreshes_batch_cap(tmp_path: Path):
    path = tmp_path / "like_review.json"
    like_review.merge_candidates(
        [{"oid": 10, "rpid": 100, "content": "a"}, {"oid": 11, "rpid": 101, "content": "b"}], path
    )
    payload = like_review.approve(["100"], path, max_count=1)
    payload = like_review.approve(["101"], path)
    assert payload["max_count"] == 2
    result = like_review.apply_approved(
        lambda oid, rpid: False,
        lambda oid, rpid: {"code": 0},
        path,
        sleep=lambda _: None,
    )
    assert result["liked"] == 2
    assert result["failed"] == 0


def test_like_apply_caps_approved_batch_and_leaves_rest_queued(tmp_path: Path):
    path = tmp_path / "like_review.json"
    like_review.merge_candidates(
        [
            {"oid": 1, "rpid": 111, "content": "first"},
            {"oid": 2, "rpid": 112, "content": "second"},
        ],
        path,
    )
    like_review.approve(["111", "112"], path, max_count=1)
    sent = []

    result = like_review.apply_approved(
        lambda oid, rpid: False,
        lambda oid, rpid: (sent.append(rpid) or {"code": 0}),
        path,
        sleep=lambda _: None,
    )

    statuses = {
        str(item["rpid"]): item["status"]
        for item in like_review.load_review(path)["candidates"]
    }
    assert result["liked"] == 1
    assert sent == [111]
    assert statuses == {"111": "applied", "112": "approved"}


def _review_payload() -> dict:
    return {
        "bvid": "BV1Review",
        "yt_id": "yt",
        "title": "title",
        "draft_messages": ["0:01:00 01. A - B"],
        "draft_song_count": 1,
        "source_text": "raw",
    }


def test_comment_review_queue_preserves_first_pending_time(tmp_path: Path):
    payload = _review_payload()
    path = review.queue_comment(payload, tmp_path)
    original = review.load_comment("BV1Review", tmp_path)
    original["queued_at"] = "2026-10-24T12:41:30+0000"
    path.write_text(json.dumps(original, ensure_ascii=False), encoding="utf-8")

    review.queue_comment({**payload, "draft_messages": ["changed"], "source_text": "changed"}, tmp_path)

    refreshed = review.load_comment("BV1Review", tmp_path)
    assert refreshed["queued_at"] == "2026-10-24T12:41:30+0000"
    assert refreshed["source_text"] == "changed"


def test_comment_review_queue_does_not_overwrite_approved(tmp_path: Path):
    payload = _review_payload()
    path = review.queue_comment(payload, tmp_path)
    review.approve_comment("BV1Review", ["0:01:00 01. A - B"], tmp_path)
    review.queue_comment({**payload, "draft_messages": ["changed"], "source_text": "changed"}, tmp_path)

    item = review.load_comment("BV1Review", tmp_path)
    assert item["status"] == "approved"
    assert item["approved_messages"] == ["0:01:00 01. A - B"]
    assert item["song_count"] == 1
    assert item["draft_messages"] == ["0:01:00 01. A - B"]
    assert path.is_file()


def test_pending_review_check_evidence_survives_refresh(tmp_path: Path):
    payload = {**_review_payload(), "bvid": "BV1J9HV6FE3u"}
    review.queue_comment(payload, tmp_path)
    review.record_review_check(
        "BV1J9HV6FE3u",
        sources=[
            "wdc:latest.json:lntoV1ZwDdc",
            "wdc:previous.json:lntoV1ZwDdc",
            "song_serch_lyrics:songlists/2026-10-25",
        ],
        result="no_structured_songlist",
        detail="简介与 11 条评论均无结构化时间戳歌单，仅一条观后感提到单曲",
        data_dir=tmp_path,
    )
    before = review.load_comment("BV1J9HV6FE3u", tmp_path)

    review.queue_comment(
        {**payload, "draft_messages": [], "source_text": "refreshed"}, tmp_path
    )
    refreshed = review.load_comment("BV1J9HV6FE3u", tmp_path)

    assert refreshed["status"] == "pending"
    assert refreshed["queued_at"] == before["queued_at"]
    assert refreshed["source_text"] == "refreshed"
    assert refreshed["last_review_check"]["result"] == "no_structured_songlist"
    assert len(refreshed["review_checks"]) == 1


def test_rejected_review_is_preserved_without_new_queue_log(tmp_path: Path, caplog):
    payload = {**_review_payload(), "bvid": "BV1D6HM6YEnj", "title": "TAB RUST"}
    review.queue_comment(payload, tmp_path)
    # Test setup records the explicit user approval required by the reject gate.
    review.reject_comment(
        "BV1D6HM6YEnj",
        "TAB RUST 游戏直播没有结构化歌单",
        tmp_path,
        user_approval="用户确认忽略该非歌回视频",
    )
    result = pipeline.VideoResult(
        bvid="BV1D6HM6YEnj",
        yt_id=payload["yt_id"],
        title=payload["title"],
        part_date="2026-10-25",
        collection="直播2",
    )

    with caplog.at_level("INFO", logger="yt_comment_automation"):
        result = pipeline._queue_codex_review(
            result, [], [], "raw", "codex_review", False, "", tmp_path
        )

    assert result.status == "preserved_review_state"
    assert "保留审核状态 rejected" in result.detail
    assert "已写入 Codex 审核队列" not in caplog.text
    assert review.load_comment("BV1D6HM6YEnj", tmp_path)["status"] == "rejected"
    assert review.list_comments(data_dir=tmp_path, status="pending") == []


def test_comment_review_reject_records_reason(tmp_path: Path):
    review.queue_comment(_review_payload(), tmp_path)

    with pytest.raises(RuntimeError, match="未经用户明确同意"):
        review.reject_comment(
            "BV1Review", "来源只有活动时间，没有歌曲列表", tmp_path
        )
    item = review.reject_comment(
        "BV1Review",
        "来源只有活动时间，没有歌曲列表",
        tmp_path,
        user_approval="用户明确同意忽略该来源",
    )

    assert item["status"] == "rejected"
    assert item["rejection_reason"] == "来源只有活动时间，没有歌曲列表"
    assert item["user_approval"] == "用户明确同意忽略该来源"
    assert item["reviewed_at"]


def test_reopen_rejected_restores_unapproved_item_to_pending(tmp_path: Path):
    review.queue_comment(_review_payload(), tmp_path)
    item = review.load_comment("BV1Review", tmp_path)
    item.update(
        {
            "status": "rejected",
            "rejection_reason": "旧逻辑仅因原始抓取无歌单而拒绝",
            "reviewed_at": "2026-10-25T04:25:51+0000",
        }
    )
    review._write_json(tmp_path / "codex_review" / "BV1Review.json", item)

    reopened = review.reopen_rejected(
        "BV1Review", "用户指出这是歌回，必须继续检索",
        tmp_path,
    )

    assert reopened["status"] == "pending"
    assert reopened["reopen_reason"] == "用户指出这是歌回，必须继续检索"
    assert "rejection_reason" not in reopened
    assert reopened["rejection_history"][-1]["rejection_reason"] == "旧逻辑仅因原始抓取无歌单而拒绝"


def test_reopen_rejected_refuses_user_approved_rejection(tmp_path: Path):
    review.queue_comment(_review_payload(), tmp_path)
    review.reject_comment(
        "BV1Review",
        "用户确认不是歌回",
        tmp_path,
        user_approval="用户确认忽略该视频",
    )

    with pytest.raises(RuntimeError, match="包含用户明确同意"):
        review.reopen_rejected("BV1Review", "尝试恢复", tmp_path)


def test_mark_user_owned_removes_item_from_pending_and_blocks_requeue(tmp_path: Path):
    review.queue_comment(_review_payload(), tmp_path)

    with pytest.raises(RuntimeError, match="未经用户明确同意"):
        review.mark_user_owned("BV1Review", "用户明确自行处理", tmp_path)
    item = review.mark_user_owned(
        "BV1Review",
        "用户明确自行处理",
        tmp_path,
        user_approval="用户明确同意忽略这条",
    )
    review.queue_comment(_review_payload(), tmp_path)

    assert item["status"] == "user_owned"
    assert item["user_owned_reason"] == "用户明确自行处理"
    assert item["user_approval"] == "用户明确同意忽略这条"
    assert review.load_comment("BV1Review", tmp_path)["status"] == "user_owned"
    assert review.list_comments(data_dir=tmp_path, status="pending") == []


def test_reconcile_published_restores_rejected_from_live_readback(tmp_path: Path, monkeypatch):
    review.queue_comment(_review_payload(), tmp_path)
    review.reject_comment(
        "BV1Review",
        "当前简介没有歌单",
        tmp_path,
        user_approval="用户明确同意忽略当前来源",
    )
    live_message = "0:11:48 ~ 0:15:52 01. A / Artist\n0:21:57 ~ 0:25:39 02. B / Artist"

    monkeypatch.setattr(review.config, "owner_mid", lambda: "owner")
    monkeypatch.setattr(review.bili_comment, "load_cookie_map", lambda: {})
    monkeypatch.setattr(
        review.bili_comment,
        "find_comment_by_rpid",
        lambda bvid, rpid, cookies: {
            "rpid": rpid,
            "exists": True,
            "mid": "owner",
            "message": live_message,
        },
    )

    item = review.reconcile_published_comment("BV1Review", "317960678337", tmp_path)

    assert item["status"] == "applied"
    assert item["approved_messages"] == [live_message]
    assert item["song_count"] == 2
    assert item["rpids"] == ["317960678337"]
    assert item["verification"]["ok"] is True
    assert "rejection_reason" not in item
    processed = json.loads((tmp_path / "processed.json").read_text(encoding="utf-8"))
    assert "BV1Review" in processed["posted"]


def test_reconcile_published_creates_missing_ledger_from_live_readback(tmp_path: Path, monkeypatch):
    live_message = "0:11:48 ~ 0:15:52 01. A / Artist\n0:21:57 ~ 0:25:39 02. B / Artist"

    monkeypatch.setattr(review.config, "owner_mid", lambda: "owner")
    monkeypatch.setattr(review.bili_comment, "load_cookie_map", lambda: {})
    monkeypatch.setattr(
        review.bili_comment,
        "find_comment_by_rpid",
        lambda bvid, rpid, cookies: {
            "rpid": rpid,
            "exists": True,
            "mid": "owner",
            "message": live_message,
        },
    )

    item = review.reconcile_published_comment("BV1MissingLedger", "317960678337", tmp_path)

    assert item["bvid"] == "BV1MissingLedger"
    assert item["status"] == "applied"
    assert item["song_count"] == 2
    assert item["verification"]["ok"] is True
    assert review.load_comment("BV1MissingLedger", tmp_path) == item
    processed = json.loads((tmp_path / "processed.json").read_text(encoding="utf-8"))
    assert "BV1MissingLedger" in processed["posted"]


def test_reconcile_published_rejects_other_account_rpid(tmp_path: Path, monkeypatch):
    review.queue_comment(_review_payload(), tmp_path)
    monkeypatch.setattr(review.config, "owner_mid", lambda: "owner")
    monkeypatch.setattr(review.bili_comment, "load_cookie_map", lambda: {})
    monkeypatch.setattr(
        review.bili_comment,
        "find_comment_by_rpid",
        lambda bvid, rpid, cookies: {
            "rpid": rpid,
            "exists": True,
            "mid": "someone-else",
            "message": "0:01:00 01. A - B",
        },
    )

    with pytest.raises(RuntimeError, match="归属"):
        review.reconcile_published_comment("BV1Review", "317960678337", tmp_path)

    assert review.load_comment("BV1Review", tmp_path)["status"] == "pending"


def test_publish_batches_merge_single_page_messages():
    messages = [
        "01:37 01. A - X",
        "04:09 02. B - Y",
        "08:55 03. C - Z",
    ]
    grouped = review._group_messages_by_pages(messages, [{"page": 1, "duration": 1891}])
    assert grouped == [chr(10).join(messages)]


def test_publish_batches_keep_existing_multi_page_comments():
    messages = ["P1\n0:01 01. A", "P2\n10:00:01 02. B"]
    pages = [{"page": 1, "duration": 36000}, {"page": 2, "duration": 600}]
    assert review._group_messages_by_pages(messages, pages) == messages


def test_publish_batches_split_flat_messages_by_page_duration():
    messages = ["0:01 01. A", "10:00:01 02. B"]
    pages = [{"page": 1, "duration": 36000}, {"page": 2, "duration": 600}]
    grouped = review._group_messages_by_pages(messages, pages)
    assert grouped == ["P1\n0:01 01. A", "P2\n10:00:01 02. B"]


def test_publish_batches_refuse_when_duration_missing(monkeypatch):
    monkeypatch.setattr(review, "_fetch_video_pages", lambda bvid, cookies: [])
    try:
        review._normalize_publish_batches("BV1NoDuration", ["0:01 A", "0:02 B"], {})
    except RuntimeError as err:
        assert "拒绝发布多条主评论" in str(err)
    else:
        raise AssertionError("缺少时长时应拒绝发布")


def test_review_cli_apply_exception_sends_detailed_failure(monkeypatch):
    item = {
        "bvid": "BV1ApplyFail",
        "yt_id": "yt-fail",
        "title": "失败测试",
        "collection": "测试",
        "status": "approved",
        "source_text": "0:01 A",
        "source_lines": "0:01 A",
        "draft_messages": ["0:01 01. A - B"],
        "approved_messages": ["0:01 01. A - B"],
        "note": "审核通过",
        "rpids": [],
        "segments": 0,
        "failures": [],
    }
    sent = []

    def fail_apply(bvid, dry_run=False):
        raise RuntimeError("发布批次校验失败: 拒绝发布多条主评论")

    monkeypatch.setattr(review, "load_comment", lambda bvid, data_dir=None: item)
    monkeypatch.setattr(review, "apply_comment", fail_apply)
    monkeypatch.setattr(
        review.notify,
        "send_feishu_message",
        lambda brief: sent.append(brief) or (True, "ok"),
    )

    with pytest.raises(RuntimeError, match="发布批次校验失败"):
        review_cli.main(["apply", "--bvid", "BV1ApplyFail"])

    assert len(sent) == 1
    brief = sent[0]
    assert "发布批次校验失败" in brief
    assert "yt_comment_automation/review_cli.py" not in brief
    assert "review_cli apply --bvid BV1ApplyFail" not in brief
    assert "rpids：[]" in brief
    assert "segments：" not in brief
    assert "failures：" not in brief
    assert "失败详情：发布批次校验失败" not in brief


def test_review_cli_apply_prints_comment_and_feishu_receipts(monkeypatch, capsys):
    item = {
        "bvid": "BV1ApplyReceipt",
        "status": "applied",
        "song_count": 9,
        "rpids": ["r1"],
        "segments": 1,
        "verification": {"ok": True, "detail": "回读通过"},
        "feishu_notification": {"status": "sent", "detail": "message_id=receipt"},
    }
    monkeypatch.setattr(review, "apply_comment", lambda bvid, dry_run=False: item)

    exit_code = review_cli.main(["apply", "--bvid", "BV1ApplyReceipt"])

    output = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert output == {
        "bvid": "BV1ApplyReceipt",
        "status": "applied",
        "song_count": 9,
        "rpids": ["r1"],
        "segments": 1,
        "verification": {"ok": True, "detail": "回读通过"},
        "feishu_notification": {"status": "sent", "detail": "message_id=receipt"},
    }


def test_codex_review_reaches_queue_before_local_gate(tmp_path: Path, monkeypatch):
    """简介只有分钟级时间戳时也不能在 Codex 模式提前丢弃来源。"""
    source = "01 1:00 A\n02 2:00 B"
    video = type("Video", (), {"bvid": "BV1Gate", "yt_id": "yt-gate", "title": "t", "part_date": "2026-10-01", "collection": "c", "section": "s"})()
    queued = []

    monkeypatch.setattr(pipeline.bili_comment, "load_cookie_map", lambda: {})
    monkeypatch.setattr(pipeline.bili_comment, "find_own_comment", lambda bvid, cookies: None)
    monkeypatch.setattr(pipeline, "_fetch_bili_video_info", lambda bvid, cookie_map=None: ("yt-gate", source, []))
    monkeypatch.setattr(pipeline, "_refetch_gate", lambda cache_dir, yt_id, part_date: (0, 0))
    monkeypatch.setattr(pipeline.yt_fetch, "fetch_youtube_raw", lambda *args, **kwargs: {"comments": [], "description": source})
    monkeypatch.setattr(pipeline, "raw_has_timestamp_songlist", lambda raw: False)
    monkeypatch.setattr(pipeline.review, "queue_comment", lambda payload, data_dir: (queued.append(payload) or tmp_path / "queued.json"))

    result = pipeline.process_video(video, tmp_path, dry_run=False)

    assert result.status == "needs_codex_review"
    assert queued and queued[0]["source_text"] == source

def test_comment_apply_marks_processed_and_verifies(tmp_path: Path, monkeypatch):
    payload = {
        "bvid": "BV1Apply",
        "yt_id": "yt",
        "title": "title",
        "draft_messages": ["0:01:00 01. A - B"],
        "draft_song_count": 1,
        "source_text": "raw",
        "upgrade_mode": False,
    }
    review.queue_comment(payload, tmp_path)
    review.approve_comment("BV1Apply", payload["draft_messages"], tmp_path)

    class Own:
        def __init__(self, message):
            self.message = message
            self.rpid = "r1"
            self.mid = "3546597260528367"

    monkeypatch.setattr(review.bili_comment, "load_cookie_map", lambda: {"bili_jct": "csrf"})
    monkeypatch.setattr(review.bili_comment, "ensure_no_own_comment_for_publish", lambda *_: None)
    monkeypatch.setattr(
        review.bili_comment,
        "post_comment_with_replies",
        lambda bvid, message, cookies: [{"code": 0, "data": {"rpid": "r1"}}],
    )
    monkeypatch.setattr(
        review.bili_comment,
        "find_own_comments",
        lambda bvid, cookies: [Own(payload["draft_messages"][0])],
    )
    success_kwargs = {}

    def capture_success(**kwargs):
        success_kwargs.update(kwargs)
        return "brief"

    monkeypatch.setattr(review.notify, "build_success_brief", capture_success)
    monkeypatch.setattr(review.notify, "send_feishu_message", lambda brief: (True, "ok"))

    item = review.apply_comment("BV1Apply", tmp_path)

    assert item["status"] == "applied"
    assert item["verification"]["ok"] is True
    assert item["feishu_notification"]["status"] == "sent"
    assert item["feishu_notification"]["detail"] == "ok"
    stored = review.load_comment("BV1Apply", tmp_path)
    assert stored["feishu_notification"]["status"] == "sent"
    assert "BV1Apply" in (tmp_path / "processed.json").read_text(encoding="utf-8")
    assert "yt_comment_automation/review.py" in success_kwargs["files"]
    assert any("review_cli apply --bvid BV1Apply" in x for x in success_kwargs["tests"])
    assert success_kwargs["verification"]["ok"] is True
    assert success_kwargs["rpids"] == ["r1"]
    assert success_kwargs["segments"] == 1
    assert success_kwargs["song_count"] == 1
    assert success_kwargs["failures"] == []


def test_apply_notification_records_failed_result_without_retry(tmp_path, monkeypatch):
    item = {"bvid": "BV1NotifyFail", "status": "applied"}
    path = tmp_path / "BV1NotifyFail.json"
    review._write_json(path, item)
    calls = []
    monkeypatch.setattr(
        review.notify,
        "send_feishu_message",
        lambda brief: calls.append(brief) or (False, "Feishu rejected message"),
    )

    receipt = review._send_apply_feishu_notification(item, path, "notice")

    assert receipt["status"] == "failed"
    assert receipt["detail"] == "Feishu rejected message"
    assert len(calls) == 1
    assert review._load(path)["feishu_notification"]["status"] == "failed"


def test_apply_notification_exception_is_recorded_as_unknown_without_retry(tmp_path, monkeypatch):
    item = {"bvid": "BV1NotifyUnknown", "status": "applied"}
    path = tmp_path / "BV1NotifyUnknown.json"
    review._write_json(path, item)
    calls = []

    def fail_after_request(brief):
        calls.append(brief)
        raise TimeoutError("response lost")

    monkeypatch.setattr(review.notify, "send_feishu_message", fail_after_request)

    receipt = review._send_apply_feishu_notification(item, path, "notice")

    assert receipt["status"] == "unknown"
    assert receipt["detail"] == "response lost"
    assert len(calls) == 1
    assert review._load(path)["feishu_notification"]["status"] == "unknown"

def test_verify_own_comments_normalizes_bilibili_html_entities(monkeypatch):
    class Own:
        def __init__(self, message):
            self.message = message

    expected = '0:01:00 01. Don\'t say "lazy" - 桜高軽音部'
    encoded = "0:01:00 01. Don&#39;t say &#34;lazy&#34; - 桜高軽音部"
    monkeypatch.setattr(review.bili_comment, "find_own_comments", lambda bvid, cookies: [Own(encoded)])

    ok, detail = review.verify_own_comments("BV1Html", [expected], {})

    assert ok is True
    assert "回读通过" in detail


def test_verify_own_comments_normalizes_bilibili_fullwidth_brackets(monkeypatch):
    class Own:
        def __init__(self, message):
            self.message = message

    expected = "0:01:00 01. LEveL - SawanoHiroyuki[nZk]:Aimer"
    rendered = "0:01:00 01. LEveL - SawanoHiroyuki【nZk】:Aimer"
    monkeypatch.setattr(review.bili_comment, "find_own_comments", lambda bvid, cookies: [Own(rendered)])

    ok, detail = review.verify_own_comments("BV1Bracket", [expected], {})

    assert ok is True
    assert "回读通过" in detail


def test_reverify_applied_without_republish(tmp_path: Path, monkeypatch):
    payload = {
        "bvid": "BV1Reverify",
        "yt_id": "yt-reverify",
        "title": "reverify",
        "draft_messages": ["0:01:00 01. A - B"],
        "draft_song_count": 1,
        "source_text": "0:01:00 A / B",
        "upgrade_mode": False,
    }
    review.queue_comment(payload, tmp_path)
    review.approve_comment("BV1Reverify", payload["draft_messages"], tmp_path)
    item = review.load_comment("BV1Reverify", tmp_path)
    item.update(
        {
            "status": "applied_unverified",
            "rpids": ["r-reverify"],
            "verification": {"ok": False, "detail": "回读缺失", "checked_at": "old"},
        }
    )
    review._write_json(review.review_dir(tmp_path) / "BV1Reverify.json", item)

    class Own:
        message = payload["draft_messages"][0]

    publish_calls = []
    monkeypatch.setattr(review.bili_comment, "load_cookie_map", lambda: {"bili_jct": "csrf"})
    monkeypatch.setattr(review.bili_comment, "find_own_comments", lambda bvid, cookies: [Own()])
    monkeypatch.setattr(
        review.bili_comment,
        "post_comment_with_replies",
        lambda *args, **kwargs: publish_calls.append(args),
    )

    verified = review.reverify_applied("BV1Reverify", tmp_path)

    assert verified["status"] == "applied"
    assert verified["verification"]["ok"] is True
    assert verified["rpids"] == ["r-reverify"]
    assert publish_calls == []


def test_recover_missing_publishes_only_when_own_comments_absent(tmp_path: Path, monkeypatch):
    payload = {
        "bvid": "BV1Recover",
        "yt_id": "yt-recover",
        "title": "recover",
        "draft_messages": ["0:01:00 01. A - B"],
        "draft_song_count": 1,
        "source_text": "0:01:00 A / B",
        "upgrade_mode": False,
    }
    review.queue_comment(payload, tmp_path)
    review.approve_comment("BV1Recover", payload["draft_messages"], tmp_path)
    item = review.load_comment("BV1Recover", tmp_path)
    item.update({"status": "applied_unverified", "rpids": []})
    review._write_json(review.review_dir(tmp_path) / "BV1Recover.json", item)

    monkeypatch.setattr(review.bili_comment, "load_cookie_map", lambda: {"bili_jct": "csrf"})
    monkeypatch.setattr(review.bili_comment, "find_own_comments", lambda bvid, cookies: [])
    applied = []

    def fake_apply(bvid, data_dir=None, dry_run=False):
        current = review.load_comment(bvid, data_dir)
        assert current["status"] == "approved"
        applied.append(bvid)
        return {"bvid": bvid, "status": "applied", "verification": {"ok": True}}

    monkeypatch.setattr(review, "apply_comment", fake_apply)

    result = review.recover_missing_comment("BV1Recover", tmp_path)

    assert result["status"] == "applied"
    assert applied == ["BV1Recover"]


def test_recover_missing_never_republishes_existing_rpid(tmp_path: Path, monkeypatch):
    payload = {
        "bvid": "BV1NoDuplicate",
        "yt_id": "yt-no-duplicate",
        "title": "no duplicate",
        "draft_messages": ["0:01:00 01. A - B"],
        "draft_song_count": 1,
        "source_text": "0:01:00 A / B",
        "upgrade_mode": False,
    }
    review.queue_comment(payload, tmp_path)
    review.approve_comment("BV1NoDuplicate", payload["draft_messages"], tmp_path)
    item = review.load_comment("BV1NoDuplicate", tmp_path)
    item.update({"status": "applied_unverified", "rpids": ["existing-rpid"]})
    review._write_json(review.review_dir(tmp_path) / "BV1NoDuplicate.json", item)

    monkeypatch.setattr(review.bili_comment, "load_cookie_map", lambda: {})
    monkeypatch.setattr(review.bili_comment, "find_own_comments", lambda bvid, cookies: [])
    monkeypatch.setattr(
        review,
        "apply_comment",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not republish")),
    )

    result = review.recover_missing_comment("BV1NoDuplicate", tmp_path)

    assert result["status"] == "applied_unverified"
    assert "不重复发布" in result["error"]
    assert result["rpids"] == ["existing-rpid"]


def test_retry_without_artist_publishes_stripped_message_once(tmp_path: Path, monkeypatch):
    payload = {
        "bvid": "BV1ArtistRetry",
        "yt_id": "yt-artist-retry",
        "title": "artist retry",
        "draft_messages": ["0:01:00 01. A - Artist"],
        "draft_song_count": 1,
        "source_text": "0:01:00 A / Artist",
        "upgrade_mode": False,
    }
    review.queue_comment(payload, tmp_path)
    review.approve_comment("BV1ArtistRetry", payload["draft_messages"], tmp_path)
    item = review.load_comment("BV1ArtistRetry", tmp_path)
    item.update({"status": "applied_unverified", "rpids": ["hidden-rpid"]})
    review._write_json(review.review_dir(tmp_path) / "BV1ArtistRetry.json", item)

    captured = []

    def fake_apply(bvid, data_dir=None, dry_run=False):
        current = review.load_comment(bvid, data_dir)
        captured.append(current["approved_messages"])
        current.update({"status": "applied", "rpids": ["new-rpid"]})
        review._write_json(review.review_dir(data_dir) / f"{bvid}.json", current)
        return current

    monkeypatch.setattr(review, "apply_comment", fake_apply)

    result = review.retry_without_artist("BV1ArtistRetry", tmp_path)

    assert result["status"] == "applied"
    assert captured == [["0:01:00 01. A"]]
    assert result["previous_rpids"] == ["hidden-rpid"]
    assert result["without_artist_retried"] is True


def test_retry_with_artist_preserves_original_message_once(tmp_path: Path, monkeypatch):
    payload = {
        "bvid": "BV1ArtistOriginal",
        "yt_id": "yt-artist-original",
        "title": "artist original",
        "draft_messages": ["0:01:00 01. A - Artist"],
        "draft_song_count": 1,
        "source_text": "0:01:00 A / Artist",
        "upgrade_mode": False,
    }
    review.queue_comment(payload, tmp_path)
    review.approve_comment("BV1ArtistOriginal", payload["draft_messages"], tmp_path)
    item = review.load_comment("BV1ArtistOriginal", tmp_path)
    item.update({"status": "applied_unverified", "rpids": ["hidden-rpid"]})
    review._write_json(review.review_dir(tmp_path) / "BV1ArtistOriginal.json", item)

    captured = []

    def fake_apply(bvid, data_dir=None, dry_run=False):
        current = review.load_comment(bvid, data_dir)
        captured.append(current["approved_messages"])
        current.update({"status": "applied", "rpids": ["new-rpid"]})
        review._write_json(review.review_dir(data_dir) / f"{bvid}.json", current)
        return current

    monkeypatch.setattr(review, "apply_comment", fake_apply)

    result = review.retry_with_artist("BV1ArtistOriginal", tmp_path)

    assert result["status"] == "applied"
    assert captured == [payload["draft_messages"]]
    assert result["previous_rpids"] == ["hidden-rpid"]
    assert result["artist_retried"] is True


def test_cleanup_duplicates_then_retry_without_artist(tmp_path: Path, monkeypatch):
    payload = {
        "bvid": "BV1CleanupRetry",
        "yt_id": "yt-cleanup-retry",
        "title": "cleanup retry",
        "draft_messages": ["0:01:00 01. A - Artist"],
        "draft_song_count": 1,
        "source_text": "0:01:00 A / Artist",
        "upgrade_mode": False,
    }
    review.queue_comment(payload, tmp_path)
    review.approve_comment("BV1CleanupRetry", payload["draft_messages"], tmp_path)
    item = review.load_comment("BV1CleanupRetry", tmp_path)
    item.update({"status": "applied_unverified", "rpids": ["101"], "previous_rpids": ["102", "103"]})
    review._write_json(review.review_dir(tmp_path) / "BV1CleanupRetry.json", item)

    deleted = []
    monkeypatch.setattr(review.config, "owner_mid", lambda: "owner")
    monkeypatch.setattr(review.bili_comment, "load_cookie_map", lambda: {"bili_jct": "csrf", "DedeUserID": "owner"})
    monkeypatch.setattr(review.bili_comment, "get_aid", lambda *_: 7)
    def raw(*_):
        ids=[rpid for rpid in ("101","102","103") if rpid not in deleted]
        return {"code":0,"data":{"page":{"num":1,"size":20,"count":len(ids)},"replies":[{"rpid":rpid,"member":{"mid":"owner"}} for rpid in ids]}}
    monkeypatch.setattr(review.bili_comment,"_request_json",raw)
    monkeypatch.setattr(review.bili_comment,"find_comment_by_rpid",lambda b,r,c: {"exists":False,"code":12006} if r in deleted else {"exists":True,"code":0,"mid":"owner","message":payload["draft_messages"][0]})
    monkeypatch.setattr(
        review.bili_comment,
        "delete_comment",
        lambda bvid, rpid, cookies: (deleted.append(rpid) or {"code": 0}),
    )
    captured = []

    def fake_apply(bvid, data_dir=None, dry_run=False, **kw):
        current = review.load_comment(bvid, data_dir)
        captured.append(current["approved_messages"])
        current.update({"status": "applied", "rpids": ["r-clean"], "verification": {"ok": True}})
        review._write_json(review.review_dir(data_dir) / f"{bvid}.json", current)
        return current

    monkeypatch.setattr(review, "apply_comment", fake_apply)

    result = review.cleanup_duplicates_and_retry_without_artist("BV1CleanupRetry", tmp_path)

    assert deleted == ["101", "102", "103"]
    assert captured == [["0:01:00 01. A"]]
    assert result["status"] == "applied"
    assert result["deleted_rpids"] == ["101", "102", "103"]


def test_cleanup_delete_only_removes_comment_without_republish(tmp_path: Path, monkeypatch):
    message = "0:01:00 01. Not A Song"
    payload = {
        "bvid": "BV1DeleteOnly",
        "yt_id": "yt-delete-only",
        "title": "delete only",
        "draft_messages": [message],
        "draft_song_count": 1,
        "source_text": "0:01:00 Not A Song",
        "upgrade_mode": False,
    }
    review.queue_comment(payload, tmp_path)
    review.approve_comment("BV1DeleteOnly", [message], tmp_path)
    item = review.load_comment("BV1DeleteOnly", tmp_path)
    item.update({"status": "applied", "rpids": ["123456"], "verification": {"ok": True}})
    review._write_json(review.review_dir(tmp_path) / "BV1DeleteOnly.json", item)

    deleted = []
    monkeypatch.setattr(review.config, "owner_mid", lambda: "owner")
    monkeypatch.setattr(
        review.bili_comment,
        "load_cookie_map",
        lambda: {"bili_jct": "csrf", "DedeUserID": "owner"},
    )
    monkeypatch.setattr(review.bili_comment, "get_aid", lambda bvid, cookies: 42)

    class Comment:
        rpid = "123456"
        mid = "owner"

    monkeypatch.setattr(
        review.bili_comment,
        "list_comments",
        lambda bvid, cookies, max_pages=5: [Comment()],
    )
    monkeypatch.setattr(
        review.bili_comment,
        "find_comment_by_rpid",
        lambda bvid, rpid, cookies: (
            {"exists": False, "code": 12006}
            if deleted
            else {"exists": True, "mid": "owner", "message": message}
        ),
    )
    monkeypatch.setattr(
        review.bili_comment,
        "delete_comment",
        lambda bvid, rpid, cookies: (deleted.append(rpid) or {"code": 0, "message": ""}),
    )
    monkeypatch.setattr(
        review,
        "apply_comment",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("delete-only must not republish")),
    )

    result = review.cleanup_duplicates_and_retry_without_artist(
        "BV1DeleteOnly", tmp_path, delete_only=True
    )

    assert deleted == ["123456"]
    assert result["status"] == "deleted"
    assert result["deleted_rpids"] == ["123456"]
    assert result["verification"] == {
        "ok": True,
        "detail": "删除后回读确认目标不存在",
        "checked_at": result["verification"]["checked_at"],
    }
    assert result["rpids"] == []
    assert result["delete_results"] == [{"rpid": "123456", "response": {"code": 0, "message": ""}}]


def test_approve_comment_rejects_real_deleted_terminal_record(tmp_path: Path):
    """A delete-only record must not be revived by the normal approve/apply path."""
    bvid = "BV1ZehV6LEMc"
    message = "0:22:30 02. God knows... - 平野綾"
    payload = {
        "bvid": bvid,
        "yt_id": "OW_iFx4GK-8",
        "title": "✧歌枠コラボ✧にじゅな＆稍麦で最高の夜へ！【にじゅな】#ややにじゅ",
        "draft_messages": [message],
        "draft_song_count": 1,
        "source_text": "25:39、52:40ここ好き！！！",
        "upgrade_mode": False,
    }
    review.queue_comment(payload, tmp_path)
    item = review.load_comment(bvid, tmp_path)
    item.update({
        "status": "deleted",
        "approved_messages": [message],
        "rpids": [],
        "previous_rpids": ["316404618993"],
        "deleted_rpids": ["316404618993"],
        "cleanup_note": "按用户要求删除，未重发",
    })
    review._write_json(review.review_dir(tmp_path) / f"{bvid}.json", item)

    with pytest.raises(RuntimeError, match="deleted 是终态"):
        review.approve_comment(bvid, [message], tmp_path)

    unchanged = review.load_comment(bvid, tmp_path)
    assert unchanged["status"] == "deleted"
    assert unchanged["deleted_rpids"] == ["316404618993"]
    assert unchanged["cleanup_note"] == "按用户要求删除，未重发"


def test_list_comments_ignores_messages_json_array(tmp_path: Path):
    review.review_dir(tmp_path).joinpath("notes.messages.json").write_text("[]", encoding="utf-8")
    payload = {
        "bvid": "BV1ListGuard",
        "title": "title",
        "part_date": "2026-10-03",
        "collection": "直播",
        "source_text": "raw",
        "draft_messages": ["0:01:00 01. A - B"],
        "draft_song_count": 1,
    }
    review.queue_comment(payload, tmp_path)

    assert [item["bvid"] for item in review.list_comments(data_dir=tmp_path)] == ["BV1ListGuard"]


def test_reverify_records_missing_rpid_without_republish(tmp_path: Path, monkeypatch):
    payload = {
        "bvid": "BV1MissingRpid",
        "yt_id": "yt-missing-rpid",
        "title": "missing rpid",
        "draft_messages": ["0:01:00 01. A - B"],
        "draft_song_count": 1,
        "source_text": "0:01:00 A / B",
        "upgrade_mode": False,
    }
    review.queue_comment(payload, tmp_path)
    review.approve_comment("BV1MissingRpid", payload["draft_messages"], tmp_path)
    item = review.load_comment("BV1MissingRpid", tmp_path)
    item.update(
        {
            "status": "applied_unverified",
            "rpids": ["316276398065"],
            "verification": {"ok": False, "detail": "回读缺失", "checked_at": "old"},
        }
    )
    review._write_json(review.review_dir(tmp_path) / "BV1MissingRpid.json", item)

    publish_calls = []
    monkeypatch.setattr(review.bili_comment, "load_cookie_map", lambda: {})
    monkeypatch.setattr(review, "verify_own_comments", lambda *args, **kwargs: (False, "回读缺失 1/1 条"))
    monkeypatch.setattr(
        review.bili_comment,
        "find_comment_by_rpid",
        lambda bvid, rpid, cookies: {
            "rpid": rpid,
            "exists": False,
            "code": 12006,
            "message": "没有该评论",
        },
    )
    monkeypatch.setattr(
        review.bili_comment,
        "post_comment_with_replies",
        lambda *args, **kwargs: publish_calls.append(args),
    )

    result = review.reverify_applied("BV1MissingRpid", tmp_path)

    assert result["status"] == "applied_unverified"
    assert result["verification"]["failure_kind"] == "recorded_rpid_missing"
    assert result["verification"]["rpid_checks"][0]["code"] == 12006
    assert "code 12006 没有该评论" in result["verification"]["detail"]
    assert publish_calls == []


def test_reapprove_rejected_repairs_invisible_comment_once(tmp_path: Path, monkeypatch):
    original = "3:26:22 01. シカせんべいのうた - 鹿乃子のこ(潘めぐみ), 虎視虎子(藤田咲)"
    corrected = "3:26:22 01. シカせんべいのうた - 潘めぐみ, 藤田咲"
    payload = {
        "bvid": "BV1RejectedRepost",
        "yt_id": "yt-rejected-repost",
        "title": "rejected repost",
        "draft_messages": [original],
        "draft_song_count": 1,
        "source_text": "3:26:22 シカせんべいのうた / 鹿乃子のこ(潘めぐみ), 虎視虎子(藤田咲)",
        "upgrade_mode": False,
    }
    review.queue_comment(payload, tmp_path)
    review.approve_comment("BV1RejectedRepost", [original], tmp_path)
    item = review.load_comment("BV1RejectedRepost", tmp_path)
    item.update(
        {
            "status": "applied_unverified",
            "rpids": ["rejected-rpid"],
            "verification": {
                "ok": False,
                "failure_kind": "recorded_rpid_not_in_readback",
                "detail": "顶层不可见",
            },
        }
    )
    review._write_json(review.review_dir(tmp_path) / "BV1RejectedRepost.json", item)

    captured = []

    def fake_apply(bvid, data_dir=None, dry_run=False):
        current = review.load_comment(bvid, data_dir)
        assert current["status"] == "approved"
        captured.append(current["approved_messages"])
        current.update({"status": "applied", "rpids": ["visible-rpid"]})
        review._write_json(review.review_dir(data_dir) / f"{bvid}.json", current)
        return current

    monkeypatch.setattr(review, "apply_comment", fake_apply)
    result = review.reapprove_rejected(
        "BV1RejectedRepost",
        [corrected],
        tmp_path,
    )

    assert result["status"] == "applied"
    assert captured == [[corrected]]
    assert result["rejected_rpids"] == ["rejected-rpid"]
    assert result["previous_rpids"] == ["rejected-rpid"]
    assert result["rejected_reapproved"] is True


def test_cleanup_rejected_duplicate_deletes_only_old_comment(tmp_path: Path, monkeypatch):
    original = "3:26:22 01. シカせんべいのうた - 鹿乃子のこ(潘めぐみ), 虎視虎子(藤田咲)"
    corrected = "3:26:22 01. シカせんべいのうた - 潘めぐみ, 藤田咲"
    payload = {
        "bvid": "BV1DeleteOldCredit",
        "title": "delete old credit",
        "draft_messages": [original],
        "draft_song_count": 1,
        "source_text": "3:26:22 シカせんべいのうた / 鹿乃子のこ(潘めぐみ), 虎視虎子(藤田咲)",
    }
    review.queue_comment(payload, tmp_path)
    review.approve_comment("BV1DeleteOldCredit", [corrected], tmp_path)
    item = review.load_comment("BV1DeleteOldCredit", tmp_path)
    item.update(
        {
            "status": "applied_unverified",
            "rpids": ["new-rpid"],
            "rejected_rpids": ["old-rpid"],
            "rejected_reapproved": True,
            "verification": {"ok": False, "failure_kind": "recorded_rpid_not_in_readback"},
        }
    )
    review._write_json(review.review_dir(tmp_path) / "BV1DeleteOldCredit.json", item)

    class Comment:
        def __init__(self, rpid):
            self.rpid = rpid
            self.mid = "owner"

    deleted = []
    monkeypatch.setattr(review.config, "owner_mid", lambda: "owner")
    monkeypatch.setattr(review.bili_comment, "load_cookie_map", lambda: {"bili_jct": "csrf", "DedeUserID": "owner"})
    monkeypatch.setattr(review.bili_comment, "get_aid", lambda bvid, cookies: 42)
    monkeypatch.setattr(
        review.bili_comment,
        "list_comments",
        lambda bvid, cookies, max_pages=5: [Comment("old-rpid"), Comment("new-rpid")],
    )
    monkeypatch.setattr(
        review.bili_comment,
        "find_comment_by_rpid",
        lambda bvid, rpid, cookies: {
            "exists": True,
            "mid": "owner",
            "message": original if rpid == "old-rpid" else corrected,
        },
    )
    monkeypatch.setattr(
        review.bili_comment,
        "delete_comment",
        lambda bvid, rpid, cookies: (deleted.append(rpid) or {"code": 0}),
    )

    def fake_reverify(bvid, data_dir=None):
        current = review.load_comment(bvid, data_dir)
        current.update({"status": "applied", "verification": {"ok": True}})
        return current

    monkeypatch.setattr(review, "reverify_applied", fake_reverify)

    result = review.cleanup_duplicates_and_retry_without_artist("BV1DeleteOldCredit", tmp_path)

    assert deleted == ["old-rpid"]
    assert result["status"] == "applied"
    assert result["rpids"] == ["new-rpid"]
    assert result["approved_messages"] == [corrected]


def test_republish_corrected_deletes_old_then_reposts(tmp_path: Path, monkeypatch):
    message = "0:01:00 01. バラライカ - 月島きらり"
    corrected = "0:01:00-0:04:30 01. バラライカ - 月島きらり"
    payload = {
        "bvid": "BV1Republish",
        "yt_id": "yt-republish",
        "title": "republish corrected",
        "draft_messages": [message],
        "draft_song_count": 1,
        "source_text": message,
        "upgrade_mode": False,
    }
    review.queue_comment(payload, tmp_path)
    review.approve_comment("BV1Republish", [message], tmp_path)
    item = review.load_comment("BV1Republish", tmp_path)
    item.update({"status": "applied", "rpids": ["123456"], "verification": {"ok": True}})
    review._write_json(review.review_dir(tmp_path) / "BV1Republish.json", item)

    deleted = []
    monkeypatch.setattr(review.config, "owner_mid", lambda: "owner")
    monkeypatch.setattr(
        review.bili_comment,
        "load_cookie_map",
        lambda: {"bili_jct": "csrf", "DedeUserID": "owner"},
    )
    monkeypatch.setattr(review.bili_comment, "get_aid", lambda bvid, cookies: 42)

    monkeypatch.setattr(review.bili_comment,"_request_json",lambda *_:{"code":0,"data":{"page":{"num":1,"size":20,"count":1},"replies":[{"rpid":123456,"member":{"mid":"owner"}}]}})

    class Comment:
        rpid = "123456"
        mid = "owner"

    monkeypatch.setattr(
        review.bili_comment,
        "list_comments",
        lambda bvid, cookies, max_pages=5: [Comment()],
    )
    monkeypatch.setattr(
        review.bili_comment,
        "find_comment_by_rpid",
        lambda bvid, rpid, cookies: (
            {"exists": False, "code": 12006}
            if deleted
            else {"exists": True, "code":0, "mid": "owner", "message": message}
        ),
    )
    monkeypatch.setattr(
        review.bili_comment,
        "delete_comment",
        lambda bvid, rpid, cookies: (deleted.append(rpid) or {"code": 0, "message": ""}),
    )
    published = []
    monkeypatch.setattr(
        review,
        "apply_comment",
        lambda bvid, data_dir=None, **kw: published.append(review.load_comment(bvid, data_dir))
        or dict(published[-1], status="applied", verification={"ok": True}),
    )

    result = review.republish_corrected("BV1Republish", [corrected], tmp_path)

    assert deleted == ["123456"]
    assert result["status"] == "applied"
    republished = review.load_comment("BV1Republish", tmp_path)
    assert republished["approved_messages"] == [corrected]
    assert republished["previous_rpids"] == ["123456"]
    assert republished["corrected_republish"] is True
    assert published[0]["approved_messages"] == [corrected]


def test_republish_corrected_refuses_identical_message(tmp_path: Path):
    message = "0:01:00 01. バラライカ - 月島きらり"
    payload = {
        "bvid": "BV1RepublishSame",
        "yt_id": "yt-republish-same",
        "title": "republish same",
        "draft_messages": [message],
        "draft_song_count": 1,
        "source_text": message,
        "upgrade_mode": False,
    }
    review.queue_comment(payload, tmp_path)
    review.approve_comment("BV1RepublishSame", [message], tmp_path)
    item = review.load_comment("BV1RepublishSame", tmp_path)
    item.update({"status": "applied", "rpids": ["123456"], "verification": {"ok": True}})
    review._write_json(review.review_dir(tmp_path) / "BV1RepublishSame.json", item)

    with pytest.raises(RuntimeError, match="与原发布内容相同"):
        review.republish_corrected("BV1RepublishSame", [message], tmp_path)


def test_like_apply_sleeps_only_after_real_action(tmp_path: Path):
    """8 秒频控只在真实点赞后消耗，最后一条之后不再空等。"""
    path = tmp_path / "like_review.json"
    fetched_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S%z")
    like_review.merge_candidates(
        [
            {"oid": 1, "rpid": 101, "content": "a", "queued_at": fetched_at},
            {"oid": 2, "rpid": 102, "content": "b", "queued_at": fetched_at},
            {"oid": 3, "rpid": 103, "content": "c", "queued_at": fetched_at},
        ],
        path,
    )
    like_review.approve(["101", "102", "103"], path)
    sleeps: list[float] = []

    result = like_review.apply_approved(
        lambda oid, rpid: rpid == 201,
        lambda oid, rpid: {"code": 0},
        path,
        sleep=sleeps.append,
    )

    assert result["liked"] == 3
    assert result["failed"] == 0
    assert sleeps == [8, 8]


def test_like_apply_does_not_sleep_when_already_liked(tmp_path: Path):
    """已赞跳过不消耗 8 秒频控，避免挤占 180 秒新鲜度窗口。"""
    path = tmp_path / "like_review.json"
    fetched_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S%z")
    like_review.merge_candidates(
        [
            {"oid": 1, "rpid": 201, "content": "a", "queued_at": fetched_at},
            {"oid": 2, "rpid": 202, "content": "b", "queued_at": fetched_at},
        ],
        path,
    )
    like_review.approve(["201", "202"], path)
    sleeps: list[float] = []

    result = like_review.apply_approved(
        lambda oid, rpid: rpid == 201,
        lambda oid, rpid: {"code": 0},
        path,
        sleep=sleeps.append,
        liked_set={"201"},
    )

    assert result["skipped"] == 1
    assert result["liked"] == 1
    assert sleeps == []


def test_like_apply_live_state_overrides_stale_liked_set(tmp_path: Path):
    path = tmp_path / "like_review.json"
    like_review.merge_candidates([{"oid": 5, "rpid": 205, "content": "missed"}], path)
    like_review.approve(["205"], path)
    sent = []
    liked = {"205"}

    result = like_review.apply_approved(
        lambda oid, rpid: False,
        lambda oid, rpid: (sent.append(rpid) or {"code": 0}),
        path,
        liked_set=liked,
        save_liked_set=lambda: None,
        sleep=lambda _: None,
    )

    assert result["liked"] == 1
    assert sent == [205]
    assert liked == {"205"}


def test_republish_corrected_allows_consecutive_explicit_corrections(tmp_path: Path, monkeypatch):
    """每次显式修正都重新走门禁；历史 rpid 与次数必须累计。"""
    bvid = "BV1RepublishTwice"
    first = "0:01:00 01. バラライカ - 月島きらり"
    second = "0:01:00 01. バラライカ - 月島きらり" + "\n0:04:00 02. あくび"
    third = second + "\n0:07:00 03. 焼肉屋の話"
    payload = {"bvid": bvid, "yt_id": "yt-twice", "title": "twice", "source_text": first}
    review.queue_comment(payload, tmp_path)
    review.approve_comment(bvid, [second], tmp_path)
    item = review.load_comment(bvid, tmp_path)
    item.update({
        "status": "applied",
        "rpids": ["current-rpid"],
        "verification": {"ok": True},
        "corrected_republish": True,
        "correction_count": 1,
        "previous_rpids": ["older-rpid"],
        "deleted_rpids": ["older-rpid"],
    })
    review._write_json(review.review_dir(tmp_path) / f"{bvid}.json", item)

    delete_calls = []
    monkeypatch.setattr(
        review,
        "_delete_replacement_targets",
        lambda called_bvid, item, messages, rpids, data_dir: delete_calls.append(called_bvid)
        or ["current-rpid"],
    )

    def fake_apply(called_bvid, data_dir=None, dry_run=False, **kw):
        current = review.load_comment(called_bvid, data_dir)
        current.update({"status": "applied", "verification": {"ok": True}})
        review._write_json(review.review_dir(data_dir) / f"{called_bvid}.json", current)
        return current

    monkeypatch.setattr(review, "apply_comment", fake_apply)

    result = review.republish_corrected(bvid, [third], tmp_path)

    assert delete_calls == [bvid]
    assert result["status"] == "applied"
    assert result["correction_count"] == 2
    assert result["previous_rpids"] == ["older-rpid", "current-rpid"]
    assert result["deleted_rpids"] == ["older-rpid", "current-rpid"]

def test_r20_actual_approve_cli_uses_rule_without_publishing(tmp_path):
    import os
    import subprocess
    import sys

    # This is the actual approval module entrypoint against an isolated local queue.
    bvid = "BV1AliasFixture"
    raw = "0:17:42 03. G-行為 - RADWIMPS\n0:22:00 04. D-tecnoLife - UVERworld"
    review.queue_comment({"bvid": bvid, "draft_messages": [raw]}, tmp_path)
    messages = tmp_path / "fixture-messages.json"
    messages.write_text(json.dumps([raw], ensure_ascii=False), encoding="utf-8")
    env = dict(os.environ, DATA_DIR=str(tmp_path))
    result = subprocess.run(
        [sys.executable, "-m", "yt_comment_automation.review_cli", "approve",
         "--bvid", bvid, "--messages-file", str(messages), "--reviewer", "offline-test"],
        env=env, capture_output=True, text=True, check=True,
    )
    assert json.loads(result.stdout)["status"] == "approved"
    stored = review.load_comment(bvid, tmp_path)
    assert stored["draft_messages"] == [raw]
    assert stored["approved_messages"] == [raw.replace("G-行為", "G行為")]
    assert stored["song_count"] == 2
    assert not stored.get("rpids")


def test_apply_refuses_legacy_upgrade_without_cookie_or_writes(tmp_path, monkeypatch):
    from unittest.mock import Mock

    item = {"status": "approved", "approved_messages": ["0:00:01 01. Song"],
            "upgrade_mode": True, "existing_rpid": "42"}
    monkeypatch.setattr(review, "load_comment", lambda *_: item)
    forbid = Mock(side_effect=AssertionError("legacy upgrade must not reach external actions"))
    monkeypatch.setattr(review.bili_comment, "load_cookie_map", forbid)
    monkeypatch.setattr(review.bili_comment, "delete_comment", forbid)
    monkeypatch.setattr(review.bili_comment, "post_comment_with_replies", forbid)
    with pytest.raises(RuntimeError, match="已有评论"):
        review.apply_comment("BV1234567890", tmp_path)
    assert item["status"] == "approved"
    forbid.assert_not_called()


def test_archive_apply_preserves_owner_comment_added_after_approval(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    item = {"status": "approved", "approved_messages": ["0:00:01 01. Song"],
            "reviewer": "archive-auto"}
    monkeypatch.setattr(review, "load_comment", lambda *_: item)
    monkeypatch.setattr(review.config, "owner_mid", lambda: "123")
    monkeypatch.setattr(review.bili_comment, "load_cookie_map", lambda: {"DedeUserID": "123"})
    monkeypatch.setattr(review.bili_comment, "get_aid", lambda *_: 7)
    monkeypatch.setattr(review.bili_comment, "_request_json", lambda *_: {"code": 0, "data": {"page": {"num": 1, "size": 20, "count": 1}, "replies": [{"rpid": 42, "member": {"mid": 123}}]}})
    forbid = Mock(side_effect=AssertionError("newly found owner comment must be preserved"))
    monkeypatch.setattr(review.bili_comment, "delete_comment", forbid)
    monkeypatch.setattr(review.bili_comment, "post_comment_with_replies", forbid)
    with pytest.raises(RuntimeError, match="已有评论"):
        review.apply_comment("BV1234567890", tmp_path)
    assert item["status"] == "approved"
    forbid.assert_not_called()
