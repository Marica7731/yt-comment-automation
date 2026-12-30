"""Regression through real replacement entry points, all API operations mocked."""
from unittest.mock import Mock
import pytest
from yt_comment_automation import review, bili_comment

BV = "BV1234567890"
OLD = "0:01:00 01. Song - Artist"
NEW = "0:01:00-0:04:30 01. Song - Artist"

def row(rpid, mid=123):
    return {"rpid": rpid, "member": {"mid": mid}}

def page(rows, count=None):
    return {"code": 0, "data": {"page": {"num": 1, "size": 20, "count": len(rows) if count is None else count}, "replies": rows}}

@pytest.fixture
def setup(monkeypatch, tmp_path):
    state = {"rpids": {"101": OLD}, "extra": {}, "incomplete": False, "post_read_code": 12006, "calls": []}
    monkeypatch.setattr(review.config, "owner_mid", lambda: "123")
    monkeypatch.setattr(bili_comment, "load_cookie_map", lambda: {"DedeUserID": "123", "bili_jct": "mock"})
    monkeypatch.setattr(bili_comment, "get_aid", lambda *_: 7)
    def request(url, cookies, referer, data=None):
        assert data is None, "real API write forbidden"
        assert url.startswith(bili_comment.REPLY_LIST_API+"?")
        rows=[dict(row(int(k)),content={"message":v}) for k,v in (state["rpids"] | state["extra"]).items()]
        if "&pn=1&" not in url: return page([])
        return page(rows, count=len(rows)+1 if state["incomplete"] else len(rows))
    monkeypatch.setattr(bili_comment, "_request_json", request)
    def find(_bvid, rpid, _cookies):
        records=state["rpids"] | state["extra"]
        return {"exists": True,"code": 0,"mid":"123","message":records[rpid]} if rpid in records else {"exists":False,"code":state["post_read_code"]}
    monkeypatch.setattr(bili_comment,"find_comment_by_rpid",find)
    def delete(_bvid,rpid,_cookies):
        state["calls"].append(("delete",rpid));state["rpids"].pop(rpid);return {"code":0}
    monkeypatch.setattr(bili_comment,"delete_comment",delete)
    def post(_bvid,message,_cookies):
        state["calls"].append(("post",message));state["rpids"]["303"]=message;return [{"code":0,"data":{"rpid":"303"}}]
    monkeypatch.setattr(bili_comment,"post_comment_with_replies",post)
    monkeypatch.setattr(review,"_send_apply_feishu_notification",lambda *_: {})
    monkeypatch.setattr(review.notify,"git_summary",lambda: "mock")
    def store(old=OLD,status="applied_unverified",rpids=None,previous=None):
        item={"bvid":BV,"status":status,"approved_messages":[old],"rpids":rpids or ["101"],"previous_rpids":previous or []}
        review._write_json(review.review_dir(tmp_path)/f"{BV}.json",item)
        return item
    state["store"]=store;state["path"]=tmp_path;store();return state

def invoke(state,kind,corrected=NEW):
    if kind=="correction": return review.republish_corrected(BV,[corrected],state["path"])
    return review.cleanup_duplicates_and_retry_without_artist(BV,state["path"])

@pytest.mark.parametrize("kind",["correction","cleanup"])
@pytest.mark.parametrize("fault",["extra","incomplete","wrong_content"])
def test_before_deletion_failure_has_zero_writes(setup,kind,fault):
    if fault=="extra": setup["extra"]["202"]="manual keep"
    elif fault=="incomplete": setup["incomplete"]=True
    else: setup["rpids"]["101"]="wrong content"
    before=review.load_comment(BV,setup["path"])
    with pytest.raises(RuntimeError): invoke(setup,kind)
    assert setup["calls"]==[]
    assert review.load_comment(BV,setup["path"])==before

def test_cleanup_noop_before_deletion(setup):
    old="0:01:00 01. Song";setup["store"](old);setup["rpids"]["101"]=old
    with pytest.raises(RuntimeError): invoke(setup,"cleanup")
    assert setup["calls"]==[]

@pytest.mark.parametrize("kind",["correction","cleanup"])
def test_normalization_failure_precedes_deletion(monkeypatch,setup,kind):
    monkeypatch.setattr(review,"_normalize_publish_batches",Mock(side_effect=RuntimeError("invalid grouping")))
    with pytest.raises(RuntimeError): invoke(setup,kind)
    assert setup["calls"]==[]

@pytest.mark.parametrize("kind",["correction","cleanup"])
def test_ambiguous_delete_read_never_posts_or_retries(setup,kind):
    setup["post_read_code"]=-412
    with pytest.raises(RuntimeError): invoke(setup,kind)
    assert setup["calls"]==[("delete","101")]
    item=review.load_comment(BV,setup["path"])
    assert item["status"]=="applied_unverified" and item["replacement_delete_uncertain"]
    with pytest.raises(RuntimeError): invoke(setup,kind)
    assert setup["calls"]==[("delete","101")]

@pytest.mark.parametrize("kind",["correction","cleanup"])
def test_exact_target_complete_read_allows_expected_replacement(setup,kind):
    result=invoke(setup,kind)
    assert result["status"]=="applied", result.get("verification")
    assert setup["calls"]==[("delete","101"),("post",NEW if kind=="correction" else "0:01:00 01. Song")]
    assert "101" in result["deleted_rpids"]


