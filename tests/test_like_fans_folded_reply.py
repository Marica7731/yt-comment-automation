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


def test_comment_sweep_uses_chronological_pages_with_bounded_depth():
    tree = ast.parse((ROOT / "like_fans.py").read_text(encoding="utf-8"))
    names = {"COMMENT_LIST_SORT", "COMMENT_LIST_PAGE_SIZE", "COMMENT_SWEEP_MAX_PAGES"}
    assignments = [
        node
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id in names for target in node.targets)
    ]
    function = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "top_level_reply_list_url"
    )
    module = ast.Module(body=[*assignments, function], type_ignores=[])
    ast.fix_missing_locations(module)
    namespace = {}
    exec(compile(module, str(ROOT / "like_fans.py"), "exec"), namespace)

    assert namespace["COMMENT_LIST_SORT"] == 0
    assert namespace["COMMENT_SWEEP_MAX_PAGES"] == 5
    assert namespace["top_level_reply_list_url"](123, 2) == (
        "https://api.bilibili.com/x/v2/reply?type=1&oid=123&sort=0&ps=20&pn=2"
    )


def test_msgfeed_scan_can_return_cursor_metadata():
    from types import SimpleNamespace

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
            "time": SimpleNamespace(sleep=lambda _: None),
        },
    )

    pages, cursors = namespace["fetch_msgfeed_pages"](
        pause=lambda _: None,
        include_cursors=True,
    )

    assert pages == [[{"page": 1}], [{"page": 2}]]
    assert cursors == [
        {"id": 10, "time": 100, "is_end": False},
        {"id": 20, "time": 80, "is_end": True},
    ]
    assert calls == [(None, None), (10, 100)]
    calls.clear()
    assert namespace["fetch_msgfeed_pages"](pause=lambda _: None) == pages


def test_recent_sweep_pages_cover_window_and_one_boundary_page():
    tree = ast.parse((ROOT / "like_fans.py").read_text(encoding="utf-8"))
    names = {"MSGFEED_SWEEP_WINDOW_SECONDS", "MSGFEED_SWEEP_FALLBACK_PAGES"}
    assignments = [
        node
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id in names for target in node.targets)
    ]
    function = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "recent_msgfeed_sweep_pages"
    )
    module = ast.Module(body=[*assignments, function], type_ignores=[])
    ast.fix_missing_locations(module)
    namespace = {"time": type("Time", (), {"time": staticmethod(lambda: 10_000_000)})}
    exec(compile(module, str(ROOT / "like_fans.py"), "exec"), namespace)

    cursors = [
        {"time": 10_000_000 - 60 * 60},
        {"time": 10_000_000 - 10 * 60 * 60},
        {"time": 10_000_000 - 23 * 60 * 60},
        {"time": 10_000_000 - 25 * 60 * 60},
        {"time": 10_000_000 - 48 * 60 * 60},
    ]

    assert namespace["recent_msgfeed_sweep_pages"](cursors) == {0, 1, 2, 3}
    assert namespace["recent_msgfeed_sweep_pages"](
        [{"time": None}, {"time": None}, {"time": None}, {"time": None}],
        now=10_000_000,
    ) == {0, 1, 2, 3}


