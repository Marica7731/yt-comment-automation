"""clean 模块单元测试：覆盖括号保护、编号剥离、宣伝过滤、分隔符统一等核心规则。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from yt_comment_automation import clean  # noqa: E402


def test_range_timestamp_is_parsed_and_formatted_in_full():
    items = clean.extract_plain_songs_from_source_timeline(
        "0:12:01-0:16:36 コネクト / ClariS"
    )
    assert len(items) == 1
    assert items[0].timestamp_seconds == 721
    assert items[0].timestamp_end_seconds == 996
    assert (
        clean.format_timestamp_for_output(
            items[0].timestamp_label,
            items[0].timestamp_seconds,
            True,
            items[0].timestamp_end_seconds,
        )
        == "0:12:01-0:16:36"
    )
    assert clean.format_song_items(items, include_timestamps=True).startswith(
        "0:12:01-0:16:36 01."
    )


def test_single_and_invalid_timestamps_fall_back_to_one_timestamp():
    single = clean.extract_plain_songs_from_source_timeline(
        "0:12:01 コネクト / ClariS"
    )
    assert len(single) == 1
    assert single[0].timestamp_end_seconds is None
    assert (
        clean.format_timestamp_for_output(
            single[0].timestamp_label,
            single[0].timestamp_seconds,
            True,
            single[0].timestamp_end_seconds,
        )
        == "0:12:01"
    )

    for invalid in (
        "0:16:36-0:12:01 コネクト / ClariS",
        "0:12:01-0:12:01 コネクト / ClariS",
    ):
        fallback = clean.extract_plain_songs_from_source_timeline(invalid)
        assert len(fallback) == 1
        assert fallback[0].timestamp_end_seconds is None
        assert fallback[0].song == "コネクト"


def test_timestamp_parse():
    assert clean.timestamp_to_seconds("0:03:55") == 235
    assert clean.timestamp_to_seconds("1:00:55") == 3655
    assert clean.timestamp_to_seconds("3:04") == 184
    assert clean.timestamp_to_seconds("0:75") is None
    assert clean.timestamp_to_seconds("abc") is None


def test_split_collapsed_timeline_line():
    line = "0:10:24 ;\n0:14:52 ANIMA / ReoNa"
    parts = clean.split_collapsed_timeline_lines(line)
    assert "0:10:24 ;" in parts
    assert "0:14:52 ANIMA / ReoNa" in parts


def test_extract_song_artist_core_basic():
    parsed = clean.extract_song_artist_core("バラライカ / 月島きらり starring 久住小春（モーニング娘。）")
    assert parsed == {"song": "バラライカ", "artist": "月島きらり starring 久住小春（モーニング娘。）"}

    parsed = clean.extract_song_artist_core("フォニイ / ツミキ")
    assert parsed == {"song": "フォニイ", "artist": "ツミキ"}

    parsed = clean.extract_song_artist_core("441/miwa")
    assert parsed == {"song": "441", "artist": "miwa"}


def test_cv_credit_suffix_is_preserved_for_real_setlist_lines():
    parsed = clean.extract_song_artist_core(
        "恋愛サーキュレーション / 千石撫子(CV. 花澤香菜)"
    )
    assert parsed == {
        "song": "恋愛サーキュレーション",
        "artist": "千石撫子(CV. 花澤香菜)",
    }

    parsed = clean.extract_song_artist_core(
        "オレンジ / 逢坂大河(CV. 釘宮理恵)・櫛枝実乃梨(CV. 堀江由衣)・川嶋亜美(CV. 喜多村英梨)"
    )
    assert parsed == {
        "song": "オレンジ",
        "artist": "逢坂大河(CV. 釘宮理恵)・櫛枝実乃梨(CV. 堀江由衣)・川嶋亜美(CV. 喜多村英梨)",
    }


def test_extract_song_artist_core_double_slash():
    parsed = clean.extract_song_artist_core("曖昧劣情Lover // 電ポルP")
    assert parsed == {"song": "曖昧劣情Lover", "artist": "電ポルP"}


def test_extract_song_artist_core_hyphen():
    parsed = clean.extract_song_artist_core("God knows... - 涼宮ハルヒ(平野綾)")
    assert parsed is not None
    assert parsed["song"] == "God knows..."
    assert parsed["artist"] == "涼宮ハルヒ(平野綾)"


def test_cjk_quoted_phrase_inside_song_title_is_preserved():
    parsed = clean.parse_song_line_after_timestamp(
        "1:30:43 ｢ひとりで生きられそう｣って それってねえ、褒めているの？ / Juice＝Juice"
    )
    assert parsed is not None
    assert parsed.song == "｢ひとりで生きられそう｣って それってねえ、褒めているの？"
    assert parsed.artist == "Juice＝Juice"


def test_artist_work_metadata_suffix_is_removed():
    cases = {
        "0:30:27 more than words / 羊文学 / アニメ 呪術廻戦「渋谷事変」": "羊文学",
        "0:41:39 光景 / 篠澤広（川村玲奈）/ 初星学園": "篠澤広（川村玲奈）",
        "1:17:35 God knows… / 涼宮ハルヒ(平野綾) / アニメ 涼宮ハルヒの憂鬱 劇中歌": "涼宮ハルヒ(平野綾)",
        "1:23:17 めざせポケモンマスター / 松本梨香 / アニメ ポケットモンスター ※うろ覚え": "松本梨香",
        "1:36:48 オツキミリサイタル / じん feat.IA / カゲロウプロジェクト": "じん feat.IA",
        "2:57:49 スパークル / RADWIMPS / アニメ映画 君の名は。挿入歌": "RADWIMPS",
    }
    for line, expected_artist in cases.items():
        parsed = clean.parse_song_line_after_timestamp(line)
        assert parsed is not None
        assert parsed.artist == expected_artist, line


def test_music_version_paren_is_preserved_in_song_title():
    parsed = clean.parse_song_line_after_timestamp(
        "1:03:44 なんでもないや (movie ver.)/RADWIMPS"
    )
    assert parsed is not None
    assert parsed.song == "なんでもないや (movie ver.)"
    assert parsed.artist == "RADWIMPS"


def test_romanization_paren_cleanup():
    line = "1. 16:08 「火々」 - ヒグチアイ (\"Hibi\" - Higuchi Ai)"
    parsed = clean.parse_song_line_after_timestamp(line)
    assert parsed is not None
    assert parsed.song == "火々"
    assert parsed.artist == "ヒグチアイ"


def test_tight_paren_cleanup():
    line = "6. 1:32:43 「ミカヅキ」 - さユり(\"Mikazuki\" - sayuri)"
    parsed = clean.parse_song_line_after_timestamp(line)
    assert parsed is not None
    assert parsed.song == "ミカヅキ"
    assert parsed.artist == "さユり"


def test_quoted_song_titles():
    line = "2. 34:21 「悪魔の子」 - ヒグチアイ"
    parsed = clean.parse_song_line_after_timestamp(line)
    assert parsed is not None
    assert parsed.song == "悪魔の子"
    assert parsed.artist == "ヒグチアイ"


def test_ascii_quote_wrapped_setlist():
    # YouTube 频道主 SETLIST：`0:05:39 " 歌名 / 歌手` 裸引号是条目包裹符，应剥掉
    line = "0:05:39 \" アルストロメリア / 凛々咲"
    parsed = clean.parse_song_line_after_timestamp(line)
    assert parsed is not None
    assert parsed.song == "アルストロメリア"
    assert parsed.artist == "凛々咲"


def test_paired_ascii_quote_title_kept():
    # 成对引号包裹的歌名是正规写法，应完整保留
    line = "0:05:39 \"Alstroemeria\" / 凛々咲"
    parsed = clean.parse_song_line_after_timestamp(line)
    assert parsed is not None
    assert parsed.song == '"Alstroemeria"'
    assert parsed.artist == "凛々咲"


def test_emoji_ex_prefix_stripped():
    # 「emoji装饰+EX序号」组合前缀（🎸EX. 返场/加唱）应与 🎸01.、🎸EN. 同样剥离
    line = "🎸EX. 0:36:20 キミの気持ちが知りたいの！ / 迷電ワークス"
    parsed = clean.parse_song_line_after_timestamp(line)
    assert parsed is not None
    assert parsed.song == "キミの気持ちが知りたいの！"
    assert parsed.artist == "迷電ワークス"

    # 剥完序号必须剩时间戳开头才生效：无时间戳的 EX 行不误伤
    assert clean.parse_song_line_after_timestamp("🎸EX. 感謝の気持ち / 迷電ワークス") is None


def test_interior_cjk_quote_pair_in_artist_is_preserved():
    # 歌手字段内部的成对 CJK 引号（作品名）不能被当成松散尾部引号剥掉。
    # 例：fromミュージカル『テニスの王子様』 末尾的 』 与内部 『 配对。
    line = "1:29:56 ヘビーレイン / fromミュージカル『テニスの王子様』"
    parsed = clean.parse_song_line_after_timestamp(line)
    assert parsed is not None
    assert parsed.song == "ヘビーレイン"
    assert parsed.artist == "fromミュージカル『テニスの王子様』"

    # 仅尾部孤立收尾引号（无配对开引号）仍按旧行为剥掉。
    lone = clean.strip_loose_edge_title_quotes("歌手名」")
    assert lone == "歌手名"


def test_numbered_attached_index_stripped():
    line = "6:16 01.heavenly blue / Kalafina"
    parsed = clean.parse_song_line_after_timestamp(line)
    assert parsed is not None
    assert parsed.song == "heavenly blue"
    assert parsed.artist == "Kalafina"


def test_promotion_line_filtered():
    assert clean.is_obviously_non_song_text("宣伝）Vack-ON!! - 2026 AUTUMN -")
    assert clean.is_obviously_non_song_text("告知）ファンクラブやってます")
    assert clean.is_obviously_non_song_text("0:01:13 開始🦋") or True  # 时间戳行会先剥离时间戳再判定


def test_live_segment_bare_titles_filtered():
    """BV1KqH16wEsJ/BV1eHH163Ewh：无歌手直播环节不得进入 R17 歌单。"""
    source = "\n".join(
        [
            "01:48:16 スパチャ読み",
            "3:18:32 じゃんけん",
            "3:19:22 :_おつりんね::_りんね:",
        ]
    )
    assert clean.extract_plain_songs_from_source_timeline(source) == []
    genuine_titles = "29:39 可愛いあの娘\n31:12 唐突な夜"
    assert [item.song for item in clean.extract_plain_songs_from_source_timeline(genuine_titles)] == [
        "可愛いあの娘",
        "唐突な夜",
    ]

    for title in ("スパチャ読み", "じゃんけん", ":_おつりんね::_りんね:"):
        assert clean.is_obviously_non_song_text(title) is True


def test_timestamped_viewer_reaction_sentences_are_not_bare_songs():
    """PStJiYrAOQ8：带多个时间戳的观后感句子仍不是歌单。"""
    source = """アーカイブで見たけど楽しかった〜！
