import json
import urllib.error
from pathlib import Path

import pytest

from yt_comment_automation import yt_fetch


def _rate_limit_error():
    return urllib.error.HTTPError(
        "https://www.youtube.com/watch?v=abcdefghijk",
        429,
        "Too Many Requests",
        None,
        None,
    )


def test_official_backend_is_explicit_primary_path(tmp_path, monkeypatch):
    expected = {"id": "abcdefghijk", "comments": [{"text": "0:01:00 Song"}]}
    monkeypatch.setenv("YOUTUBE_API_KEY", "test-key-not-real")
    monkeypatch.setenv("YOUTUBE_FETCH_MODE", "auto")
    monkeypatch.setenv("YOUTUBE_FETCH_BACKEND", "official")
    monkeypatch.setattr(
        yt_fetch,
        "_fetch_youtube_innertube_raw",
        lambda *args, **kwargs: pytest.fail("official backend must not use Innertube"),
    )
    monkeypatch.setattr(
        yt_fetch,
        "_fetch_youtube_official_raw",
        lambda *args, **kwargs: expected,
    )

    assert yt_fetch.fetch_youtube_raw("abcdefghijk", cache_dir=tmp_path) == expected


def test_official_backend_without_key_fails_explicitly(tmp_path, monkeypatch):
    monkeypatch.delenv("YOUTUBE_API_KEY", raising=False)
    monkeypatch.setenv("YOUTUBE_FETCH_MODE", "auto")
    monkeypatch.setenv("YOUTUBE_FETCH_BACKEND", "official")
    with pytest.raises(yt_fetch.YtFetchError, match="official 主路径缺少"):
        yt_fetch.fetch_youtube_raw("abcdefghijk", cache_dir=tmp_path)


def test_innertube_429_without_key_keeps_original_error(tmp_path, monkeypatch):
    monkeypatch.delenv("YOUTUBE_API_KEY", raising=False)
    original = _rate_limit_error()
    monkeypatch.setattr(
        yt_fetch,
        "_fetch_youtube_innertube_raw",
        lambda *args, **kwargs: (_ for _ in ()).throw(original),
    )

    try:
        yt_fetch.fetch_youtube_raw("abcdefghijk", cache_dir=tmp_path)
    except urllib.error.HTTPError as err:
        assert err is original
    else:
        raise AssertionError("429 should be re-raised when no API key is configured")


def test_innertube_page_structure_error_falls_back_to_official(tmp_path, monkeypatch):
    expected = {"id": "abcdefghijk", "comments": [], "description": "fresh"}
    monkeypatch.setenv("YOUTUBE_API_KEY", "test-key-not-real")
    monkeypatch.setenv("YOUTUBE_FETCH_MODE", "auto")
    monkeypatch.setenv("YOUTUBE_FETCH_BACKEND", "auto")
    monkeypatch.setattr(
        yt_fetch,
        "_fetch_youtube_innertube_raw",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            yt_fetch.YtFetchError("ytInitialData not found")
        ),
    )
    monkeypatch.setattr(
        yt_fetch,
        "_fetch_youtube_official_raw",
        lambda *args, **kwargs: expected,
    )

    assert yt_fetch.fetch_youtube_raw("abcdefghijk", cache_dir=tmp_path) == expected


def test_official_api_fallback_failure_is_auditable(tmp_path, monkeypatch):
    monkeypatch.setenv("YOUTUBE_API_KEY", "test-key-not-real")
    monkeypatch.setattr(
        yt_fetch,
        "_fetch_youtube_innertube_raw",
        lambda *args, **kwargs: (_ for _ in ()).throw(_rate_limit_error()),
    )
    monkeypatch.setattr(
        yt_fetch,
        "_fetch_youtube_official_raw",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("quota exhausted")),
    )

    try:
        yt_fetch.fetch_youtube_raw("abcdefghijk", cache_dir=tmp_path)
    except yt_fetch.YtFetchError as err:
        assert "429" in str(err)
        assert "quota exhausted" in str(err)
    else:
        raise AssertionError("fallback failure should be wrapped for audit")


def test_official_api_parser_extracts_description_and_replies(tmp_path, monkeypatch):
    calls = []

    def fake_get(resource, params):
        calls.append((resource, params))
        if resource == "videos":
            return {"items": [{"snippet": {"description": "0:01:00 Song\nArtist"}}]}
        return {
            "items": [
                {
                    "snippet": {
                        "topLevelComment": {
                            "id": "top",
                            "snippet": {"textOriginal": "0:01:00 Song"},
                        }
                    },
                    "replies": {
                        "comments": [
                            {"id": "reply", "snippet": {"textOriginal": "reply text"}}
                        ]
                    },
                }
            ]
        }

    monkeypatch.setattr(yt_fetch, "_youtube_api_get", fake_get)
    raw = yt_fetch._fetch_youtube_official_raw(
        "abcdefghijk", Path(tmp_path), False, None, False
    )

    assert raw["description"].startswith("0:01:00 Song")
    assert [item["text"] for item in raw["comments"]] == ["0:01:00 Song", "reply text"]
    assert calls[0][0] == "videos"
    assert calls[1][0] == "commentThreads"
    assert (Path(tmp_path) / "fetch_times.json").is_file()
    assert json.loads((Path(tmp_path) / "yt_comment_ids.json").read_text())["abcdefghijk"] == [
        "top",
        "reply",
    ]


