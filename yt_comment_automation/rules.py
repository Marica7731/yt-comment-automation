"""确定性统一规则实现（对应根目录 RULES.md R01-R23）。

规则来源：RULES.md 与 tests/test_rules.py 的人工审核记录。
本模块把这些规则以确定性函数落地，供 clean.py 与插件移植。
所有正则兼容 Python 与 JS（不使用 \\p 等差异语法）。
"""
from __future__ import annotations

import re

# R20: verified official title corrections. Exact song + credited artist only.
# Evidence: https://radwimps.jp/music/7939/ (official discography).
VERIFIED_SONG_TITLE_ALIASES = {("G-行為", "RADWIMPS"): "G行為"}


def normalize_verified_song_title(song: str, artist: str | None) -> str:
    # Only an explicitly proven same-work title; never infer an artist.
    return VERIFIED_SONG_TITLE_ALIASES.get((song, artist), song)

# --- R01 / R10 全角数字/字母转半角 ---
FULLWIDTH_DIGITS_RE = re.compile(r"[０-９]")

_JP_CHAR_RE = re.compile(r"[ぁ-んァ-ヶ一-龯々〆〤]")


def _is_japanese_char(ch: str) -> bool:
    return bool(ch) and bool(_JP_CHAR_RE.match(ch))
FULLWIDTH_ASCII_RE = re.compile(r"[０-９Ａ-Ｚａ-ｚ]")

# --- R02 行首数字序号剥离（点后非数字才剥离，保护 8.32）---
LEADING_NUMERAL_PREFIX_RE = re.compile(r"^[0-9０-９]+[.、.)）．](?![0-9０-９])\s*")

# --- R03 全角括号序号 ---
LEADING_FULLWIDTH_BRACKET_NUMERAL_RE = re.compile(r"^〔[0-9０-９]+〕\s*")

# --- R04 行首列表装饰符 ---
LIST_DECORATION_PREFIX_RE = re.compile(r"^[└├│▸▪●○◆◇☆★➔→・]\s*")

# --- R05 歌名最外层成对单引号 ---
SURROUNDING_SINGLE_QUOTES_RE = re.compile(r"^'([^']*)'")

# --- R06 末尾译文/罗马字括号（内含空格或 |；版本词与 CV 演出者标注保护，忽略大小写）---
TRANSLITERATION_PAREN_SUFFIX_RE = re.compile(
    r"(?i)\s*[(（](?!\s*cv\.?\s)(?!.*\b(?:remix|mix|live|ver(?:sion)?\.?|edit|instrumental)\b)[^)）]*(?:\s|\|)[^)）]*[)）]\s*(?=/|$)"
)

# --- R07 末尾表演备注括号 ---
PERFORMANCE_NOTE_PAREN_SUFFIX_RE = re.compile(
    r"\s*[（(](?:少し|ちょっと|うろ覚え|練習|[0-9０-９]+番(?:のみ)?|short\.?|ワンコーラス|途中まで)[）)]\s*(?=/|$)"
)

# --- R08 非歌曲噪音行 ---
NOISE_LINE_RE = re.compile(r"^(?:締め|[0-9０-９]+[,，][0-9０-９]+曲リクエスト)$")

# --- R09 保护正式标题符号（命中则整个字段跳过清洗）---
PROTECTED_TITLE_PATTERNS = [
    re.compile(r"DISH//"),
    # Official release spellings; do not treat these exact symbols as annotation.
    re.compile(r"サムライハート\s*[(（]Some Like It Hot!![)）]"),
    re.compile(r"「僕は\.\.\.」"),
    re.compile(r"Don't say \"lazy\""),
    re.compile(r"God knows\.\.\."),
    re.compile(r"ハロ／ハワユ"),
    re.compile(r"ryo\(supercell\)"),
    re.compile(r"ナノウ\(ほえほえP\)"),
    re.compile(r"ツインテールは20歳まで♡"),
    re.compile(r"粛清!!ロリ神レクイエム☆"),
]

# --- R13 标题前数字序号（后跟空格或非数字）---
TRACK_NUMBER_PREFIX_RE = re.compile(r"^\s*[0-9０-９]{1,3}\s*[.．:：](?:\s+|(?=[^0-9０-９\s]))")
# R13: the title starts with a fractional number, not a second ordinal.
# Restrict the no-space exception to the verified numeric-title surface.
NUMERIC_TITLE_ORDINAL_RE = re.compile(r"^\d{1,3}\s*[.．]\s*(?=1[/／]3の純情な感情(?:\s|[／/|｜￤∣丨┊]|$))")