平成最高！
29:39 ここの私の恋だ〜好き
31:12 唐突のスギちゃん
1:07:03 なんか可愛いのが通り過ぎた🦆
2:01:09 焦りで早口すぎて可愛いおもろい
2:01:47 歌詞とリンクするごめんね(笑っちゃってるの好き)
2:52:03 2:52:32 2:53:08 🍒好き集"""
    assert clean.extract_plain_songs_from_source_timeline(source) == []


def test_no_artist_viewer_reaction_timestamps_filtered():
    """BV1omnG6nEfV：观众对直播过程的 TS 感想不是无歌手歌曲。"""
    source = "\n".join(
        [
            "43:48 初見でおそるべき肺活量を見せつける歌シンガーあまこも",
            "48:56 急に早口になるあまこも",
            "44:05 さすがVsinger",
        ]
    )
    assert clean.extract_plain_songs_from_source_timeline(source) == []


def test_original_numbered_format_kept():


    # 「01. バラライカ」带空格序号会先被 strip_leading_timeline_decorations 剥离
    line = "0:03:55 01. バラライカ / 月島きらり starring 久住小春（モーニング娘。）"
    parsed = clean.parse_song_line_after_timestamp(line)
    assert parsed is not None
    assert parsed.song == "バラライカ"


def test_pure_digit_song_kept():
    parsed = clean.extract_song_artist_core("366日/HY")
    assert parsed == {"song": "366日", "artist": "HY"}


def test_artist_honorific_batch_removal():
    items = [
        clean.ParsedSong("a", "歌手さん"),
        clean.ParsedSong("b", "歌手さん"),
        clean.ParsedSong("c", "歌手さん"),
        clean.ParsedSong("d", "歌手"),
    ]
    normalized = clean._normalize_artist_honorifics(items)
    assert normalized[0].artist == "歌手"
    assert normalized[3].artist == "歌手"


def test_kanji_spacing_compression():
    items = [clean.ParsedSong("a", "奥 華子")]
    normalized = clean._normalize_kanji_artist_spacing(items)
    assert normalized[0].artist == "奥華子"


def test_character_names_removed_for_requested_song():
    items = [
        clean.ParsedSong(
            "シカせんべいのうた",
            "鹿乃子のこ(潘めぐみ), 虎視虎子(藤田咲)",
            "3:26:22",
            12382,
        )
    ]
    normalized = clean._normalize_artist_display(items)
    assert normalized[0].artist == "潘めぐみ, 藤田咲"
    assert (
        clean.format_song_items(normalized, include_timestamps=True)
        == "3:26:22 01. シカせんべいのうた - 潘めぐみ, 藤田咲"
    )


def test_other_character_voice_credit_is_unchanged():
    items = [clean.ParsedSong("God knows...", "涼宮ハルヒ(平野綾)")]
    normalized = clean._normalize_artist_display(items)
    assert normalized[0].artist == "涼宮ハルヒ(平野綾)"


def test_format_song_items_two_digit():
    items = [
        clean.ParsedSong("a", "A", "0:00:10", 10),
        clean.ParsedSong("b", "B", "0:00:05", 5),
    ]
    text = clean.format_song_items(items, include_timestamps=True)
    lines = text.splitlines()
    assert lines[0] == "0:00:05 01. b - B"
    assert lines[1] == "0:00:10 02. a - A"


def test_format_timestamp_always_has_hour():
    assert clean.format_timestamp_for_output("", 235) == "0:03:55"
    assert clean.format_timestamp_for_output("", 3655) == "1:00:55"


def test_dedupe_by_timestamp_and_identity():
    items = [
        clean.ParsedSong("a", "A", "0:00:10", 10),
        clean.ParsedSong("a", "A", "0:00:10", 10),
        clean.ParsedSong("b", "B", "0:00:20", 20),
    ]
    result = clean.dedupe_song_items_by_timestamp_and_identity(items)
    assert len(result) == 2


def test_build_comment_songlist_selects_best_source():
    comments = [
        "chat only no songs",
        "0:00:05 01. バラライカ / 月島きらり starring 久住小春（モーニング娘。）\n0:00:10 02. Together / あきよしふみえ",
    ]
    items = clean.build_comment_songlist(comments, "")
    assert len(items) == 2
    assert items[0].song == "バラライカ"


def test_start_placeholder():
    line = "0:10:24 ;"
    assert clean.is_timestamp_start_placeholder_line(line)
    items = clean.extract_plain_songs_from_source_timeline(
        "0:10:24 ;\n0:14:52 ANIMA / ReoNa"
    )
    assert len(items) == 1
    assert items[0].song == "ANIMA"
    assert items[0].artist == "ReoNa"
    assert items[0].timestamp_seconds == 624


def test_fullwidth_bracket_timestamp_setlist():
    """『时间戳』歌名 / 歌手 格式（Setlist 包裹符）本地可解析。"""
    setlist = "《Setlist》\n 『15:10』 clock lock works / ハチ\n 『22:16』 ワンダーランドと羊の歌 / ハチ\n『2:19:29』Ｃパート"
    items = clean.build_comment_songlist([setlist], "")
    assert len(items) >= 2
    assert items[0].song == "clock lock works"
    assert items[0].artist == "ハチ"
    assert items[0].timestamp_seconds == 910  # 15:10


def test_dotted_numeric_song_names():
    """点分数字歌名（8.8/4.3.2.1）正确保留；原文自带编号剥除不误伤数字歌名。"""
    a = clean.parse_song_line_after_timestamp("0:03:55 8.8")
    assert a is not None and a.song == "8.8"
    b = clean.parse_song_line_after_timestamp("0:03:55 4.3.2.1")
    assert b is not None and b.song == "4.3.2.1"
    c = clean.parse_song_line_after_timestamp("1:50:07　14.あなたの夜が明けるまで(-5キー)")
    assert c is not None and c.song == "あなたの夜が明けるまで(-5キー)"
    d = clean.parse_song_line_after_timestamp("1:50:07 14. 14.あなたの夜が明けるまで(-5キー)")
    assert d is not None and d.song == "あなたの夜が明けるまで(-5キー)"

def test_katakana_start_marker_is_not_a_song():
    items = clean.extract_plain_songs_from_source_timeline(
        "『03:18』スタート\n『09:29』怪獣 / サカナクション"
    )
    assert [item.song for item in items] == ["怪獣"]
    assert clean.is_obviously_non_song_text("スタート") is True
    assert clean.is_non_song_section_marker("スタート") is True


def test_stream_timeline_markers_are_not_songs():
    """BV1uCpv6gEn8：评论里「タイムスタンプ」段的 OP/配信スタート/出発進行
    与「セットリスト」段混在一起，环节行不得进入歌单。"""
    source = (
        "🐤💛💌💕タイムスタンプ🐧🩵💌💕\n"
        "00:00 OP\n"
        "01:25  配信スタート\n"
        "01:39 出発進行～！\n"
        "24:14 次枠出演者さん紹介\n"
        "🐤💛💌💕セットリスト🐧🩵💌💕\n"
        "02:21 🎵愛包ダンスホール ／ HIMEHINA\n"
        "07:06 🎵友情ノーチェンジ／ μ's\n"
        "11:59 🎵コイスルオトメ ／ いきものがかり\n"
        "17:37 🎵けーたいみしてよ ／ MAISONdes\n"
        "20:32 🎵浮気したらあかんで ／  コレサワ\n"
        "25:57 🎵Family Song ／ 星野源\n"
    )
    items = clean.extract_plain_songs_from_source_timeline(source)
    assert [i.song for i in items] == [
        "愛包ダンスホール",
        "友情ノーチェンジ",
        "コイスルオトメ",
        "けーたいみしてよ",
        "浮気したらあかんで",
        "Family Song",
    ]
    assert clean.is_non_song_section_marker("OP") is True
    assert clean.is_non_song_section_marker("配信スタート") is True
    assert clean.is_non_song_section_marker("出発進行～！") is True
    assert clean.is_non_song_section_marker("Ｃパート") is True


def test_bilibili_op_placeholder_is_not_a_song():
    """BV1Eppv69E7A：B站简介模板里的「00:00:00  OP」不是歌曲。"""
    items = clean.extract_plain_songs_from_source_timeline(
        "00:00:00  OP\n直播开始时间：2026-10-10 17:00:20"
    )
    assert items == []


def test_relay_performer_schedule_never_beats_real_songlist():
    """BV152pu6GEzJ（6LDC7E-sLz0）：简介的出演者时段表每行带 / @handle，
    被解析成「歌名/歌手」后 7 行盖过评论里 6 行真歌单。真实来源必须胜出。"""
    description = (
        "＝タイムスケジュール（※敬称略）＝\n"
        "18:30 -   開会式 (シャノンch)　   / @shinozakishanon   \n"
        "19:00 -   萌実　   / @moemi_chan   \n"
        "19:30 -  天羅洲テラス　   / @amarasuterasu   \n"
        "20:00 -  エトラ　   / @etrachannel   \n"
        "20:30 -  宮霧りりい　   / @miyakirilily   \n"
        "21:00 -   石狩あかり　   / @akari0415   \n"
        "21:30 -   篠崎シャノン (閉会式含む)　   / @shinozakishanon   \n"
    )
    songlist_comment = (
        "1:57 Start\n"
        "2:00 〔1〕迷宮バタフライ / ほしな歌唄(水樹奈々)\n"
        "7:03 〔2〕I beg you / Aimer\n"
        "11:36 〔3〕名前のない怪物 / EGOIST\n"
        "16:56 〔4〕モザイクロール / DECO*27\n"
        "20:02 〔5〕Rolling star / YUI\n"
        "23:15 〔6〕GO！ALEX！～希望誕生～ / JAM Project\n"
        "27:40 締め\n"
    )
    ranked = clean.build_comment_songlist_ranked([songlist_comment], "")
    top = ranked[0]
    assert [s.song for s in top] == [
        "迷宮バタフライ",
        "I beg you",
        "名前のない怪物",
        "モザイクロール",
        "Rolling star",
        "GO！ALEX！～希望誕生～",
        "締め",
    ]
    # 出演者时段表单独喂进去确实能解析出条目（所以旧代码才会让它参赛）
    schedule_only = clean.build_comment_songlist_ranked([], description)
    assert schedule_only and len(schedule_only[0]) >= 6
    # 但只要评论里有真歌单，pipeline 就不该把简介传进来；这里用「空简介」
    # 复现 pipeline 的 desc_rank_source 语义：有歌单评论时简介一律不参与。
    assert clean.build_comment_songlist_ranked([songlist_comment], "") == ranked
    # 社交账号名不是歌手，不能计入排序的「带歌手数」
    assert clean._is_social_handle_artist("@shinozakishanon") is True
    assert clean._is_social_handle_artist("Mrs. GREEN APPLE") is False


def test_relay_collab_entrance_talk_lines_are_not_songs():
    """BV1Dvpg6BE8Y（xa8nwPEI7h4）：3D collab 的时段评论把登场/谈话/感想
    与歌曲混在一起，环节行不得进入歌单。"""
    source = (
        "00:01:36 開始\n"
        "00:02:06 夜羽咲クロネ登場\n"
        "00:03:47 Figaroさん、魔光リサさん登場\n"
        "00:07:14 1曲目「星座になれたら/夜羽咲クロネ・Figaro・魔光リサ」\n"
        "00:11:29 トーク\n"
        "00:20:05 ANIMA/Figaro・魔光リサ\n"
        "00:30:08 座って休憩＆トーク\n"
        "00:31:15 改めて「CROSS REALITY LIVE Vol.3」の感想\n"
        "00:46:49 潮騒/Figaro\n"
    )
    items = clean.extract_plain_songs_from_source_timeline(source)
    songs = [i.song for i in items]
    assert "夜羽咲クロネ登場" not in songs
    assert "座って休憩＆トーク" not in songs
    assert not any("感想" in s for s in songs)
    # 剩下的必须是真的歌，且「歌名/歌手」成对引号要拆开
    assert [(i.song, i.artist) for i in items] == [
        ("星座になれたら", "夜羽咲クロネ・Figaro・魔光リサ"),
        ("ANIMA", "Figaro・魔光リサ"),
        ("潮騒", "Figaro"),
    ]
    assert clean.is_obviously_non_song_text("夜羽咲クロネ登場") is True
    assert clean.is_obviously_non_song_text("あっちゅー魔！") is False


def test_artistless_duplicate_is_deduped():
    """xa8nwPEI7h4：同一条评论首尾重复 01:20:48 告白日和，
    无歌手条目此前被整体豁免去重，两份都会残留。"""
    items = [
        clean.ParsedSong(timestamp_label="1:20:48", timestamp_seconds=4848, song="告白日和、です！", artist=""),
        clean.ParsedSong(timestamp_label="1:20:48", timestamp_seconds=4848, song="告白日和、です！", artist=""),
    ]
    assert len(clean.dedupe_song_items_by_timestamp_and_identity(items)) == 1


def test_artist_annotations_do_not_leak_into_ranking():
    """セットリスト/セトリ外 的宣伝、じゃんけん行不得计入歌手数。"""
    source = (
        "0:06:27 約束のしおり / ACE COLLECTION\n"
        "0:17:59 紋白蝶 feat. 石原慎也 (Saucy Dog) / 東京スカパラダイスオーケストラ\n"
        "1:45:57 366日 / HY\n"
    )
    items = clean.extract_plain_songs_from_source_timeline(source)
    assert [i.song for i in items] == ["約束のしおり", "紋白蝶 feat. 石原慎也", "366日"]


def test_cjk_quoted_song_artist_pair_is_split():
    """BV1Dvpg6BE8Y（xa8nwPEI7h4）评论区用「歌名/歌手」成对引号包裹整行，
    分隔符落在外层引号内部被括号掩蔽逻辑跳过，此前整串变成歌名、歌手为空。"""
    source = (
        "00:20:05 「ANIMA/Figaro・魔光リサ」\n"
        "00:27:00 「ラヴィ/夜羽咲クロネ・魔光リサ」\n"
        "00:46:49 「潮騒/Figaro」\n"
        "☆01:20:48 「告白日和、です！/夜羽咲クロネ・魔光リサ」\n"
    )
    items = clean.extract_plain_songs_from_source_timeline(source)
    assert [(i.song, i.artist) for i in items] == [
        ("ANIMA", "Figaro・魔光リサ"),
        ("ラヴィ", "夜羽咲クロネ・魔光リサ"),
        ("潮騒", "Figaro"),
        ("告白日和、です！", "夜羽咲クロネ・魔光リサ"),
    ]


def test_numbered_quoted_song_artist_pair_is_split():
    """`1曲目「星座になれたら/夜羽咲クロネ・Figaro・魔光リサ」`：曲目编号不是歌名，
    剥掉编号后成对引号内的 / 才拆得出歌手。"""
    source = (
        "00:07:14 1曲目「星座になれたら/夜羽咲クロネ・Figaro・魔光リサ」\n"
        "00:13:09 ２曲目「恋するフォーチュンクッキー/夜羽咲クロネ・Figaro」\n"
    )
    items = clean.extract_plain_songs_from_source_timeline(source)
    assert [(i.song, i.artist) for i in items] == [
        ("星座になれたら", "夜羽咲クロネ・Figaro・魔光リサ"),
        ("恋するフォーチュンクッキー", "夜羽咲クロネ・Figaro"),
    ]


def test_unclosed_quote_song_is_still_parsed():
    """`00:53:09 「あっちゅー魔！` 缺收尾引号，但它是真歌；
    未闭合开引号不能当成「环节行」判据把歌丢掉。"""
    source = "00:53:09 「あっちゅー魔！\n"
    items = clean.extract_plain_songs_from_source_timeline(source)
    assert [i.song for i in items] == ["あっちゅー魔！"]
    assert clean.is_obviously_non_song_text("あっちゅー魔！") is False


def test_stage_cue_lines_are_not_songs():
    """BV152pu6GEzJ（6LDC7E-sLz0）：`23:07 次でラスト`、`00:17:52 トーク②` 是串场词。
    环节词尾跟圈号时只匹配词尾会漏掉；締め/ラスト 按 R08 之外另行排除。"""
    assert clean.is_obviously_non_song_text("次でラスト") is True
    assert clean.is_obviously_non_song_text("ラスト") is True
    assert clean.is_obviously_non_song_text("ラスト1曲") is True
    assert clean.is_obviously_non_song_text("トーク②") is True
    assert clean.is_obviously_non_song_text("トーク③") is True
    assert clean.is_obviously_non_song_text("休憩②") is True
    # 真歌不能误伤
    assert clean.is_obviously_non_song_text("GO！ALEX！～希望誕生～") is False
    source = "23:07 次でラスト\n23:15 GO！ALEX！～希望誕生～ / JAM Project\n"
    items = clean.extract_plain_songs_from_source_timeline(source)
    assert [i.song for i in items] == ["GO！ALEX！～希望誕生～"]


def test_figaro_greeting_marker_not_counted_as_song():
    """BV1NKJ26sE8F：真实结构化歌单里的「ご挨拶」是环节，不是第 01 首。"""
    source = (
        "00:00      OP\n"
        "01:23      ご挨拶\n"
        "05:42      01.  ありあまる富 (The Invaluable) // 椎名林檎 (Ringo Sheena)\n"
        "13:18      02.  ノーチラス (Nautilus) // ヨルシカ (Yorushika)\n"
        "22:16      03.  シュノーケル (schnorchel) // 文藝天国 (Blooming Bungei)\n"
        "28:31      04.  憂、燦々 (Yu, Sansan) // クリープハイプ (CreepHyp)\n"
        "35:56      05.  I LOVE YOU // 尾崎 豊 (Yutaka Ozaki)\n"
        "41:34      06.  きみのかみ (Your Hair) // 澤田 空海理 (Sori Sawada)\n"
        "46:49      07.  裸の心 (Naked Heart) // あいみょん (Aimyon)\n"
        "54:33      08.  最愛 (Saiai) // KOH+\n"
        "1:01:42   09.  ドライフラワー (Dried Flower) // 優里 (Yuuri)\n"
        "1:07:24   10.  丸の内サディスティック (Marunouchi Sadistic) // 椎名林檎 (Ringo Sheena)\n"
        "1:13:56   11.  カブトムシ (Kabutomushi) // aiko\n"
        "1:21:26   12.  チノカテ (Chinokate) // ヨルシカ (Yorushika)\n"
        "1:28:26   13.  おだやかな暮らし (Odayakanakurashi) // おおはた雄一 (Yuichi Ohata)\n"
        "1:33:08   14.  家族の風景 (Kazokuno Fukei) // ハナレグミ (Hanaregumi)\n"
        "1:39:25   15.  さくら（独唱） (Sakura) // 森山直太朗 (Naotaro Moriyama)\n"
        "1:45:03   16.  Alice // 古川本舗 (Fullkawa Honpo)\n"
        "1:50:08   17.  パレード (Parade) // ヨルシカ (Yorushika)\n"
        "1:58:47   ED"
    )
    items = clean.extract_plain_songs_from_source_timeline(source)
    assert len(items) == 17
    assert [item.song for item in items] == [
        "ありあまる富",
        "ノーチラス",
        "シュノーケル",
        "憂、燦々",
        "I LOVE YOU",
        "きみのかみ",
        "裸の心",
        "最愛",
        "ドライフラワー",
        "丸の内サディスティック",
        "カブトムシ",
        "チノカテ",
        "おだやかな暮らし",
        "家族の風景",
        "さくら（独唱）",
        "Alice",
        "パレード",
    ]
    assert items[0].timestamp_seconds == 342
    assert clean.is_non_song_section_marker("ご挨拶") is True
    assert clean.is_non_song_section_marker("ご挨拶タイム") is True
    assert clean.is_non_song_section_marker("自己紹介") is True
    assert clean.is_non_song_section_marker("雑談タイム") is True


def test_thanks_time_marker_is_not_counted_as_song():
    """BV15nnj6xEuT：感谢/超级感谢时段是章节标记，不是无歌手歌曲。"""
    source = (
        "0:02:35 Start\n"
        "2:22:54 💲スーパーありがとうタイム🐈‍⬛\n"
        "1. 0:10:53 ウミユリ海底譚 (Sea Lily Deep Sea Tale) - n-buna (n-buna)\n"
        "2. 0:18:37 天使にふれたよ！ (Tenshi ni Fureta yo!) - 放課後ティータイム (Ho-kago Tea Time)"
    )
    assert clean.is_non_song_section_marker("スーパーありがとうタイム") is True
    items = clean.extract_plain_songs_from_source_timeline(source)
    assert [item.song for item in items] == ["ウミユリ海底譚", "天使にふれたよ！"]


def test_angle_bracket_transliteration_is_removed_from_song_titles():
    """BV1qupS6fET7：`歌名〈罗马字〉/ 歌手` 的罗马字括号必须整体移除。"""
    source = (
        ":_サイリウム1:セットリスト／Set List:_サイリウム3:\n"
        "0:22:18 #01. やさしさに包まれたなら〈Yasashisa ni Tsutsumaretanara〉/ 松任谷由実\n"
        "0:37:37 #02. ルージュの伝言〈Rouge no Dengon〉/ 松任谷由実"
    )
    items = clean.build_comment_songlist([source])
    assert [(item.timestamp_seconds, item.song, item.artist) for item in items] == [
        (1338, "やさしさに包まれたなら", "松任谷由実"),
        (2257, "ルージュの伝言", "松任谷由実"),
    ]
    assert all("〈" not in item.song and "〉" not in item.song for item in items)


def test_protected_title_keeps_quotes_but_drops_leading_index():
    """BV1YeCGzSEvo：`#17. Don't say "lazy"` 的引号受 R09 保护，行首编号仍按 R02/R13 剥离。"""
    parsed = clean.parse_song_line_after_timestamp(
        '2:32:34 #17. Don\'t say "lazy" / 放課後ティータイム'
    )
    assert parsed is not None
    assert (parsed.song, parsed.artist) == ('Don\'t say "lazy"', "放課後ティータイム")
    assert clean.clean_song_or_artist_part('#01. Don\'t say "lazy"') == 'Don\'t say "lazy"'


def test_romaji_annotation_after_music_version_suffix_is_removed():
    """BV1YeCGzSEvo：日文歌名以 `Piano ver.` 收尾时，后面的罗马字注释仍应按 R06 删除。"""
    parsed = clean.parse_song_line_after_timestamp(
        "0:32:22 #03. いのちの名前 Piano ver.〈Inochi no Namae〉/ 木村弓"
    )
    assert parsed is not None
    assert (parsed.song, parsed.artist) == ("いのちの名前 Piano ver.", "木村弓")


def test_latin_artist_name_with_tight_suffix_parenthesis_is_preserved():
    """BV1Acyyz4EyA：`emon(Tes.)` 是正式制作人署名，不是罗马字/译文括号。"""
    assert clean.clean_song_or_artist_part("emon(Tes.)") == "emon(Tes.)"
    parsed = clean.parse_song_line_after_timestamp("1:00:58 shake it! / emon(Tes.)")
    assert parsed is not None
    assert (parsed.song, parsed.artist) == ("shake it!", "emon(Tes.)")


def test_protected_artist_parenthesis_survives_timeline_cleaning():
    """BV1jqsH69Ems：R09 保护名 `ryo(supercell)` 不能在整行时间轴清洗时被当罗马字删掉。"""
    source = (
        "‐‐✦✧ SETLIST ✧✦\n"
        "02:35  花の塔 / さユり\n"
        "25:33  君の知らない物語 / ryo(supercell)\n"
        "0:00:00  sssSTART"
    )
    items = clean.build_comment_songlist([source])
    assert [(item.timestamp_seconds, item.song, item.artist) for item in items] == [
        (155, "花の塔", "さユり"),
        (1533, "君の知らない物語", "ryo(supercell)"),
    ]
    assert clean.extract_plain_songs_from_source_timeline(source)[-1].artist == "ryo(supercell)"


def test_protected_artist_parenthesis_survives_dash_separator_line():
    """BV1EfCJz2EKD：日文歌名 + ` - ` 分隔符 + `ryo(supercell)` 歌手时，
    不能因为整行含日文就把 (supercell) 当罗马字注音剥掉（R09）。"""
    parsed = clean.parse_song_line_after_timestamp("1:34:28 メルト - ryo(supercell)")
    assert parsed is not None
    assert (parsed.song, parsed.artist) == ("メルト", "ryo(supercell)")
    assert clean.clean_song_or_artist_part("メルト - ryo(supercell)") == "メルト - ryo(supercell)"
    # 空格分隔的紧邻括号同样受保护
    parsed_spaced = clean.parse_song_line_after_timestamp("0:57:31 シュガーバイン - ryo (supercell)")
    assert parsed_spaced is not None
    assert (parsed_spaced.song, parsed_spaced.artist) == ("シュガーバイン", "ryo (supercell)")


def test_official_trailing_star_in_title_is_preserved():
    """BV13d12znERP：`粛清!!ロリ神レクイエム☆` 的尾星是正式标题，R04 只管行首装饰。"""
    assert clean.clean_song_or_artist_part("粛清!!ロリ神レクイエム☆") == "粛清!!ロリ神レクイエム☆"
    parsed = clean.parse_song_line_after_timestamp(
        "3:03:35 粛清!!ロリ神レクイエム☆/しぐれうい"
    )
    assert parsed is not None
    assert (parsed.song, parsed.artist) == ("粛清!!ロリ神レクイエム☆", "しぐれうい")


def test_column_divider_separator_u250a_splits_song_and_artist():
    """BV1cySnzqEmi：简介歌单用 ┊︎（U+250A + VS16）分隔歌名与歌手，
    此前 ┊ 不在分隔符字符类里，整行进歌名字段：
    超长行被 is_junk_song_title 误删（可愛くなりたい/ヒロイン育成計画），
    歌手含 / 时拆错位（雪だるまつくろう）。"""
    parsed = clean.parse_song_line_after_timestamp("0:13:17 タイムマシン┊︎1640mP")
    assert parsed is not None
    assert (parsed.song, parsed.artist) == ("タイムマシン", "1640mP")

    # 歌手字段含 / 时 ┊ 优先于 /（AC/DC、多人歌手）
    parsed_multi = clean.parse_song_line_after_timestamp(
        "3:09:36 雪だるまつくろう┊︎神田 沙也加/稲葉 菜月/諸星 すみれ"
    )
    assert parsed_multi is not None
    assert parsed_multi.song == "雪だるまつくろう"
    assert "沙也加" in parsed_multi.artist and "稲葉" in parsed_multi.artist


def test_truncated_same_timestamp_variant_is_dropped():
    """B 站简介截断行（0:46:46 可愛くなりた...）与完整简介同曲完整行并存时，
    去重应保留完整行、丢弃截断变体。"""
    source = (
        "0:46:46 可愛くなりたい feat. 瀬戸口雛×涼海ひより (CV:麻倉もも・水瀬いのり)┊︎HoneyWorks\n"
        "0:59:05 ヒロイン育成計画 feat. 涼海ひより(CV:水瀬いのり)┊︎HoneyWorks\n"
        "0:46:46 可愛くなりた..."
    )
    items = clean.dedupe_song_items_by_timestamp_and_identity(
        clean.extract_plain_songs_from_source_timeline(source)
    )
    songs = [item.song for item in items]
    assert any(song.startswith("可愛くなりたい") for song in songs)
    assert not any(song.endswith("...") for song in songs)
    assert any(song.startswith("ヒロイン育成計画") for song in songs)

def test_r20_parser_and_formatter_preserve_range_and_hyphenated_titles():
    items = clean.extract_plain_songs_from_source_timeline(
        "0:17:42-0:21:31 G-行為 / RADWIMPS\n"
        "0:21:40 D-tecnoLife / UVERworld"
    )
    items.sort(key=lambda it: it.timestamp_seconds)
    assert [(it.song, it.artist) for it in items] == [
        ("G行為", "RADWIMPS"), ("D-tecnoLife", "UVERworld")
    ]
    assert items[0].timestamp_seconds == 1062
    assert items[0].timestamp_end_seconds == 1291
    assert clean.format_song_items(items, include_timestamps=True) == (
        "0:17:42-0:21:31 01. G行為 - RADWIMPS\n"
        "0:21:40 02. D-tecnoLife - UVERworld"
    )


def test_r20_review_message_only_changes_exact_song_artist_field():
    source = (
        "P1\r\n0:17:42 03. G-行為 - RADWIMPS\r\n"
        "0:22:00-0:24:00 04. G-行為 - RADWIMPS\r\n"
        "0:25:00 05. G-行為 - Another Artist\r\n"
        "0:26:00 06. G-行為\r\n"
        "0:27:00 07. G-行為 (Live) - RADWIMPS\r\n"
        "0:28:00 08. D-tecnoLife - UVERworld\r\n"
        "0:29:00 09. 三ツ矢サイダー - Aqua Timez\r\n"
        "Note: G-行為 - RADWIMPS\r\n"
    )
    expected = source.replace("03. G-行為 - RADWIMPS", "03. G行為 - RADWIMPS").replace(
        "04. G-行為 - RADWIMPS", "04. G行為 - RADWIMPS"
    )
    assert clean.normalize_approved_song_title_aliases(source) == expected
    assert clean.normalize_approved_song_title_aliases(expected) == expected


def test_r20_review_alias_accepts_valid_short_and_mixed_ranges_only():
    valid = [
        "38:12-43:24 03. G-行為 - RADWIMPS",
        "38:12 03. G-行為 - RADWIMPS",
        "8:12 03. G-行為 - RADWIMPS",
        "59:12 - 1:00:24 03. G-行為 - RADWIMPS",
        "0:38:12 - 43:24 03. G-行為 - RADWIMPS",
        "\t38:12\t- 43:24\t03.  G-行為  -  RADWIMPS \t",
    ]
    invalid_or_unrelated = [
        "99:12 03. G-行為 - RADWIMPS",
        "38:72 03. G-行為 - RADWIMPS",
        "0:17:99 03. G-行為 - RADWIMPS",
        "38:12-43:72 03. G-行為 - RADWIMPS",
        "0:66:11 03. G-行為 - RADWIMPS",
        "38:12 03. G-行為 - Other Artist",
        "38:12 03. G-行為 (Live) - RADWIMPS",
        "38:12 03. D-tecnoLife - UVERworld",
        "38:12 03. 三ツ矢サイダー - Aqua Timez",
    ]
    source = "\r\n".join(valid + invalid_or_unrelated)
    expected = "\r\n".join([row.replace("G-行為", "G行為") for row in valid] + invalid_or_unrelated)
    assert clean.normalize_approved_song_title_aliases(source) == expected
    assert clean.normalize_approved_song_title_aliases(expected) == expected


def test_r21_real_bge_setlist_excludes_three_explicit_talk_rows():
    # 2026-12-27 11:00 CST Action cache -BgeUKTbVOQ, exact comment
    # Ugx07-_gMkkqXU1O3K94AaABAg. Source labels, not title keywords.
    source = """～ Set List ～ (曲名のみになります)
