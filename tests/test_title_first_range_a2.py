"""Offline title-first wrapped setlist range regression; no production calls."""
import socket

import pytest

from yt_comment_automation import clean, collections, pipeline


@pytest.fixture(autouse=True)
def ban_network(monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("offline parser regression must not access network")

    monkeypatch.setattr(socket.socket, "connect", fail)
    monkeypatch.setattr(socket.socket, "connect_ex", fail)
    monkeypatch.setattr(socket, "create_connection", fail)
    monkeypatch.setattr(socket, "getaddrinfo", fail)


TITLE = "第1曲目：Fixture Alpha / Fixture Singer"


@pytest.mark.parametrize("separator", ["〜", "～", "-", "—"])
def test_title_first_explicit_clock_only_range_preserves_both(separator):
    source = TITLE + f"\n0:12:01{separator}0:16:36"
    items = clean.build_comment_songlist([source])
    assert [(x.song, x.artist, x.timestamp_seconds, x.timestamp_end_seconds) for x in items] == [
        ("Fixture Alpha", "Fixture Singer", 721, 996)
    ]
    assert clean.format_song_items(items, include_timestamps=True) == (
        "0:12:01-0:16:36 01. Fixture Alpha - Fixture Singer"
    )


@pytest.mark.parametrize(
    "clock",
    [
        "0:12:01", "0:12:01〜", "0:12:01〜0:10:05",
        "0:12:01〜0:12:01", "0:12:01〜0:16:99", "0:12:01〜0:16:360",
        "0:12:01〜0:16:6", "0:12:01〜0:16:36.5", "0:12:01〜0:160:36",
        "0:12:01〜0:16:36:1", "0:12:01\n0:16:36",
        "0:12:01〜\n0:16:36",
    ],
)
def test_title_first_no_unverified_end_or_malformed_prefix(clock):
    items = clean.build_comment_songlist([TITLE + "\n" + clock])
    assert [(x.song, x.artist, x.timestamp_seconds, x.timestamp_end_seconds) for x in items] == [
        ("Fixture Alpha", "Fixture Singer", 721, None)
    ]
    assert clean.format_song_items(items, include_timestamps=True) == (
        "0:12:01 01. Fixture Alpha - Fixture Singer"
    )


def test_clocks_first_and_numbered_inline_range_preserved():
    for source in [
        "0:12:01〜0:16:36\nFixture Alpha / Fixture Singer",
        "第1曲目：0:12:01〜0:16:36 Fixture Alpha / Fixture Singer",
    ]:
        rows = clean.extract_plain_songs_from_source_timeline(source)
        assert [(x.song, x.artist, x.timestamp_seconds, x.timestamp_end_seconds) for x in rows] == [
            ("Fixture Alpha", "Fixture Singer", 721, 996)
        ]


def test_title_first_end_belongs_only_to_that_song_and_not_next():
    source = TITLE + "\n0:12:01〜0:16:36\n0:18:00 Fixture Beta / Other Artist"
    items = clean.build_comment_songlist([source])
    assert [(x.song, x.timestamp_seconds, x.timestamp_end_seconds) for x in items] == [
        ("Fixture Alpha", 721, 996), ("Fixture Beta", 1080, None)
    ]


@pytest.mark.parametrize("section", ["🎶/歌 💬/トーク", "〜告知・お知らせ〜"])
def test_r21_r23_classified_boundaries_do_not_lend_title_a_clock(section):
    if section.startswith("🎶"):
        source = section + "\n" + TITLE + "\n🐰💬 0:14:00 Topic\n0:18:00 Fixture Beta / Other Artist"
    else:
        source = TITLE + "\n" + section + "\n0:12:01〜0:16:36\n《Setlist》\n0:18:00 Fixture Beta / Other Artist"
    items = clean.build_comment_songlist([source])
    assert [(x.song, x.timestamp_seconds, x.timestamp_end_seconds) for x in items] == [
        ("Fixture Beta", 1080, None)
    ]


@pytest.mark.parametrize("song,artist", [
    ("8.32", "*Luna"), ("RE:I AM", "Aimer"), ("ツインテールは20歳まで♡", "DISH//"),
    ("Fixture Title", "ryo(supercell)"),
])
def test_title_first_explicit_range_preserves_title_artist_protections(song, artist):
    source = f"第1曲目：{song} / {artist}\n0:12:01〜0:16:36"
    items = clean.build_comment_songlist([source])
    assert [(x.song, x.artist, x.timestamp_seconds, x.timestamp_end_seconds) for x in items] == [
        (song, artist, 721, 996)
    ]


def test_r23_title_first_range_after_clearly_resumed_song_section():
    source = (
        "〜告知・お知らせ〜\n0:20 Product / Seller\n《Setlist》\n"
        + TITLE + "\n0:12:01〜0:16:36\n0:18:00 夏オリ曲"
    )
    rows = clean.build_comment_songlist([source])
    assert [(r.song, r.timestamp_seconds, r.timestamp_end_seconds) for r in rows] == [
        ("Fixture Alpha", 721, 996), ("夏オリ曲", 1080, None)
    ]

@pytest.mark.parametrize("clock,end_seconds", [
    ("0:12:01-0:16:36", 996),
    ("0:12:01〜0:16:36", 996),
    ("0:12:01-0:160:36", None),
])
def test_title_first_complete_range_does_not_swallow_next_standalone_clock(clock, end_seconds):
    source = TITLE + "\n" + clock + "\n0:18:00\nFixture Beta / Other Artist"
    items = clean.build_comment_songlist([source])
    assert [(x.song, x.timestamp_seconds, x.timestamp_end_seconds) for x in items] == [
        ("Fixture Alpha", 721, end_seconds), ("Fixture Beta", 1080, None)
    ]


def test_title_first_pipeline_offline_raw_evidence_and_page_ranges(tmp_path, monkeypatch, caplog):
    yt_id = "abcdefghijk"
    source = ("第1曲目：Example Song / Example Artist\n0:12:01〜0:16:36\n"
              "0:17:00 Another Song / Another Artist\n"
              "0:27:00 Third Song / Third Artist")
    raw = {"comments": [{"text": source}], "description": ""}
    video = collections.CollectionVideo(collection="test", section="test", bvid="BV1RangeSample",
                                        title="test", part_date="2026-12-30", yt_id=yt_id)
    monkeypatch.setenv("ARCHIVE_AUTO_PUBLISH", "0")
    monkeypatch.setenv("YOUTUBE_FETCH_MODE", "cache_only")
    monkeypatch.setattr(pipeline.config, "ignore_bvids", lambda: set())
    monkeypatch.setattr(pipeline.config, "require_artist", lambda: False)
    monkeypatch.setattr(pipeline.bili_comment, "load_cookie_map", lambda: {})
    monkeypatch.setattr(pipeline.bili_comment, "find_own_comment", lambda *a: None)
    monkeypatch.setattr(pipeline, "_fetch_bili_video_info", lambda *a: (
        yt_id, "https://youtu.be/abcdefghijk", [{"duration": 1000}, {"duration": 1000}]))
    monkeypatch.setattr(pipeline, "_archive_draft_or_none", lambda *a: None)
    monkeypatch.setattr(pipeline.yt_fetch, "fetch_youtube_raw", lambda *a, **kw: raw)
    def no_post(*args, **kwargs):
        raise AssertionError("ordinary review must not publish")
    monkeypatch.setattr(pipeline.review, "apply_comment", no_post)
    cache = tmp_path / "data" / "yt_raw"
    cache.mkdir(parents=True)
    result = pipeline.process_video(video, cache, dry_run=False)
    assert result.status == "needs_codex_review"
    saved = pipeline.review.load_comment(video.bvid, cache.parent)
    assert saved["status"] == "pending"
    assert source in saved["source_text"]
    assert source.splitlines()[1] in saved['source_lines']
    assert saved["draft_messages"] == [
        "P1\n0:12:01-0:16:36 01. Example Song - Example Artist",
        "P2\n0:00:20 01. Another Song - Another Artist\n0:10:20 02. Third Song - Third Artist",
    ]
    assert "721-996" not in caplog.text


@pytest.mark.parametrize("song,artist", [
    ("D/N/A", "Azari feat.flower"),
    ("1/3の純情な感情", "SIAM SHADE"),
    ("サムライハート(Some Like It Hot!!)", "SPYAIR"),
    ("「僕は...」", "あたらよ"),
])
def test_combined_formal_title_and_wrapped_range(song, artist):
    rows = clean.build_comment_songlist([f"第1曲目：{song} / {artist}\n0:12:01〜0:16:36"])
    assert [(r.song, r.artist, r.timestamp_seconds, r.timestamp_end_seconds) for r in rows] == [
        (song, artist, 721, 996)
    ]


def test_combined_context_marker_and_wrapped_range():
    source = (
        "0:10 01．Example / Singer\n0:20 02．Example 2 / Singer\n"
        "0:30 03．Example 3 / Singer\n第4曲目：Example 4 / Singer\n"
        "0:40〜0:50\n1:00 💬こんばんは～"
    )
    rows = clean.build_comment_songlist([source])
    assert [(r.song, r.timestamp_seconds, r.timestamp_end_seconds) for r in rows] == [
        ("Example", 10, None), ("Example 2", 20, None), ("Example 3", 30, None),
        ("Example 4", 40, 50),
    ]