# --- R14 末尾注音假名括号（括号内全为假名）---
FURIGANA_PAREN_SUFFIX_RE = re.compile(r"\s*[（(][ぁ-んァ-ヶー]+[）)]\s*(?=/|$)")

# --- R15 末尾发行日期括号（完整日期，锚定行尾；避免与日期内 / 冲突）---
RELEASE_DATE_PAREN_SUFFIX_RE = re.compile(
    r"\s*[\[（(]\s*(?:18|19|20|21)\d{2}(?:\s*[\/.\-]\s*\d{1,2})?(?:\s*[\/.\-]\s*\d{1,2})?\s*(?:年|月)?\s*日?\s*[\]）)]\s*$"
)


def normalize_fullwidth(text: str) -> str:
    """R01+R10：全角数字/ASCII 字母统一半角。"""
    value = FULLWIDTH_DIGITS_RE.sub(lambda m: str(ord(m.group(0)) - 0xFF10), text or "")
    return FULLWIDTH_ASCII_RE.sub(
        lambda m: chr(ord(m.group(0)) - 0xFEE0), value
    )


def strip_leading_numeral_prefix(text: str) -> str:
    """R02+R13：剥离行首/标题前数字序号（保护 8.32、RE:I AM）。"""
    t = NUMERIC_TITLE_ORDINAL_RE.sub("", text or "")
    t = LEADING_NUMERAL_PREFIX_RE.sub("", t)
    t = TRACK_NUMBER_PREFIX_RE.sub("", t)
    return t


def strip_leading_fullwidth_bracket_numeral(text: str) -> str:
    """R03：剥离 〔10〕 序号前缀。"""
    return LEADING_FULLWIDTH_BRACKET_NUMERAL_RE.sub("", text or "")


def strip_list_decoration_prefix(text: str) -> str:
    """R04：剥离行首列表装饰符（树形 setlist）。"""
    return LIST_DECORATION_PREFIX_RE.sub("", text or "")


def strip_surrounding_single_quotes(text: str) -> str:
    """R05：剥离歌名最外层成对单引号（'PPPP' → PPPP）。"""
    m = SURROUNDING_SINGLE_QUOTES_RE.match(text or "")
    if m:
        return m.group(1)
    return text or ""


def has_protected_title(text: str) -> bool:
    """R09：是否命中受保护正式标题（命中则不允许删改）。"""
    return any(p.search(text or "") for p in PROTECTED_TITLE_PATTERNS)


def strip_protected_title_ordinal(text: str) -> str:
    """Drop a leading source ordinal only when a known formal title begins the remainder."""
    raw = (text or "").strip()
    candidate = strip_leading_numeral_prefix(raw).strip()
    if candidate != raw:
        for pattern in PROTECTED_TITLE_PATTERNS:
            match = pattern.match(candidate)
            if match and (match.end() == len(candidate) or candidate[match.end()].isspace()
                          or candidate[match.end()] in "/／"):
                return candidate
    return raw


def strip_performance_note_parens(text: str) -> str:
    """R07：删除末尾表演备注括号（（少し）（ちょっと）（1番/1番のみ）等）。"""
    return PERFORMANCE_NOTE_PAREN_SUFFIX_RE.sub("", text or "")


def strip_furigana_parens(text: str) -> str:
    """R14：删除末尾注音假名括号（奏（かなで）→ 奏，仅当括号全为假名）。"""
    return FURIGANA_PAREN_SUFFIX_RE.sub("", text or "")


def strip_release_date_parens(text: str) -> str:
    """R15：删除末尾发行日期括号。"""
    return RELEASE_DATE_PAREN_SUFFIX_RE.sub("", text or "")


def is_numbered_yawn_marker(text: str) -> bool:
    normalized = normalize_fullwidth((text or "").strip())
    return bool(re.fullmatch(r"^あくび[0-9]{1,3}$", normalized))


