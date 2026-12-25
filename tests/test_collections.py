from datetime import datetime, timezone

import pytest

from yt_comment_automation import collections


def test_unformatted_paged_video_uses_description_and_pubdate(monkeypatch):
    bvid = "BV1iCk2zmEGT"
    anchor_bvid = "BV1Collection"
    pubdate = int(datetime(2026, 12, 3, 18, 30, tzinfo=timezone.utc).timestamp())
    detail_calls = []

    def fake_fetch_json(url, retries=3):
        if url == f"{collections.VIEW_API}?bvid={anchor_bvid}":
            return {
                "code": 0,
                "data": {
                    "ugc_season": {
                        "sections": [
                            {
                                "title": "直播",
                                "episodes": [
                                    {
                                        "bvid": bvid,
                                        "title": "长时直播",
                                        "page": {"part": "P001"},
                                    },
                                ],
                            }
                        ]
                    }
                },
            }

        detail_calls.append(url)
        return {
            "code": 0,
            "data": {
                "pubdate": pubdate,
                "desc": "https://youtu.be/unO2-6vvPJo\n直播简介",
                "pages": [
                    {"page": 1, "part": "P001", "duration": 35997},
                    {"page": 2, "part": "P002", "duration": 1440},
                ],
            },
        }

    monkeypatch.setattr(collections, "_fetch_json", fake_fetch_json)

    videos = collections.fetch_collection_videos(anchor_bvid, "直播")

    assert len(videos) == 1
    assert (videos[0].part_date, videos[0].yt_id) == (
        "2026-12-04",
        "unO2-6vvPJo",
    )
    assert detail_calls == [f"{collections.VIEW_API}?bvid={bvid}"]


def test_unformatted_p_page_with_missing_pubdate_preserves_source(monkeypatch):
    anchor_bvid = "BV1Collection"
    bvid = "BV1iCk2zmEGT"

    def fake_fetch_json(url, retries=3):
        if url == f"{collections.VIEW_API}?bvid={anchor_bvid}":
            return {
                "code": 0,
                "data": {
                    "ugc_season": {
                        "sections": [
                            {
                                "title": "直播",
                                "episodes": [
                                    {
                                        "bvid": bvid,
                                        "title": "长时直播",
                                        "page": {"part": "P001"},
                                    }
                                ],
                            }
                        ]
                    }
                },
            }
        return {"code": 0, "data": {"desc": "https://youtu.be/unO2-6vvPJo"}}

    monkeypatch.setattr(collections, "_fetch_json", fake_fetch_json)

    videos = collections.fetch_collection_videos(anchor_bvid, "直播")
    assert len(videos) == 1 and videos[0].part_date == "" and videos[0].yt_id == "unO2-6vvPJo"
