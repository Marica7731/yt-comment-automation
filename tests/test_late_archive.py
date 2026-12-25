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


def test_late_exact_archive_reconciles_verified_owned_comment_once(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from yt_comment_automation import config, review, bili_comment, songlist_archive
    path=tmp_path / "archive-late-state.json"
    late_archive.save(path, {"seen":{"abcdefghijk":"old"},"pending":[],"held":{}})
    monkeypatch.setattr(late_archive,"fingerprints",lambda *_:{"abcdefghijk":"new"})
    v=SimpleNamespace(yt_id="abcdefghijk",bvid="BV1234567890",part_date="2026-12-25")
    row={"status":"applied","verification":{"ok":True},"rpids":["42"],"approved_messages":["old"],"source":"local"}
    draft=SimpleNamespace(messages=["new"],source="song_serch_lyrics",label="index.md",song_count=1)
    monkeypatch.setattr(config,"in_codex_scope",lambda *a,**k:True)
    monkeypatch.setattr(config,"ignore_bvids",lambda:set())
    monkeypatch.setattr(config,"owner_mid",lambda:"123")
    monkeypatch.setattr(review,"load_comment",lambda *a,**k:row)
    monkeypatch.setattr(songlist_archive,"auto_draft",lambda *a,**k:draft)
    monkeypatch.setattr(bili_comment,"load_cookie_map",lambda:{"DedeUserID":"123"})
    monkeypatch.setattr(bili_comment,"get_video_owner_mid",lambda *a:"123")
    monkeypatch.setattr(bili_comment,"find_own_comments",lambda *a:[SimpleNamespace(rpid="42")])
    monkeypatch.setattr(bili_comment,"find_comment_by_rpid",lambda *a:{"exists":True,"mid":"123","like":0,"reply_count":0,"message":"old"})
    monkeypatch.setattr(review,"_group_messages_by_pages",lambda m,p:m)
    monkeypatch.setattr(review,"_normalize_publish_batches",lambda b,m,c:m)
    replacement=Mock(return_value={"status":"applied","verification":{"ok":True}})
    monkeypatch.setattr(review,"republish_corrected",replacement)
    monkeypatch.setattr(review,"_write_json",Mock())
    fetch=lambda *a:("abcdefghijk","",[{"duration":40}])
    late_archive.reconcile(tmp_path,tmp_path,[v],{v.bvid},fetch,logger=Mock())
    assert replacement.call_count==1
    late_archive.reconcile(tmp_path,tmp_path,[v],{v.bvid},fetch,logger=Mock())
    assert replacement.call_count==1


def test_missing_bv_does_not_guess(tmp_path, monkeypatch):
    from unittest.mock import Mock
    late_archive.save(tmp_path/"archive-late-state.json",{"seen":{},"pending":[],"held":{}})
    monkeypatch.setattr(late_archive,"fingerprints",lambda *_:{"abcdefghijk":"new"})
    fetch=Mock()
    late_archive.reconcile(tmp_path,tmp_path,[],set(),fetch,logger=Mock())
    assert not fetch.called
    import json
    assert json.loads((tmp_path/"archive-late-state.json").read_text())["pending"]==["abcdefghijk"]