def test_innertube_parser_excludes_blocked_comment_author():
    blocked_id = "UC5efbPKzrDaVfMaH5ghB8Bg"
    data = {
        "contents": [
            {
                "commentEntityPayload": {
                    "properties": {"commentId": "blocked", "content": {"content": "bad setlist"}},
                    "author": {"channelId": blocked_id, "displayName": "@changed-name"},
                }
            },
            {
                "commentEntityPayload": {
                    "properties": {"commentId": "allowed", "content": {"content": "good setlist"}},
                    "author": {"channelId": "UCallowed", "displayName": "trusted"},
                }
            },
        ]
    }

    assert blocked_id in yt_fetch.BLOCKED_COMMENT_AUTHOR_CHANNEL_IDS
    assert yt_fetch._extract_comment_entries(data) == [
        {"id": "allowed", "text": "good setlist"}
    ]


def test_innertube_parser_excludes_unreliable_jp_nimono_real_sample():
    data = {
        "contents": [
            {
                "commentEntityPayload": {
                    "properties": {
                        "commentId": "Ugwry9k5B2-BtxzgzfF4AaABAg",
                        "content": {
                            "content": "歌位置メモ\n0:08:34 ; 0:12:39 亜麻色の髪の乙女 / 島谷ひとみ"
                        },
                    },
                    "author": {
                        "channelId": "UCIrT2s7NYs2Gkcnp-i0V_Cg",
                        "displayName": "@JP.にもの",
                    },
                }
            }
        ]
    }

    assert yt_fetch._extract_comment_entries(data) == []


def test_official_parser_excludes_blocked_comment_author():
    items = [
        {
            "snippet": {
                "topLevelComment": {
                    "id": "blocked",
                    "snippet": {
                        "authorChannelId": {"value": "UC5efbPKzrDaVfMaH5ghB8Bg"},
                        "textOriginal": "bad setlist",
                    },
                },
            }
        },
        {
            "snippet": {
                "topLevelComment": {
                    "id": "allowed",
                    "snippet": {
                        "authorChannelId": {"value": "UCallowed"},
                        "textOriginal": "good setlist",
                    },
                },
            }
        },
    ]

    assert yt_fetch._official_comment_entries(items) == [
        {"id": "allowed", "text": "good setlist"}
    ]


def test_watch_page_retries_transient_missing_initial_data(monkeypatch):
    calls = []
    good = (
        'var ytInitialData = {"a":1};'
        'var cfg = {"INNERTUBE_API_KEY":"k",'
        '"INNERTUBE_CLIENT_VERSION":"2.x"};'
    )
    # 真实故障形态：HTTP 200 但页面只有配置、没有 ytInitialData。
    transient = 'var cfg = {"INNERTUBE_API_KEY":"k","INNERTUBE_CLIENT_VERSION":"2.x"};'

    def fake_get(url):
        calls.append(url)
        return transient if len(calls) == 1 else good

    monkeypatch.setattr(yt_fetch, "_http_get", fake_get)
    monkeypatch.setattr(yt_fetch, "WATCH_PAGE_RETRY_DELAY_SECONDS", 0.0)

    api_key, client_version, initial_data = yt_fetch._fetch_watch_page("abcdefghijk")
    assert len(calls) == 2
    assert api_key == "k"
    assert client_version == "2.x"
    assert initial_data == {"a": 1}


def test_watch_page_is_bounded_when_page_never_recovers(monkeypatch):
    calls = []

    def fake_get(url):
        calls.append(url)
        return 'var cfg = {"INNERTUBE_API_KEY":"k"};'

    monkeypatch.setattr(yt_fetch, "_http_get", fake_get)
    monkeypatch.setattr(yt_fetch, "WATCH_PAGE_RETRY_DELAY_SECONDS", 0.0)

    with pytest.raises(yt_fetch.YtFetchError, match="ytInitialData not found"):
        yt_fetch._fetch_watch_page("abcdefghijk")
    assert len(calls) == yt_fetch.WATCH_PAGE_ATTEMPTS


