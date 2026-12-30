"""Offline regression for first-post preservation; no live HTTP."""
from unittest.mock import Mock
import pytest
from yt_comment_automation import review, bili_comment


def page(replies, count=None, num=1):
    return {"code": 0, "data": {"page": {"num": num, "size": 20, "count": len(replies) if count is None else count}, "replies": replies}}


def comment(rpid=1, mid=123):
    return {"rpid": rpid, "member": {"mid": mid}}


@pytest.mark.parametrize("reviewer,corrected", [("codex", False), ("archive-auto", False), ("codex", True)])
@pytest.mark.parametrize("response,kind", [
    (page([comment()]), "已有评论"),
    ({"code": 0, "data": {}}, "未完整检查"),
    ({"code": -412}, "未完整检查"),
    (page([], count=1), "未完整检查"),
    (page([comment(mid=999)], count=2), "未完整检查"),
    (page([{"rpid": 1}], count=1), "未完整检查"),
])
def test_post_blocked_on_own_or_incomplete(monkeypatch, tmp_path, reviewer, corrected, response, kind):
    item = {"status": "approved", "approved_messages": ["0:00:01 01. Song"], "reviewer": reviewer, "corrected_republish": corrected}
    monkeypatch.setattr(review, "load_comment", lambda *_: item)
    monkeypatch.setattr(review.config, "owner_mid", lambda: "123")
    monkeypatch.setattr(bili_comment, "load_cookie_map", lambda: {"DedeUserID": "123"})
    monkeypatch.setattr(bili_comment, "get_aid", lambda *_: 7)
    monkeypatch.setattr(bili_comment, "_request_json", lambda *_: response)
    forbidden = Mock(side_effect=AssertionError("POST/delete forbidden"))
    monkeypatch.setattr(bili_comment, "post_comment_with_replies", forbidden)
    monkeypatch.setattr(bili_comment, "delete_comment", forbidden)
    with pytest.raises(RuntimeError, match=kind):
        review.apply_comment("BV1234567890", tmp_path)
    assert item["status"] == "approved"
    assert kind in item["error"]
    forbidden.assert_not_called()


@pytest.mark.parametrize("reviewer,corrected", [("codex", False), ("archive-auto", False), ("codex", True)])
@pytest.mark.parametrize("response", [page([]), page(None,count=0), page([comment(mid=999)])])
def test_clean_read_reaches_mock_post(monkeypatch, tmp_path, reviewer, corrected, response):
    item = {"status": "approved", "approved_messages": ["0:00:01 01. Song"], "reviewer": reviewer, "corrected_republish": corrected}
    monkeypatch.setattr(review, "load_comment", lambda *_: item)
    monkeypatch.setattr(review.config, "owner_mid", lambda: "123")
    monkeypatch.setattr(bili_comment, "load_cookie_map", lambda: {"DedeUserID": "123"})
    monkeypatch.setattr(bili_comment, "get_aid", lambda *_: 7)
    monkeypatch.setattr(bili_comment, "_request_json", lambda *_: response)
    post = Mock(side_effect=RuntimeError("MOCK_POST_ONLY"))
    monkeypatch.setattr(bili_comment, "post_comment_with_replies", post)
    with pytest.raises(RuntimeError, match="MOCK_POST_ONLY"):
        review.apply_comment("BV1234567890", tmp_path)
    post.assert_called_once()


def test_cap_owner_and_clean_multi_page(monkeypatch):
    monkeypatch.setattr(bili_comment.config, "owner_mid", lambda: "123")
    monkeypatch.setattr(bili_comment, "get_aid", lambda *_: 7)
    rows = [comment(i+1,999) for i in range(20)]
    for count,last,should_pass in [(61, [comment(i+41,999) for i in range(20)],False),(21,[comment(21,999)],True),(21,[comment(21,123)],False)]:
        responses = iter([page(rows,count=count),page(last,count=count,num=2)] if count==21 else [page(rows,count=count),page([comment(i+21,999) for i in range(20)],count=count,num=2),page(last,count=count,num=3)])
        monkeypatch.setattr(bili_comment, "_request_json", lambda *_: next(responses))
        if should_pass:
            bili_comment.ensure_no_own_comment_for_publish("BV1234567890", {"DedeUserID":"123"})
        else:
            with pytest.raises(RuntimeError):
                bili_comment.ensure_no_own_comment_for_publish("BV1234567890", {"DedeUserID":"123"})


def test_pinned_owner_is_preserved(monkeypatch):
    monkeypatch.setattr(bili_comment.config, "owner_mid", lambda: "123")
    monkeypatch.setattr(bili_comment, "get_aid", lambda *_: 7)
    data = page([]); data["data"]["upper"] = {"top": comment()}
    monkeypatch.setattr(bili_comment, "_request_json", lambda *_: data)
    with pytest.raises(RuntimeError, match="已有评论"):
        bili_comment.ensure_no_own_comment_for_publish("BV1234567890", {"DedeUserID":"123"})
