"""Source-local context regression: WDC 2026-12-31 18:00 cache."""
from yt_comment_automation.clean import build_comment_songlist


def _parse(text):
    return [(s.timestamp_label, s.song, s.artist) for s in build_comment_songlist([text])]


def test_outside_setlist_only_excludes_proven_context_marker():
    source = """⚙セットリスト⚙　🗝曲名 / artist💛
0:00:49 開始⚙
0:05:42 アヤノの幸福理論 / じん
0:16:06 いつも何度でも / 木村弓
0:22:28 忘れじの言の葉 / 未来古代楽団 feat. 安次嶺希和子
0:38:28 night whisper / からくりんね
⚙セトリ外⚙
0:29:04 しわあわせ / Vaundy
1:01:40 年越しジャンプ"""
    out = _parse(source)
    assert len(out) == 5
    assert any(x[1] == "しわあわせ" for x in out)
    assert any(x[1] == "年越しジャンプ" for x in _parse(source.replace("年越しジャンプ", "年越しジャンプ / Artist")))
    assert any(x[1] == "年越しジャンプ" for x in _parse("0:12:00 年越しジャンプ"))
    assert any(x[1] == "年越しジャンプ" for x in _parse(source.replace("⚙セトリ外⚙", "⚙別の楽曲⚙")))


def test_complete_numbered_block_proves_only_explicit_contexts():
    source = """✤⛓ SET LIST ⛓✤
0:02:03 OP明け
0:02:11 01．私は最強 / ウタ（Ado）
0:06:34 02．ETERNAL BLAZE / 水樹奈々
0:11:52 💬こんばんは～
0:16:15 03．ANIMA / ReoNa
0:20:15 💧水汲みタイム
0:21:48 04．唱 / Ado
0:22:19 ㊗2027年、明けましておめでとうございます！
0:25:00 🎞エンディングムービー
0:25:59 未公開オリジナル"""
    out = _parse(source)
    assert [x[0] for x in out] == ["0:02:11","0:06:34","0:16:15","0:21:48","0:25:59"]
    # Broken sequence cannot supply contextual proof.
    assert any(x[1] == "OP明け" for x in _parse(source.replace("03．", "05．")))
    assert any(x[1] == "こんばんは～" for x in _parse(source.replace("💬こんばんは～", "💬こんばんは～ / Artist")))
    assert any(x[1] == "OP明け" for x in _parse(source.replace("0:02:03 OP明け", "0:02:03 OP明け / Artist")))


def test_known_noworld_release_metadata_only_with_same_source_bare_credit():
    src = """14:38 MYOB - NoWorld 1st EP「制御不能」
25:41 HELLo World - NoWorld 2nd Album 「境界のアポカリプスは謳う」
1:10:49 meLIE - NoWorld
1:51:54 ハッピーニューイヤー"""
    assert [x[2] for x in _parse(src)] == ["NoWorld","NoWorld","NoWorld",""]
    assert any(x[1] == "ハッピーニューイヤー" for x in _parse(src))
    assert any(x[2] == "NoWorld 1st EP「制御不能」" for x in _parse(src.replace("1:10:49 meLIE - NoWorld", "1:10:49 meLIE - Another Artist")))
    assert any(x[2] == "NoWorld 1st EP「福隠」" for x in _parse(src.replace("1st EP「制御不能」", "1st EP「福隠」")))
    assert any(x[2] == "Other 1st EP「制御不能」" for x in _parse(src.replace("NoWorld 1st EP","Other 1st EP")))