def test_request_gap_is_configurable(monkeypatch):
    from yt_comment_automation import req_pace

    seen = []
    monkeypatch.setenv("YOUTUBE_REQUEST_MIN_GAP_SECONDS", "3")
    monkeypatch.setattr(req_pace, "pace", lambda gap: seen.append(gap))
    yt_fetch._throttle()
    assert seen == [3.0]


def test_description_candidates_keep_full_body_without_timestamps():
    content = "#新人Vtuber #歌枠\n\nこれは歌单ではなく通常の简介です。"
    data = {"attributedDescription": {"content": content}, "simpleText": "页面噪声"}

    assert yt_fetch._extract_description_candidates(data) == [content]

def test_description_candidates_ignore_timestamp_recommendation_when_body_exists():
    content = "#歌枠\n0:04:34 メッセージ"
    data = {
        "attributedDescriptionBodyText": {"content": content},
        "simpleText": "Santo Rosário | Sexta-feira | 04:00 | 10/10/2025 | Live Ao vivo",
        "runs": [{"text": "22:30～復活配信だぁああ✨アコギ弾き語り配信"}],
    }

    assert yt_fetch._extract_description_candidates(data) == [content]


def test_description_missing_does_not_borrow_end_screen_or_recommendation():
    unrelated = "Santo Rosario | 04:00 | 25/12/2026 | Live"
    data = {
        "contents": {"twoColumnWatchNextResults": {
            "results": {"results": {"contents": [
                {"videoPrimaryInfoRenderer": {"title": {"simpleText": "Karaoke"}}},
                {"videoSecondaryInfoRenderer": {"descriptionPlaceholder": {"simpleText": "Loading"}}},
            ]}},
            "secondaryResults": {"results": [{"attributedDescription": {"content": unrelated}}]},
        }},
        "playerOverlays": {"endScreen": {"title": {"simpleText": unrelated}}},
        "engagementPanels": [{"unrelatedRenderer": {"simpleText": unrelated}}],
    }
    assert yt_fetch._extract_description_candidates(data) == []


def test_description_primary_legacy_and_structured_panel_preserve_actual_body():
    body = "0:15 Song A\n4:30 Song B"
    data = {"contents": {"twoColumnWatchNextResults": {"results": {"results": {"contents": [
        {"videoSecondaryInfoRenderer": {"description": {"runs": [{"text": body}]}}},
    ]}}}}}
    assert yt_fetch._extract_description_candidates(data) == [body]
    data = {"engagementPanels": [{"engagementPanelSectionListRenderer": {"content": {
        "structuredDescriptionContentRenderer": {"items": [
            {"expandableVideoDescriptionBodyRenderer": {"attributedDescriptionBodyText": {"content": body}}}
        ]}
    }}}]}
    assert yt_fetch._extract_description_candidates(data) == [body]


def _page_fixture(comment_id, text, next_token=None):
    contents = [{
        "commentEntityPayload": {
            "properties": {"commentId": comment_id, "content": {"content": text}},
            "author": {"channelId": "UCsynthetic", "displayName": "synthetic"},
        }
    }]
    if next_token is not None:
        contents.append({
            "continuationItemRenderer": {
                "continuationEndpoint": {"continuationCommand": {"token": next_token}}
            }
        })
    return {"contents": contents}


def _stub_innertube_pages(monkeypatch, responses):
    calls = []
    initial = {"attributedDescriptionBodyText": {"content": "synthetic description"}}
    monkeypatch.setattr(yt_fetch, "_fetch_watch_page", lambda video_id: ("key", "version", initial))
    monkeypatch.setattr(yt_fetch, "_find_newest_comments_continuation", lambda _initial: "first")

    def fake_continuation(api_key, client_version, token):
        calls.append(token)
        assert token in responses, f"unexpected request {token}"
        return responses[token]

    monkeypatch.setattr(yt_fetch, "_fetch_youtube_continuation", fake_continuation)
    return calls, initial


def test_innertube_preserves_second_page_raw_evidence(tmp_path, monkeypatch):
    first = _page_fixture("first-id", "ordinary comment", "second")
    second = _page_fixture("second-id", "0:04:30 Example Song")
    reply = _page_fixture("reply-id", "synthetic reply")
    calls, initial = _stub_innertube_pages(monkeypatch, {"first": first, "second": second})

    def fake_replies(api_key, client_version, comments_response, entries_out):
        assert comments_response is first
        entries_out.extend(yt_fetch._extract_comment_entries(reply))
        return ["synthetic reply"], [reply]

    monkeypatch.setattr(yt_fetch, "_fetch_comment_reply_texts_with_responses", fake_replies)
    info = yt_fetch._fetch_youtube_innertube_raw("abcdefghijk", cache_dir=tmp_path)
    assert calls == ["first", "second"]
    assert info["raw"]["initial_data"] == initial
    assert info["raw"]["comments_response"] == first
    assert info["raw"]["comment_page_responses"] == [second]
    assert info["raw"]["reply_responses"] == [reply]
    assert info["comment_entries"] == [
        {"id": "first-id", "text": "ordinary comment"},
        {"id": "second-id", "text": "0:04:30 Example Song"},
        {"id": "reply-id", "text": "synthetic reply"},
    ]
    nested = json.dumps(info["raw"], ensure_ascii=False)
    assert nested.count("second-id") == 1
    assert nested.count("first-id") == 1
    assert "0:04:30 Example Song" in nested
    saved = json.loads((tmp_path / "abcdefghijk.info.json").read_text(encoding="utf-8"))
    assert saved["raw"]["comment_page_responses"] == [second]