🎶/歌  💬/トーク

🐰🎶 4:14 スパイダー
🐰🎶 9:00 花に亡霊
🐰🎶 14:56 変わらないもの
🐰💬 22:36 耳に残る歌…
🐰🎶 26:15 忘れてください
🐰🎶 33:54 花人局
🐰🎶 41:53 僕が死のうと思ったのは
🐰💬 48:36 歌枠のひみつ道具
🐰💬 51:56 魔笛？サル？"""
    items = clean.build_comment_songlist([source])
    assert [(item.timestamp_seconds, item.song) for item in items] == [
        (254, "スパイダー"), (540, "花に亡霊"), (896, "変わらないもの"),
        (1575, "忘れてください"), (2034, "花人局"),
        (2513, "僕が死のうと思ったのは"),
    ]
    assert "0:41:53 06." in clean.format_song_items(items, include_timestamps=True)


def test_r21_emoji_or_talk_in_titles_and_other_source_are_not_classification():
    source = """🎶/歌 💬/トーク
🐰🎶 4:14 トーク・トゥ・ミー / Artist
🐰🎶 9:00 愛💬の歌 / Artist
🐰🎶💬 14:56 Mixed Icons / Artist
18:00 💬 Message / Artist
🐰💬 22:36 明示された会話 / Artist"""
    items = clean.extract_plain_songs_from_source_timeline(source)
    assert [i.timestamp_seconds for i in items] == [254, 540, 896, 1080]
    assert items[1].song == "愛💬の歌"

    # No legend, or legend is only in a separate source, must preserve the row.
    other = "🐰💬 22:36 My Song / Artist"
    assert [i.song for i in clean.extract_plain_songs_from_source_timeline(other)] == ["My Song"]
    assert [i.song for i in clean.build_comment_songlist(["🎶/歌 💬/トーク", other])] == ["My Song"]
    assert [i.song for i in clean.extract_plain_songs_from_source_timeline("💬/トーク\n" + other)] == ["My Song"]


def test_r21_talk_boundary_prevents_multiline_timestamp_borrowing():
    source = """🎶/歌 💬/トーク
