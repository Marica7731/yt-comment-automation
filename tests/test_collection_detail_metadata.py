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

    def test_unconfigured_collection_resolves_nonstandard_page_title(self):
        def fetch(url, retries=3):
            if url.endswith("BV1Anchor"):
                return {"code": 0, "data": {"ugc_season": {"sections": [
                    {"title": "old", "episodes": [{"bvid": "BV11hS8zTEEJ", "title": "stream", "page": {"part": "nonstandard title"}}]}
                ]}}}
            return {"code":0,"data":{"pubdate":int(datetime(2026,12,24,18,tzinfo=timezone.utc).timestamp()),"desc":"https://www.youtube.com/watch?v=_rJzp20pAhM\nstream"}}
        with patch.object(collections,"_fetch_json",side_effect=fetch) as mock:
            videos=collections.fetch_collection_videos("BV1Anchor","old")
        self.assertEqual((videos[0].part_date,videos[0].yt_id),("2026-12-25","_rJzp20pAhM"))
        self.assertEqual(mock.call_count,2)
        # Positive detail cache only; a previous empty ID must not suppress lookup.
        with patch.object(collections,"_fetch_json",side_effect=fetch) as mock:
            cached=collections.fetch_collection_videos("BV1Anchor","old",prior_metadata={videos[0].bvid:videos[0]})
        self.assertEqual(cached[0].yt_id,"_rJzp20pAhM")
        self.assertEqual(mock.call_count,1)


if __name__ == "__main__":
    unittest.main()