def test_sweep_reopens_stale_local_like_only_when_live_state_is_unliked():
    from types import SimpleNamespace

    liked_set = {"123"}
    review_statuses = {"123": "applied"}
    saved_states = []
    reopened = []
    queued = []

    def save_liked_set():
        saved_states.append(set(liked_set))

    def reopen_applied_unliked(rpids, reason, path):
        reopened.append((rpids, reason, path))

    def add_review_candidate(*args):
        queued.append(args)
        return True

    namespace = _load_functions(
        {"process_sweep_reply"},
        {
            "OWNER_MID": "owner",
            "liked_set": liked_set,
            "review_statuses": review_statuses,
            "save_liked_set": save_liked_set,
            "reply_is_liked": lambda reply: reply.get("action") == 1,
            "remember_liked": lambda rpid: None,
            "like_review": SimpleNamespace(
                reopen_applied_unliked=reopen_applied_unliked
            ),
            "REVIEW_PATH": Path("/tmp/like_review.json"),
            "add_review_candidate": add_review_candidate,
        },
    )

    created = namespace["process_sweep_reply"](
        456,
        "BV1owned1234",
        {
            "member": {"mid": "fan"},
            "rpid": 123,
            "action": 0,
            "content": {"message": "ten-hour comment"},
        },
    )

    assert created is True
    assert liked_set == set()
    assert saved_states == [set()]
    assert review_statuses["123"] == "pending"
    assert reopened == [
        ([123], "评论区实时状态确认未赞", Path("/tmp/like_review.json"))
    ]
    assert queued == [(456, 123, "ten-hour comment", "sweep:BV1owned1234", "BV1owned1234")]


def test_collect_video_oids_keeps_videos_from_earlier_pages():
    namespace = _load_functions(
        {"collect_video_oids"},
        {
            "_bvid_from_uri": lambda uri: "BV1first1234" if "BV1first1234" in uri else "",
            "is_own_video": lambda bvid: bvid == "BV1first1234",
        },
    )
    first_page = [
        {"item": {"uri": "https://www.bilibili.com/video/BV1first1234", "subject_id": 11}},
        {"item": {"uri": "https://www.bilibili.com/video/BV1foreign1234", "subject_id": 22}},
    ]
    final_page = [
        {"item": {"uri": "https://www.bilibili.com/video/BV1foreign1234", "subject_id": 33}},
    ]

    assert namespace["collect_video_oids"]([*first_page, *final_page]) == {
        "BV1first1234": 11,
    }


def test_collect_video_oids_checks_untracked_video_owner_before_sweep():
    from types import SimpleNamespace

    owner_calls = []

    def get_video_owner_mid(bvid, cookies):
        owner_calls.append(bvid)
        return "owner" if bvid == "BV1owned1234" else "another-account"

    namespace = {
        "_bvid_from_uri": lambda uri: next(
            (value for value in ("BV1owned1234", "BV1foreign1234") if value in uri),
            "",
        ),
        "OWN_BVIDS": set(),
        "VIDEO_OWNER_CACHE": {},
        "OWNER_MID": "owner",
        "cookies": {},
        "bili_comment": SimpleNamespace(get_video_owner_mid=get_video_owner_mid),
    }
    namespace = _load_functions({"collect_video_oids", "is_own_video"}, namespace)

    items = [
        {"item": {"uri": "https://www.bilibili.com/video/BV1owned1234", "subject_id": 11}},
        {"item": {"uri": "https://www.bilibili.com/video/BV1foreign1234", "subject_id": 22}},
        {"item": {"uri": "https://www.bilibili.com/video/BV1owned1234", "subject_id": 11}},
    ]

    assert namespace["collect_video_oids"](items) == {"BV1owned1234": 11}
    assert owner_calls == ["BV1owned1234", "BV1foreign1234"]
    assert namespace["OWN_BVIDS"] == {"BV1owned1234"}


def test_external_like_is_written_to_dedup_state_once():
    state = set()
    saved = []
    namespace = _load_functions(
        {"remember_liked"},
        {
            "liked_set": state,
            "save_liked_set": lambda: saved.append(tuple(sorted(state))),
        },
    )

    namespace["remember_liked"](316395831537)
    namespace["remember_liked"](316395831537)

    assert namespace["liked_set"] == {"316395831537"}
    assert saved == [("316395831537",)]


def test_snapshot_loader_accepts_current_top_level_list_schema():
    namespace = _load_functions({"snapshot_bvids"}, {})

    current_schema = [{"bvid": "BV1ruH16JEFP"}]
    legacy_schema = {"videos": [{"bvid": "BV1BgH16UEmE"}]}

    assert namespace["snapshot_bvids"](current_schema) == {"BV1ruH16JEFP"}
    assert namespace["snapshot_bvids"](legacy_schema) == {"BV1BgH16UEmE"}
