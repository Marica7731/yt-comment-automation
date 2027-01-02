"""YouTube 评论时间轴 → 歌曲列表 本地规则清洗（Python 移植版）。

规则设计移植自油猴脚本「YouTube 评论纯文本复制（括号保护 + 曲目数量校正版）」
的核心本地清洗逻辑：括号保护、译文/罗马字括号删除、分隔符统一、时间戳提取、
多行折叠时间轴合并、去重、格式化输出。
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, replace
from typing import Optional

from .rules import apply_song_cleanup as apply_unified_rules  # noqa: F401
from .rules import has_protected_title as rules_has_protected_title  # noqa: F401
from .rules import (
    is_declared_talk_icon_prefix,
    is_explicit_announcement_section_heading,
    is_explicit_song_section_heading,
    has_marked_song_heading_prefix,
    has_marked_song_heading_suffix,
    is_explicit_song_talk_icon_legend,
    is_numbered_yawn_marker,
    normalize_verified_song_title,
    NUMERIC_TITLE_ORDINAL_RE,
    strip_protected_title_ordinal,
)

# ---------- 基础文本规整 ----------

_CJK_EDGE_QUOTE_PAIRS = {"「": "」", "『": "』", "【": "】", "《": "》", "〈": "〉", "｢": "｣"}



def _unwrap_matched_cjk_edge_brackets(text: str) -> str:
    """整行被成对 CJK 引号/括号包裹时剥掉外层。

    日文评论区歌单惯用「时间戳 \"歌名/歌手\"」的写法，分隔符落在外层引号内部，
    被 _FULLWIDTH_BRACKETS_OPEN 的括号掩蔽逻辑跳过，歌名与歌手拆不开，
    结果整串变成歌名、歌手为空（xa8nwPEI7h4 真实样例）。
    只剥真正成对的最外层（最多 3 层），内部内容不动；不成对时不剥。
    """
    t = (text or "").strip()
    # `1曲目「星座になれたら/…」`：曲目编号不是歌名，剥掉后才看得到成对引号
    without_index = re.sub(r"^第?\s*\d{1,3}\s*曲目?\s*", "", t).strip()
    if without_index and _CJK_EDGE_QUOTE_PAIRS.get(without_index[0]):
        t = without_index
    for _ in range(3):
        if len(t) < 3:
            break
        if _CJK_EDGE_QUOTE_PAIRS.get(t[0]) != t[-1]:
            break
        inner = t[1:-1].strip()
        if not inner:
            break
        t = inner
    return t
def normalize_text(text: str) -> str:
    value = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    value = value.replace("\u00a0", " ").replace("\u200b", "")
    # 变体选择符（VS15/VS16）只是呈现字形标记，永远不是内容；
    # 「┊︎」这类分隔符带 VS16 时会污染分隔符识别（BV1cySnzqEmi）。
    value = value.replace("\ufe0e", "").replace("\ufe0f", "")
    lines = []
    for line in value.split("\n"):
        cleaned = re.sub(r"[ \t]+", " ", line).strip()
        if cleaned:
            lines.append(cleaned)
    return "\n".join(lines).strip()


def normalize_timeline_marker_chars(text: str) -> str:
    value = text or ""
    value = re.sub(r"[０-９]", lambda m: str(ord(m.group(0)) - 0xFF10), value)
    value = value.replace("：", ":").replace("．", ".").replace("＃", "#")
    return value


def timestamp_to_seconds(timestamp: str) -> Optional[int]:
    parts = normalize_timeline_marker_chars(str(timestamp or "")).split(":")
    if len(parts) < 2 or len(parts) > 3:
        return None
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return None
    if any(not (0 <= n) for n in nums):
        return None
    seconds, minutes = nums[-1], nums[-2]
    hours = nums[0] if len(nums) == 3 else 0
    if seconds >= 60 or minutes >= 60 or hours < 0:
        return None
    return hours * 3600 + minutes * 60 + seconds


def find_timestamp_start_positions_in_line(line: str) -> list[int]:
    source = normalize_timeline_marker_chars(line or "")
    positions: list[int] = []
    regex = re.compile(r"(^|[^\d])((?:[\[【(（『]\s*)?\d{1,2}:\d{2}(?::\d{2})?(?:\s*[\]】)）』])?)(?!\d)")
    for match in regex.finditer(source):
        raw_timestamp = re.sub(r"^[\[【(（『]\s*", "", match.group(2) or "")
        raw_timestamp = re.sub(r"\s*[\]】)）』]$", "", raw_timestamp)
        if timestamp_to_seconds(raw_timestamp) is None:
            continue
        index = match.start() + (len(match.group(1)) if match.group(1) else 0)
        if index > 0 and source[index - 1].isdigit():
            continue
        positions.append(index)
    return sorted(set(positions))


def split_collapsed_timeline_line(line: str) -> list[str]:
    """单行多个时间戳时按时间戳切分（同 start 样式），保留起止时间行不切。"""
    source = normalize_timeline_marker_chars(line or "").strip()
    if not source:
        return []
    if should_keep_inline_setlist_range_line(source):
        return [source]
    positions = find_timestamp_start_positions_in_line(source)
    if len(positions) <= 1:
        return [source]
    result: list[str] = []
    if positions[0] > 0:
        prefix = source[: positions[0]].strip()
        if prefix:
            result.append(prefix)
    for i in range(len(positions)):
        start = positions[i]
        end = positions[i + 1] if i + 1 < len(positions) else len(source)
        chunk = source[start:end].strip()
        if chunk:
            result.append(chunk)
    return result


def should_keep_inline_setlist_range_line(line: str) -> bool:
    source = normalize_timeline_marker_chars(line or "").strip()
    if not source:
        return False
    # 活动场次信息（開場 18:15 開演 19:00）含多个钟点，但不是歌曲时间轴。
    # 保留整行，避免按时间戳切成 18:15 / 19:00 后误配后续活动标题。
    if re.match(r"^(?:開場|開演|受付|終演).*\d{1,2}:\d{2}", source):
        return True
    # 1曲目 38:12~43:24「ガーネット／奥華子」
    if re.search(
        r"^第?\s*\d{1,3}\s*(?:曲目|曲)\s*[：:\s\u3000]*\d{1,2}:\d{2}(?::\d{2})?\s*[~～〜\-－—–−]\s*\d{1,2}:\d{2}(?::\d{2})?\s*(?:[「『｢《〈【]|[\s\S]*[\/／|｜￤∣丨┊])[\s\S]+$",
        source,
    ):
        return True
    # 普通区间行：0:12:01 - 0:16:36 コネクト / ClariS（起止时间+歌名/歌手）
    # 必须整行保留——按时间戳切分会把歌名跟到结束时间上（BV1syaV6aEB1 全部错成结束时间）
    if re.search(
        r"^\d{1,2}:\d{2}(?::\d{2})?\s*[~～〜\-－—–−]\s*\d{1,2}:\d{2}(?::\d{2})?\s*(?:[「『｢《〈【]|[\s\S]*[\/／|｜￤∣丨┊])[\s\S]+$",
        source,
    ):
        return True
    # 纯区间行（歌名在下一行）：0:12:01 - 0:16:36 ⏎ コネクト / ClariS
    return bool(
        re.match(
            r"^\d{1,2}:\d{2}(?::\d{2})?\s*[~～〜\-－—–−]\s*\d{1,2}:\d{2}(?::\d{2})?$",
            source,
        )
    )


def split_collapsed_timeline_lines(text: str) -> list[str]:
    normalized = normalize_text(text)
    if not normalized:
        return []
    lines: list[str] = []
    for line in normalized.split("\n"):
        for part in split_collapsed_timeline_line(line):
            value = part.strip()
            if value:
                lines.append(value)
    return lines


# ---------- 时间戳信息 ----------


def extract_first_timestamp_info(text: str) -> dict:
    normalized = normalize_timeline_marker_chars(text or "")
    match = re.search(r"\d{1,2}:\d{2}(?::\d{2})?", normalized)
    if not match:
        return {"label": "", "seconds": None}
    seconds = timestamp_to_seconds(match.group(0))
    if seconds is None:
        return {"label": "", "seconds": None}
    return {"label": match.group(0), "seconds": seconds}


def extract_primary_timestamp(text: str) -> str:
    match = re.search(r"(\d{1,2}:\d{2}(?::\d{2})?)", text or "")
    return match.group(1) if match else ""


def extract_timeline_timestamps(text: str) -> list[dict]:
    normalized = normalize_text(text or "")
    if not normalized:
        return []
    seen: set[str] = set()
    result: list[dict] = []
    for match in re.finditer(r"(^|[^\d])(\d{1,2}:\d{2}(?::\d{2})?)(?!\d)", normalized):
        label = match.group(2)
        seconds = timestamp_to_seconds(label)
        if seconds is None or label in seen:
            continue
        seen.add(label)
        result.append({"label": label, "seconds": seconds})
    return result


# ---------- 字符/语言判断 ----------

_JAPANESE_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_MUSIC_QUALIFIER_RE = re.compile(
    r"\b(feat\.?|ft\.?|ver\.?|version|mix|remix|edit|size|inst(?:rumental)?|off\s*vocal|live|solo|duet|acoustic|arrange|cover|chorus|short|full|tv|anime|movie|op|ed|from|single|album|demo|self[\s-]?cover|piano|guitar)\b",
    re.IGNORECASE,
)


def contains_japanese(text: str) -> bool:
    return bool(_JAPANESE_RE.search(text or ""))


def contains_latin(text: str) -> bool:
    return bool(_LATIN_RE.search(text or ""))


def looks_like_latin_annotation(text: str) -> bool:
    if not text:
        return False
    t = text.strip()
    if not contains_latin(t):
        return False
    if contains_japanese(t):
        return False
    return bool(
        re.fullmatch(
            r"[A-Za-zÀ-ÖØ-öø-ÿ\u0100-\u024F0-9 .,:'’\"“”&+_\-/!?~～()[\]（）［］#＃♯♭★☆♪♫♡♥◎・･=×∞]+",
            t,
        )
    )


def looks_like_romanization_or_translation(text: str) -> bool:
    t = (text or "").strip()
    if not looks_like_latin_annotation(t):
        return False
    if _MUSIC_QUALIFIER_RE.search(t):
        return False
    return True


def looks_like_music_qualifier(text: str) -> bool:
    return bool(_MUSIC_QUALIFIER_RE.search(text or ""))


# ---------- 括号处理 ----------


def strip_transliteration_parens_from_line(line: str) -> str:
    """删除「名称 + 空格 + (罗马字/译文)」里的译文括号；保留正式名称括号与音乐信息括号。"""
    if not line:
        return line

    def repl(match: re.Match) -> str:
        inner = match.group("content")
        content = (inner or "").strip()
        # R09：括号若属于受保护正式名（如 `ryo(supercell)`），整行清洗时也不能剥离。
        # 只看括号紧邻的字段尾部，避免因为行内别处出现受保护名而误留真正的罗马字括号。
        owner = line[: match.start()].rstrip()
        owner_parts = [part for part in re.split(r"[\s/／|｜]+", owner) if part]
        owner_tail = owner_parts[-1] if owner_parts else ""
        # R09：紧邻 token 本体即受保护名（如拉丁歌手 `ryo` + `(supercell)`）时，
        # 不能因为同行前面有日文歌名就把 owner 回溯改判而剥掉署名括号。
        if owner_tail and rules_has_protected_title(f"{owner_tail}{match.group(0).strip()}"):
            return match.group(0)
        # `いのちの名前 Piano ver.〈Inochi no Namae〉`：尾部的 ver. 是歌名本体，
        # 但注音注释属于整个日文歌名，不能因为紧邻 token 是拉丁版本词就误判所有者。
        for index in range(len(owner_parts) - 2, -1, -1):
            if contains_japanese(owner_parts[index]):
                owner_tail = " ".join(owner_parts[index:])
                break
        if rules_has_protected_title(f"{owner_tail}{match.group(0).strip()}"):
            return match.group(0)
        # R06 的罗马字/译文括号是跟在名称后的注释：只有所有者字段含日文时才成立。
        # 纯拉丁正式名后的紧邻括号（如 `emon(Tes.)`）是署名本体，不当译文剥离。
        if not contains_japanese(owner_tail):
            return match.group(0)
        if looks_like_romanization_or_translation(content):
            return ""
        return match.group(0)  # 保留音乐信息括号与正式名称括号

    line = re.sub(
        r"\s*[\(（](?P<content>[^()（）]{1,80})[\)）]",
        repl,
        line,
    )
    return re.sub(
        r"\s*[〈《](?P<content>[^〈《》〉]{1,80})[》〉]",
        repl,
        line,
    )


def find_trailing_bracket_suffix(text: str) -> Optional[dict]:
    raw = (text or "").strip()
    if not raw:
        return None
    close_to_open = {")": "(", "）": "（", "]": "[", "］": "［"}
    close = raw[-1]
    open_b = close_to_open.get(close)
    if not open_b:
        return None
    depth = 0
    for i in range(len(raw) - 1, -1, -1):
        ch = raw[i]
        if ch == close:
            depth += 1
            continue
        if ch != open_b:
            continue
        depth -= 1
        if depth != 0:
            continue
        if not re.match(r"[\s\u3000]", raw[i - 1] if i > 0 else ""):
            return None
        return {
            "before": raw[:i].strip(),
            "content": raw[i + 1 : len(raw) - 1].strip(),
            "removed": raw[i:].strip(),
        }
    return None


def normalize_duplicate_annotation_comparable(text: str) -> str:
    value = (text or "").normalize("NFKC") if hasattr(text, "normalize") else (text or "")
    value = re.sub(r"[“”‘’\"'`]", "", value)
    value = re.sub(r"[\s\u3000]+", "", value)
    value = re.sub(r"[.．。｡、,，:：;；!！?？~～\-—–−_/／|｜￤∣丨┊]+", "", value)
    return value.strip().lower()


def strip_trailing_latin_annotation_suffix(text: str) -> str:
    raw = (text or "").strip()
    if not raw:
        return raw

    def _paren_owner_segment(before: str) -> str:
        """括号归属判断只看「最后一个歌名/歌手分隔符之后」的段：
        メルト(2007年)／ryo(supercell) 的 (supercell) 属于拉丁歌手名 ryo 本体，
        不能因为整行含日文（歌名部分）就当罗马字注音删掉。"""
        parts = re.split(r"\s*[／/]\s*", before or "")
        return parts[-1] if parts else (before or "")

    def _paren_token_protected(before: str, paren_text: str) -> bool:
        """R09：紧邻括号的最后一个 token（歌手/版本词本体，如 `ryo`）+ 括号
        命中受保护正式名时，即使 owner 段含日文也不得剥离。"""
        parts = [p for p in re.split(r"[\s\u3000]+", (before or "").strip()) if p]
        tail = parts[-1] if parts else ""
        if not tail:
            return False
        return rules_has_protected_title(f"{tail}{paren_text}")

    trailing = find_trailing_bracket_suffix(raw)
    if trailing and trailing["before"] and normalize_duplicate_annotation_comparable(
        trailing["before"]
    ) == normalize_duplicate_annotation_comparable(trailing["content"]):
        return trailing["before"]
    if trailing and trailing["before"] and contains_japanese(_paren_owner_segment(trailing["before"])) and looks_like_romanization_or_translation(
        trailing["content"]
    ):
        if not _paren_token_protected(trailing["before"], trailing["removed"]):
            return trailing["before"]

    tight = re.search(r"([\(（\[［])([^()（）\[\]［］]{1,120})([\)）\]］])\s*$", raw)
    if tight:
        open_b, inner, close_b = tight.group(1), tight.group(2), tight.group(3)
        before = raw[: tight.start()].strip()
        content = (inner or "").strip()
        matched = {")": "(", "）": "（", "]": "[", "］": "［"}
        if matched.get(close_b) == open_b and before:
            if normalize_duplicate_annotation_comparable(before) == normalize_duplicate_annotation_comparable(content):
                return before
            if contains_japanese(_paren_owner_segment(before)) and looks_like_romanization_or_translation(content):
                if not _paren_token_protected(before, f"{open_b}{inner}{close_b}"):
                    return before

    def repl(match: re.Match) -> str:
        open_b, inner, close_b = match.group(2), match.group(3), match.group(4)
        before = raw[: match.start()].strip()
        content = (inner or "").strip()
        matched = {")": "(", "）": "（", "]": "[", "］": "［"}
        if matched.get(close_b) != open_b:
            return match.group(0)
        if before and normalize_duplicate_annotation_comparable(before) == normalize_duplicate_annotation_comparable(
            content
        ):
            return ""
        if before and contains_japanese(_paren_owner_segment(before)) and looks_like_romanization_or_translation(content):
            if not _paren_token_protected(before, f"{open_b}{inner}{close_b}"):
                return ""
        return match.group(0)

    return re.sub(r"([ \t\u3000]+)([\(（\[［])([^()（）\[\]［］]{1,120})([\)）\]］])\s*$", repl, raw).strip()


# ---------- 字段清理 ----------


def strip_leading_song_index_marker(text: str) -> str:
    t = (text or "").strip()
    if not t:
        return t
    # R13: exact known numeric title following a source ordinal.
    without = NUMERIC_TITLE_ORDINAL_RE.sub("", t).strip()
    if without != t:
        return without
    without = re.sub(r"^\d{1,3}\s*[\-—–−]\s*", "", t).strip()
    if without != t:
        return without
    without = re.sub(r"^[#＃]\s*\d{1,3}\s*[.)．。、,，：:\-—–−]\s*", "", t).strip()
    if without != t:
        return without
    # 「01.heavenly」这类编号紧贴歌名（点后无空格）也要剥离，但不伤害 8.32 这类数字歌名
    without = re.sub(r"^\d{1,3}\s*[.)．。]\s*(?=[A-Za-z\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff])", "", t).strip()
    if without != t:
        return without
    return re.sub(r"^[#＃]\s*\d{1,3}[\s\u3000]+", "", t).strip()


def strip_leading_song_context_marker(text: str) -> str:
    return re.sub(r"^(?:encore|アンコール)[\s\u3000]+", "", text or "", flags=re.IGNORECASE).strip()


def strip_leading_serial_marker(text: str) -> str:
    t = normalize_timeline_marker_chars(text or "").strip()
    patterns = [
        NUMERIC_TITLE_ORDINAL_RE,
        # 原文自带编号剥除（防双重编号「14.14.歌名」）：编号后（可隔空格）须紧跟文字，
        # 「8.8」「4.3.2.1」这类数字歌名（编号后是数字）不受影响。
        re.compile(r"^\d{1,3}[.)．。]\s*(?=(?:\d{1,3}[.)．。]\s*)?[A-Za-zぁ-んァ-ヶ一-龯々])"),
        re.compile(r"^Re\s*[:：]\s*(?![A-Za-z])", re.IGNORECASE),
        re.compile(r"^【\s*\d{1,3}\s*】\s*"),
        re.compile(r"^[⟦〚]\s*\d{1,3}\s*[⟧〛]\s*"),
        re.compile(r"^\[\s*\d{1,3}\s*\]\s*"),
        re.compile(r"^\(\s*\d{1,3}\s*\)\s*"),
        re.compile(r"^\d{1,3}\s*曲\s*[\/／]\s*"),
        re.compile(r"^\d{1,3}\s+(?=\d{1,2}:\d{2}(?::\d{2})?\b)"),
        re.compile(r"^\d{1,3}\s*[,，]\s+(?!\d)"),
        re.compile(r"^\d{1,3}\s*[\-—–−]\s*"),
        re.compile(r"^\d{1,3}\s*[.)．。、,，：:]\s+(?!\d)"),
    ]
    for p in patterns:
        if p.search(t):
            t = p.sub("", t).strip()
            break
    return t


def strip_leading_timeline_icon_marks(text: str) -> str:
    value = re.sub(
        r"^(?:[\s\uFE0F\u200E\u200F\u2060\u00A0\u3000]*(?:[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D]|[♪♫♬♩]))+\s*",
        "",
        text or "",
    )
    return strip_timeline_tree_prefix(value).strip()


def strip_timeline_tree_prefix(text: str) -> str:
    return re.sub(
        r"^[\s\uFE0F\u200E\u200F\u2060\u00A0\u3000]*(?:(?:[├└┣┗┝┖│┃┆┇┊┋]+|[>＞]+|[-－—–−]+|[・･●○◆◇■□]+)(?![A-Za-z0-9ぁ-んァ-ヶ一-龯々〆〤]))\s*",
        "",
        text or "",
    ).strip()


def strip_weird_leading_chars(text: str) -> str:
    return re.sub(r"^[\s\uFE0F\u200E\u200F\u2060\u00A0\u3000️]+", "", text or "").strip()


def strip_leading_timestamp(text: str) -> str:
    t = normalize_timeline_marker_chars(strip_timeline_tree_prefix(text or "")).strip()
    timestamp_pattern = re.compile(
        r"^(?:[\[【(（『]\s*)?\d{1,2}:\d{2}(?::\d{2})?\s*(?:[\]】)）』])?(?:[\s\u3000]*[;；,，、~～\-—–−]+\s*(?![A-Za-zぁ-んァ-ヶ一-龯々〆〤]))?"
    )
    for _ in range(8):
        next_t = strip_timeline_tree_prefix(timestamp_pattern.sub("", t)).strip()
        if next_t == t:
            break
        t = next_t
    return t


def strip_leading_timeline_decorations(text: str) -> str:
    t = strip_timeline_tree_prefix(text or "").strip()
    for _ in range(6):
        next_t = strip_leading_serial_marker(
            strip_leading_timeline_icon_marks(strip_leading_timestamp(strip_timeline_tree_prefix(t)))
        )
        if next_t == t:
            break
        t = next_t
    return t


def strip_trailing_visual_decorations(text: str) -> str:
    t = (text or "").strip()
    for _ in range(6):
        next_t = re.sub(r"[\s\u00A0\u3000\uFE0F\u200D]*(?:[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D]|[♪♫♬♩♡♥★☆⭐✨❄☂])\s*$", "", t)
        next_t = re.sub(r"[\s\u00A0\u3000\uFE0F\u200D]+$", "", next_t).strip()
        if next_t == t:
            break
        t = next_t
    return t


def strip_trailing_year_annotation(text: str) -> str:
    return re.sub(r"\s*[\[［【(（]\s*(?:18|19|20|21)\d{2}\s*(?:年)?\s*[\]］】)）]?\s*$", "", text or "").strip()


def strip_loose_edge_title_quotes(text: str) -> str:
    t = (text or "").strip()
    closing_pairs = {close: opening for opening, close in _CJK_EDGE_QUOTE_PAIRS.items()}
    for _ in range(3):
        if not t:
            break
        next_t = t
        opening = t[0]
        closing = _CJK_EDGE_QUOTE_PAIRS.get(opening)
        if closing:
            if t.endswith(closing):
                next_t = t[1:-1].strip()
            elif closing in t[1:]:
                # 成对引号位于歌名内部时（如 ｢歌名｣って），保留引号本体。
                break
            else:
                next_t = t[1:].strip()
        elif t[-1] in closing_pairs:
            opener = closing_pairs[t[-1]]
            if opener in t[:-1]:
                # 成对引号位于文本内部时（如 fromミュージカル『テニスの王子様』），
                # 尾部收尾引号是正式名称的一部分，保留本体。
                break
            next_t = t[:-1].strip()
        if next_t == t:
            break
        t = next_t
    return t


def strip_unpaired_leading_ascii_quote(text: str) -> str:
    """剥掉歌名前导的裸 ASCII 引号（YouTube 频道主 SETLIST 用 `"` 包裹条目）。

    只处理「以引号开头、但后续没有配对收尾引号」的情况：
    - `" アルストロメリア / 凛々咲` → `アルストロメリア / 凛々咲`（真实场景，引号是条目包裹开始符）
    - `"Alstroemeria" / 凛々咲` → 保留（成对引号包裹的歌名，是正规写法）
    """
    t = (text or "").strip()
    if not t or not t.startswith('"'):
        return t
    rest = t[1:].strip()
    if not rest:
        return rest
    # 行内任意位置存在配对的收尾引号 → 成对包裹，不剥
    if rest.endswith('"') or '"' in rest:
        return t
    return rest


def clean_song_or_artist_part(text: str) -> str:
    raw = (text or "").replace("\ufe0e", "").replace("\ufe0f", "")
    # 行首序号/环节标记不是标题符号，受保护标题也要先剥掉（`#17. Don't say "lazy"`）。
    t = strip_leading_song_index_marker(raw).strip()
    t = strip_leading_song_context_marker(t).strip()
    # 受保护正式标题（R09）：任何清洗步骤都不删改符号，直接返回干净结果
    if rules_has_protected_title(t):
        return strip_protected_title_ordinal(t)
    # 先套用确定性统一规则（R06/R07/R13/R14/R15：表演备注、译文括号、注音、日期、序号）
    t = apply_unified_rules(t, field_only=True)
    t = strip_transliteration_parens_from_line(t).strip()
    t = strip_timeline_tree_prefix(t)
    t = strip_trailing_latin_annotation_suffix(t)
    t = strip_leading_song_index_marker(t).strip()
    t = strip_leading_song_context_marker(t).strip()
    t = strip_loose_edge_title_quotes(t)
    # 只清理真正像分隔符的边缘字符，不再清理 . " [] 等可能属于正式名称的字符
    t = re.sub(r"^[\[［]+", "", t)
    t = re.sub(r"[\]］]+$", "", t)
    # -ERROR 这类紧贴正文的连字符是歌名本体；后接空白/结尾时才当装饰剥离。
    t = re.sub(
        r"^[\-—–−/／|｜￤∣丨┊:：;；]+(?![A-Za-z0-9ぁ-んァ-ヶ一-龯々〆〤])",
        "",
        t,
    )
    # 歌名可合法以连字符收尾（如 RADWIMPS《夕星-ゆうづつ-》）；只有空格后的连字符按装饰剥离。
    t = re.sub(r"(?<=\s)[\-—–−]+$", "", t)
    t = re.sub(r"[/／|｜￤∣丨┊:：;；]+$", "", t)
    t = t.strip()
    t = strip_trailing_year_annotation(t)
    return strip_trailing_visual_decorations(strip_loose_edge_title_quotes(t))


def is_bad_field(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return True
    if re.match(r"^(歌名|歌手|编号|未确定)$", t, re.IGNORECASE):
        return True
    if re.match(r"^\d{1,2}:\d{2}(?::\d{2})?$", t):
        return True
    if re.match(r"^(talk|mc|雑談|聊天|感想|开场|结束|告知|返场|休息)$", t):
        return True
    return False


# ---------- 歌名/歌手拆分 ----------

_FULLWIDTH_BRACKETS_OPEN = "([{（［【「『《〈｢"
_FULLWIDTH_BRACKETS_CLOSE = ")]}）］】」』》〉｣"


def _is_whitespace_char(ch: str) -> bool:
    return bool(re.match(r"[\s\u3000]", ch or ""))


def _find_spaced_delimiters_outside_brackets(text: str, delimiters: str) -> list[dict]:
    matches: list[dict] = []
    depth = 0
    for i, ch in enumerate(text):
        if ch in _FULLWIDTH_BRACKETS_OPEN:
            depth += 1
            continue
        if ch in _FULLWIDTH_BRACKETS_CLOSE:
            depth = max(0, depth - 1)
            continue
        if depth != 0:
            continue
        if ch in delimiters and _is_whitespace_char(text[i - 1] if i > 0 else "") and _is_whitespace_char(
            text[i + 1] if i + 1 < len(text) else ""
        ):
            matches.append({"index": i, "length": 1})
    return matches


def _is_date_slash_delimiter_at(text: str, index: int) -> bool:
    source = normalize_timeline_marker_chars(text or "")
    if index <= 0 or index >= len(source) - 1 or source[index] != "/":
        return False
    before = source[:index]
    after = source[index + 1 :]
    return bool(re.search(r"\d{1,4}\s*$", before)) and bool(re.match(r"^\s*\d{1,2}(?:\D|$)", after))


def _find_loose_song_artist_delimiter_index(text: str) -> int:
    source = text or ""
    if not source:
        return -1
    depth = 0
    ascii_slash: list[int] = []
    fullwidth_slash: list[int] = []
    pipe: list[int] = []
    column_divider: list[int] = []
    for i, ch in enumerate(source):
        if ch in _FULLWIDTH_BRACKETS_OPEN:
            depth += 1
            continue
        if ch in _FULLWIDTH_BRACKETS_CLOSE:
            depth = max(0, depth - 1)
            continue
        if depth != 0:
            continue
        if ch == "/":
            if not _is_date_slash_delimiter_at(source, i):
                ascii_slash.append(i)
            continue
        if ch == "／":
            fullwidth_slash.append(i)
            continue
        if ch == "┊":
            column_divider.append(i)
            continue
        if ch in "|｜￤∣丨┊":
            pipe.append(i)
    # ┊ 是歌单惯用的栏位分隔装饰符，几乎不会出现在歌名/歌手本体内；
    # 歌手字段常含 /（AC/DC、神田 沙也加/稲葉 菜月），斜杠优先级会让 ┊ 行拆错位（BV1cySnzqEmi）。
    if column_divider:
        return column_divider[0]
    if ascii_slash:
        return ascii_slash[0]
    if pipe:
        return pipe[-1]
    if fullwidth_slash:
        return fullwidth_slash[-1]
    return -1


def _find_spaced_double_slash_outside_brackets(text: str) -> int:
    source = text or ""
    depth = 0
    for i in range(len(source) - 1):
        ch = source[i]
        if ch in _FULLWIDTH_BRACKETS_OPEN:
            depth += 1
            continue
        if ch in _FULLWIDTH_BRACKETS_CLOSE:
            depth = max(0, depth - 1)
            continue
        if depth != 0:
            continue
        if source[i] == "/" and source[i + 1] == "/" and _is_whitespace_char(
            source[i - 1] if i > 0 else ""
        ) and _is_whitespace_char(source[i + 2] if i + 2 < len(source) else ""):
            return i
    return -1


def _clean_artist_part(text: str) -> str:
    raw = clean_song_or_artist_part(text)
    return strip_trailing_visual_decorations(raw)


_ARTIST_WORK_METADATA_RE = re.compile(
    r"\s*[/／]\s+(?=(?:アニメ(?:映画)?|TVアニメ|ゲーム|映画|ドラマ|カゲロウプロジェクト|初星学園)(?:\s|$|[「『【]))"
)


def _clean_artist_with_optional_metadata(text: str) -> str:
    raw = (text or "").strip()
    if not raw:
        return ""
    # setlist 常在歌手后用 `/ アニメ …`、`/ 初星学園` 标注出处；
    # 这些是作品/系列元数据，不是歌手名。
    raw = _ARTIST_WORK_METADATA_RE.split(raw, maxsplit=1)[0].strip()
    pipe_matches = _find_spaced_delimiters_outside_brackets(raw, "|｜￤∣丨┊")
    if not pipe_matches:
        return _clean_artist_part(raw)
    first_pipe = pipe_matches[0]
    artist = _clean_artist_part(raw[: first_pipe["index"]])
    metadata = clean_song_or_artist_part(raw[first_pipe["index"] + first_pipe["length"] :])
    if not artist:
        return _clean_artist_part(raw)
    if not metadata:
        return artist
    return f"{artist} [{metadata}]"


@dataclass
class ParsedSong:
    song: str
    artist: str
    timestamp_label: str = ""
    timestamp_seconds: Optional[int] = None
    timestamp_end_seconds: Optional[int] = None  # 区间行（起-止 歌名）的结束时间；普通行 None


def extract_song_artist_core(text: str) -> Optional[dict]:
    """按优先级拆分「歌名 / 歌手」。"""
    raw = (text or "").strip()
    if not raw:
        return None
    # 「歌名/歌手」整行成对包裹时，分隔符被外层引号掩蔽，先剥外层再拆分
    # （xa8nwPEI7h4：00:07:14「星座になれたら/夜羽咲クロネ・Figaro・魔光リサ」）。
    raw = _unwrap_matched_cjk_edge_brackets(raw)
    if not raw:
        return None

    # 双斜杠分隔：A // B
    double_slash_idx = _find_spaced_double_slash_outside_brackets(raw)
    if double_slash_idx > 0:
        song = clean_song_or_artist_part(raw[:double_slash_idx])
        artist = _clean_artist_with_optional_metadata(raw[double_slash_idx + 2 :])
        if not is_bad_field(song) and not is_bad_field(artist):
            return {"song": song, "artist": artist}

    # 空格分隔的 /、｜、|（括号外）
    spaced = _find_spaced_delimiters_outside_brackets(raw, "/／|｜￤∣丨┊")
    if spaced:
        first = spaced[0]
        song = clean_song_or_artist_part(raw[: first["index"]])
        artist = _clean_artist_with_optional_metadata(raw[first["index"] + first["length"] :])
        if not is_bad_field(song) and not is_bad_field(artist):
            return {"song": song, "artist": artist}

    # 前后都有空格的分隔符，贪婪左侧
    m = re.match(r"^(.+)\s+[\/／|｜￤∣丨┊]\s+(.+)$", raw)
    if m:
        song = clean_song_or_artist_part(m.group(1))
        artist = _clean_artist_with_optional_metadata(m.group(2))
        if not is_bad_field(song) and not is_bad_field(artist):
            return {"song": song, "artist": artist}

    # 连字符分隔必须两边有空格（避免误切开 Os-宇宙人）
    m = re.match(r"^(.+)\s+[-—–−]\s+(.+)$", raw)
    if m:
        song = clean_song_or_artist_part(m.group(1))
        artist = _clean_artist_with_optional_metadata(m.group(2))
        if not is_bad_field(song) and not is_bad_field(artist):
            return {"song": song, "artist": artist}

    # 全角 ／ 优先于半角 /：日文歌名内常含半角 /（ハロ/ハワユ），全角 ／ 是刻意的歌名/歌手分隔
    fw = raw.find("／")
    if fw > 0 and fw < len(raw) - 1:
        song = clean_song_or_artist_part(raw[:fw])
        artist = _clean_artist_with_optional_metadata(raw[fw + 1 :])
        if not is_bad_field(song) and not is_bad_field(artist):
            return {"song": song, "artist": artist}

    # 无空格写法：441/miwa、366日/HY
    idx = _find_loose_song_artist_delimiter_index(raw)
    if idx > 0 and idx < len(raw) - 1:
        song = clean_song_or_artist_part(raw[:idx])
        artist = _clean_artist_with_optional_metadata(raw[idx + 1 :])
        if not is_bad_field(song) and not is_bad_field(artist):
            return {"song": song, "artist": artist}

    return None


# ---------- 非歌曲判定 ----------


# R21/R23 boundary: classified non-song material must not let a
# neighboring multiline timeline inherit its timestamp/title across it.
_CLASSIFIED_TALK_BOUNDARY = "\x00r21-classified-talk"


def _exclude_explicit_announcement_sections(source_lines: list[str]) -> list[str]:
    """R23: exclude an explicit announcement section, local to one source.

    Do this before timestamp splitting and all title/time continuation logic.
    Keep a hard boundary even if a later explicit song section resumes.
    """
    lines: list[str] = []
    in_announcement = False
    for line in source_lines:
        if is_explicit_announcement_section_heading(line):
            lines.append(_CLASSIFIED_TALK_BOUNDARY)
            in_announcement = True
        elif in_announcement:
            if is_explicit_song_section_heading(line):
                lines.append(_CLASSIFIED_TALK_BOUNDARY)
                in_announcement = False
                continue
            # Mixed layout: a proven complete heading followed directly by a
            # timestamp is a real resumption; remove only that exact prefix.
            # If earlier text is intermingled, keep the entire ambiguous row
            # for semantic review and stop excluding the following rows.
            for pos in find_timestamp_start_positions_in_line(line):
                prefix = line[:pos].strip()
                if is_explicit_song_section_heading(prefix):
                    lines.extend((_CLASSIFIED_TALK_BOUNDARY, line[pos:]))
                    in_announcement = False
                    break
                if has_marked_song_heading_suffix(prefix):
                    lines.extend((_CLASSIFIED_TALK_BOUNDARY, line))
                    in_announcement = False
                    break
            if in_announcement and has_marked_song_heading_prefix(line):
                # A marked heading plus non-timestamp continuation could be
                # the next title followed by its time on a later physical row.
                # Do not silently extend deletion across that uncertain layout.
                lines.extend((_CLASSIFIED_TALK_BOUNDARY, line))
                in_announcement = False
        else:
            lines.append(line)
    return lines


# A complete consecutive numbered music block proves the unnumbered
# contextual markers are not additional numbered songs. Do not infer that
# every unnumbered title is noise, or apply this across different sources.
_CONTEXT_TIMESTAMP = re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?\s+(.+)$")
_CONTEXT_NUMBERED = re.compile(r"^(\d{1,3})[.．]\s*(.+\s[/／]\s.+)$")
_NUMBERED_CONTEXT_MARKER = re.compile(
    r"(?:OP明け|💬\s*(?:こんばんは[～〜~!！]*|トークタイム|スパチャ読み|MC)|"
    r"💧\s*水汲みタイム|㊗\s*\d{4}年[、,]\s*明けましておめでとうございます[!！]*|"
    r"🎞\s*エンディングムービー)"
)
_OUTSIDE_SETLIST_HEADING = re.compile(r"^⚙\s*セトリ外\s*⚙$")
_INSIDE_SETLIST_HEADING = re.compile(r"^⚙\s*セットリスト\s*⚙(?:\s*🗝曲名\s*[/／]\s*artist💛)?$", re.I)


def _exclude_contextual_timestamp_markers(source_lines: list[str]) -> list[str]:
    bodies = []
    for line in source_lines:
        normalized = normalize_timeline_marker_chars(line)
        m = _CONTEXT_TIMESTAMP.fullmatch(normalized)
        # A collapsed row may have mixed timestamps and is not a safe boundary.
        bodies.append(m.group(1) if m and len(find_timestamp_start_positions_in_line(normalized)) == 1 else None)
    numbers = [int(m.group(1)) for body in bodies if body
               if (m := _CONTEXT_NUMBERED.fullmatch(body))]
    numbered_block = len(numbers) >= 3 and numbers == list(range(1, len(numbers) + 1))
    outside = False
    saw_inside = False
    result = []
    for line, body in zip(source_lines, bodies):
        if _INSIDE_SETLIST_HEADING.fullmatch(line.strip()):
            saw_inside = True
            outside = False
        elif _OUTSIDE_SETLIST_HEADING.fullmatch(line.strip()):
            outside = saw_inside
        elif body is None:
            # Unknown mixed layout or new physical heading ends this narrow scope.
            outside = False
        if body and ((numbered_block and _NUMBERED_CONTEXT_MARKER.fullmatch(body.strip()))
                     or (outside and body.strip() == "年越しジャンプ")):
            result.append(_CLASSIFIED_TALK_BOUNDARY)
        else:
            result.append(line)
    return result


def _split_source_timeline_preserving_talk_boundaries(normalized: str) -> list[str]:
    raw_source_lines = normalized.split("\n")
    # R21 applies to the entire original same-source legend even if the
    # declaration itself is inside an R23 non-song section.
    has_legend = any(is_explicit_song_talk_icon_legend(line) for line in raw_source_lines)
    source_lines = _exclude_contextual_timestamp_markers(_exclude_explicit_announcement_sections(raw_source_lines))
    if not has_legend and _CLASSIFIED_TALK_BOUNDARY not in source_lines:
        return split_collapsed_timeline_lines(normalized)

    lines: list[str] = []
    for line in source_lines:
        if line == _CLASSIFIED_TALK_BOUNDARY:
            lines.append(line)
            continue
        if has_legend and is_explicit_song_talk_icon_legend(line):
            lines.append(_CLASSIFIED_TALK_BOUNDARY)
            continue
        if has_legend:
            positions = find_timestamp_start_positions_in_line(line)
            # Only an unambiguous single timestamp row with the icon field before
            # the timestamp is deterministic. Keep collapsed/ambiguous layouts for
            # ordinary semantic review; never drop a following song accidentally.
            if len(positions) == 1 and is_declared_talk_icon_prefix(line[:positions[0]]):
                lines.append(_CLASSIFIED_TALK_BOUNDARY)
                continue
        lines.extend(split_collapsed_timeline_line(line))
    return lines


def is_obviously_non_song_text(text: str) -> bool:
    if text == _CLASSIFIED_TALK_BOUNDARY:
        return True
    t = strip_weird_leading_chars(text or "")
    t = strip_trailing_visual_decorations(t)
    if not t:
        return True
    if re.match(r"^(開始|开始|结束|終了|end|start|スタート)$", t, re.IGNORECASE):
        return True
    # 活动场次时间是宣传元数据，不是直播回放里的歌曲时间轴。
    # 例如「開場 18:15 開演 19:00」曾被拆成 0:18:15「開演」。
    if re.match(r"^(?:開場|開演|受付|終演)\s*\d{1,2}:\d{2}(?::\d{2})?", t):
        return True
    if re.fullmatch(r"(?:開場|開演|受付|終演)", t):
        return True
    if re.match(r"^(talk|mc|雑談|聊天|感想|告知|返场|休息)$", t, re.IGNORECASE):
        return True
    # 无歌手裸标题中的直播环节标记，避免被 R17 的宽松路径当成歌名。
    if re.fullmatch(r"スパチャ読み|じゃんけん", t, re.IGNORECASE):
        return True
    # B站/直播常用的 `:_emote::_emote:` 结尾戳记不是歌名。
    if re.fullmatch(r"(?::_[^:\s]+)(?:::+_[^:\s]+)*:?", t):
        return True
    # 简介歌单常见非歌行（BV15wYE68EBb）
    if re.match(r"^(エンドカード|エンドロール|end\s*card|end\s*roll|cm|提供)$", t, re.IGNORECASE):
        return True
    if re.search(r"(?:宣伝|告知|お知らせ)\s*$", t):
        return True
    # 宣伝/告知 开头的行（宣伝）Vack-ON!! 这类）整体视为非歌曲
    if re.match(r"^[（(]?\s*(?:宣伝|告知|お知らせ)[)）]?", t):
        return True
    if re.match(r"^編集中です", t):
        return True
    # 社交账号/推文行（X：handle/status/123…、@handle）不是歌名
    if re.search(r"\bX\s*[：:]\s*\S+", t) or re.search(r"status/\d{5,}", t):
        return True
    # 直播环节行：バンドメンバー紹介/誕生日グッズ紹介/アンコール待ち 这类结尾
    if re.search(r"(?:紹介|説明|コーナー|待ち|コール)\s*$", t):
        return True
    # 登场/退场/出演 行（xa8nwPEI7h4：00:02:06 夜羽咲クロネ登場）不是歌曲
    if re.search(r"(?:登場|退場|出演|開場|オープニング)\s*$", t):
        return True
    # 谈话/休息/感想 行（00:30:08 座って休憩＆トーク、00:17:52 トーク②）不是歌曲；
    # 环节词后常跟 ②③ 之类的圈号，只匹配词尾会漏掉。
    if re.search(r"(?:トーク|休憩|雑談|感想|タイムキープ)[①-⑳0-9０-９]*\s*$", t):
        return True
    if re.search(r"の(?:感想|時間)|^改めて", t):
        return True
    # 串场提示词（23:07 次でラスト：下一首就是最后一首）不是歌名
    if re.fullmatch(r"(?:次で|いよいよ|これで)?\s*ラスト(?:\s*[0-9０-９]+\s*曲)?", t):
        return True
    # Relay next-segment introductions are not songs.
    if re.match(r"^(?:NEXT|次枠).*?(?:紹介|案内)", t, re.IGNORECASE):
        return True
    # 只含一个开引号且没有任何内容的残片不是歌名
    if re.fullmatch(r"[「『｢《〈【]", t):
        return True
    if re.fullmatch(r"s{0,3}START", t, re.IGNORECASE):
        return True
    return False

def is_timestamp_only_line(text: str) -> bool:
    t = normalize_timeline_marker_chars(strip_timeline_tree_prefix(strip_weird_leading_chars(text or "")))
    if re.match(r"^(?:[\s\uFE0F\u200E\u200F\u2060\u00A0\u3000]*(?:[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D]|[♪♫♬♩▶▷►▸▹>|・･●○◆◇■□]))*\s*\d{1,2}:\d{2}(?::\d{2})?(?:\s+\d{1,2}:\d{2}(?::\d{2})?)*\s*$", t):
        return True
    return is_timestamp_start_placeholder_line(t)


def is_timestamp_start_placeholder_line(text: str) -> bool:
    t = normalize_timeline_marker_chars(strip_timeline_tree_prefix(strip_weird_leading_chars(text or "")))
    return bool(
        re.match(
            r"^(?:[\s\uFE0F\u200E\u200F\u2060\u00A0\u3000]*(?:[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D]|[♪♫♬♩▶▷►▸▹>|・･●○◆◇■□]))*\s*\d{1,2}:\d{2}(?::\d{2})?\s*[;；]+\s*$",
            t,
        )
    )


def is_timestamp_range_like_line(text: str) -> bool:
    t = normalize_timeline_marker_chars(strip_weird_leading_chars(text or "")).strip()
    if not t:
        return False
    return bool(
        re.match(
            r"^(?:[#＃]?\s*\d{1,3}\s*[.)．。、,，：:]?\s*)?\d{1,2}:\d{2}(?::\d{2})?\s*[~～〜-－—–−]\s*(?:\d{1,2}:\d{2}(?::\d{2})?)?\s*$",
            t,
        )
    )


def is_standalone_setlist_number_line(text: str) -> bool:
    t = strip_weird_leading_chars(text or "")
    t = re.sub(r"[①②③④⑤⑥⑦⑧⑨]", lambda m: str("①②③④⑤⑥⑦⑧⑨".index(m.group(0)) + 1), t)
    return bool(re.match(r"^[#＃]?\s*\d{1,3}\s*[.)．。、,，：:]?\s*$", t))


def looks_like_meta_only(line: str) -> bool:
    t = (line or "").strip()
    if not t:
        return True
    if re.match(r"^(```|~~~)", t):
        return True
    if re.match(r"^(以下|下面|整理|结果|输出|歌曲列表|最终结果|说明|注：|注意|按顺序|已按顺序|共\s*\d+\s*首|共\d+首)", t):
        return True
    if re.search(r"编号.*歌名.*歌手", t):
        return True
    return False


# ---------- 行解析 ----------


def _strip_leading_numbered_marker(text: str) -> str:
    """去掉行首的序号前缀：「1. 16:08 ...」/「2) 34:21 ...」/「10: 2:03:23 ...」。

    只去掉「数字 + 标点 + 空格」前缀且后跟时间戳，不伤害 441/miwa 这类无标点数字歌名。
    """
    t = normalize_timeline_marker_chars(text or "").strip()
    m = re.match(r"^(\d{1,3})\s*[.)．。、,，：:]\s+(.+)$", t)
    if m and re.match(r"^\d{1,2}:\d{2}(?::\d{2})?", m.group(2)):
        return m.group(2)
    return t


# 无歌手歌名接受的排除词（简介/闲聊常见，避免宽松解析收脏）
_BARE_TITLE_EXCLUDE = re.compile(
    r"(https?://|@|＠|\d{1,2}月\d{1,2}日)",
    re.IGNORECASE,
)


# R17 无歌手路径的观众 TS 反应句不是 SETLIST 条目。只匹配明确的评价/身份描述语法，避免误伤同名歌名。
_BARE_TITLE_REACTION_RE = re.compile(
    r"(?:^初見で|おそるべき|を見せつける|歌シンガー|^急に.+になる|^さすが(?:Vsinger|Vtuber)|"
    r"ここの私|唐突の|通り過ぎた|早口すぎ|おもろい|ごめんね|歌詞とリンク|好き集)"
)


def is_bare_title_excluded(song: str) -> bool:
    """无歌手歌名的结构排除判定（URL、账号、日期等确定性非歌内容）。

    模糊的短歌名与具体标题不在此处判断，必须保留给逐条语义审核。
    """
    return bool(_BARE_TITLE_EXCLUDE.search((song or "").strip()))


def _is_numbered_yawn_marker_line(line: str) -> bool:
    """识别带时间戳的あくびN聊天计数器，不匹配无编号歌名。"""
    if not extract_first_timestamp_info(line or "")["label"]:
        return False
    body = strip_leading_timeline_decorations(line)
    return is_numbered_yawn_marker(body)


def _looks_like_bare_song_title(text: str, source_line: str = "") -> bool:
    """无歌手裸歌名判定（简介 SETLIST「0:04:34 Citylight Fantasy」）。

    时间戳已剥离后的文本：短、无感想词/URL/营销词、非纯符号 → 视为歌名。
    source_line 为剥离时间戳前的原始行（营销行如「販売期間：…21:00～23:59まで」
    剥离后剩残片，需在原始行上查营销词才能排除）。
    """
    t = (text or "").strip()
    if not t or len(t) > 60:
        return False
    if _BARE_TITLE_EXCLUDE.search(t):
        return False
    if source_line and _BARE_TITLE_EXCLUDE.search(source_line):
        return False
    if _BARE_TITLE_REACTION_RE.search(t):
        return False
    # 直播环节/章节标记（OP、配信スタート、出発進行、Cパート 等）不是歌名
    if is_non_song_section_marker(t):
        return False
    # 纯数字/符号/单字符假名不算（点分数字歌名「8.8」算）；
    # 单个汉字可以是真歌名（奏/虹/桜/星/花），不得因长度为 1 被洗掉
    if not re.search(
        r"[A-Za-z0-9][.．。]?[A-Za-z0-9]"    # 点分数字/缩写
        r"|[A-Za-zぁ-んァ-ヶ一-龯々]{2,}"     # 2+ 字符正常歌名
        r"|[一-龯々]",                        # 单字汉字歌名
        t,
    ):
        return False
    return True


def parse_song_line_after_timestamp(line: str) -> Optional[ParsedSong]:
    """处理单行时间轴：「0:03:55 バラライカ / 月島きらり ...」。

    兼容：
    - 「1. 16:08 歌名 - 歌手」序号前缀
    - 行尾罗马字/译文括号（先删再拆，避免其内部 " - " 被误当分隔符）
    """
    t = strip_weird_leading_chars(line)
    # A bare En. ordinal (mixed-case included) is a setlist marker only
    # when followed immediately by a valid standalone timestamp. The
    # existing non-song and field validation below still applies.
    t = re.sub(r"^(?i:en)\s*[.．]\s*(?=\d{1,2}:[0-5]\d(?::[0-5]\d)?(?:\s|$))", "", t).strip()
    # 🎸01. 0:05:03 … / 🎸EN. 1:01:08 … / 🎸EX. 0:36:20 …：剥「emoji装饰+序号」组合前缀直到时间戳开头。
    # 剥完序号必须剩时间戳开头才生效（保护 8.8 等数字歌名与无时间戳行）
    for _ in range(3):
        t2 = re.sub(r"^(?![-—–−][A-Za-z0-9])[^\dA-Za-zぁ-んァ-ヶ一-龯々〆〤]+", "", t).strip()
        if t2 == t:
            break
        t = t2
        t2 = re.sub(r"^(?:\d{1,3}|EN|en|EX|ex)\s*[.、.．]\s*", "", t).strip()
        if t2 == t or not re.match(r"^\d{1,2}:\d{2}(?::\d{2})?", t2):
            break
        t = t2
    # 兼容带包裹符的时间戳：『15:10』、[15:10]、15:10 等
    ts_prefixed = re.match(r"^[\[【(（『]\s*\d{1,2}:\d{2}(?::\d{2})?\s*[\]】)）』]\s*", t)
    if not re.match(r"^\d{1,2}:\d{2}(?::\d{2})?\s*", t):
        stripped = _strip_leading_numbered_marker(t)
        if stripped == t:
            # 若还不是数字时间戳开头，但带包裹符时间戳（『15:10』）则继续
            if not ts_prefixed:
                return None
        else:
            t = stripped
    if not re.match(r"^\d{1,2}:\d{2}(?::\d{2})?\s*", t) and not ts_prefixed:
        return None
    timestamp_info = extract_first_timestamp_info(t)
    t = strip_leading_timeline_decorations(t)
    # YouTube 频道主 SETLIST 用裸引号包裹条目：`0:05:39 " 歌名 / 歌手` → 剥掉前导引号
    t = strip_unpaired_leading_ascii_quote(t)
    if not t or is_obviously_non_song_text(t):
        return None
    # 先清理行尾译文/罗马字括号，避免其内部 " - " 干扰歌名/歌手拆分
    t = strip_transliteration_parens_from_line(t)
    t = strip_trailing_latin_annotation_suffix(t)
    if not t or is_obviously_non_song_text(t):
        return None
    # 行内含 URL：链接不是歌名/歌手，整行跳过（防 https 被分隔符拆成歌名）
    if re.search(r"https?://", t):
        return None
    parsed = extract_song_artist_core(t)
    if parsed and (is_bad_field(parsed["song"]) or is_bad_field(parsed["artist"])):
        return None
    if not parsed:
        # 无歌手歌名（简介 SETLIST 常见：「0:04:34 Citylight Fantasy」）
        # 内容判定通过时接受为无歌手条目；脏词/营销行由 _looks_like_bare_song_title 排除
        if not _looks_like_bare_song_title(t, line):
            return None
        return ParsedSong(
            song=strip_loose_edge_title_quotes(t),
            artist="",
            timestamp_label=timestamp_info["label"],
            timestamp_seconds=timestamp_info["seconds"],
        )
    if is_non_song_chapter_like_pair(parsed["song"], parsed["artist"]):
        return None
    return ParsedSong(
        song=parsed["song"],
        artist=parsed["artist"],
        timestamp_label=timestamp_info["label"],
        timestamp_seconds=timestamp_info["seconds"],
    )


_NON_SONG_SECTION_MARKER_RE = re.compile(
    r"^(opening|open|op|start|starting|intro|introduction|幕開け|開幕|開始|スタート|オープニング|closing|close|end|ending|ed|outro|閉幕|終幕|終了|エンディング|配信スタート|配信開始|配信終了|出発進行|タイムスタンプ|セットリスト|setlist|曲リスト|(?:[a-z]+)?パート|(?:ご)?挨拶(?:タイム)?|(?:ご)?あいさつ(?:タイム)?|自己紹介(?:タイム)?|お知らせ|告知|雑談(?:タイム)?|トーク(?:タイム)?|スーパーありがとうタイム)$"
)


def normalize_section_marker_text(text: str) -> str:
    value = strip_trailing_visual_decorations(strip_weird_leading_chars(text or ""))
    value = unicodedata.normalize("NFKC", value)
    value = re.sub(r"[\s　_\-—–−/／|｜￤∣丨┊:：;；,，.。!！?？~～・･]+", "", value)
    return value.strip().lower()


def is_non_song_section_marker(text: str) -> bool:
    return bool(_NON_SONG_SECTION_MARKER_RE.match(normalize_section_marker_text(text)))


def is_non_song_chapter_like_pair(song: str, artist: str) -> bool:
    s, a = (song or "").strip(), (artist or "").strip()
    if not s or not a:
        return False
    if is_non_song_section_marker(s) and is_non_song_section_marker(a):
        return True
    return False


def is_likely_translation_only_line(text: str) -> bool:
    t = strip_timeline_tree_prefix(strip_weird_leading_chars(text or "")).strip()
    if not t:
        return True
    m = re.match(r"^[\(（\[［][^()（）\[\]［］]{1,140}[\)）\]］]$", t)
    if m:
        inner = t[1:-1].strip()
        return looks_like_latin_annotation(inner)
    return False


# ---------- 多行时间轴合并（树形 setlist、时间行+歌名行等） ----------


def _is_song_artist_only_line(text: str) -> bool:
    t = normalize_timeline_marker_chars(strip_weird_leading_chars(text or ""))
    if not t or extract_first_timestamp_info(t)["label"]:
        return False
    if is_timestamp_only_line(t):
        return False
    t = strip_leading_timeline_decorations(t)
    if not t or is_obviously_non_song_text(t):
        return False
    return bool(extract_song_artist_core(t))


def _find_song_line_after_setlist_time_block(raw_lines: list[str], start_index: int, max_lookahead: int = 8):
    start_info = None
    saw_time_block = False
    for j in range(start_index, min(len(raw_lines), start_index + max_lookahead)):
        candidate = strip_weird_leading_chars(raw_lines[j] or "")
        if not candidate:
            continue
        if is_standalone_setlist_number_line(candidate):
            if saw_time_block:
                break
            continue
        if is_timestamp_range_like_line(candidate) or is_timestamp_start_placeholder_line(candidate):
            info = extract_first_timestamp_info(candidate)
            if info["label"] and not start_info:
                start_info = info
            saw_time_block = True
            continue
        if is_timestamp_only_line(candidate):
            info = extract_first_timestamp_info(candidate)
            if info["label"] and not start_info:
                start_info = info
            saw_time_block = True
            continue
        if is_likely_translation_only_line(candidate):
            continue
        if not saw_time_block or not start_info or not start_info["label"]:
            break
        song_candidate = strip_timeline_tree_prefix(candidate)
        if song_candidate and not is_obviously_non_song_text(song_candidate) and _is_song_artist_only_line(song_candidate):
            return {"timestamp": start_info, "line": song_candidate, "index": j}
        break
    return None


class _AmbiguousInlineRangeBoundary(ValueError):
    """Malformed clock directly attached to an inseparable possible title."""


def _extract_song_item_from_inline_setlist_range_line(text: str) -> Optional[ParsedSong]:
    t = strip_weird_leading_chars(text or "")
    m = re.match(
        r"^第?\s*\d{1,3}\s*(?:曲目|曲)\s*[：:\s\u3000]*(\d{1,2}:\d{2}(?::\d{2})?)\s*[~～〜\-－—–−]\s*(.+)$",
        t,
    )
    if not m:
        return None
    label = m.group(1)
    seconds = timestamp_to_seconds(label)
    if seconds is None:
        return None
    body = m.group(2).strip()
    # Consume the entire leading colon/digit token before validating it. An
    # invalid 0:16:360 must not produce the valid-looking prefix 0:16:36 or
    # contaminate the title with its last digit. A digit-starting title after
    # whitespace is not part of this token.
    end_seconds = None
    end_token = re.match(r"^[0-9]+(?::[0-9]*)+(?:[.,][0-9]+)*", body)
    if end_token:
        token = end_token.group(0)
        remainder = body[end_token.end():]
        candidate = None
        if re.fullmatch(r"[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?", token):
            candidate = timestamp_to_seconds(token)
        if candidate is None and remainder and not remainder[0].isspace():
            # An invalid clock glued to a title can be a malformed clock or a
            # valid end followed by a digit-starting title; neither split is
            # reliable. Mark this row handled so other parsers cannot reparse
            # it or borrow a subsequent song's clock.
            raise _AmbiguousInlineRangeBoundary(f"{label} / {token}")
        body = remainder.strip()
        if candidate is not None and candidate > seconds:
            end_seconds = candidate
    body = re.sub(r"\s+\d{1,2}:\d{2}(?::\d{2})?\s*[~～〜\-－—–−]\s*(?:\d{1,2}:\d{2}(?::\d{2})?)?\s*$", "", body).strip()
    body = strip_trailing_visual_decorations(strip_loose_edge_title_quotes(body))
    if not body or is_obviously_non_song_text(body):
        return None
    parsed = extract_song_artist_core(body)
    if not parsed or is_bad_field(parsed["song"]) or is_bad_field(parsed["artist"]):
        return None
    return ParsedSong(song=parsed["song"], artist=parsed["artist"], timestamp_label=label,
                      timestamp_seconds=seconds, timestamp_end_seconds=end_seconds)


def _extract_song_artist_from_setlist_title_line(text: str) -> Optional[dict]:
    t = strip_weird_leading_chars(text or "")
    if not re.match(r"^第?\s*\d{1,3}\s*(?:曲目|曲)\s*[：:]", t):
        return None
    t = re.sub(r"^第?\s*\d{1,3}\s*曲目\s*[：:]\s*", "", t)
    t = re.sub(r"^第?\s*\d{1,3}\s*曲\s*[：:]\s*", "", t)
    t = re.sub(r"\s+\d{1,2}:\d{2}(?::\d{2})?\s*[~～〜\-－—–−]\s*\d{1,2}:\d{2}(?::\d{2})?\s*$", "", t).strip()
    t = strip_trailing_visual_decorations(strip_loose_edge_title_quotes(t))
    if not t or is_obviously_non_song_text(t):
        return None
    parsed = extract_song_artist_core(t)
    if not parsed:
        return None
    if not parsed["song"] or not parsed["artist"] or is_bad_field(parsed["song"]) or is_bad_field(parsed["artist"]):
        return None
    return parsed


def _title_first_clock_range(clock_line: str) -> Optional[dict]:
    """Recognize an explicit clock-only range for a numbered title.

    Consume the whole end token, even when malformed, and keep only the
    reliable start unless both clocks are valid and strictly increasing.
    A bare second clock on another row is never promoted to an end.
    """
    clock_line = normalize_timeline_marker_chars(clock_line).strip()
    match = re.fullmatch(
        r"(\d{1,2}:\d{2}(?::\d{2})?)\s*[~～〜\-－—–−]\s*"
        r"([0-9]+(?::[0-9]*)+(?:[.,][0-9]+)*)?",
        clock_line,
    )
    if not match:
        return None
    label, end_token = match.groups()
    start_seconds = timestamp_to_seconds(label)
    if start_seconds is None:
        return None
    end = None
    if end_token and re.fullmatch(r"\d{1,2}:\d{2}(?::\d{2})?", end_token):
        candidate = timestamp_to_seconds(end_token)
        if candidate is not None and candidate > start_seconds:
            end = candidate
    return {
        "timestamp": {"label": label, "seconds": start_seconds},
        "timestamp_end_seconds": end,
        "has_end_token": end_token is not None,
    }


def _find_start_timestamp_after_setlist_title(raw_lines: list[str], start_index: int, max_lookahead: int = 6):
    for j in range(start_index, min(len(raw_lines), start_index + max_lookahead)):
        candidate = strip_weird_leading_chars(raw_lines[j] or "")
        if candidate == _CLASSIFIED_TALK_BOUNDARY:
            return None
        if not candidate:
            continue
        if is_likely_translation_only_line(candidate):
            continue
        explicit_range = _title_first_clock_range(candidate)
        if explicit_range or is_timestamp_range_like_line(candidate) or is_timestamp_start_placeholder_line(candidate) or is_timestamp_only_line(
            candidate
        ):
            info = explicit_range["timestamp"] if explicit_range else extract_first_timestamp_info(candidate)
            if not info["label"]:
                continue
            index = j
            next_line = strip_weird_leading_chars(raw_lines[j + 1] if j + 1 < len(raw_lines) else "")
            if (
                next_line
                # A complete range clock row already owns its end token.
                # Never consume a following bare clock, which can belong to
                # the next title (including an explicit malformed end token).
                and not (explicit_range and explicit_range["has_end_token"])
                and is_timestamp_only_line(next_line)
                and not is_timestamp_start_placeholder_line(next_line)
                and (re.match(r"^\d{1,2}:\d{2}(?::\d{2})?\s*[~～〜-－—–−]\s*$", candidate) or not re.search(r"[~～〜-－—–−]", candidate))
            ):
                index = j + 1
            return {
                "timestamp": info,
                "index": index,
                "timestamp_end_seconds": explicit_range["timestamp_end_seconds"] if explicit_range else None,
            }
        if is_standalone_setlist_number_line(candidate) or _extract_song_artist_from_setlist_title_line(candidate):
            return None
        if is_obviously_non_song_text(candidate):
            continue
        return None
    return None


# ---------- 主提取函数 ----------


def _normalize_artist_honorifics(items: list[ParsedSong]) -> list[ParsedSong]:
    """多数歌手统一带敬语（さん/様/氏）时批量去掉。"""
    valid = [it for it in items if it.artist and it.artist.strip()]
    if not valid:
        return items
    honorific_count = sum(1 for it in valid if re.search(r"(?:さん|様|氏)\s*$", it.artist))
    if honorific_count < 3 or honorific_count / len(valid) < 0.6:
        return items
    result = []
    for it in items:
        if it.artist and re.search(r"(?:さん|様|氏)\s*$", it.artist):
            it = ParsedSong(it.song, re.sub(r"(?:さん|様|氏)\s*$", "", it.artist).strip(), it.timestamp_label, it.timestamp_seconds, it.timestamp_end_seconds)
        result.append(it)
    return result


def _normalize_kanji_artist_spacing(items: list[ParsedSong]) -> list[ParsedSong]:
    """压缩汉字之间的空格：奥 華子 -> 奥華子。"""
    result = []
    for it in items:
        if it.artist:
            artist = re.sub(r"(?<=[\u3400-\u9FFF\uF900-\uFAFF])\s+(?=[\u3400-\u9FFF\uF900-\uFAFF])", "", it.artist).strip()
            it = ParsedSong(it.song, artist, it.timestamp_label, it.timestamp_seconds, it.timestamp_end_seconds)
        result.append(it)
    return result


# Source-proven NoWorld catalog descriptors. Require a separate bare NoWorld
# credit in the same extracted setlist; do not remove arbitrary album-looking
# artist names, guesses, or unknown release metadata.
_NOWORLD_RELEASE_CREDIT = re.compile(
    r"NoWorld\s+(?:"
    r"1st EP\s*(?:「制御不能」|｢制御不能｣)|"
    r"2nd Album\s*(?:「境界のアポカリプスは謳う」|｢境界のアポカリプスは謳う｣)|"
    r"7th Anniversary EP\s*(?:「福隠」|｢福隠｣)|"
    r"6th anniversary Mini Album\s*(?:「ME:rror」|｢ME:rror｣)|"
    r"EP\s*(?:「緑青ノ心臓」|｢緑青ノ心臓｣)|"
    r"3rd EP\s*(?:「改想」|｢改想｣))"
)


def _normalize_artist_display(items: list[ParsedSong]) -> list[ParsedSong]:
    character_voice = re.compile(
        r"^\s*[^,、()（）]+\s*[（(]([^()（）]+)[)）]\s*[,，]\s*"
        r"[^,、()（）]+\s*[（(]([^()（）]+)[)）]\s*$"
    )
    normalized = []
    has_bare_noworld = any(item.artist == "NoWorld" for item in items)
    for item in items:
        artist = item.artist
        if has_bare_noworld and _NOWORLD_RELEASE_CREDIT.fullmatch(artist or ""):
            artist = "NoWorld"
        song = normalize_verified_song_title(item.song, artist)
        if item.song.strip() == "シカせんべいのうた":
            match = character_voice.match(artist or "")
            if match:
                artist = f"{match.group(1).strip()}, {match.group(2).strip()}"
        if artist != item.artist or song != item.song:
            item = ParsedSong(
                song,
                artist,
                item.timestamp_label,
                item.timestamp_seconds,
                item.timestamp_end_seconds,
            )
        normalized.append(item)

    return _normalize_kanji_artist_spacing(_normalize_artist_honorifics(normalized))


def _extract_plain_range_item(lines: list[str], i: int) -> tuple[Optional[ParsedSong], int]:
    """解析普通区间行（起-止 歌名/歌手），起止时间都保留。

    支持三种形态（源作者写了首尾就都输出，只有尾巴根本看不了）：
    A 同行：0:12:01 - 0:16:36 コネクト / ClariS
    B 跨行：0:12:01 - 0:16:36 ⏎ コネクト / ClariS
    C 跨行（结束时间在下一行）：0:12:01 - ⏎ 0:16:36 コネクト / ClariS
    返回 (ParsedSong|None, 下一索引)；不匹配返回 (None, i+1) 走默认解析。
    """
    line = strip_weird_leading_chars(lines[i] if i < len(lines) else "")
    m = re.match(
        r"^(\d{1,2}:\d{2}(?::\d{2})?)\s*[-－—–−~～〜]\s*(?:(\d{1,2}:\d{2}(?::\d{2})?))?(\s+.*)?$",
        line,
    )
    if not m:
        return None, i + 1
    t1, t2, content = m.group(1), m.group(2), (m.group(3) or "").strip()
    s1 = timestamp_to_seconds(t1)
    if s1 is None:
        return None, i + 1
    consumed = i
    if not t2 and not content:
        # C：下一行以结束时间开头
        nxt = strip_weird_leading_chars(lines[i + 1] if i + 1 < len(lines) else "")
        m2 = re.match(r"^(\d{1,2}:\d{2}(?::\d{2})?)\s+(.+)$", nxt or "")
        if not m2:
            return None, i + 1
        t2, content = m2.group(1), m2.group(2).strip()
        consumed = i + 1
    elif not content and t2:
        # B：歌名在下一行（无时间戳）
        nxt = strip_weird_leading_chars(lines[i + 1] if i + 1 < len(lines) else "")
        if not nxt or is_obviously_non_song_text(nxt) or extract_first_timestamp_info(nxt)["label"]:
            return None, i + 1
        content = nxt
        consumed = i + 1
    if not t2 or not content:
        return None, i + 1
    s2 = timestamp_to_seconds(t2)
    if s2 is None or s2 <= s1:
        return None, i + 1  # 结束≤开始，不是区间
    if is_obviously_non_song_text(content):
        return None, i + 1
    parsed = extract_song_artist_core(content)
    if not parsed:
        if not _looks_like_bare_song_title(content, line):
            return None, i + 1
        parsed = {"song": strip_loose_edge_title_quotes(content), "artist": ""}
    if is_bad_field(parsed["song"]):
        return None, i + 1
    return (
        ParsedSong(
            song=parsed["song"],
            artist=parsed.get("artist") or "",
            timestamp_label=f"{t1}-{t2}",
            timestamp_seconds=s1,
            timestamp_end_seconds=s2,
        ),
        consumed + 1,
    )


def extract_plain_songs_from_source_timeline(text: str) -> list[ParsedSong]:
    """从评论/简介文本中提取歌曲列表（时间戳 + 歌名 + 歌手）。"""
    import html as _html

    normalized = normalize_text(_html.unescape(text or ""))
    if not normalized:
        return []
    raw_lines = [
        strip_weird_leading_chars(line)
        for line in _split_source_timeline_preserving_talk_boundaries(normalized)
        if strip_weird_leading_chars(line)
    ]
    numbered_yawn_count = sum(
        1 for line in raw_lines if _is_numbered_yawn_marker_line(line)
    )
    ignore_numbered_yawns = numbered_yawn_count >= 3
    range_items: list[ParsedSong] = []  # 区间行直接产 ParsedSong（带结束时间）
    merged_lines: list[str] = []
    inline_ends: dict[int, int] = {}  # keep the validated end through the existing second-pass parser
    i = 0
    while i < len(raw_lines):
        line = raw_lines[i]
        if not line or line == _CLASSIFIED_TALK_BOUNDARY:
            i += 1
            continue

        if ignore_numbered_yawns and _is_numbered_yawn_marker_line(line):
            i += 1
            continue

        try:
            inline_range = _extract_song_item_from_inline_setlist_range_line(line)
        except _AmbiguousInlineRangeBoundary as err:
            logging.getLogger(__name__).warning(
                "Ambiguous numbered inline range (%s); no draft row, "
                "original evidence retained in review source", err
            )
            i += 1
            continue
        if inline_range:
            if inline_range.timestamp_end_seconds is not None:
                inline_ends[len(merged_lines)] = inline_range.timestamp_end_seconds
            merged_lines.append(f"{inline_range.timestamp_label} {inline_range.song} / {inline_range.artist}")
            i += 1
            continue

        # 普通区间行（起-止都保留）：同行/歌名换行/结束时间换行三种形态
        plain_range, nxt_i = _extract_plain_range_item(raw_lines, i)
        if plain_range:
            range_items.append(plain_range)
            i = nxt_i
            continue

        title_parsed = _extract_song_artist_from_setlist_title_line(line)
        if title_parsed:
            time_after = _find_start_timestamp_after_setlist_title(raw_lines, i + 1)
            if time_after and time_after["timestamp"]["label"]:
                if time_after["timestamp_end_seconds"] is not None:
                    inline_ends[len(merged_lines)] = time_after["timestamp_end_seconds"]
                merged_lines.append(f"{time_after['timestamp']['label']} {title_parsed['song']} / {title_parsed['artist']}")
                i = time_after["index"] + 1
                continue

        if is_standalone_setlist_number_line(line) or is_timestamp_range_like_line(line):
            block = _find_song_line_after_setlist_time_block(
                raw_lines, i + 1 if is_standalone_setlist_number_line(line) else i
            )
            if block and block["timestamp"]["label"] and block["line"]:
                merged_lines.append(f"{block['timestamp']['label']} {block['line']}")
                i = block["index"] + 1
                continue

        if is_timestamp_start_placeholder_line(line):
            ts = extract_primary_timestamp(line)
            next_line = strip_timeline_tree_prefix(
                strip_weird_leading_chars(raw_lines[i + 1] if i + 1 < len(raw_lines) else "")
            )
            if ts and next_line and not is_timestamp_only_line(next_line) and not is_obviously_non_song_text(next_line):
                merged_lines.append(f"{ts} {next_line}")
                i += 2
                continue
            i += 1
            continue

        # Song title ends with a delimiter while the artist wraps to the next line.
        continuation = strip_timeline_tree_prefix(strip_weird_leading_chars(raw_lines[i + 1] if i + 1 < len(raw_lines) else ""))
        if (
            extract_first_timestamp_info(line)["label"]
            and re.search(r"[／/]\s*$", line)
            and continuation
            and not extract_first_timestamp_info(continuation)["label"]
            and not is_timestamp_only_line(continuation)
            and not is_obviously_non_song_text(continuation)
        ):
            merged_lines.append(f"{line} {continuation}")
            i += 2
            continue

        # 歌名行 + 下一行时间：🎸 衛星 / 赤い公園 / ▶ 02:22
        if _is_song_artist_only_line(line) and is_timestamp_only_line(
            raw_lines[i + 1] if i + 1 < len(raw_lines) else ""
        ) and not is_timestamp_start_placeholder_line(raw_lines[i + 1] if i + 1 < len(raw_lines) else ""):
            ts = extract_primary_timestamp(raw_lines[i + 1] if i + 1 < len(raw_lines) else "")
            if ts:
                merged_lines.append(f"{ts} {line}")
                i += 2
                continue

        # 时间行 + 下一行歌名：8:47 / 蜩/tetoさん
        if is_timestamp_only_line(line):
            ts = extract_primary_timestamp(line)
            next_line = strip_timeline_tree_prefix(
                strip_weird_leading_chars(raw_lines[i + 1] if i + 1 < len(raw_lines) else "")
            )
            next_has_own_timestamp = bool(extract_first_timestamp_info(next_line)["label"])
            if next_line and not next_has_own_timestamp and not is_timestamp_only_line(next_line) and not is_obviously_non_song_text(
                next_line
            ):
                merged_lines.append(f"{ts} {next_line}")
                i += 2
                continue
            i += 1
            continue

        merged_lines.append(line)
        i += 1

    items: list[ParsedSong] = []
    for index, line in enumerate(merged_lines):
        parsed = parse_song_line_after_timestamp(line)
        if parsed:
            if index in inline_ends:
                parsed.timestamp_end_seconds = inline_ends[index]
            items.append(parsed)
    items.extend(range_items)
    return _normalize_artist_display(items)


# ---------- 去重 ----------


def _normalize_loose_comparable_text(text: str) -> str:
    value = (text or "").normalize("NFKC") if hasattr(text, "normalize") else (text or "")
    value = re.sub(r"[“”‘’\"'`]", "", value)
    value = re.sub(r"[\s\u3000]+", "", value)
    value = re.sub(r"[，,、｡。]", "", value)
    value = re.sub(r"[!！?？~～]", "", value)
    value = re.sub(r"[.．…]+", "", value)
    return value.strip().lower()


_TRAILING_ELLIPSIS_RE = re.compile(r"(?:\.{2,}|…|⋯)+\s*$")


def _drop_truncated_same_timestamp_variants(items: list[ParsedSong]) -> list[ParsedSong]:
    """同一时间戳下丢弃被截断的歌名变体。

    B 站简介常在转载时被截断（BV1cySnzqEmi：0:46:46 可愛くなりた...），
    与完整简介中同一首歌的完整歌名同时入列时，截断行只应以完整行为准。
    仅当截断行（以省略号结尾）去掉省略号后是同组另一条歌名的前缀时才丢弃，
    保守处理，不动其他形态的重复。
    """
    by_ts: dict[int, list[int]] = {}
    for idx, item in enumerate(items):
        if item.timestamp_seconds is not None:
            by_ts.setdefault(item.timestamp_seconds, []).append(idx)
    drop: set[int] = set()
    for idxs in by_ts.values():
        if len(idxs) < 2:
            continue
        for a in idxs:
            song_a = (items[a].song or "").strip()
            if not _TRAILING_ELLIPSIS_RE.search(song_a):
                continue
            stem_a = _TRAILING_ELLIPSIS_RE.sub("", song_a).strip()
            if not stem_a:
                continue
            for b in idxs:
                if b == a or b in drop:
                    continue
                song_b = _normalize_loose_comparable_text(items[b].song or "")
                if song_b and song_b.startswith(_normalize_loose_comparable_text(stem_a)):
                    drop.add(a)
                    break
    return [item for idx, item in enumerate(items) if idx not in drop]


def dedupe_song_items_by_timestamp_and_identity(items: list[ParsedSong]) -> list[ParsedSong]:
    items = _drop_truncated_same_timestamp_variants(items)
    # Existing loose deduplication is unchanged. End evidence may be combined
    # only for an exact timestamp/title/artist identity, not a loose alias.
    exact_counts: dict[tuple[int, str, str], int] = {}
    exact_ends: dict[tuple[int, str, str], set[int]] = {}
    for item in items:
        if item.timestamp_seconds is None:
            continue
        identity = (item.timestamp_seconds, item.song, item.artist)
        exact_counts[identity] = exact_counts.get(identity, 0) + 1
        if item.timestamp_end_seconds is not None and item.timestamp_end_seconds > item.timestamp_seconds:
            exact_ends.setdefault(identity, set()).add(item.timestamp_end_seconds)
    seen: set[str] = set()
    result: list[ParsedSong] = []
    for item in items:
        song_key = _normalize_loose_comparable_text(item.song)
        artist_key = _normalize_loose_comparable_text(item.artist)
        # 无歌手条目此前被整体豁免去重，同一条歌单评论首尾重复的同一首歌
        # （xa8nwPEI7h4 评论头尾各出现一次 01:20:48 告白日和）会残留两份。
        # 同一时间戳 + 同一歌名已足以判定重复，缺失歌手不构成豁免理由。
        if not song_key or item.timestamp_seconds is None:
            result.append(item)
            continue
        key = (
            f"{item.timestamp_seconds}|{song_key}|{artist_key}"
            if artist_key
            else f"{item.timestamp_seconds}|{song_key}"
        )
        if key in seen:
            continue
        seen.add(key)
        identity = (item.timestamp_seconds, item.song, item.artist)
        if exact_counts[identity] > 1:
            ends = exact_ends.get(identity, set())
            end = next(iter(ends)) if len(ends) == 1 else None
            label = item.timestamp_label
            if len(ends) > 1:
                logging.getLogger(__name__).warning(
                    "Conflicting duplicate range ends at %d: %s; draft start-only, "
                    "original evidence retained in review source",
                    item.timestamp_seconds, sorted(ends),
                )
                label = extract_first_timestamp_info(label)["label"] or label
            item = replace(item, timestamp_label=label, timestamp_end_seconds=end)
        result.append(item)
    return result


# ---------- 输出 ----------


def format_timestamp_for_output(
    label: str, seconds: Optional[int], force_hours: bool = False, end_seconds: Optional[int] = None
) -> str:
    if seconds is None:
        label_seconds = timestamp_to_seconds(label or "")
        if label_seconds is None:
            return ""
        seconds = label_seconds
    total = max(0, seconds)
    hours = total // 3600
    minutes = (total % 3600) // 60
    rest = total % 60
    mm = f"{minutes:02d}"
    ss = f"{rest:02d}"
    # 参考已发布评论格式：始终带小时位 0:03:55（1 小时以上则正常 H:MM:SS）
    start = f"{hours}:{mm}:{ss}"
    # 区间行源作者写了起止就都输出（0:12:01-0:16:36）
    if end_seconds is not None and end_seconds > seconds:
        e_h = end_seconds // 3600
        e_m = f"{(end_seconds % 3600) // 60:02d}"
        e_s = f"{end_seconds % 60:02d}"
        return f"{start}-{e_h}:{e_m}:{e_s}"
    return start


# Canonical review row, including an optional range; the original punctuation,
# timestamps, numbering, whitespace and all unrelated lines stay unchanged.
_REVIEW_ALIAS_TIMESTAMP = r"(?:\d+:[0-5]\d:[0-5]\d|[0-5]?\d:[0-5]\d)"
_REVIEW_ALIAS_ROW = re.compile(
    rf"(?m)^(?P<prefix>[ \t]*{_REVIEW_ALIAS_TIMESTAMP}"
    rf"(?:[ \t]*-[ \t]*{_REVIEW_ALIAS_TIMESTAMP})?[ \t]+"
    r"(?:\d{1,3}\.[ \t]+)?)"
    r"(?P<song>[^\r\n]+?)(?P<separator>[ \t]+-[ \t]+)"
    r"(?P<artist>[^\r\n]+?)(?P<suffix>[ \t]*\r?)$"
)


def normalize_approved_song_title_aliases(message: str) -> str:
    # Apply only exact R20 aliases to canonical reviewed timestamp rows.
    def replacement(match: re.Match) -> str:
        song = normalize_verified_song_title(match["song"], match["artist"])
        if song == match["song"]:
            return match[0]
        return match["prefix"] + song + match["separator"] + match["artist"] + match["suffix"]

    return _REVIEW_ALIAS_ROW.sub(replacement, message)


def format_song_items(items: list[ParsedSong], include_timestamps: bool = False) -> str:
    if not items:
        return ""
    width = 3 if len(items) >= 100 else 2
    # 稳定排序：有时间戳的按时间升序，无时间戳的保持原顺序
    ordered = sorted(
        enumerate(items),
        key=lambda pair: (
            pair[1].timestamp_seconds is None,
            pair[1].timestamp_seconds if pair[1].timestamp_seconds is not None else 0,
            pair[0],
        ),
    )
    ordered = [pair[1] for pair in ordered]
    force_hours = include_timestamps and any(
        it.timestamp_seconds is not None and it.timestamp_seconds >= 3600 for it in ordered
    )
    lines = []
    for idx, item in enumerate(ordered, 1):
        song = normalize_verified_song_title(item.song, item.artist)
        if item.artist:
            line = f"{str(idx).zfill(width)}. {song} - {item.artist}"
        else:
            line = f"{str(idx).zfill(width)}. {song}"
        if include_timestamps:
            ts = format_timestamp_for_output(
                item.timestamp_label, item.timestamp_seconds, force_hours, item.timestamp_end_seconds
            )
            if ts:
                line = f"{ts} {line}"
        lines.append(line)
    return "\n".join(lines)


_SOCIAL_HANDLE_ARTIST_RE = re.compile(r"^[@＠]\s*[A-Za-z0-9_.]{2,}$")


def _is_social_handle_artist(artist: Optional[str]) -> bool:
    """演出者时段表行尾的社交链接 (/ @handle) 不是歌手，不能计入歌手数。"""
    return bool(_SOCIAL_HANDLE_ARTIST_RE.match((artist or "").strip()))


def build_comment_songlist_ranked(comment_texts: list[str], description: str = "") -> list[list[ParsedSong]]:
    """多来源提取，按歌曲信号强度降序返回全部候选来源。

    排序依据：带歌手数 > 秒级时间戳数（H:MM:SS 两条时间轴特征）> 条数。
    活动接力时段表（18:00〜18:30　出场者）条数多但没有歌手、时间戳是钟点格式，
    信号最弱——之前按条数排它反而压过真歌单（BV1KUez6kEzN 事故）。
    """
    all_texts = [t for t in comment_texts if t and t.strip()] + ([description] if description and description.strip() else [])
    sources: list[list[ParsedSong]] = []
    for text in all_texts:
        songs = dedupe_song_items_by_timestamp_and_identity(extract_plain_songs_from_source_timeline(text))
        if songs:
            sources.append(songs)
    sources.sort(
        key=lambda songs: (
            sum(1 for s in songs if s.artist and not _is_social_handle_artist(s.artist)),
            sum(1 for s in songs if (s.timestamp_label or "").count(":") >= 2),
            len(songs),
        ),
        reverse=True,
    )
    # 同一歌单可能被 YouTube 评论长度限制拆成多条（BV1h6hn6sEMM 100曲分两条）：
    # 两段时间轴不重叠（无论先后顺序）时是互补关系，合并成完整歌单，
    # 不能当竞争版本二选一。合并后按时间升序排好。
    merged: list[list[ParsedSong]] = []
    for songs in sources:
        if merged:
            prev_ts = [s.timestamp_seconds for s in merged[-1] if s.timestamp_seconds is not None]
            cur_ts = [s.timestamp_seconds for s in songs if s.timestamp_seconds is not None]
            if prev_ts and cur_ts and (max(prev_ts) < min(cur_ts) or max(cur_ts) < min(prev_ts)):
                merged[-1] = sorted(
                    merged[-1] + songs, key=lambda s: s.timestamp_seconds or 0
                )
                continue
        merged.append(songs)
    return merged


def build_comment_songlist(comment_texts: list[str], description: str = "") -> list[ParsedSong]:
    """多来源提取 + 择优：返回最优来源的歌曲列表。

    与 song_serch_lyrics 的 _select_best_comment_songs 相同策略：
    无 EDL 时选「条数最多 + 带歌手最多」的来源。
    """
    ranked = build_comment_songlist_ranked(comment_texts, description)
    return ranked[0] if ranked else []
import unicodedata
