from yt_comment_automation import late_archive


def test_baseline_and_new_changed_archive(tmp_path):
    p = tmp_path / "state.json"
    baseline = late_archive.track(p, {"a":"1", "b":"2"})
    assert baseline["pending"] == []
    late_archive.save(p, baseline)
    changed = late_archive.track(p, {"a":"3", "b":"2", "c":"4"})
    assert changed["pending"] == ["a", "c"]
    changed["held"]["a"] = "3"
    late_archive.save(p, changed)
    assert late_archive.track(p, {"a":"3", "b":"2", "c":"4"})["pending"] == ["c"]
    assert late_archive.track(p, {"a":"5", "b":"2", "c":"4"})["pending"] == ["a", "c"]


def test_fingerprint_only_index_changes(tmp_path):
    d=tmp_path / "songlists" / "date"; d.mkdir(parents=True)
    p=d / "x.md"
    s="文件名：歌单_[2026-12-25][abcdefghijk].md\n# 起止时间版索引\n```text\n00:01~00:22 1. title / original\n```\n"
    p.write_text(s)
    first=late_archive.fingerprints(tmp_path)
    assert set(first)=={"abcdefghijk"}
    p.write_text(s+"not part of index\n")
    assert late_archive.fingerprints(tmp_path)==first
    p.write_text(s.replace("00:22","00:23"))
    assert late_archive.fingerprints(tmp_path)!=first


def test_fingerprint_tracks_conflicting_start_counterpart_and_repair(tmp_path):
    folder = tmp_path / "songlists" / "date"
    folder.mkdir(parents=True)
    p = folder / "pair.md"
    good = ("文件名：pair [abcdefghijk].md\n## 开始时间版索引\n```text\n"
            "00:10 01. Alpha / Artist\n```\n## 起止时间版索引\n```text\n"
            "00:10 ~ 00:20 01. Alpha / Artist\n```\n")
    p.write_text(good, encoding="utf-8")
    first = late_archive.fingerprints(tmp_path)
    p.write_text(good.replace("00:10 01.", "00:11 01."), encoding="utf-8")
    conflict = late_archive.fingerprints(tmp_path)
    assert set(conflict) == set(first) == {"abcdefghijk"}
    assert conflict != first
    p.write_text(good.replace("00:10 01.", "00:12 01."), encoding="utf-8")
    assert late_archive.fingerprints(tmp_path) != conflict
    p.write_text(good, encoding="utf-8")
    assert late_archive.fingerprints(tmp_path) == first


def test_late_exact_archive_preserves_any_existing_comment(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    import json
    from yt_comment_automation import config, review, bili_comment

    path = tmp_path / "archive-late-state.json"
    late_archive.save(path, {"seen": {"abcdefghijk": "old"}, "pending": [], "held": {}})
    monkeypatch.setattr(late_archive, "fingerprints", lambda *_: {"abcdefghijk": "new"})
    v = SimpleNamespace(yt_id="abcdefghijk", bvid="BV1234567890", part_date="2026-12-25")
    monkeypatch.setattr(config, "in_codex_scope", lambda *a, **k: True)
    for obj, field in ((review,"republish_corrected"), (review,"load_comment"),
                       (bili_comment,"delete_comment"), (bili_comment,"load_cookie_map")):
        monkeypatch.setattr(obj, field, Mock(side_effect=AssertionError(field)))
    fetch = Mock(side_effect=AssertionError("no metadata calls for existing review"))
    for _ in range(2):
        late_archive.reconcile(tmp_path, tmp_path, [v], {v.bvid}, fetch, logger=Mock())
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["pending"] == []
    assert saved["held"]["abcdefghijk"] == "new"
    assert saved["reasons"]["abcdefghijk"] == "existing_comment_preserved"


def test_missing_bv_does_not_guess(tmp_path, monkeypatch):
    from unittest.mock import Mock
    late_archive.save(tmp_path/"archive-late-state.json",{"seen":{},"pending":[],"held":{}})
    monkeypatch.setattr(late_archive,"fingerprints",lambda *_:{"abcdefghijk":"new"})
    fetch=Mock()
    late_archive.reconcile(tmp_path,tmp_path,[],set(),fetch,logger=Mock())
    assert not fetch.called
    import json
    assert json.loads((tmp_path/"archive-late-state.json").read_text())["pending"]==["abcdefghijk"]