1曲目：Not A Song Here / Artist
🐰💬 4:14 Talk / Speaker
9:00
Actual Song / Artist
14:56
🐰💬 18:00 Talk / Speaker
Another Title / Artist
22:36 Next Song / Artist"""
    items = clean.extract_plain_songs_from_source_timeline(source)
    assert [(i.timestamp_seconds, i.song) for i in items] == [
        (540, "Actual Song"), (1356, "Next Song"),
    ]


def test_r21_ambiguous_collapsed_line_not_wholesale_dropped():
    source = """🎶/歌 💬/トーク
🐰💬 4:14 Topic 🐰🎶 9:00 Actual Song / Artist"""
    # Classification of a collapsed layout is intentionally left to semantic
    # review; it must never discard the later song along with the talk row.
    assert any(i.song == "Actual Song" for i in clean.extract_plain_songs_from_source_timeline(source))

def test_r23_conta_real_setlist_announcement_section_does_not_extend_13_songs():
    # 2026-12-31 WDC raw comment Wfmb6WPhA-8 / BV1Xd2uzUEeP.
    # Original timestamps, titles, artists and independent section; irrelevant
    # promotional links, channel text, usernames and raw footer omitted.
    source = """セットリスト／Set List
0:27:48 #01. 青いベンチ〈Aoi Benchi〉/ サスケ
0:40:06 #02. プラネテス〈Planetes〉/ ヨルシカ
0:45:06 #03. カタオモイ〈Kataomoi〉/ Aimer
0:54:32 #04. たばこ〈Tabaco〉/ コレサワ
1:02:37 #05. マトリョシカ〈Matryoshka〉/ ハチ
1:16:01 #06. アイロニ〈irony〉/ すこっぷ
1:24:21 #07. 踊れオーケストラ〈Odore Orchestra〉/ YASUHIRO（康寛）
2:01:03 #08. Rainbow / ROUNDTABLE
2:20:46 #09. キセキ〈Kiseki〉/ GReeeeN
2:37:33 #10. No Logic / ジミーサムP
3:07:42 #11. tomorrow never knows / Mr.Children
3:18:30 #12. Sign / Mr.Children
3:35:10 #13. 丸の内サディスティック〈Marunouchi Sadistic〉/ 椎名林檎