def test_innertube_early_stop_retains_fetched_zero_new_page(tmp_path, monkeypatch):
    first = _page_fixture("new-id", "new comment", "second")
    second = _page_fixture("old-id", "old comment", "never-fetch")
    (tmp_path / "yt_comment_ids.json").write_text(json.dumps({"abcdefghijk": ["old-id"]}), encoding="utf-8")
    calls, _ = _stub_innertube_pages(monkeypatch, {"first": first, "second": second})
    info = yt_fetch._fetch_youtube_innertube_raw("abcdefghijk", cache_dir=tmp_path, early_stop=True)
    assert calls == ["first", "second"]
    assert info["raw"]["comment_page_responses"] == [second]
    assert info["raw"]["comments_response"] == first
    assert info["raw"]["reply_responses"] == []
    assert info["comment_entries"] == [
        {"id": "new-id", "text": "new comment"},
        {"id": "old-id", "text": "old comment"},
    ]


def test_innertube_no_new_first_page_retains_empty_page_list(tmp_path, monkeypatch):
    first = _page_fixture("known-id", "known comment", "never-fetch")
    (tmp_path / "yt_comment_ids.json").write_text(json.dumps({"abcdefghijk": ["known-id"]}), encoding="utf-8")
    calls, _ = _stub_innertube_pages(monkeypatch, {"first": first})
    info = yt_fetch._fetch_youtube_innertube_raw("abcdefghijk", cache_dir=tmp_path)
    assert calls == ["first"]
    assert info["raw"]["comments_response"] == first
    assert info["raw"]["comment_page_responses"] == []
    assert info["raw"]["reply_responses"] == []


def test_innertube_no_comment_continuation_retains_empty_page_list(tmp_path, monkeypatch):
    calls, _ = _stub_innertube_pages(monkeypatch, {})
    monkeypatch.setattr(yt_fetch, "_find_newest_comments_continuation", lambda _initial: None)
    monkeypatch.setattr(yt_fetch, "_find_comments_continuation", lambda _initial: None)
    info = yt_fetch._fetch_youtube_innertube_raw("abcdefghijk", cache_dir=tmp_path)
    assert calls == []
    assert info["raw"]["comments_response"] is None
    assert info["raw"]["comment_page_responses"] == []
    assert info["raw"]["reply_responses"] == []


def test_innertube_legacy_cached_payload_without_page_list_is_not_refetched(tmp_path, monkeypatch):
    old = {"id": "abcdefghijk", "raw": {"initial_data": {}, "comments_response": {}, "reply_responses": []}}
    (tmp_path / "abcdefghijk.info.json").write_text(json.dumps(old), encoding="utf-8")
    monkeypatch.setattr(yt_fetch, "_fetch_watch_page", lambda *_: pytest.fail("legacy cache should not force refetch"))
    assert yt_fetch._fetch_youtube_innertube_raw("abcdefghijk", cache_dir=tmp_path) == old


def test_innertube_continuation_raw_survives_action_payload(tmp_path, monkeypatch):
    from yt_comment_automation import youtube_action

    first = _page_fixture("first-action-id", "ordinary comment", "second")
    second = _page_fixture("second-action-id", "0:07:00 Example Song")
    calls, _ = _stub_innertube_pages(monkeypatch, {"first": first, "second": second})
    monkeypatch.setattr(yt_fetch, "fetch_youtube_raw", yt_fetch._fetch_youtube_innertube_raw)
    payload = youtube_action.run(["abcdefghijk"], tmp_path)
    assert calls == ["first", "second"]
    assert payload["failures"] == []
    saved = json.loads((tmp_path / "payload.json").read_text(encoding="utf8"))
    raw = saved["results"]["abcdefghijk"]["raw"]
    assert raw["comments_response"] == first
    assert raw["comment_page_responses"] == [second]
    assert raw["reply_responses"] == []
    assert saved["results"]["abcdefghijk"]["comment_entries"][-1] == {
        "id": "second-action-id", "text": "0:07:00 Example Song"
    }
