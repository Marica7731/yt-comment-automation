"""song_serch_lyrics 归档歌单导入：pending 候选缺少结构化来源时的补充检测层。

归档仓库（Marica7731/song_serch_lyrics，默认分支 song_serch_lyrics）按
`songlists/<日期范围>/*.md` 组织；合并文件内以「文件名：…[日期][yt_id]….md」分节，
每节带 主歌单 / 开始时间版索引 / 起止时间版索引 三个 text 代码块。

发布格式遵循 RULES.md 通用原则 #2：有起止时间戳输出 `开始-结束`，只有开始时间输出开始。
本模块不做猜测性补全；解析不出索引或行时返回 None / 跳过该行。
结构化 SETLIST 中没有歌手的编号歌曲仍是有效条目，按 R17 保留无歌手格式。
"""
from __future__ import annotations

import base64
import logging
import os
import re
import subprocess
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

logger = logging.getLogger("yt_comment_automation")

# WDC 上的 GitHub token 文件（项目 AGENTS.md 约定）；仅在 git fetch 时经环境变量注入，不落盘不进日志
DEFAULT_TOKEN_FILE = "/root/.secrets/github-token"
FETCH_TIMEOUT_SECONDS = 60.0

_RANGE_LINE_RE = re.compile(
    r"^(?P<start>\d{1,2}:\d{2}(?::\d{2})?)\s*[~～〜]\s*(?P<end>\d{1,2}:\d{2}(?::\d{2})?)\s+"
    r"(?P<num>\d{1,3})[.．]\s*(?P<title>.+?)\s*(?<![／/])[/／](?![/／])\s*(?P<artist>.+)$"
)
_START_LINE_RE = re.compile(
    r"^(?P<start>\d{1,2}:\d{2}(?::\d{2})?)\s+(?P<num>\d{1,3})[.．]\s*"
    r"(?P<title>.+?)\s*(?<![／/])[/／](?![/／])\s*(?P<artist>.+)$"
)
_RANGE_TITLE_ONLY_RE = re.compile(
    r"^(?P<start>\d{1,2}:\d{2}(?::\d{2})?)\s*[~～〜]\s*"
    r"(?P<end>\d{1,2}:\d{2}(?::\d{2})?)\s+(?P<num>\d{1,3})[.．]\s*"
    r"(?P<title>.+?)\s*$"
)
_START_TITLE_ONLY_RE = re.compile(
    r"^(?P<start>\d{1,2}:\d{2}(?::\d{2})?)\s+(?P<num>\d{1,3})[.．]\s*"
    r"(?P<title>.+?)\s*$"
)
# 顺序即优先级：起止时间版 > 开始时间版（RULES.md 通用原则 #2）
_INDEX_HEADINGS = ("起止时间版索引", "开始时间版索引")
_INDEX_PATTERNS = (_RANGE_LINE_RE, _START_LINE_RE, _RANGE_TITLE_ONLY_RE, _START_TITLE_ONLY_RE)

_refresh_attempted = False


@dataclass
class ArchiveDraft:
    source: str  # 审核队列 payload 的 source 字段，固定 song_serch_lyrics
    label: str  # 归档位置，如 songlists/2026-10-28至2026-10-29/歌单_xxx.md
    index_text: str  # 命中的原始索引行，随审核材料一并交给审核方
    messages: list[str]  # 发布格式草稿：单条多行消息，超长切分由发布层负责
    song_count: int  # 歌曲行数（≠ messages 条数）

    def review_addendum(self, prefix_empty: bool) -> str:
        header = f"[song_serch_lyrics 归档 {self.label}]\n{self.index_text}"
        if prefix_empty:
            return header
        return "\n\n---\n\n" + header