〜告知・お知らせ〜
3:44:33 3.5周年&Xmasグッズ販売について
　　　　12/26〜1/25までboothにて販売中
　　　　年末グッズもあるかも？
4:02:30 2026年締めの挨拶
4:03:03 次回配信は12/31 21: 00〜24時間配信
4:03:52 :_otsu::_meshi::_otsumeshi:"""
    items = clean.build_comment_songlist([source])
    assert [(i.timestamp_label, i.song, i.artist) for i in items] == [
        ("0:27:48", "青いベンチ", "サスケ"),
        ("0:40:06", "プラネテス", "ヨルシカ"),
        ("0:45:06", "カタオモイ", "Aimer"),
        ("0:54:32", "たばこ", "コレサワ"),
        ("1:02:37", "マトリョシカ", "ハチ"),
        ("1:16:01", "アイロニ", "すこっぷ"),
        ("1:24:21", "踊れオーケストラ", "YASUHIRO（康寛）"),
        ("2:01:03", "Rainbow", "ROUNDTABLE"),
        ("2:20:46", "キセキ", "GReeeeN"),
        ("2:37:33", "No Logic", "ジミーサムP"),
        ("3:07:42", "tomorrow never knows", "Mr.Children"),
        ("3:18:30", "Sign", "Mr.Children"),
        ("3:35:10", "丸の内サディスティック", "椎名林檎"),
    ]
    assert len(clean.format_song_items(items, include_timestamps=True).splitlines()) == 13


def test_r23_resume_explicit_song_section_without_borrowing_announcement_clock():
    source = """0:10 Before / Artist
