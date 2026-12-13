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
    names = {
        "COMMENT_LIST_SORT",
        "COMMENT_LIST_PAGE_SIZE",
        "COMMENT_SWEEP_MAX_PAGES",
        "COMMENT_NESTED_PAGE_SIZE",
    }
    assignments = [
        node
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id in names for target in node.targets)
    ]
    functions = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name in {"top_level_reply_list_url", "nested_reply_list_url"}
    ]
    module = ast.Module(body=[*assignments, *functions], type_ignores=[])
    ast.fix_missing_locations(module)
    namespace = {}
    exec(compile(module, str(ROOT / "like_fans.py"), "exec"), namespace)

    assert namespace["COMMENT_LIST_SORT"] == 0
    assert namespace["COMMENT_SWEEP_MAX_PAGES"] == 5
    assert namespace["COMMENT_NESTED_PAGE_SIZE"] == 20
    assert namespace["top_level_reply_list_url"](123, 2) == (
        "https://api.bilibili.com/x/v2/reply?type=1&oid=123&sort=0&ps=20&pn=2"
    )
    assert namespace["nested_reply_list_url"](123, 456, 2) == (
        "https://api.bilibili.com/x/v2/reply/reply?type=1&oid=123&root=456&ps=20&pn=2"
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
        include_cursors=True,
    )

    assert pages == [[{"page": 1}], [{"page": 2}]]
    assert cursors == [
        {"id": 10, "time": 100, "is_end": False},
        {"id": 20, "time": 80, "is_end": True},
    ]
    assert calls == [(None, None), (10, 100)]
    calls.clear()
    assert namespace["fetch_msgfeed_pages"]() == pages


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

    def add_review_candidate(*args, **kwargs):
        queued.append((args, kwargs))
        return True

    namespace = _load_functions(
        {"process_sweep_reply"},
        {
            "OWNER_MID": "owner",
            "liked_set": liked_set,
            "review_statuses": review_statuses,
            "save_liked_set": save_liked_set,
            "reply_is_liked": lambda reply: reply.get("action") == 1,
                "reply_is_recent": lambda reply: True,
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
            "member": {"mid": "fan", "uname": "viewer"},
            "rpid": 123,
            "action": 0,
            "content": {"message": "ten-hour comment"},
        },
        root_id="98",
        root_page=3,
    )

    assert created is True
    assert liked_set == set()
    assert saved_states == [set()]
    assert review_statuses["123"] == "pending"
    assert reopened == [
        ([123], "评论区实时状态确认未赞", Path("/tmp/like_review.json"))
    ]
    assert queued == [
        (
            (456, 123, "ten-hour comment", "sweep:BV1owned1234", "BV1owned1234"),
            {"root_id": "98", "root_page": 3, "commenter": "viewer"},
        )
    ]


def test_nested_reply_tasks_cover_all_api_pages():
    tree = ast.parse((ROOT / "like_fans.py").read_text(encoding="utf-8"))
    names = {"COMMENT_NESTED_PAGE_SIZE"}
    assignments = [
        node
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id in names for target in node.targets)
    ]
    functions = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name in {"nested_reply_page_count", "nested_reply_page_tasks"}
    ]
    namespace = {}
    module = ast.Module(body=[*assignments, *functions], type_ignores=[])
    ast.fix_missing_locations(module)
    exec(compile(module, str(ROOT / "like_fans.py"), "exec"), namespace)

    reply = {"rpid": 456, "rcount": 52, "replies": [{"rpid": 1}, {"rpid": 2}, {"rpid": 3}]}
    assert namespace["nested_reply_page_count"](52) == 3
    assert namespace["nested_reply_page_tasks"]("BV1owned1234", 123, reply) == [
        ("BV1owned1234", 123, 456, 1),
        ("BV1owned1234", 123, 456, 2),
        ("BV1owned1234", 123, 456, 3),
    ]