def refresh(root: str | Path, timeout: float = FETCH_TIMEOUT_SECONDS) -> bool:
    """有界 git fetch 更新本地归档克隆；工作树不干净时一律不动。

    归档克隆是只读镜像（reset --hard 到 FETCH_HEAD 即更新）；
    若把 SONG_SERCH_LYRICS_ROOT 指到有本地改动的克隆，这里会拒绝刷新以保护现场。
    """
    root_path = Path(root)
    if not (root_path / ".git").is_dir():
        return False
    try:
        dirty = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=root_path,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=True,
        )
        if dirty.stdout.strip():
            logger.warning("song_serch_lyrics 克隆有本地改动，跳过归档刷新: %s", root_path)
            return False
        branch = subprocess.run(
            ["git", "symbolic-ref", "--short", "HEAD"],
            cwd=root_path,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        ).stdout.strip()
        env = dict(os.environ)
        token_file = Path(os.environ.get("SONG_SERCH_LYRICS_TOKEN_FILE", DEFAULT_TOKEN_FILE))
        if token_file.is_file():
            token = token_file.read_text(encoding="utf-8").strip()
            if token:
                # github.com 的 git 端点只认 Basic（Bearer 仅 REST API 可用，实测 401）
                basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
                env["GIT_CONFIG_COUNT"] = "1"
                env["GIT_CONFIG_KEY_0"] = "http.extraHeader"
                env["GIT_CONFIG_VALUE_0"] = f"Authorization: Basic {basic}"
        subprocess.run(
            ["git", "fetch", "--depth", "1", "origin", branch or "HEAD"],
            cwd=root_path,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=True,
            env=env,
        )
        subprocess.run(
            ["git", "reset", "--hard", "FETCH_HEAD"],
            cwd=root_path,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=True,
        )
        archive_sections.cache_clear()
        auto_available_ids.cache_clear()
        return True
    except (OSError, subprocess.SubprocessError) as err:
        logger.warning("song_serch_lyrics 归档刷新失败（沿用本地现有数据）: %s", err)
        return False


def ensure_fresh(root: str | Path) -> bool:
    """每个管线进程只在首次命中归档检测时刷新一次，避免逐视频重复 fetch。"""
    global _refresh_attempted
    if _refresh_attempted:
        return False
    _refresh_attempted = True
    archive_sections.cache_clear()
    auto_available_ids.cache_clear()
    return refresh(root)


def reset_refresh_state_for_tests() -> None:
    global _refresh_attempted
    _refresh_attempted = False
    auto_available_ids.cache_clear()
    archive_sections.cache_clear()


def _split_sections(lines: list[str]) -> list[list[str]]:
    sections: list[list[str]] = []
    current: list[str] = []
    for line in lines:
        if line.startswith("文件名："):
            if current:
                sections.append(current)
            current = [line]
        elif current:
            current.append(line)
    if current:
        sections.append(current)
    return sections


def find_section(root: str | Path, yt_id: str) -> tuple[str, list[str]] | None:
    """按 [yt_id] 定位小节；目录与文件按名称倒序扫描（新日期范围优先）。"""
    yt = (yt_id or "").strip()
    if not yt:
        return None
    marker = f"[{yt}]"
    songlists = Path(root) / "songlists"
    if not songlists.is_dir():
        return None
    for md in sorted(songlists.glob("*/*.md"), reverse=True):
        try:
            lines = md.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        label = f"songlists/{md.parent.name}/{md.name}"
        for section in _split_sections(lines):
            if any(marker in line for line in section[:10]):
                return label, section
    return None


def _heading_block(section: list[str], heading: str) -> list[str]:
    for idx, line in enumerate(section):
        if line.strip().startswith("#") and heading in line:
            block: list[str] = []
            in_block = False
            for tail in section[idx + 1:]:
                stripped = tail.strip()
                if stripped.startswith("```"):
                    if in_block:
                        return block
                    in_block = True
                    continue
                if in_block:
                    block.append(tail)
            return block
    return []


def _clock_seconds(value: str) -> int:
    parts = [int(x) for x in value.split(":")]
    if any(x >= 60 for x in parts[1:]):
        raise ValueError("invalid clock")
    return sum(v * 60 ** (len(parts) - i - 1) for i, v in enumerate(parts))

