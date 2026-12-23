import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from yt_comment_automation import collections


class CollectionDetailMetadataTests(unittest.TestCase):
    def test_title_part_uses_video_details_for_enabled_collection(self):
        anchor = "BV1Anchor"
        video = "BV1Video"
        pubdate = int(datetime(2026, 12, 3, 18, 30, tzinfo=timezone.utc).timestamp())
        calls = []

        def fetch(url, retries=3):
            calls.append(url)
            if url == f"{collections.VIEW_API}?bvid={anchor}":
                return {"code": 0, "data": {"ugc_season": {"sections": [
                    {"title": "直播5", "episodes": [
                        {"bvid": video, "title": "歌枠", "page": {"part": "歌枠"}}
                    ]}
                ]}}}
            return {"code": 0, "data": {"pubdate": pubdate, "desc": "https://youtu.be/unO2-6vvPJo\n简介"}}

        with patch.object(collections, "_fetch_json", side_effect=fetch), patch.object(
            collections.config, "collection_detail_metadata_anchors", return_value={anchor}
        ):
            videos = collections.fetch_collection_videos(anchor, "直播5")
        self.assertEqual((videos[0].part_date, videos[0].yt_id), ("2026-12-04", "unO2-6vvPJo"))
        self.assertEqual(calls, [f"{collections.VIEW_API}?bvid={anchor}", f"{collections.VIEW_API}?bvid={video}"])

    def test_unconfigured_collection_keeps_existing_behavior(self):
        def fetch(url, retries=3):
            return {"code": 0, "data": {"ugc_season": {"sections": [
                {"title": "旧合集", "episodes": [
                    {"bvid": "BV1Video", "title": "歌枠", "page": {"part": "歌枠"}}
                ]}
            ]}}}

        with patch.object(collections, "_fetch_json", side_effect=fetch) as fetch_mock, patch.object(
            collections.config, "collection_detail_metadata_anchors", return_value=set()
        ):
            videos = collections.fetch_collection_videos("BV1Anchor", "旧合集")
        self.assertEqual((videos[0].part_date, videos[0].yt_id), ("", ""))
        self.assertEqual(fetch_mock.call_count, 1)


if __name__ == "__main__":
    unittest.main()