# R23: a standalone, explicitly decorated compound announcement heading.
# A bare word (告知/お知らせ), an inline timestamp/title, or an artist
# separator is not enough to classify all following physical source rows.
_R23_ANNOUNCEMENT_LABEL = r"(?:告知\s*[・･]\s*お知らせ|お知らせ\s*[・･]\s*告知)"
_R23_ANNOUNCEMENT_HEADING_RE = re.compile(
    rf"(?:[~～〜]+\s*{_R23_ANNOUNCEMENT_LABEL}\s*[~～〜]+"
    rf"|【\s*{_R23_ANNOUNCEMENT_LABEL}\s*】)"
)
_R23_SONG_HEADING_LABEL = (
    r"(?:set\s*list|セットリスト(?:\s*[/／]\s*set\s*list)?|"
    r"セトリ(?:\s*[&＆]\s*タイムスタンプ)?|曲目一覧|曲リスト|歌唱再開|歌枠再開)"
)
# Match the complete heading in known decoration layouts, not global emoji
# stripping. The decoration fields cannot contain title or artist words.
_R23_HEADING_ICON = r"[\U0001F000-\U0001FAFF\u2600-\u27BF]"
_R23_HEADING_ICONS = rf"(?:{_R23_HEADING_ICON}[\ufe0e\ufe0f\u200d]*\s*)+"
_R23_HEADING_DASHES = r"[-‐‑‒–—―－]*"
_R23_R17_HEADING_SUFFIX = r"(?:\s*(?:\(曲名のみになります\)|（曲名のみになります）))?"
_R23_MARKED_SONG_HEADING = (
    rf"(?:{_R23_SONG_HEADING_LABEL}\s*[：:]|"
    rf"[~～〜]+\s*{_R23_SONG_HEADING_LABEL}\s*[~～〜]+{_R23_R17_HEADING_SUFFIX}|"
    rf"【\s*{_R23_SONG_HEADING_LABEL}\s*】|"
    rf"《\s*{_R23_SONG_HEADING_LABEL}\s*》|"
    rf":_[^:\s]+:\s*{_R23_SONG_HEADING_LABEL}\s*:_\w+:|"
    rf"{_R23_HEADING_DASHES}{_R23_HEADING_ICONS}\s*"
    rf"{_R23_SONG_HEADING_LABEL}\s*{_R23_HEADING_ICONS}{_R23_HEADING_DASHES})"
)
_R23_SONG_HEADING_RE = re.compile(
    rf"(?:{_R23_SONG_HEADING_LABEL}|{_R23_MARKED_SONG_HEADING})", re.IGNORECASE
)
# Adjacent to but not part of an earlier title. Only marked, whole headings
# may be noticed at the end of a mixed-layout prefix; bare words are unsafe.
_R23_MARKED_SONG_HEADING_SUFFIX_RE = re.compile(
    rf"(?:^|\s){_R23_MARKED_SONG_HEADING}$", re.IGNORECASE
)
_R23_MARKED_SONG_HEADING_PREFIX_RE = re.compile(
    rf"^{_R23_MARKED_SONG_HEADING}(?=\s)", re.IGNORECASE
)


def is_explicit_announcement_section_heading(line: str) -> bool:
    """R23: heading only, never title substring or a timestamped song row."""
    return bool(_R23_ANNOUNCEMENT_HEADING_RE.fullmatch((line or "").strip()))


def is_explicit_song_section_heading(line: str) -> bool:
    """R23: an explicit complete new song heading can end announcement state."""
    return bool(_R23_SONG_HEADING_RE.fullmatch((line or "").strip()))


def has_marked_song_heading_suffix(prefix: str) -> bool:
    """An explicitly marked complete heading may end a mixed-layout prefix."""
    return bool(_R23_MARKED_SONG_HEADING_SUFFIX_RE.search((prefix or "").strip()))


def has_marked_song_heading_prefix(line: str) -> bool:
    """Potential resumption plus continuation: preserve for semantic review."""
    return bool(_R23_MARKED_SONG_HEADING_PREFIX_RE.match((line or "").strip()))


# R21: explicit, source-local icon legend. Never interpret an arbitrary
# speech emoji or a song title mentioning talk as a category.
_SONG_ICON_LEGEND = r"(?:🎶|🎵)\s*[/／=:：]\s*(?:歌|曲|歌曲|songs?)"
_TALK_ICON_LEGEND = r"💬\s*[/／=:：]\s*(?:トーク|雑談|talk|chat|聊天)"
_ICON_LEGEND_SEPARATOR = r"(?:\s+|\s*[,，・|｜;；]\s*)"
_EXPLICIT_ICON_LEGEND_RE = re.compile(
    rf"(?:{_SONG_ICON_LEGEND}{_ICON_LEGEND_SEPARATOR}{_TALK_ICON_LEGEND}"
    rf"|{_TALK_ICON_LEGEND}{_ICON_LEGEND_SEPARATOR}{_SONG_ICON_LEGEND})",
    re.IGNORECASE,
)
# A category label is before the timestamp, in the dedicated icon field.
# It may have a channel mascot (e.g. 🐰), but no song/lyric text.
# A music and talk icon in the same field is ambiguous and must not be dropped.
_ICON_FIELD_RE = re.compile(
    r"^[\s\u200e\u200f\u2060\u200d\ufe0e\ufe0f"
    r"\U0001f000-\U0001faff\u2600-\u27bf"
    r"├└┣┗│┃┊・･▶>＞\-－—–−]+$"
)