def _numbered_index(section: list[str], heading: str):
    occurrences: dict[int, int] = {}
    rows = {}
    for line in _heading_block(section, heading):
        match = next((m for pattern in _INDEX_PATTERNS if (m := pattern.fullmatch(line.strip()))), None)
        if match is None:
            continue
        number = int(match["num"])
        occurrence = occurrences.get(number, 0)
        occurrences[number] = occurrence + 1
        rows[(number, occurrence)] = (line, match)
    return rows

def _metadata_key(value: str) -> str:
    # Harmless width and whitespace differences are not a song/artist conflict.
    # Preserve punctuation, case and meaningful characters; no fuzzy aliases.
    return " ".join(unicodedata.normalize("NFKC", value).split())

def paired_index_conflict(section: list[str]) -> str | None:
    """Validate the same ordinal/occurrence in both blocks before preferring ranges."""
    start_by_key = _numbered_index(section, _INDEX_HEADINGS[1])
    range_by_key = _numbered_index(section, _INDEX_HEADINGS[0])
    for key in sorted(start_by_key.keys() & range_by_key.keys()):
        start = start_by_key[key][1]
        span = range_by_key[key][1]
        try:
            if _clock_seconds(start["start"]) != _clock_seconds(span["start"]):
                return "index_pair_conflict"
        except ValueError:
            return "invalid_clock"
        if _metadata_key(start["title"]) != _metadata_key(span["title"]):
            return "index_pair_conflict"
        start_artist = _metadata_key(start.groupdict().get("artist") or "")
        span_artist = _metadata_key(span.groupdict().get("artist") or "")
        if start_artist and span_artist and start_artist != span_artist:
            return "index_pair_conflict"
    return None


def extract_index(section: list[str]) -> tuple[str, list[str]] | None:
    """Prefer ranges only when counterpart rows agree; fill absent rows from starts."""
    if paired_index_conflict(section):
        return None
    start_by_key = _numbered_index(section, _INDEX_HEADINGS[1])
    range_by_key = _numbered_index(section, _INDEX_HEADINGS[0])
    if range_by_key:
        order = sorted(start_by_key.keys() | range_by_key.keys())
        return "range", [
            (range_by_key[key] if key in range_by_key else start_by_key[key])[0]
            for key in order
        ]
    if start_by_key:
        return "start", [row[0] for row in start_by_key.values()]
    return None


def index_fingerprint_text(section: list[str]) -> str | None:
    """Keep valid legacy fingerprints; track both index blocks on pair conflicts."""
    error = paired_index_conflict(section)
    if error:
        return "\n".join(
            ["paired-index-hold:" + error]
            + [part for heading in _INDEX_HEADINGS
               for part in [heading, *_heading_block(section, heading)]]
        )
    idx = extract_index(section)
    return "\n".join(idx[1]) if idx else None


def build_messages(index_lines: list[str]) -> list[str]:
    out: list[str] = []
    for line in index_lines:
        text = line.strip()
        if not text:
            continue
        m = _RANGE_LINE_RE.match(text)
        if m:
            out.append(f"{m['start']}-{m['end']} {m['num']}. {m['title']} - {m['artist']}")
            continue
        m = _START_LINE_RE.match(text)
        if m:
            out.append(f"{m['start']} {m['num']}. {m['title']} - {m['artist']}")
            continue
        m = _RANGE_TITLE_ONLY_RE.match(text)
        if m:
            out.append(f"{m['start']}-{m['end']} {m['num']}. {m['title'].strip()}")
            continue
        m = _START_TITLE_ONLY_RE.match(text)
        if m:
            out.append(f"{m['start']} {m['num']}. {m['title'].strip()}")
    return out