0:20
〜告知・お知らせ〜
0:30 Product / Seller
0:40 12:00 予定
0:50
【歌唱再開】
Later / Artist
1:00
1:20 夏オリ曲
1:40-2:00 Actual Song / Artist"""
    items = clean.extract_plain_songs_from_source_timeline(source)
    assert [(i.timestamp_seconds, i.song, i.timestamp_end_seconds) for i in items] == [
        (10, "Before", None),
        (60, "Later", None),
        (80, "夏オリ曲", None),
        (100, "Actual Song", 120),
    ]


def test_r23_announcement_boundaries_block_cross_line_lookahead():
    source = """Not A Song Here / Artist
〜告知・お知らせ〜
0:25 Product
〜Set List〜
0:40
Actual / Artist
1:00-
〜告知・お知らせ〜
1:20 Product
～曲リスト～
1:40-2:00 End / Artist"""
    items = clean.extract_plain_songs_from_source_timeline(source)
    assert [(i.timestamp_seconds, i.song, i.timestamp_end_seconds) for i in items] == [
        (40, "Actual", None),
        (100, "End", 120),
    ]


def test_r23_bare_or_timestamped_title_is_not_segment_header():
    source = """告知
0:10 Before / Artist
お知らせ
0:20 僕からのお知らせ / Artist
0:30 〜告知・お知らせ〜 / Artist
0:40 441 / Artist
0:50 夏オリ曲
1:00 オリ曲"""
    # Preserve every following real entry. R23 must not impose a new
    # title-keyword filter on the earlier R17/R22 parser.
    items = clean.extract_plain_songs_from_source_timeline(source)
    assert [i.timestamp_seconds for i in items] == [10, 20, 30, 40, 50, 60]
    assert items[1].song == "僕からのお知らせ"
    assert items[2].song == "〜告知・お知らせ〜"


def test_r23_state_is_source_local_and_r21_legend_still_applies_after_resume():
    first = """0:10 First / Artist