def is_explicit_song_talk_icon_legend(line: str) -> bool:
    """R21: both song and talk labels declared in the same standalone legend."""
    text = (line or "").replace("\ufe0e", "").replace("\ufe0f", "").strip()
    return bool(_EXPLICIT_ICON_LEGEND_RE.fullmatch(text))


def is_declared_talk_icon_prefix(prefix: str) -> bool:
    """Caller must already have proved a same-source two-category legend."""
    text = (prefix or "").strip()
    return bool(
        _ICON_FIELD_RE.fullmatch(text)
        and text.rstrip("\ufe0e\ufe0f\u200d").endswith("💬")
        and "🎶" not in text
        and "🎵" not in text
    )


def strip_parenthetical_transliteration(text: str) -> str:
    """R06：删除末尾含空格或 | 的罗马字/译文括号（保护 ryo(supercell)）。"""
    return TRANSLITERATION_PAREN_SUFFIX_RE.sub("", text or "")


def is_noise_line(text: str) -> bool:
    """R08：是否噪音行（締め、1,2曲リクエスト）。"""
    return bool(NOISE_LINE_RE.match((text or "").strip()))


def apply_song_cleanup(text: str, *, field_only: bool = False) -> str:
    """对单个歌名字段应用本模块规则（顺序：保护 → 规范化 → 剥离）。

    注意：R06/R07/R14 的括号删除只在括号位于「/ 分隔符前」时安全执行，
    因此此处先按 / 切分，只对歌名部分做括号清理，歌手字段不动。
    """
    raw = (text or "").strip()
    if not raw:
        return raw
    if has_protected_title(raw):
        return strip_protected_title_ordinal(raw)

    # 保护纯数字歌名（8.32、441）
    if re.fullmatch(r"\d{1,4}[.．]\d{1,4}", raw):
        return raw

    t = normalize_fullwidth(raw)
    # 剥离 R02/R03/R04/R05 前缀
    t = strip_leading_numeral_prefix(t)
    t = strip_leading_fullwidth_bracket_numeral(t)
    t = strip_list_decoration_prefix(t)
    t = strip_surrounding_single_quotes(t).strip()
    if not t:
        return t

    # An already isolated song/artist field must not be reparsed as a pair.
    # Otherwise e.g. D/N/A becomes D / N/A and 1/3 loses its spelling.
    # 括号清理只对歌名部分（/ 前）执行；跳过括号内部的 /（如日期 2019/05/05、DISH//）
    slash_idx = -1
    depth = 0
    for i, ch in enumerate(t):
        if ch in "([{（［【「『《〈":
            depth += 1
            continue
        if ch in ")]}）］】」』》〉":
            depth = max(0, depth - 1)
            continue
        if depth != 0:
            continue
        if not field_only and ch in "/／" and (i == 0 or t[i - 1] not in "/／") and (i + 1 >= len(t) or t[i + 1] not in "/／"):
            prev_ch = t[i - 1] if i > 0 else ""
            next_ch = t[i + 1] if i + 1 < len(t) else ""
            # 两侧都是假名/汉字的无空格斜杠是歌名本体（ハロ/ハワユ），不是分隔符
            if _is_japanese_char(prev_ch) and _is_japanese_char(next_ch):
                continue
            # Prefer an explicit spaced separator over an internal tight slash.
            if prev_ch.isspace() or next_ch.isspace():
                slash_idx = i
                break
            if slash_idx < 0:
                slash_idx = i
    if slash_idx > 0:
        song = t[:slash_idx]
        artist = t[slash_idx + 1 :]
    else:
        song = t
        artist = ""
    # 后缀括号清理（表演备注/注音/日期/译文）对歌名部分执行
    song = strip_performance_note_parens(song)
    song = strip_furigana_parens(song)
    song = strip_release_date_parens(song)
    song = strip_parenthetical_transliteration(song).strip()
    song = song.strip()
    if not artist:
        return song
    artist = artist.strip()
    return f"{song} / {artist}".strip(" /")