def import_draft(root: str | Path, yt_id: str) -> ArchiveDraft | None:
    found = find_section(root, yt_id)
    if not found:
        return None
    label, section = found
    index = extract_index(section)
    if not index:
        return None
    messages = build_messages(index[1])
    if not messages:
        return None
    return ArchiveDraft(
        source="song_serch_lyrics",
        label=label,
        index_text="\n".join(index[1]),
        messages=["\n".join(messages)],
        song_count=len(messages),
    )


@lru_cache(maxsize=2)
def archive_sections(root: str | Path):
    """Per process / refresh exact header index; return unreadable-file count too."""
    by_id = {}
    errors = 0
    for md in sorted((Path(root) / "songlists").glob("*/*.md"), reverse=True):
        try:
            sections = _split_sections(md.read_text(encoding="utf-8").splitlines())
        except (OSError, UnicodeError):
            errors += 1
            continue
        label = f"songlists/{md.parent.name}/{md.name}"
        for section in sections:
            if section and section[0].startswith("文件名："):
                for yt in set(re.findall(r"\[([A-Za-z0-9_-]{11})\]", section[0])):
                    by_id.setdefault(yt, []).append((label, section))
    return by_id, errors


def auto_draft_diagnostic(root: str | Path, yt_id: str, duration: int) -> tuple[ArchiveDraft | None, str]:
    """Strict exact archive path with classified non-content diagnostic reasons."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", yt_id):
        return None, "invalid_yt_id"
    if duration <= 0:
        return None, "duration_missing"
    index, errors = archive_sections(root)
    if errors:
        return None, "archive_unreadable"
    matches = index.get(yt_id, [])
    if not matches:
        return None, "no_archive"
    patterns = _INDEX_PATTERNS
    candidates = []
    for label, section in matches:
        for heading in _INDEX_HEADINGS:
            for raw in _heading_block(section, heading):
                if raw.strip() and not any(p.fullmatch(raw.strip()) for p in patterns):
                    return None, "invalid_line"
        pair_error = paired_index_conflict(section)
        if pair_error:
            return None, pair_error
        idx = extract_index(section)
        if not idx:
            return None, "missing_index"
        last = -1
        seen = set()
        try:
            for pos, line in enumerate(idx[1]):
                m = next(p.fullmatch(line.strip()) for p in patterns if p.fullmatch(line.strip()))
                n = int(m["num"])
                start = _clock_seconds(m["start"])
                end = _clock_seconds(m["end"]) if "end" in m.groupdict() else None
                if n in seen or n != len(seen)+1:
                    return None, "sequence_invalid"
                if start < last:
                    return None, "start_not_monotonic"
                if start >= duration:
                    return None, "duration_exceeded"
                if end is not None and not start < end:
                    return None, "nonpositive_range"
                if end is not None and end > duration:
                    # Do not silently publish an impossible endpoint; near-tail drift is distinguishable.
                    return None, "duration_exceeded_near_tail" if pos == len(idx[1])-1 and end <= duration+5 else "duration_exceeded"
                if m["title"].strip() in {"未确定", "未確定", "不明", "unknown", "UNKNOWN"}:
                    return None, "unresolved_title"
                seen.add(n)
                last = start
        except (ValueError, StopIteration):
            return None, "invalid_clock"
        messages = build_messages(idx[1])
        if not messages or len(messages) != len(idx[1]):
            return None, "message_count_mismatch"
        candidates.append(ArchiveDraft("song_serch_lyrics", label, "\n".join(idx[1]), ["\n".join(messages)], len(messages)))
    if any(x.messages != candidates[0].messages for x in candidates[1:]):
        return None, "duplicate_conflict"
    return candidates[0], "ok"


def auto_draft(root: str | Path, yt_id: str, duration: int) -> ArchiveDraft | None:
    """Compatibility interface for callers needing only the exact draft."""
    return auto_draft_diagnostic(root, yt_id, duration)[0]


@lru_cache(maxsize=2)
def auto_available_ids(root: str | Path) -> set[str]:
    return set(archive_sections(root)[0])