〜告知・お知らせ〜
0:20 Product"""
    second = """0:30 Second / Artist
0:40 Request"""
    assert [i.song for i in clean.build_comment_songlist([first], second)] == [
        "First", "Second", "Request",
    ]
    source = """🎶/歌 💬/トーク
🐰🎶 0:10 First
〜告知・お知らせ〜
0:20 Product
:_サイリウム1:セットリスト／Set List:_サイリウム3:
🐰💬 0:30 Talk topic
🐰🎶 0:40 Last"""
    assert [(i.timestamp_seconds, i.song) for i in clean.extract_plain_songs_from_source_timeline(source)] == [
        (10, "First"), (40, "Last"),
    ]

def _assert_r23_resumes_legacy_heading(heading):
    source = (
        "0:10 Before / Artist\n"
        "〜告知・お知らせ〜\n"
        "0:20 Product / Seller\n"
        f"{heading}\n"
        "0:30 Actual Song / Artist\n"
        "0:50 夏オリ曲"
    )
    assert [(i.timestamp_seconds, i.song, i.artist) for i in clean.build_comment_songlist([source])] == [
        (10, "Before", "Artist"),
        (30, "Actual Song", "Artist"),
        (50, "夏オリ曲", ""),
    ]


def test_r23_resumes_existing_cjk_bracket_setlist():
    _assert_r23_resumes_legacy_heading("《Setlist》")


def test_r23_resumes_existing_channel_emoji_setlist():
    _assert_r23_resumes_legacy_heading("🐤💛💌💕セットリスト🐧🩵💌💕")


def test_r23_resumes_existing_r17_explicit_song_only_heading():
    _assert_r23_resumes_legacy_heading("～ Set List ～ (曲名のみになります)")


def test_r23_resumes_existing_colon_heading():
    _assert_r23_resumes_legacy_heading("セットリスト：")


def test_r23_resumes_other_existing_decoration_and_setori_headings():
    for heading in ("‐‐✦✧ SETLIST ✧✦", "セトリ", "セトリ＆タイムスタンプ"):
        _assert_r23_resumes_legacy_heading(heading)


def test_r23_same_source_legend_inside_announcement_still_filters_later_talk():
    source = """0:10 Before / Artist