def test_recorded_reply_not_in_top_list_is_not_deletable(setup):
    setup["store"](rpids=["101","404"])
    from unittest.mock import patch
    original=bili_comment.find_comment_by_rpid
    with patch.object(bili_comment,"find_comment_by_rpid",lambda b,r,c: {"exists":True,"code":0,"mid":"123","message":OLD} if r=="404" else original(b,r,c)):
        with pytest.raises(RuntimeError,match="顶层删除目标"):
            invoke(setup,"correction")
    assert setup["calls"]==[]


def test_normalized_noop_and_empty_song_reject_before_delete(monkeypatch,setup):
    monkeypatch.setattr(review,"_normalize_publish_batches",lambda *_:[OLD])
    with pytest.raises(RuntimeError,match="与原发布内容相同"):
        invoke(setup,"correction")
    monkeypatch.setattr(review,"_normalize_publish_batches",lambda *_:["no timestamp"])
    with pytest.raises(RuntimeError,match="缺少可发布歌曲"):
        invoke(setup,"correction")
    assert setup["calls"]==[]


def test_uncertain_deleted_state_blocks_direct_apply(setup):
    setup["post_read_code"]=-412
    with pytest.raises(RuntimeError): invoke(setup,"correction")
    item=review.load_comment(BV,setup["path"]);item["status"]="approved"
    review._write_json(review.review_dir(setup["path"])/f"{BV}.json",item)
    with pytest.raises(RuntimeError,match="删除状态不确定"):
        review.apply_comment(BV,setup["path"])
    assert setup["calls"]==[("delete","101")]


def test_transport_failure_after_delete_is_not_confirmed(monkeypatch,setup):
    original=bili_comment.find_comment_by_rpid
    def flaky(b,r,c):
        if setup["calls"]: raise OSError("mock lost readback")
        return original(b,r,c)
    monkeypatch.setattr(bili_comment,"find_comment_by_rpid",flaky)
    with pytest.raises(RuntimeError,match="待核对"):
        invoke(setup,"correction")
    item=review.load_comment(BV,setup["path"])
    assert item["replacement_delete_uncertain"] and item["rpids"]==["101"] and item["deleted_rpids"]==[]
    assert item["delete_results"][0]["response"]["code"]==0
    assert setup["calls"]==[("delete","101")]


def test_owner_appears_after_confirmed_delete_final_guard_still_holds(monkeypatch,setup):
    original=bili_comment.delete_comment
    def delete_then_other(b,r,c):
        response=original(b,r,c);setup["extra"]["202"]="manual keep";return response
    monkeypatch.setattr(bili_comment,"delete_comment",delete_then_other)
    with pytest.raises(RuntimeError,match="已有评论"):
        invoke(setup,"correction")
    item=review.load_comment(BV,setup["path"])
    assert item["status"]=="applied_unverified" and not item["replacement_delete_uncertain"]
    assert item["replacement_requires_reconcile"] and not item["replacement_post_attempted"]
    assert item["replacement_publish_state"]=="blocked_before_post" and not item["verification"]["ok"]
    assert item["replacement_old_messages"]==[OLD] and item["replacement_requested_messages"]==[NEW]
    with pytest.raises(RuntimeError,match="替换待核对"): review.apply_comment(BV,setup["path"])
    assert item["deleted_rpids"]==["101"] and item["delete_results"][0]["post_delete"]["code"]==12006
    assert setup["calls"]==[("delete","101")] and setup["extra"]=={"202":"manual keep"}


def test_partial_multiple_target_delete_retains_confirmed_and_uncertain_receipts(monkeypatch,setup):
    setup["store"](rpids=["101","102"]);setup["rpids"]["102"]=OLD
    item=review.load_comment(BV,setup["path"]);item["verification"]={"ok":True}
    review._write_json(review.review_dir(setup["path"])/f"{BV}.json",item)
    original=bili_comment.find_comment_by_rpid
    def flaky(b,r,c):
        if r=="102" and r not in setup["rpids"]: return {"exists":False,"code":-412}
        return original(b,r,c)
    monkeypatch.setattr(bili_comment,"find_comment_by_rpid",flaky)
    with pytest.raises(RuntimeError,match="待核对"):
        invoke(setup,"cleanup")
    item=review.load_comment(BV,setup["path"])
    assert item["status"]=="applied_unverified" and item["verification"]["ok"] is False
    assert item["replacement_delete_uncertain"] and not item["replacement_delete_verified"]
    assert item["rpids"]==["102"] and item["deleted_rpids"]==["101"]
    assert [r["post_delete"]["code"] for r in item["delete_results"]]==[12006,-412]
    assert setup["calls"]==[("delete","101"),("delete","102")]
    with pytest.raises(RuntimeError,match="删除状态不确定"):
        invoke(setup,"cleanup")
    assert setup["calls"]==[("delete","101"),("delete","102")]


def test_post_exception_after_confirmed_delete_requires_reconciliation(monkeypatch,setup):
    def unknown_post(bvid,message,cookies):
        setup["calls"].append(("post_attempt",message));raise OSError("mock POST response lost")
    monkeypatch.setattr(bili_comment,"post_comment_with_replies",unknown_post)
    with pytest.raises(OSError,match="response lost"): invoke(setup,"correction")
    item=review.load_comment(BV,setup["path"])
    assert item["status"]=="applied_unverified" and item["replacement_post_attempted"]
    assert item["replacement_requires_reconcile"] and item["replacement_publish_state"]=="post_attempted_unverified"
    assert item["deleted_rpids"]==["101"] and item["replacement_old_messages"]==[OLD]
    with pytest.raises(RuntimeError,match="替换待核对"): review.apply_comment(BV,setup["path"])
    assert setup["calls"]==[("delete","101"),("post_attempt",NEW)]