def test_bvid_aid_conversion_and_recent_snapshot_window():
    from datetime import date, datetime, timedelta, timezone

    tree = ast.parse((ROOT / "like_fans.py").read_text(encoding="utf-8"))
    names = {"BV_ALPHABET", "BV_XOR_CODE", "BV_MASK_CODE"}
    assignments = [
        node
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id in names for target in node.targets)
    ]
    functions = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name in {"bvid_to_aid", "recent_snapshot_bvids"}
    ]
    namespace = {"date": date, "datetime": datetime, "timedelta": timedelta, "timezone": timezone}
    module = ast.Module(body=[*assignments, *functions], type_ignores=[])
    ast.fix_missing_locations(module)
    exec(compile(module, str(ROOT / "like_fans.py"), "exec"), namespace)

    assert namespace["bvid_to_aid"]("BV17x411w7KC") == 170001
    assert namespace["bvid_to_aid"]("invalid") is None
    now = datetime(2026, 12, 13, tzinfo=timezone.utc).timestamp()
    videos = [
        {"bvid": "BV1recent0000", "part_date": "2026-12-13"},
        {"bvid": "BV1monthold0", "part_date": "2026-11-20"},
        {"bvid": "BV1weekold00", "part_date": "2026-12-07"},
        {"bvid": "BV1old000000", "part_date": "2026-10-30"},
    ]
    assert namespace["recent_snapshot_bvids"](videos, now=now, days=7) == {
        "BV1recent0000",
        "BV1weekold00",
    }
    assert namespace["recent_snapshot_bvids"](videos, now=now, days=30) == {
        "BV1recent0000",
        "BV1monthold0",
        "BV1weekold00",
    }


def test_known_bvids_convert_to_oids_without_per_video_api_lookups():
    tree = ast.parse((ROOT / "like_fans.py").read_text(encoding="utf-8"))
    names = {"BV_ALPHABET", "BV_XOR_CODE", "BV_MASK_CODE"}
    assignments = [
        node
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id in names for target in node.targets)
    ]
    functions = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name in {"bvid_to_aid", "bvids_to_oids"}
    ]
    namespace = {}
    module = ast.Module(body=[*assignments, *functions], type_ignores=[])
    ast.fix_missing_locations(module)
    exec(compile(module, str(ROOT / "like_fans.py"), "exec"), namespace)

    assert namespace["bvids_to_oids"](
        ["BV17x411w7KC", "invalid"]
    ) == {"BV17x411w7KC": 170001}


def test_sweep_reply_freshness_window_excludes_old_comments():
    from types import SimpleNamespace

    now = 2_000_000
    tree = ast.parse((ROOT / "like_fans.py").read_text(encoding="utf-8"))
    assignment = next(
        node
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name)
            and target.id == "COMMENT_SWEEP_RECENT_WINDOW_SECONDS"
            for target in node.targets
        )
    )
    function = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "reply_is_recent"
    )
    module = ast.Module(body=[assignment, function], type_ignores=[])
    ast.fix_missing_locations(module)
    namespace = {"time": SimpleNamespace(time=lambda: now)}
    exec(compile(module, str(ROOT / "like_fans.py"), "exec"), namespace)

    assert namespace["reply_is_recent"]({"ctime": now - 47 * 3600}) is True
    assert namespace["reply_is_recent"]({"ctime": now - 49 * 3600}) is False
    assert namespace["reply_is_recent"]({"ctime": None}) is False


def test_sweep_does_not_enqueue_old_unliked_comment():
    queued = []
    namespace = _load_functions(
        {"process_sweep_reply"},
        {
            "OWNER_MID": "owner",
            "reply_is_recent": lambda reply: False,
            "add_review_candidate": lambda *args, **kwargs: queued.append((args, kwargs)),
        },
    )

    created = namespace["process_sweep_reply"](
        456,
        "BV1owned1234",
        {"member": {"mid": "fan", "uname": "viewer"}, "rpid": 123, "ctime": 1},
    )

    assert created is False
    assert queued == []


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
        "sweep:BV1owned1234",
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


def test_rotating_window_reaches_the_tail_over_consecutive_cycles():
    namespace = _load_functions({"rotating_window"}, {})
    values = list("abcdefghij")
    observed = set()
    for slot in range(3):
        observed.update(
            namespace["rotating_window"](values, 4, slot, key=lambda value: value)
        )
    assert observed == set(values)


def test_video_selection_preserves_feed_priority_and_rotates_full_own_pool():
    namespace = _load_functions(
        {"rotating_window", "select_active_videos"}, {}
    )
    videos = {f"BV{i:010d}": i for i in range(1, 11)}
    feed = {"BV0000000008": 8, "BV0000000009": 9}
    priority = {"BV0000000001"}

    first = namespace["select_active_videos"](
        videos, feed, priority, max_videos=5, feed_limit=1, slot=0
    )
    second = namespace["select_active_videos"](
        videos, feed, priority, max_videos=5, feed_limit=1, slot=1
    )
    third = namespace["select_active_videos"](
        videos, feed, priority, max_videos=5, feed_limit=1, slot=2
    )

    assert first[0] == ("BV0000000001", 1)
    assert first[1] == ("BV0000000008", 8)
    assert {bvid for bvid, _ in first}.isdisjoint({"BV0000000009"})
    assert {bvid for bvid, _ in second} >= {"BV0000000001", "BV0000000008"}
    assert {bvid for bvid, _ in first + second + third} == set(videos)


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