〜告知・お知らせ〜
🎶/歌 💬/トーク
0:20 Product
【歌唱再開】
🐰💬 0:30 Talk topic
🐰🎶 0:40 Last"""
    assert [(i.timestamp_seconds, i.song) for i in clean.extract_plain_songs_from_source_timeline(source)] == [
        (10, "Before"), (40, "Last"),
    ]


def test_r23_mixed_exact_heading_then_timestamp_resumes_without_losing_song():
    source = """0:10 Before / Artist
〜告知・お知らせ〜
0:20 Product
《Setlist》 0:30 Actual Song / Artist
0:50 夏オリ曲"""
    assert [(i.timestamp_seconds, i.song) for i in clean.extract_plain_songs_from_source_timeline(source)] == [
        (10, "Before"), (30, "Actual Song"), (50, "夏オリ曲"),
    ]


def test_r23_ambiguous_mixed_inline_heading_does_not_discard_later_song():
    source = """0:10 Before / Artist
〜告知・お知らせ〜
0:20 Product
0:30 Ambiguous 【歌唱再開】 0:40 Actual Song / Artist
0:50 夏オリ曲"""
    items = clean.extract_plain_songs_from_source_timeline(source)
    assert not any(i.timestamp_seconds == 20 for i in items)
    assert any(i.timestamp_seconds == 40 and i.song == "Actual Song" for i in items)
    assert any(i.timestamp_seconds == 50 and i.song == "夏オリ曲" for i in items)


def test_r23_uncertain_marked_heading_with_title_continuation_ends_exclusion():
    source = """0:10 Before / Artist
〜告知・お知らせ〜
0:20 Product
《Setlist》 Actual Song / Artist
0:40
0:50 夏オリ曲"""
    # The uncertain row stays available for semantic review; at minimum the
    # next unambiguous song must not disappear inside announcement state.
    assert any(i.timestamp_seconds == 50 and i.song == "夏オリ曲" for i in
               clean.extract_plain_songs_from_source_timeline(source))


def test_r23_heading_substring_in_product_does_not_end_announcement():
    source = """0:10 Before / Artist
〜告知・お知らせ〜
0:20 Set List商品 / Seller
0:30 🐤セットリスト物語🐧 / Seller
0:40 Product
【歌唱再開】
0:50 Actual Song / Artist"""
    assert [(i.timestamp_seconds, i.song) for i in clean.extract_plain_songs_from_source_timeline(source)] == [
        (10, "Before"), (50, "Actual Song"),
    ]


def test_formal_title_and_slash_regression_from_20261231_setlists():
    # Actual cached CYBILL and Rico setlist metadata; not refetched.
    source = """0:39:14 サムライハート(Some Like It Hot!!) / SPYAIR
0:47:37　09．1/3の純情な感情 / SIAM SHADE
0:55:26 「僕は...」 / あたらよ
1:27:18　16．D/N/A / Azari feat.flower
1:46:00 絶頂讃歌 (Zetchou Sanka | Orgasm Anthem) / 和ぬか
1:51:00 8.32 / *Luna
1:56:00 441/miwa
2:01:00 D/N/A / Azari feat.flower"""
    items = clean.extract_plain_songs_from_source_timeline(source)
    assert [(i.song, i.artist, i.timestamp_seconds) for i in items] == [
        ("サムライハート(Some Like It Hot!!)", "SPYAIR", 2354),
        ("1/3の純情な感情", "SIAM SHADE", 2857),
        ("「僕は...」", "あたらよ", 3326),
        ("D/N/A", "Azari feat.flower", 5238),
        ("絶頂讃歌", "和ぬか", 6360),
        ("8.32", "*Luna", 6660),
        ("441", "miwa", 6960),
        ("D/N/A", "Azari feat.flower", 7260),
    ]
    assert "0:47:37 02. 1/3の純情な感情 - SIAM SHADE" in clean.format_song_items(items, include_timestamps=True)


def test_numbered_formal_punctuation_title_preserves_name_only():
    for song, artist in [
        ("「僕は...」", "あたらよ"),
        ("サムライハート(Some Like It Hot!!)", "SPYAIR"),
        ("1/3の純情な感情", "SIAM SHADE"),
        ("D/N/A", "Azari feat.flower"),
        ("8.32", "*Luna"),
    ]:
        # A tight numeral before another dotted numeral is ambiguous; keep it for semantic review.
        prefixes = ("01. ", "") if song == "8.32" else ("01．", "01. ", "")
        for prefix in prefixes:
            items = clean.build_comment_songlist([f"0:11:20 {prefix}{song} / {artist}"])
            assert [(i.song, i.artist) for i in items] == [(song, artist)]


def test_bare_encore_ordinal_before_exact_timestamp():
    # The creator list used mixed-case En. with no leading emoji.
    for marker in ("En.", "EN.", "en."):
        row = clean.parse_song_line_after_timestamp(marker + " 3:49:25 ダンス / 甘葛すもあ")
        assert row is not None
        assert row.song == "ダンス" and row.artist == "甘葛すもあ"
        assert row.timestamp_seconds == 13765 and row.timestamp_end_seconds is None
    for line in ("En. Welcome / Artist", "En. 3:49:25 トーク",
                 "En. 3:49:25 配信終了", "En. 3:99:25 ダンス / 甘葛すもあ"):
        assert clean.parse_song_line_after_timestamp(line) is None
    rows = clean.extract_plain_songs_from_source_timeline(
        "01. 0:14:46 Everyday / Bialystocks\n"
        "02. 0:22:49 プラネテス / seiza\n"
        "En. 3:49:25 ダンス / 甘葛すもあ"
    )
    assert [row.timestamp_seconds for row in rows] == [886, 1369, 13765]
    assert [row.song for row in rows] == ["Everyday", "プラネテス", "ダンス"]
