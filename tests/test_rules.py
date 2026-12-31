"""rules.py 统一规则单元测试（对应 RULES.md R01-R23）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from yt_comment_automation import rules  # noqa: E402


def test_r01_fullwidth_digits():
    assert rules.normalize_fullwidth("１・２・３") == "1・2・3"
    assert rules.normalize_fullwidth("オリジナル１（少し）") == "オリジナル1（少し）"


def test_r10_fullwidth_ascii():
    assert rules.normalize_fullwidth("ＬＩＦＥ") == "LIFE"
    assert rules.normalize_fullwidth("０１. RE:I AM") == "01. RE:I AM"


def test_r02_numeral_prefix_protects_8_32():
    assert rules.strip_leading_numeral_prefix("01. 'PPPP' / TAK") == "'PPPP' / TAK"
    assert rules.strip_leading_numeral_prefix("8.32") == "8.32"  # 纯数字歌名保护


def test_r03_fullwidth_bracket_numeral():
    assert rules.strip_leading_fullwidth_bracket_numeral("〔10〕 JANE DOE") == "JANE DOE"


def test_r04_list_decoration():
    assert rules.strip_list_decoration_prefix("└  Blue Jeans / HANA") == "Blue Jeans / HANA"


def test_r05_single_quotes():
    assert rules.strip_surrounding_single_quotes("'PPPP'") == "PPPP"
    # Don't say "lazy" 不以单引号开头，内部双引号不删
    assert rules.strip_surrounding_single_quotes("Don't say \"lazy\"") == "Don't say \"lazy\""


def test_r06_transliteration_paren():
    assert rules.strip_parenthetical_transliteration("絶頂讃歌 (Zetchou Sanka | Orgasm Anthem)") == "絶頂讃歌"
    assert rules.strip_parenthetical_transliteration("ryo(supercell)") == "ryo(supercell)"
    assert rules.strip_parenthetical_transliteration("千石撫子(CV. 花澤香菜)") == "千石撫子(CV. 花澤香菜)"


def test_r07_performance_notes():
    assert rules.strip_performance_note_parens("ロビンソン（少し）") == "ロビンソン"
    assert rules.strip_performance_note_parens("瞬き（1番のみ）") == "瞬き"
    assert rules.strip_performance_note_parens("ラストバージン（1番）") == "ラストバージン"
    assert rules.strip_performance_note_parens("ウィステリア（ちょっと）") == "ウィステリア"
    assert rules.strip_performance_note_parens("エイリアンズ（練習）") == "エイリアンズ"
    assert rules.strip_performance_note_parens("Lemon（うろ覚え）") == "Lemon"


def test_r08_noise_line():
    assert rules.is_noise_line("締め")
    assert rules.is_noise_line("1,2曲リクエスト")
    assert not rules.is_noise_line("リクエスト")


def test_r09_protected_titles():
    assert rules.has_protected_title("Don't say \"lazy\"")
    assert rules.has_protected_title("ryo(supercell)")
    assert rules.has_protected_title("DISH//")
    assert rules.has_protected_title("ツインテールは20歳まで♡")
    assert rules.has_protected_title("粛清!!ロリ神レクイエム☆")
    assert not rules.has_protected_title("バラライカ")


def test_r13_track_number_prefix():
    assert rules.strip_leading_numeral_prefix("01. RE:I AM") == "RE:I AM"
    assert rules.strip_leading_numeral_prefix("16. 奏（かなで）") == "奏（かなで）"


def test_r14_furigana_parens():
    assert rules.strip_furigana_parens("奏（かなで）") == "奏"
    assert rules.strip_furigana_parens("涼宮ハルヒ(平野綾)") == "涼宮ハルヒ(平野綾)"  # 括号含汉字不删


def test_r15_release_date():
    assert rules.strip_release_date_parens("Aimer (2019/05/05)") == "Aimer"
    assert rules.strip_release_date_parens("橋本潮 [2018年]") == "橋本潮"


def test_apply_song_cleanup_integration():
    # 组合：序号 + 表演备注 + 译文括号
    assert rules.apply_song_cleanup("01. ロビンソン（少し）/スピッツ") == "ロビンソン / スピッツ"
    assert rules.apply_song_cleanup("2. 絶頂讃歌 (Zetchou Sanka | Orgasm Anthem) / 和ぬか") == "絶頂讃歌 / 和ぬか"
    # 纯数字歌名保护
    assert rules.apply_song_cleanup("8.32 / *Luna") == "8.32 / *Luna"
    # 受保护标题不删
    assert rules.apply_song_cleanup("Don't say \"lazy\" - 桜高軽音部") == "Don't say \"lazy\" - 桜高軽音部"
    assert rules.apply_song_cleanup("ラストバージン（1番）/RADWIMPS") == "ラストバージン / RADWIMPS"
    # 发行日期删除
    assert rules.apply_song_cleanup("Aimer (2019/05/05)") == "Aimer"


def test_rule_re_i_am_protected():
    """R02/R13/SerialMarker：RE:I AM 的 RE: 是歌名一部分，不可剥离。"""
    parsed = rules.apply_song_cleanup("01. RE:I AM // Aimer")
    assert "RE:I AM" in parsed
    assert "Aimer" in parsed


def test_rule_remix_protected():
    """R06：括号内含 Remix 是版本标注，不是译文注释，保留。"""
    parsed = rules.apply_song_cleanup("モニタリング (Best Friend Remix) / DECO*27")
    assert "モニタリング (Best Friend Remix)" in parsed
    assert "DECO*27" in parsed


def test_rule_version_spelled_out_protected():
    """R06：Version 全拼与 ver 缩写一样是版本标注，保留（与 clean.py 版本词表一致）。"""
    parsed = rules.apply_song_cleanup("草創のスレシア (Jazz Version) / ネモ・テルミナス")
    assert "草創のスレシア (Jazz Version)" in parsed
    assert "ネモ・テルミナス" in parsed
    # 真正含空格的译文/罗马字括号仍要删除
    assert rules.apply_song_cleanup("絶頂讃歌 (Zetchou Sanka | Orgasm Anthem) / 和ぬか").startswith("絶頂讃歌 /")


def test_rule_performance_notes():
    """R07：表演备注括号删除（含新 short. 变体）。"""
    parsed = rules.apply_song_cleanup("メルティランドナイトメア(short.) // 初音ミク／はるまきごはん")
    assert "メルティランドナイトメア" in parsed


def test_rule_fullwidth_bracket_numeral():
    """R03：全角括号序号剥离。"""
    parsed = rules.apply_song_cleanup("〔10〕 JANE DOE")
    assert "JANE DOE" in parsed

def test_r20_verified_title_alias_is_exact():
    assert rules.normalize_verified_song_title("G-行為", "RADWIMPS") == "G行為"
    for song, artist in [
        ("G-行為", "other"), ("G-行為", None), ("G行為", "RADWIMPS"),
        ("G-行為 (Live)", "RADWIMPS"), ("G-行為別版", "RADWIMPS"),
        ("G-行為", "RADWIMPS feat. other"), ("G-行為", "radwimps"),
        ("G-行為", "RADWIMPS cover"), ("G-行為", ""),
        ("G-行為", "RADWIMPSさん"), ("G–行為", "RADWIMPS"),
        ("三ツ矢サイダー", "Aqua Timez"), ("D-tecnoLife", "UVERworld"),
    ]:
        assert rules.normalize_verified_song_title(song, artist) == song


def test_r21_only_explicit_source_local_song_talk_legend():
    assert rules.is_explicit_song_talk_icon_legend("🎶/歌　💬/トーク")
    assert rules.is_explicit_song_talk_icon_legend("💬️：雑談 | 🎵／歌曲")
    assert not rules.is_explicit_song_talk_icon_legend("💬/トーク")
    assert not rules.is_explicit_song_talk_icon_legend("🎶/歌 って 💬/トーク だよ")
    assert not rules.is_explicit_song_talk_icon_legend("1:20 🎶/歌 💬/トーク")
    assert rules.is_declared_talk_icon_prefix("🐰💬 ")
    assert rules.is_declared_talk_icon_prefix("└ 💬️ ")
    assert not rules.is_declared_talk_icon_prefix("🐰🎶💬 ")
    assert not rules.is_declared_talk_icon_prefix("歌詞💬 ")
    assert not rules.is_declared_talk_icon_prefix("💬🐰 ")

def test_r23_only_standalone_decorated_compound_announcement_heading():
    for heading in ("〜告知・お知らせ〜", "【お知らせ・告知】", " ～ 告知 ・ お知らせ ～ "):
        assert rules.is_explicit_announcement_section_heading(heading)
    for ambiguous in (
        "告知", "お知らせ", "告知・お知らせ", "〜告知〜", "【お知らせ】",
        "0:12 〜告知・お知らせ〜", "〜告知・お知らせ〜 / Artist",
        "僕からのお知らせ / Artist", "告知・お知らせ / Artist",
        "〜告知・お知らせ〜 0:12 Product",
    ):
        assert not rules.is_explicit_announcement_section_heading(ambiguous)
    for heading in (
        "～Set List～", "セットリスト／Set List", "【歌唱再開】",
        ":_サイリウム1:セットリスト／Set List:_サイリウム3:",
        "《Setlist》", "🐤💛💌💕セットリスト🐧🩵💌💕",
        "～ Set List ～ (曲名のみになります)", "セットリスト：",
        "‐‐✦✧ SETLIST ✧✦", "セトリ", "セトリ＆タイムスタンプ",
    ):
        assert rules.is_explicit_song_section_heading(heading)
    for not_heading in (
        "0:12 Set List / Artist", "Set List / Artist", "歌詞", "お知らせ", "歌",
        "僕のセットリスト", "🐤セットリスト物語🐧",
        "🐤セットリスト", "《Setlist》 / Artist", "～Set List～ (別名)",
        "Setlist：歌名 / Artist",
    ):
        assert not rules.is_explicit_song_section_heading(not_heading)

def test_r23_mixed_heading_helpers_are_marked_complete_and_not_title_substrings():
    assert rules.has_marked_song_heading_suffix("0:20 Product 【歌唱再開】")
    assert rules.has_marked_song_heading_prefix("《Setlist》 Actual Song / Artist")
    for text in ("0:20 MySetlist", "0:20 My Set List", "僕のセットリスト", "歌名 Set List"):
        assert not rules.has_marked_song_heading_suffix(text)
    assert not rules.has_marked_song_heading_prefix("《Setlist》Story / Artist")


def test_formal_title_punctuation_and_single_field_cleanup():
    assert rules.apply_song_cleanup("D/N/A", field_only=True) == "D/N/A"
    assert rules.apply_song_cleanup("D/N/A / Azari feat.flower") == "D/N/A / Azari feat.flower"
    assert rules.apply_song_cleanup("09．1/3の純情な感情 / SIAM SHADE") == "1/3の純情な感情 / SIAM SHADE"
    assert rules.apply_song_cleanup("サムライハート(Some Like It Hot!!) / SPYAIR") == "サムライハート(Some Like It Hot!!) / SPYAIR"
    assert rules.apply_song_cleanup("「僕は...」 / あたらよ") == "「僕は...」 / あたらよ"
    assert rules.apply_song_cleanup("8.32", field_only=True) == "8.32"
    assert rules.apply_song_cleanup("AC/DC", field_only=True) == "AC/DC"


def test_protected_title_ordinal_does_not_override_name():
    for title in ("「僕は...」", "サムライハート(Some Like It Hot!!)", 'Don’t say "lazy"'.replace("’", "'")):
        assert rules.apply_song_cleanup("01．" + title, field_only=True) == title
        assert rules.apply_song_cleanup(title, field_only=True) == title
    assert rules.apply_song_cleanup("8.32", field_only=True) == "8.32"
    assert rules.apply_song_cleanup("01. 8.32", field_only=True) == "8.32"
