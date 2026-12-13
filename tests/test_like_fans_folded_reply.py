"""Regression coverage for folded msgfeed replies and external like state."""

from __future__ import annotations

import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _load_functions(names: set[str], namespace: dict):
    tree = ast.parse((ROOT / "like_fans.py").read_text(encoding="utf-8"))
    functions = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in names
    ]
    assert {node.name for node in functions} == names
    module = ast.Module(body=functions, type_ignores=[])
    ast.fix_missing_locations(module)
    exec(compile(module, str(ROOT / "like_fans.py"), "exec"), namespace)
    return namespace




def test_msgfeed_scan_follows_notification_cursor_pages():
    calls = []

    def fetch(cursor_id=None, cursor_time=None):
        calls.append((cursor_id, cursor_time))
        if cursor_id is None:
            return ([{"page": 1}], {"id": 10, "time": 100, "is_end": False})
        return ([{"page": 2}], {"id": 20, "time": 80, "is_end": True})

    namespace = _load_functions(
        {"fetch_msgfeed_pages"},
        {
            "fetch_msgfeed_page": fetch,
            "MSGFEED_MAX_PAGES": 10,
        },
    )

    pages = namespace["fetch_msgfeed_pages"]()

    assert pages == [[{"page": 1}], [{"page": 2}]]
    assert calls == [(None, None), (10, 100)]


def test_msgfeed_commenter_reads_bilibili_nickname_and_legacy_fields():
    namespace = _load_functions({"msgfeed_commenter"}, {})

    assert namespace["msgfeed_commenter"](
        {"user": {"mid": 123, "nickname": "留言者昵称"}}
    ) == "留言者昵称"
    assert namespace["msgfeed_commenter"](
        {"user": {"uname": "legacy uname"}}
    ) == "legacy uname"
    assert namespace["msgfeed_commenter"](
        {"item": {"member": {"name": "nested member"}}}
    ) == "nested member"
    assert namespace["msgfeed_commenter"]({"user": {"mid": 123}}) == ""


def test_comment_metadata_from_state_read_fills_missing_commenter_and_time():
    metadata = {}
    namespace = _load_functions(
        {"remember_comment_metadata", "attach_like_comment_metadata"},
        {"comment_metadata_by_rpid": metadata},
    )

    namespace["remember_comment_metadata"](
        {
            "rpid": 901,
            "ctime": 1700000000,
            "member": {"uname": "真实用户名"},
            "content": {"message": "来自评论详情"},
        }
    )
    rows = [{"rpid": "901", "commenter": "", "content": "来自消息提醒"}]
    namespace["attach_like_comment_metadata"](rows)

    assert rows == [
        {
            "rpid": "901",
            "commenter": "真实用户名",
            "content": "来自消息提醒",
            "ctime": 1700000000,
        }
    ]


def test_candidate_discovery_is_limited_to_msgfeed():
    source = (ROOT / "like_fans.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    functions = {
        node.name: node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
    }
    assert {
        "process_sweep_reply",
        "collect_video_oids",
        "is_own_video",
        "select_active_videos",
        "recent_msgfeed_sweep_pages",
    }.isdisjoint(functions)
    process_items = functions["process_items"]
    candidate_calls = [
        node
        for node in ast.walk(process_items)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "add_review_candidate"
    ]
    assert len(candidate_calls) == 1
    assert isinstance(candidate_calls[0].args[3], ast.Constant)
    assert candidate_calls[0].args[3].value == "msgfeed"
    commenter_arg = next(
        keyword.value
        for keyword in candidate_calls[0].keywords
        if keyword.arg == "commenter"
    )
    assert isinstance(commenter_arg, ast.Call)
    assert isinstance(commenter_arg.func, ast.Name)
    assert commenter_arg.func.id == "msgfeed_commenter"
    top_level_reads = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "top_level_reply_verification_url"
    ]
    assert len(top_level_reads) == 1
    assert any(
        call is top_level_reads[0]
        for call in ast.walk(functions["resolve_real_liked"])
    )
    assert "processed.json" not in source
    assert "collections_snapshot.json" not in source
















def test_refreshing_approved_candidate_adds_commenter_metadata():
    namespace = _load_functions(
        {"add_review_candidate"},
        {
            "root_id_by_rpid": {},
            "root_page_by_rpid": {},
            "review_statuses": {"123": "approved"},
            "liked_set": set(),
            "review_candidates": {},
        },
    )

    created = namespace["add_review_candidate"](
        456,
        123,
        "comment",
        "msgfeed",
        "BV1owned1234",
        commenter="Potato3834",
    )

    assert created is True
    assert namespace["review_candidates"]["123"]["commenter"] == "Potato3834"


def test_apply_verification_reads_the_saved_nested_reply_page_first():
    from types import SimpleNamespace

    calls = []

    def fetch_nested_reply_page(oid, root_id, pn):
        calls.append((oid, root_id, pn))
        return {"data": {"replies": [{"rpid": 123, "action": 0}]}}

    namespace = _load_functions(
        {"resolve_real_liked"},
        {
            "root_id_by_rpid": {"123": "98"},
            "root_page_by_rpid": {"123": 3},
            "our_root_rpid_cache": {},
            "item_uri": {},
            "bili_comment": SimpleNamespace(),
            "cookies": {},
            "re": __import__("re"),
            "fetch_nested_reply_page": fetch_nested_reply_page,
            "reply_is_liked": lambda reply: reply.get("action") == 1,
        },
    )

    assert namespace["resolve_real_liked"](456, 123) is False
    assert calls == [(456, "98", 3)]
