"""Offline regression for numbered inline ranges and page-local range evidence."""
import pytest

from yt_comment_automation import clean, collections, pipeline


@pytest.mark.parametrize("separator", ["〜", "～", "-", "—"])
def test_numbered_inline_range_preserved(separator):
    source = f"第1曲目：0:12:01{separator}0:16:36 Example Song / Example Artist"
    items = clean.extract_plain_songs_from_source_timeline(source)
    assert len(items) == 1
    assert (items[0].song, items[0].artist) == ("Example Song", "Example Artist")
    assert (items[0].timestamp_seconds, items[0].timestamp_end_seconds) == (721, 996)
    assert clean.format_song_items(items, include_timestamps=True) == (
        "0:12:01-0:16:36 01. Example Song - Example Artist"
    )


@pytest.mark.parametrize("tail", ["", "0:10:05", "0:12:01", "0:16:99"])
def test_numbered_inline_missing_or_invalid_end_preserves_start_only(tail):
    items = clean.extract_plain_songs_from_source_timeline(
        f"第1曲目：0:12:01〜{tail} Example Song / Example Artist"
    )
    assert len(items) == 1
    assert (items[0].song, items[0].artist) == ("Example Song", "Example Artist")
    assert (items[0].timestamp_seconds, items[0].timestamp_end_seconds) == (721, None)
    assert clean.format_song_items(items, include_timestamps=True) == (
        "0:12:01 01. Example Song - Example Artist"
    )


def test_page_local_ranges_and_exact_seams(caplog):
    items = [
        clean.ParsedSong("End on seam", "Artist", "", 50, 100),
        clean.ParsedSong("Starts on seam", "Artist", "", 100, 140),
        clean.ParsedSong("Within second", "Artist", "", 150, 180),
        clean.ParsedSong("Across pages", "Artist", "", 190, 210),
        clean.ParsedSong("Unknown end", "Artist", "", 220),
        clean.ParsedSong("Reversed", "Artist", "", 230, 229),
        clean.ParsedSong("Outside", "Artist", "", 310, 320),
    ]
    pages = pipeline.split_items_by_pages(items, [100, 100, 100])
    clocks = [[(x.timestamp_seconds, x.timestamp_end_seconds) for x in group] for group in pages]
    assert clocks == [[(50, 100)], [(0, 40), (50, 80), (90, None)],
                      [(20, None), (30, None), (110, None)]]
    assert (items[3].timestamp_seconds, items[3].timestamp_end_seconds) == (190, 210)
    assert "190-210" in caplog.text


def test_pipeline_cross_page_raw_evidence_and_review_only(tmp_path, monkeypatch, caplog):
    yt_id = "abcdefghijk"
    source = ("第1曲目：0:12:01〜0:16:36 Example Song / Example Artist\n"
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
        yt_id, "https://youtu.be/abcdefghijk", [{"duration": 900}, {"duration": 900}]))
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
    assert "第1曲目：0:12:01〜0:16:36" in saved["source_lines"]
    assert saved["draft_messages"] == [
        "P1\n0:12:01 01. Example Song - Example Artist",
        "P2\n0:02:00 01. Another Song - Another Artist\n0:12:00 02. Third Song - Third Artist",
    ]
    assert "721-996" in caplog.text


@pytest.mark.parametrize("malformed", ["0:16:300", "0:16:360", "0:16:6", "0:16:",
                                       "0:160:36", "0:016:36", "0:16:36:1", "0:1:6",
                                       "0:16:36.5", "0:16:36,5"])
def test_malformed_end_never_becomes_valid_prefix_or_title(malformed):
    source = f"第1曲目：0:12:01〜{malformed} Example Song / Example Artist"
    items = clean.extract_plain_songs_from_source_timeline(source)
    assert len(items) == 1
    assert (items[0].song, items[0].artist) == ("Example Song", "Example Artist")
    assert (items[0].timestamp_seconds, items[0].timestamp_end_seconds) == (721, None)


@pytest.mark.parametrize("end", ["", "0:16:36"])
def test_explicitly_separated_digit_starting_title_not_consumed(end):
    items = clean.extract_plain_songs_from_source_timeline(
        f"第1曲目：0:12:01〜{end} 123 Example Song / Example Artist"
    )
    assert len(items) == 1
    assert (items[0].song, items[0].artist) == ("123 Example Song", "Example Artist")
    assert (items[0].timestamp_seconds, items[0].timestamp_end_seconds) == (
        721, 996 if end else None
    )


@pytest.mark.parametrize("reverse", [False, True])
def test_exact_duplicate_unique_valid_end_survives_either_order(reverse):
    start_only = clean.ParsedSong("Example Song", "Example Artist", "0:12:01", 721)
    ranged = clean.ParsedSong("Example Song", "Example Artist", "0:12:01-0:16:36", 721, 996)
    items = [start_only, ranged]
    if reverse:
        items.reverse()
    deduped = clean.dedupe_song_items_by_timestamp_and_identity(items)
    assert len(deduped) == 1
    assert deduped[0].timestamp_end_seconds == 996
    assert start_only.timestamp_end_seconds is None
    assert ranged.timestamp_end_seconds == 996


@pytest.mark.parametrize("reverse", [False, True])
def test_duplicate_conflicting_valid_ends_become_start_only(reverse, caplog):
    items = [
        clean.ParsedSong("Example Song", "Example Artist", "0:12:01-0:16:36", 721, 996),
        clean.ParsedSong("Example Song", "Example Artist", "0:12:01-0:17:00", 721, 1020),
    ]
    if reverse:
        items.reverse()
    deduped = clean.dedupe_song_items_by_timestamp_and_identity(items)
    assert len(deduped) == 1
    assert deduped[0].timestamp_end_seconds is None
    assert clean.format_song_items(deduped, include_timestamps=True) == (
        "0:12:01 01. Example Song - Example Artist"
    )
    assert sorted(x.timestamp_end_seconds for x in items) == [996, 1020]
    assert "721" in caplog.text and "996" in caplog.text and "1020" in caplog.text


@pytest.mark.parametrize("invalid", [0, 700, 721])
def test_duplicate_invalid_end_not_promoted(invalid):
    items = [
        clean.ParsedSong("Example Song", "Example Artist", "0:12:01", 721, invalid),
        clean.ParsedSong("Example Song", "Example Artist", "0:12:01", 721),
    ]
    assert clean.dedupe_song_items_by_timestamp_and_identity(items)[0].timestamp_end_seconds is None
    valid = clean.ParsedSong("Example Song", "Example Artist", "0:12:01", 721, 996)
    assert clean.dedupe_song_items_by_timestamp_and_identity(items + [valid])[0].timestamp_end_seconds == 996


def test_no_end_merge_for_different_recording_or_loose_identity_collision():
    items = [
        clean.ParsedSong("Example Song", "Example Artist", "0:12:01", 721),
        clean.ParsedSong("ExampleSong", "Example Artist", "0:12:01", 721, 996),
        clean.ParsedSong("Example Song", "Other Artist", "0:12:01", 721, 980),
        clean.ParsedSong("Example Song", "Example Artist", "0:13:01", 781, 990),
    ]
    deduped = clean.dedupe_song_items_by_timestamp_and_identity(items)
    # Preserve existing loose dedupe behavior, but never borrow an end from a different exact identity.
    assert [(x.song, x.artist, x.timestamp_seconds, x.timestamp_end_seconds) for x in deduped] == [
        ("Example Song", "Example Artist", 721, None),
        ("Example Song", "Other Artist", 721, 980),
        ("Example Song", "Example Artist", 781, 990),
    ]


@pytest.mark.parametrize("reverse", [False, True])
def test_ranked_source_preserves_explicit_duplicate_end(reverse):
    lines = ["0:12:01 Example Song / Example Artist",
             "第1曲目：0:12:01〜0:16:36 Example Song / Example Artist"]
    if reverse:
        lines.reverse()
    candidates = clean.build_comment_songlist_ranked(["\n".join(lines)])
    assert len(candidates) == 1 and len(candidates[0]) == 1
    assert candidates[0][0].timestamp_end_seconds == 996


@pytest.mark.parametrize("ambiguous", ["0:16:36366日", "0:16:300Example Song",
                                       "0:16:6Example Song", "0:16:99Example Song",
                                       "0:16:36.5Example Song"])
def test_glued_malformed_clock_preserved_raw_but_no_partial_title(ambiguous, caplog):
    source = (f"第1曲目：0:12:01〜{ambiguous} / Example Artist\n"
              "0:20:00 Another Song / Another Artist\n"
              "第3曲目：0:21:01〜0:22:36 Third Song / Third Artist")
    items = clean.extract_plain_songs_from_source_timeline(source)
    assert [(x.song, x.timestamp_seconds, x.timestamp_end_seconds) for x in items] == [
        ("Another Song", 1200, None), ("Third Song", 1261, 1356)]
    assert "Ambiguous numbered inline range" in caplog.text


@pytest.mark.parametrize("title", ["Example Song", "「Example Song」"])
def test_valid_end_with_no_space_before_alpha_or_quoted_title(title):
    items = clean.extract_plain_songs_from_source_timeline(
        f"第1曲目：0:12:01〜0:16:36{title} / Example Artist"
    )
    assert len(items) == 1
    assert (items[0].song, items[0].timestamp_seconds, items[0].timestamp_end_seconds) == (
        "Example Song", 721, 996
    )


def test_ambiguous_glued_row_raw_evidence_retained_in_pending_review(tmp_path, monkeypatch, caplog):
    yt_id = "abcdefghijk"
    ambiguous = "第1曲目：0:12:01〜0:16:36366日 / Example Artist"
    source = (ambiguous + "\n0:20:00 Another Song / Another Artist\n"
              "0:21:00 Third Song / Third Artist")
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
        yt_id, "https://youtu.be/abcdefghijk", [{"duration": 1800}]))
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
    assert source in saved["source_text"] and ambiguous in saved["source_lines"]
    assert saved["draft_messages"] == [
        "0:20:00 01. Another Song - Another Artist\n0:21:00 02. Third Song - Third Artist"]
    assert "Ambiguous numbered inline range" in caplog.text
