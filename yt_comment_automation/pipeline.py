"""管道编排：合集检测 → 评论抓取 → 本地规则清洗 → Codex 审核队列。

运行策略：
1. 抓取合集全部视频（view API，无 cookie）
2. 对比上次快照，检测新增视频（增量模式）或全量扫描
3. 对每个候选视频：
   a. 检查本账号是否已发布时间戳歌轴评论 → 已发布跳过
   b. 从 B 站简介第一行取 YouTube 链接（与 part 字段互相校验）
   c. 抓取 YouTube 评论 + 简介原始 JSON
   d. 本地规则生成草稿或收集原始时间戳来源
   e. 写入 Codex 审核队列（发布动作只在审核后由 review_cli 执行）
4. 保存合集快照与处理记录（幂等，可重跑）
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import logging
import os
import re
import shutil
from . import review
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from . import (
    bili_comment,
    clean,
    collections,
    config,
    notify,
    songlist_archive,
    youtube_cache_sync,
    yt_fetch,
)

logger = logging.getLogger("yt_comment_automation")

# 质量升级阈值：已发歌单首数 + 该阈值以上，YouTube 出现更全歌单时才升级（避免 1→2 首抖动刷屏）
UPGRADE_THRESHOLD = 3
# 升级复查 TTL（秒）：超过一周的老投稿降频为 2 小时抓一次（避免无限期高频重抓）
UPGRADE_CHECK_TTL = 7200
# 新投稿认定窗口（天）：B站发布时间在该窗口内的升级复查保持每轮 force 重抓
UPGRADE_FRESH_DAYS = 7
# Codex pending 候选按用户要求降频：同一视频至少间隔 12 小时再查评论区
PENDING_RECHECK_HOURS = 12

# 本地规则结果可信的下限：低于此数量时仍保留原始来源交 Codex 审核
MIN_CONFIDENT_SONGS = 5

# 本次运行已发过 YouTube 抓取失败通知的 bvid（多目标失败时只提醒一次，避免刷屏）
_yt_fetch_failure_notified: set[str] = set()


@dataclass
class VideoResult:
    bvid: str
    yt_id: str
    title: str
    part_date: str
    collection: str
    status: str = ""  # posted / skipped_throttled / skipped_no_songs / skipped_action_fetch_failed / raw_fetch_invalid / error_cache_miss / error / needs_codex_review
    # / preserved_review_state when an existing manual/terminal review state wins
    song_count: int = 0
    source: str = ""  # local / codex_review
    message: str = ""
    error: str = ""
    detail: str = ""
    desc_profile: str = ""  # 简介提取的「主播 + 原标题」，随成功通知发送
    source_lines: str = ""  # 原始抓取来源中全部含时间戳的行（未过滤），随成功通知发送用于对比


@dataclass
class RunRecord:
    run_at: str
    total: int
    results: list[dict] = field(default_factory=list)


def load_processed(data_dir: Path) -> set[str]:
    """已处理（成功发布）的 bvid 集合。"""
    path = data_dir / "processed.json"
    if not path.is_file():
        return set()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return set(payload.get("posted", []))
    except (json.JSONDecodeError, OSError):
        return set()


@contextlib.contextmanager
def _processed_write_lock(data_dir: Path):
    """跨进程独占锁：串行化 processed.json 的所有改写，避免并发 apply/cycle 丢更新。"""
    data_dir.mkdir(parents=True, exist_ok=True)
    lock_path = data_dir / ".processed.lock"
    fh = open(lock_path, "w")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        finally:
            fh.close()


def _atomic_write_json(path: Path, payload: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def save_processed(
    data_dir: Path, posted: set[str], recheck: set[str] | None = None
) -> None:
    """Persist the posted ledger.

    Read-modify-write under an exclusive lock so a concurrent ``review_cli apply``
    write cannot be lost. A recheck bvid is only dropped from the ledger when THIS
    cycle is actually re-posting it (``recheck & posted``): a ``pending`` bvid that
    Codex just published via ``apply`` is never in ``posted``, so it is preserved
    instead of being stripped merely because the cycle snapshotted it as pending
    before the publish. This keeps the dedup guard intact for exactly the videos
    being actively published.
    """
    path = data_dir / "processed.json"
    with _processed_write_lock(data_dir):
        existing = load_processed(data_dir)
        if recheck:
            existing -= set(recheck) & set(posted)
        merged = existing | set(posted)
        payload = {
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "posted": sorted(merged),
        }
        _atomic_write_json(path, payload)


def _remove_content_caches(results: list[VideoResult], cache_dir: Path, dry_run: bool) -> None:
    """清空全部原始内容缓存与抓取账本；结果参数保留用于调用点审计。"""
    del results
    if dry_run:
        return

    for cache_path in cache_dir.glob("*.info.json"):
        try:
            cache_path.unlink()
        except OSError as del_err:
            logger.warning("[%s] 删除原始内容缓存失败（忽略）: %s", cache_path, del_err)

    history_root = cache_dir / "history"
    if history_root.is_dir():
        shutil.rmtree(history_root, ignore_errors=True)

    for ledger_name in (
        "fetch_times.json",
        "yt_comment_ids.json",
        "action_pending_ids.json",
    ):
        ledger_path = cache_dir / ledger_name
        if ledger_path.is_file():
            try:
                ledger_path.unlink()
            except OSError as ledger_err:
                logger.warning("[%s] 删除抓取账本失败（忽略）: %s", ledger_name, ledger_err)


def _fetch_bili_video_info(bvid: str, cookie_map: dict[str, str] | None = None) -> tuple[str, str, list[dict]]:
    """一次 view API 调用返回 (简介首行 YouTube ID, 完整简介, 分P列表)。

    分P列表元素形如 {"page": 1, "part": "P001", "duration": 35995}；
    单P视频也返回 1 个元素。请求失败时 pages 为空列表。
    """
    try:
        cookies = cookie_map if cookie_map is not None else bili_comment.load_cookie_map()
        aid = bili_comment.get_aid(bvid, cookies)
    except Exception:  # noqa: BLE001
        return "", "", []
    url = f"https://api.bilibili.com/x/web-interface/view?aid={aid}"
    data = bili_comment._request_json(url, cookies, "https://www.bilibili.com/")  # noqa: SLF001
    d = data.get("data") or {}
    desc = d.get("desc") or ""
    pages = [
        {"page": p.get("page"), "part": p.get("part"), "duration": p.get("duration")}
        for p in (d.get("pages") or [])
        if isinstance(p, dict)
    ]
    return yt_fetch.extract_description_first_line_youtube_url(desc), desc, pages


def _fetch_youtube_id_for_bvid(bvid: str) -> str:
    """从 B 站简介第一行取 YouTube 链接 ID（兼容旧调用）。"""
    yt_id, _, _ = _fetch_bili_video_info(bvid)
    return yt_id


def split_items_by_pages(items: list, durations: list[int]) -> list[list]:
    """按分P时长把歌单切到各P。返回每个P的条目列表，时间戳已重算为P内相对时间。

    时间计算方法：P_k 覆盖 YouTube 时间 [前 k-1 个P时长之和, 前 k 个P时长之和)。
    P_k 内显示时间 = 原时间戳 - 前面所有P的时长之和。
    例：P1=35995s 时，YouTube 4:20:00 → P1 原样；10:14:06 → P2 的 0:14:11。
    同一P的有效结束时间也重算，结束恰在P边界时保留；跨P仅显示起点，
    原始全局区间仍在审核来源 source_text/source_lines，另外记录日志，不编造分段结束点。
    超出总时长的条目归入最后一个P（时间戳可能仍超长，调用方可再校验）。
    """
    from .clean import ParsedSong

    if not durations:
        durations = [0]
    bounds = [0]
    for d in durations:
        bounds.append(bounds[-1] + max(0, int(d or 0)))
    pages: list[list] = [[] for _ in durations]
    for it in items:
        ts = it.timestamp_seconds
        if ts is None:
            continue
        if ts < bounds[-1]:
            # 找 ts 所属P：bounds = [0, d1, d1+d2, ...]；ts==边界值归下一个P
            idx = 0
            for k in range(len(durations)):
                if bounds[k] <= ts < bounds[k + 1]:
                    idx = k
                    break
        else:
            idx = len(durations) - 1
        offset = bounds[idx]
        end = it.timestamp_end_seconds
        local_end = None
        if end is not None and end > ts:
            if end <= bounds[idx + 1]:
                local_end = end - offset
            else:
                logger.warning("P%d global range %d-%d exceeds page end %d; "
                               "draft start-only, original range retained in review source",
                               idx + 1, ts, end, bounds[idx + 1])
        pages[idx].append(ParsedSong(it.song, it.artist, "", ts - offset, local_end))
    return pages


def _extract_yt_id_from_part(part: str) -> str:
    m = re.match(r"^\[(\d{4}-\d{2}-\d{2})\]\[([\w-]{11})\](.*)$", part or "")
    return m.group(2) if m else ""


# 非歌曲时间戳标记词（带时间戳但内容不是歌：开始/MC/章节/杂谈/告知/截图等）
_NON_SONG_TS_MARKERS = re.compile(
    r"(?:開始|开始|start|スタート|終了|end|opening|open|closing|close|mc|雑談|talk|感想|告知|お知らせ|"
    r"チャプター|chapter|セトリ|setlist|タイムスタンプ|timestamp|スクショ|挨拶|自己紹介|コメント|"
    r"おつ|お疲れ|ありがとう|宣伝|休憩|トイレ|お水|スパチャ読み|リクエスト募集|助かる|てぇてぇ|"
    r"声入り|開始前|準備|待機|待機所|文房具|マウント|ご飯|お風呂|お風呂|おかえり|ただいま|"
    r"配信開始|配信終了|終了予定|挨拶タイム|ダジャレ|冗談|雑談タイム|本編開始|"
    r"うんぽこ|ぽこ|ぷんぷん|ぱふぱふ|ららら|るるる|うぅ|あぁ|いぇい|おー|えー|うー)",
    re.IGNORECASE,
)

# 歌名/歌手分隔特征（时间戳行里出现这些才算"歌曲行"）
_SONG_LINE_SEPARATORS = re.compile(r"[\/／|｜￤∣丨┊＠@]|\s-\s|\s–\s|\s-\s")

# 感想句特征词：时间戳行去掉时间戳后若含这些 → 是感想不是歌名。
# 只作用于"无歌手分隔符"的行（有 歌名/歌手 分隔的一定是歌名，感想不会这么写）。
_FEELING_MARKS = re.compile(
    r"(www+|w{2,}|[！!]{2,}|好き|すごい|凄い|やば|面白|笑|楽し|最高|ここ|めっ+ちゃ|"
    r"ありがとう|おつ|良い[ー~～]?$|いい[ー~～]?$)",
    re.IGNORECASE,
)


# 感谢/观后感开头的评论必须有至少两行明确的“歌名 / 歌手”结构，
# 否则时间点只能是直播片段、台词或反应，不能当歌单。
_CONVERSATIONAL_OPENER = re.compile(
    r"(?:おつかささまでした|お疲れ様でした|配信ありがとうございました|"
    r"ありがとうございました|おつイズ|おつにじゅ|コラボ配信おつ)",
    re.IGNORECASE,
)

_TIMESTAMP_REACTION_MARKERS = re.compile(
    r"(?:ここ好き|ここの私|のところ|達成の瞬間|日付が変わる瞬間|話題|黙れる|かわいい|"
    r"いけいけ|沼ってけよ|大好きっすよ|合いの手|めっちゃ良かった|面白すぎ|"
    r"唐突の|通り過ぎた|早口すぎ|おもろい|ごめんね|歌詞とリンク|好き集)",
    re.IGNORECASE,
)

# 活动/日程行里的时间是开演/售票时间，不是歌单时间轴：命中日期、场次
# 星期或会场/票务标记的整行一律跳过，避免把演出日程当 SETLIST。
_SCHEDULE_LINE_MARKERS = re.compile(
    r"(?:\d{1,2}\s*月\s*\d{1,2}\s*日|[（(]\s*[月火水木金土日]\s*[)）]|"
    r"[📅🗓📍🎫]|開催|公演|開場|開演|会場|チケット|販売中|発売中)",
    re.IGNORECASE,
)



def _looks_like_song_line_rest(rest: str) -> bool:
    """时间戳行去掉时间戳后的内容，判断是否像歌名（歌曲行）。

    规则（只拦"感想句"，不误伤真歌名）：
    - 有 歌名/歌手 分隔符（/、-、|、＠）→ 一定是歌名（感想不会写"歌名/歌手"）
    - 无分隔符：含感想词（www/！！！/好き/めっちゃ 等）→ 感想
    - 无分隔符长句（>20 字符且 ≥2 个 の）→ 感想（如"の「すずめ」のところの..."）
    - 其余短文本 → 歌名（无歌手歌名，如"すずめ"、"ライラック"）
    """
    if not rest:
        return False
    if _SONG_LINE_SEPARATORS.search(rest):
        return True
    if _FEELING_MARKS.search(rest):
        return False
    if len(rest) > 20 and rest.count("の") >= 2:
        return False
    return True


# 同一视频重抓间隔控制（按"两次抓取的间隔"，不是轮次间隔——YouTube 风控
# 看的是同一视频被反复请求的频率）：
NEW_VIDEO_DAYS = 2  # B站投稿 ≤2 天 = 新视频，保持每轮抓（歌单常延迟出现）
OLD_VIDEO_REFETCH_HOURS = 12  # 老视频同一视频至少间隔 12 小时才再抓


def _last_fetch_age(cache_dir, yt_id: str) -> float:
    """距上次真实抓取的秒数：优先查抓取时间账本（无歌单的抓取不落主缓存，
    mtime 永远缺失，靠账本才能算出间隔）；无账本记录时回退主缓存 mtime；
    都没有 = 从没抓过 = inf。"""
    ledger = Path(cache_dir) / "fetch_times.json"
    try:
        ts = json.loads(ledger.read_text(encoding="utf-8")).get(yt_id)
        if ts:
            return time.time() - float(ts)
    except (OSError, ValueError):
        pass
    f = Path(cache_dir) / f"{yt_id}.info.json"
    if f.is_file():
        return time.time() - f.stat().st_mtime
    return float("inf")


def _is_new_video(part_date: str) -> bool:
    """投稿日期是否落在「新视频」窗口内（B站投稿 <=2 天）。

    新视频必须每轮重抓：歌单常常延迟出现，若被 pending 审核队列的
    12 小时节流压住，会在 setlist 刚贴出时整轮错过。
    """
    if not part_date:
        return False
    try:
        import datetime as _dt

        return (_dt.date.today() - _dt.date.fromisoformat(part_date)).days <= NEW_VIDEO_DAYS
    except ValueError:
        return False


def _refetch_gate(cache_dir, yt_id: str, part_date: str) -> tuple[float, float]:
    """返回 (该视频要求的最小重抓间隔秒数, 距上次抓取的秒数)。

    新视频 → (0, 0) 不设限；老视频 → 12 小时。没抓过 → age=inf 必抓。
    """
    if _is_new_video(part_date):
        return 0.0, 0.0
    return OLD_VIDEO_REFETCH_HOURS * 3600.0, _last_fetch_age(cache_dir, yt_id)


def load_upgrade_targets(data_dir: Path) -> dict[str, Any]:
    """返回 {yt_id: {bvid, ...}}，需要升级复查的视频台账。

    已发布视频被 youtube_targets 排除在 Action 目标之外，而 WDC 是
    cache_only、force 无效，若不单独记账，upgrade 只能读到永不刷新的缓存。
    """
    path = Path(data_dir) / "upgrade_targets.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def forget_upgrade_target(data_dir: Path, yt_id: str) -> None:
    """歌单已补足、不再需要升级复查时，把该 yt_id 从 Action 台账摘除。"""
    payload = load_upgrade_targets(data_dir)
    if yt_id not in payload:
        return
    payload.pop(yt_id, None)
    Path(data_dir).joinpath("upgrade_targets.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def record_upgrade_target(data_dir: Path, bvid: str, yt_id: str) -> None:
    """把升级复查候选记入台账，交由 GitHub Action 供给新鲜缓存。"""
    if not yt_id:
        return
    payload = load_upgrade_targets(data_dir)
    payload[yt_id] = {"bvid": bvid, "detected_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    path = Path(data_dir) / "upgrade_targets.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _pending_review_status(bvid: str, data_dir: Path) -> str:
    try:
        return str(review.load_comment(bvid, data_dir=data_dir).get("status") or "")
    except (FileNotFoundError, OSError, ValueError):
        return ""


def is_junk_song_title(song: str, artist: str = "") -> bool:
    """是否脏歌名：直播拟声、碎片和无歌手环节标记。"""
    s = (song or "").strip()
    if not s:
        return True
    # 混合大小写 StaRt 是明确歌名写法，不按普通 start 环节词拦截。
    if s.casefold() == "start" and any(ch.islower() for ch in s) and any(ch.isupper() for ch in s):
        return False
    if len(s) > 40:
        return True
    if re.fullmatch(
        r"(?:sssstart|start|スタート|開始|終了|end|mc|雑談|告知|声入り|ｃパート|cパート)",
        s,
        re.IGNORECASE,
    ):
        if artist and not clean.is_non_song_section_marker(artist):
            return False
        return True
    base = re.sub(r"[ﾞﾟ]", "", s)
    if re.fullmatch(r"[ｦ-ﾟ]+", s) and len(base) <= 2:
        return True
    if re.fullmatch(r"[ぁ-んァ-ヶ]{1}", s):
        return True
    return False


def filter_song_candidates(
    items: list[clean.ParsedSong], require_artist: bool = False
) -> list[clean.ParsedSong]:
    """过滤缺时间戳、缺歌手和已确认的拟声/环节脏歌名。"""
    return [
        item
        for item in items
        if item.timestamp_seconds is not None
        and (item.artist or not require_artist)
        and not is_junk_song_title(item.song, item.artist)
    ]


def _exclude_verified_luci_terminal_signoff(text: str, desc_profile: str) -> str:
    """Remove only the independently repeated, channel-bound terminal farewell.

    Keep the raw review evidence untouched. Never use a global title blacklist:
    a credited or interior occurrence, or another channel, remains a candidate.
    """
    if not any(re.fullmatch(r"主播(?:/稿件上传者)?[：:]\s*あかつき\s*るき\s*/\s*Akatsuki\s*Luci@akatsukiluci", line.strip(), re.I)
               for line in (desc_profile or "").splitlines()):
        return text
    lines = (text or "").splitlines(keepends=True)
    nonempty = [i for i, line in enumerate(lines) if line.strip()]
    if not nonempty:
        return text
    clock = r"(?:\d{1,2}:)?\d{1,2}:[0-5]\d"
    signoff = re.compile(r"^" + clock + r"\s+(?:ヴァイ|メリクリスヴァイ)$")
    holiday = re.compile(r"^" + clock + r"\s+良いお年を～ﾖｲｵﾄｼｦ～ﾖｲｵﾄｼｦ～\.\.\.$")
    drop = [nonempty[-1]]
    if holiday.fullmatch(lines[drop[0]].strip()) and len(nonempty) >= 2:
        drop.insert(0, nonempty[-2])
    if not signoff.fullmatch(lines[drop[0]].strip()):
        return text
    # This must follow at least two explicit, credited song rows in this very
    # comment. Bare titles elsewhere and partial/unrelated comments stay intact.
    credited = re.compile(r"^" + clock + r"\s+\S.*?\s*[/／]\s*\S")
    if sum(bool(credited.match(line.strip())) for line in lines[:drop[0]]) < 2:
        return text
    return "".join(line for i, line in enumerate(lines) if i not in drop)


def _is_songlist_comment(text: str) -> bool:
    """判定评论是否为结构化歌单；感谢语、反应和直播片段一律排除。"""
    ts_re = re.compile(r"(?:^|[^\d:])(\d{1,2}:\d{2}(?::\d{2})?)(?!\d)")
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    if len(lines) < 2:
        return False

    song_ts_lines = 0
    strong_song_ts_lines = 0
    for idx, line in enumerate(lines):
        if not ts_re.search(line):
            continue
        if _SCHEDULE_LINE_MARKERS.search(line):
            continue
        rest = ts_re.sub("", line).strip()
        if not rest:
            if idx + 1 >= len(lines):
                continue
            rest = lines[idx + 1].strip()
            if ts_re.search(rest):
                continue
        if _NON_SONG_TS_MARKERS.search(rest):
            continue
        if _TIMESTAMP_REACTION_MARKERS.search(rest):
            continue
        if not _looks_like_song_line_rest(rest):
            continue
        song_ts_lines += 1
        if _SONG_LINE_SEPARATORS.search(rest) or re.match(r"^\d{1,3}\s*[.．:：]", rest):
            strong_song_ts_lines += 1

    if any(_CONVERSATIONAL_OPENER.search(line) for line in lines[:3]):
        return strong_song_ts_lines >= 2
    return song_ts_lines >= 2


def _count_own_songlist_lines(message: str) -> int:
    """数本账号已发评论的歌单首数。

    我们发布的格式每行一首：`时间戳 NN. 歌名 - 歌手`（编号 NN. 紧跟时间戳）。
    统计带「时间戳 + 编号 + 点」的行数即为首数。
    """
    if not message:
        return 0
    ts_idx_re = re.compile(r"\d{1,2}:\d{2}(?::\d{2})?\s+\d{2,3}\.")
    count = 0
    for line in message.splitlines():
        if ts_idx_re.search(line.strip()):
            count += 1
    return count


def raw_has_timestamp_songlist(raw: dict) -> bool:
    """抓取到的原始 JSON 里，评论区是否已有结构化歌单评论。

    用途：决定是否信任缓存。缓存里有歌单 → 直接用；没歌单 → 每次 cron 重新抓
    YouTube（直到评论区出现歌单为止）。
    """
    for c in raw.get("comments", []) or []:
        text = c.get("text", "") if isinstance(c, dict) else str(c)
        if _is_songlist_comment(text):
            return True
    return False


def _queue_codex_review(
    result: VideoResult,
    messages: list[str],
    items: list,
    source_text: str,
    source: str,
    upgrade_mode: bool,
    existing_rpid: str,
    data_dir: Path,
    song_count: Optional[int] = None,
) -> VideoResult:
    count = len(items) if song_count is None else song_count
    payload = {
        "bvid": result.bvid,
        "yt_id": result.yt_id,
        "title": result.title,
        "part_date": result.part_date,
        "collection": result.collection,
        "desc_profile": result.desc_profile,
        "source_lines": result.source_lines,
        "source_text": source_text,
        "draft_messages": messages,
        "draft_song_count": count,
        "source": source or "local",
        "upgrade_mode": upgrade_mode,
        "existing_rpid": existing_rpid,
        "song_count": count,
    }
    path = review.queue_comment(payload, data_dir)
    try:
        saved_status = str(review.load_comment(result.bvid, data_dir).get("status") or "")
    except FileNotFoundError:
        saved_status = ""
    if saved_status in review.NON_REQUEUE_STATUSES:
        result.status = "preserved_review_state"
        result.detail = f"保留审核状态 {saved_status}，未重新入队: {path.name}"
        logger.info("[%s] %s", result.bvid, result.detail)
        return result
    result.status = "needs_codex_review"
    result.source = source or "codex_review"
    result.song_count = count
    result.message = "\n---\n".join(messages)
    result.detail = f"已写入 Codex 审核队列: {path.name}"
    logger.info("[%s] %s", result.bvid, result.detail)
    return result


def _archive_draft_or_none(yt_id: str) -> Optional[songlist_archive.ArchiveDraft]:
    """song_serch_lyrics 归档检测：仅当配置了归档根目录时生效，任何失败不阻塞主管线。"""
    root = config.song_serch_lyrics_root()
    if not root:
        return None
    try:
        songlist_archive.ensure_fresh(root)
        return songlist_archive.import_draft(root, yt_id)
    except Exception as err:  # noqa: BLE001
        logger.warning("[%s] song_serch_lyrics 归档检测失败: %s", yt_id, err)
        return None


def _auto_publish_archive(result, archive, cookies, pages, data_dir):
    """User-approved deterministic archive lane; no AI; never upgrade/repost."""
    try:
        prior = review.load_comment(result.bvid, data_dir)
    except FileNotFoundError:
        prior = {}
    if prior.get("status") in review.NON_REQUEUE_STATUSES or prior.get("existing_rpid") or prior.get("upgrade_mode") or prior.get("rpids"):
        result.status = "preserved_review_state"
        result.detail = "archive auto: existing state preserved"
        return result
    try:
        owner = config.owner_mid()
        if str(cookies.get("DedeUserID", "")) != owner or bili_comment.get_video_owner_mid(result.bvid, cookies) != owner:
            raise RuntimeError("owner binding failed")
        comments = bili_comment.list_comments(result.bvid, cookies)
        if len(comments) >= 60 or any(c.mid == owner for c in comments):
            raise RuntimeError("existing or incomplete own-comment check")
        messages = review._group_messages_by_pages(archive.messages, pages)
        queued = _queue_codex_review(result, messages, [], archive.review_addendum(prefix_empty=True),
                                     archive.source, False, "", data_dir, song_count=archive.song_count)
        if queued.status != "needs_codex_review":
            return queued
        saved = review.load_comment(result.bvid, data_dir)
        if saved.get("status") != "pending" or saved.get("source") != archive.source or saved.get("yt_id") != result.yt_id or saved.get("draft_messages") != messages:
            raise RuntimeError("archive queue changed")
        review.approve_comment(result.bvid, messages, data_dir=data_dir, reviewer="archive-auto",
                               note="Owner 2026-12-25: exact archive automatic publication; no AI; range index preferred.", normalize_aliases=False)
        applied = review.apply_comment(result.bvid, data_dir=data_dir)
        result.status = "archive_auto_applied" if applied.get("status") == "applied" and (applied.get("verification") or {}).get("ok") is True else "archive_auto_hold"
        result.detail = f"archive auto: {applied.get('status')}; verification={bool((applied.get('verification') or {}).get('ok'))}"
        result.song_count = int(applied.get("song_count") or archive.song_count)
        result.source = archive.source
        return result
    except Exception as err:
        result.status = "archive_auto_hold"
        result.error = str(err)
        result.detail = "archive auto: guarded failure; no automatic retry of approved/applying/ambiguous write"
        logger.warning("[%s] %s: %s", result.bvid, result.detail, err)
        return result


def _notify_yt_fetch_failure_once(
    video: VideoResult,
    error: str,
    test_line: str,
    *,
    rate_limited: bool,
) -> None:
    """Send one fetch-failure alert per pipeline run, even when several targets fail."""
    if _yt_fetch_failure_notified:
        return
    _yt_fetch_failure_notified.add(video.bvid)
    files = [
        "yt_comment_automation/pipeline.py",
        "yt_comment_automation/yt_fetch.py",
        "cron_job.sh",
    ]
    try:
        if rate_limited:
            brief = notify.build_yt_rate_limit_brief(
                video.bvid,
                error,
                files=files,
                tests=[test_line],
                commit=notify.git_summary(),
                failures=[error],
                yt_link=f"https://youtu.be/{video.yt_id}" if video.yt_id else "",
                channel=notify.channel_label(video.desc_profile),
            )
        else:
            brief = notify.build_failure_brief(
                video.bvid,
                error,
                files=files,
                tests=[test_line],
                commit=notify.git_summary(),
                failures=[error],
                status="skipped_action_fetch_failed",
                yt_link=f"https://youtu.be/{video.yt_id}" if video.yt_id else "",
                channel=notify.channel_label(video.desc_profile),
            )
        ok, note = notify.send_feishu_message(brief)
        logger.info("[%s] 飞书 YouTube 抓取失败通知: %s %s", video.bvid, ok, note)
    except Exception as notify_err:  # noqa: BLE001
        logger.warning("[%s] 飞书 YouTube 抓取失败通知失败: %s", video.bvid, notify_err)


def process_video(video: collections.CollectionVideo, cache_dir: Path, dry_run: bool, *, archive_only: bool = False) -> VideoResult:
    result = VideoResult(
        bvid=video.bvid,
        yt_id=video.yt_id,
        title=video.title,
        part_date=video.part_date,
        collection=video.collection,
    )
    try:
        cookies = bili_comment.load_cookie_map()
    except Exception as err:  # noqa: BLE001
        result.status = "error"
        result.error = f"cookie 加载失败: {err}"
        return result

    # 0. 忽略列表：标题带歌但实际非歌枠的投稿，不写评论、不播报
    if video.bvid in config.ignore_bvids():
        result.status = "ignored"
        result.detail = "忽略列表（用户指定）"
        return result

    # 1. Preserve every existing author comment, even a short/manual one.
    #    Exact archives are only an automatic source for first-time comments.
    try:
        existing = bili_comment.find_own_comment(video.bvid, cookies)
    except Exception as err:  # noqa: BLE001
        logger.warning("[%s] existing-comment check failed: %s", video.bvid, err)
        result.status = "error"
        result.error = f"无法确认已有评论状态，未发布: {err}"
        return result
    if existing is not None:
        if not dry_run:
            forget_upgrade_target(cache_dir.parent, video.yt_id)
            youtube_cache_sync.mark_processed(cache_dir.parent, video.yt_id)
        result.status = "already_posted"
        result.detail = f"rpid={existing.rpid} 本账号已有评论，原样保留"
        return result
    upgrade_mode = False
    existing_rpid = ""
    # 2. 确定 YouTube ID（part 字段优先，简介首行校验）；顺带拿完整简介与分P列表
    yt_id = video.yt_id
    desc = ""
    pages: list[dict] = []
    if not yt_id:
        yt_id, desc, pages = _fetch_bili_video_info(video.bvid, cookies)
    desc_url_id = ""
    if not desc:
        try:
            desc_url_id, desc, pages = _fetch_bili_video_info(video.bvid, cookies)
        except Exception:  # noqa: BLE001
            desc_url_id = ""
    else:
        desc_url_id = yt_fetch.extract_description_first_line_youtube_url(desc)
    if yt_id and desc_url_id and yt_id != desc_url_id:
        logger.warning("[%s] part 与简介 YouTube ID 不一致: %s vs %s，采用简介", video.bvid, yt_id, desc_url_id)
        yt_id = desc_url_id
    if not yt_id and desc_url_id:
        yt_id = desc_url_id
    if not yt_id:
        result.status = "no_yt_link"
        result.detail = "B 站简介首行没有 YouTube 链接"
        return result
    result.yt_id = yt_id
    # 简介提取「主播 + 原标题」，随成功通知发送
    result.desc_profile = notify.extract_desc_profile(desc)
    # Exact owner archive has priority and does not depend on YouTube JSON/AI.
    # Explicit enable only in the existing locked WDC scheduler.
    if not dry_run and not upgrade_mode and config.get("ARCHIVE_AUTO_PUBLISH", "0") == "1":
        root = config.song_serch_lyrics_root()
        if root:
            songlist_archive.ensure_fresh(root)
            if yt_id in songlist_archive.auto_available_ids(root):
                archive = None
                reason = "desc_url_mismatch" if desc_url_id != yt_id else "duration_missing"
                if desc_url_id == yt_id and pages and all(int(p.get("duration") or 0) > 0 for p in pages):
                    archive, reason = songlist_archive.auto_draft_diagnostic(root, yt_id, sum(int(p["duration"]) for p in pages))
                if not archive:
                    result.status = "archive_auto_hold"
                    result.detail = f"exact archive hold: {reason}; no post"
                    return result
                applied = _auto_publish_archive(result, archive, cookies, pages, cache_dir.parent)
                if applied.status == "archive_auto_applied":
                    youtube_cache_sync.mark_processed(cache_dir.parent, yt_id)
                return applied
    if archive_only:
        result.status = "archive_auto_hold"
        result.detail = "exact archive candidate not eligible for automatic publish; never consume old Action JSON"
        return result
    if upgrade_mode:
        # 已发布视频不在 Action 常规目标里；记账让 due_targets 把它加回来，
        # 否则 cache_only 下只能读到永不刷新的缓存，升级复查形同虚设。
        record_upgrade_target(cache_dir.parent, video.bvid, yt_id)

    # 3. 抓取 YouTube 评论 + 简介
    #    抓取频率按"同一视频两次抓取的间隔"控制（不是轮次间隔）：
    #    - 新视频（B站投稿 ≤2 天）：保持每轮抓（歌单常延迟出现）
    #    - 老视频：同一视频至少间隔 12 小时（上次抓取时间=缓存 mtime，只用
    #      元数据算间隔，不用缓存内容顶替）
    #    请求节奏：全局任意两次 YouTube 请求间隔 ≥2 秒（yt_fetch 内置节流）；
    #    429 重试最多 5 次，任一次成功直接放行，全失败报错跳过该视频。
    try:
        action_pending = youtube_cache_sync.is_pending_action(cache_dir.parent, yt_id)
        if action_pending:
            logger.info("[%s] Action payload 已同步，使用本轮原始结果", video.bvid)
        if config.get("YOUTUBE_FETCH_MODE", "auto").lower() == "cache_only":
            raw = yt_fetch.fetch_youtube_raw(
                yt_id,
                cache_dir=cache_dir,
                force=False,
                early_stop=upgrade_mode,
            )
        else:
            # 非 Action 模式保留旧行为：内容证据取当前网络返回，不读 raw。
            raw = yt_fetch.fetch_youtube_raw(
                yt_id,
                cache_dir=None,
                force=True,
                early_stop=upgrade_mode,
            )
    except Exception as err:  # noqa: BLE001
        if isinstance(err, yt_fetch.YtCacheMissError):
            action_error = youtube_cache_sync.action_failure_for(cache_dir.parent, yt_id)
            if action_error:
                error_message = f"YouTube Action 抓取失败: {action_error}"
                logger.warning("[%s] %s", video.bvid, error_message)
                _notify_yt_fetch_failure_once(
                    result,
                    error_message,
                    f"Action fetch_youtube_raw({yt_id}) failed: {action_error}",
                    rate_limited=yt_fetch.is_rate_limited_error(Exception(action_error)),
                )
                # Action 的单视频失败写在成功同步的同轮 payload 里。它不代表
                # 远端歌单仓库没有这首歌的结构化歌单；命中精确 yt_id 时，仍把
                # 归档内容交给 Codex++ 审核。干跑仍不写审核队列。
                archive = _archive_draft_or_none(yt_id) if not dry_run else None
                if archive:
                    source_text = (
                        f"[本轮 YouTube Action 抓取失败，未取得同轮原始 JSON：{action_error}]\n\n"
                        + archive.review_addendum(prefix_empty=True)
                    )
                    queued = _queue_codex_review(
                        result,
                        archive.messages,
                        [],
                        source_text,
                        archive.source,
                        upgrade_mode,
                        existing_rpid,
                        cache_dir.parent,
                        song_count=archive.song_count,
                    )
                    if queued.status == "needs_codex_review":
                        queued.detail += "；本轮抓取失败，待按归档来源复核"
                    return queued
                result.status = "skipped_action_fetch_failed"
                result.error = error_message
                result.detail = "本轮 Action 未返回该目标且无匹配归档，等待下轮重试"
                return result
            result.status = "error_cache_miss"
            result.error = str(err)
            logger.error("[%s] Action 缓存缺失，按生产异常处理", video.bvid)
            return result
        result.status = "error"
        result.error = f"YouTube 抓取失败: {type(err).__name__}: {err}"
        # 429 重试 5 次后仍失败 → 飞书提醒（一轮只提醒一次）
        if yt_fetch.is_rate_limited_error(err):
            _notify_yt_fetch_failure_once(
                result,
                result.error,
                f"fetch_youtube_raw({yt_id}) → HTTP 429; retry exhausted after 5 attempts",
                rate_limited=True,
            )
        return result

    if action_pending:
        youtube_cache_sync.mark_processed(cache_dir.parent, yt_id)

    comments = [c.get("text", "") for c in raw.get("comments", [])]
    description = raw.get("description", "")

    # 不合并 history：历史内容没有可信有效期，只使用本次网络返回值。
    comments = list(dict.fromkeys(comments))

    # 同轮强制抓取的直接返回值为空时，禁止用 B 站简介或旧队列内容兜底。
    # 这类结果保留 pending，但写入 raw_fetch_invalid，等待下轮重新强制抓取。
    if not any(str(comment).strip() for comment in comments) and not str(description or "").strip():
        result.status = "raw_fetch_invalid"
        result.error = "raw_fetch_invalid: forced raw returned empty description/comments"
        result.detail = "raw_fetch_invalid；保持 pending 等待下轮新抓，禁止 approve/apply"
        try:
            review.mark_raw_fetch_invalid(
                video.bvid,
                result.error,
                data_dir=cache_dir.parent,
                finished_at=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            )
        except FileNotFoundError:
            result.detail += "；审核文件不存在，未写入 failed"
        logger.error("[%s] %s", video.bvid, result.detail)
        return result

    # 3b. 只保留「结构化歌单评论」，零散感想评论（夹 1 个时间戳的聊天）不进入候选，
    #    避免把「1:30:53 つかさくんの『悪ノ召使』めっちゃ良い」这类感想当歌单、
    #    还把 UP 主昵称当歌手（BV1eYgV6WEq3 的错误根源）。
    songlist_comments = [t for t in comments if _is_songlist_comment(t)]

    # 3c. 评论区无歌单时，简介自带的 SETLIST 也是可靠来源：YouTube 简介
    #     （attributedDescription，频道主常写 SETLIST）优先，其次 B 站简介
    #     （投稿模板连同原文 SETLIST 一起写入，BV15wYE68EBb）。
    source_candidates = list(songlist_comments)
    if not source_candidates:
        for cand in (description, desc):
            if cand and _is_songlist_comment(cand):
                source_candidates = [cand]
                logger.info("[%s] 评论区无歌单，简介含 SETLIST，交给 Codex 审核", video.bvid)
                break

    # 源时间戳行（未过滤全量）：原始抓取评论+简介中所有含时间戳的行，随飞书通知供人工对比
    _ts_line_re = re.compile(r"\d{1,2}:\d{2}(?::\d{2})?")
    _src_lines: list[str] = []
    for _src in list(dict.fromkeys(comments + [x for x in (description, desc) if x])):
        for _ln in _src.splitlines():
            _ln = _ln.strip()
            if _ln and _ts_line_re.search(_ln):
                _src_lines.append(_ln)
    result.source_lines = chr(10).join(_src_lines)
    # Codex 审核需要看到原始时间戳来源，即使本地规则判为无歌单也不能静默丢掉。
    review_parts = list(source_candidates)
    for candidate_source in (description, desc):
        if candidate_source and candidate_source not in review_parts:
            review_parts.append(candidate_source)
    for source_line in _src_lines:
        if source_line and not any(source_line in part for part in review_parts):
            review_parts.append(source_line)
    review_source_text = "\n\n---\n\n".join(review_parts)

    # Owner-approved canonical source: exact archive before extracted setlists.
    # Raw source remains attached for comparison; preserve existing posting gates.
    if not dry_run:
        archive = _archive_draft_or_none(yt_id)
        if archive:
            if upgrade_mode:
                existing_count = _count_own_songlist_lines(existing.message) if existing else 0
                if archive.song_count <= existing_count or archive.song_count < UPGRADE_THRESHOLD:
                    result.status = "already_posted"
                    result.detail = f"archive {archive.song_count} vs existing {existing_count}; retain existing comment"
                    return result
            source_text = review_source_text + archive.review_addendum(
                prefix_empty=not review_source_text.strip()
            )
            return _queue_codex_review(
                result, archive.messages, [], source_text, archive.source,
                upgrade_mode, existing_rpid, cache_dir.parent,
                song_count=archive.song_count,
            )

    # 4. 本地规则清洗（两个简介一并参与，结果只作为 Codex 审核草稿）
    local_source_text = description + ("\n" + desc if desc else "")

    # 5. 本地规则生成候选；无论结果如何，原始来源都会进入 Codex 审核队列。
    items: list = []
    source = ""
    if not items:
        # 本地提取闸门：没有结构化歌单评论时，简介必须"像真歌单"才尝试本地提取——
        # 至少含 2 个秒级时间戳（H:MM:SS）。接力时段表/预告文的钟点时间（19:00）
        # 没有秒，直接拦掉（BV1gthU6TEsX 两行 SZNO、BV1ALha63EuK 预告文残片两起）；
        # 有歌单评论时不设此限（评论歌单的 M:SS 格式合法）。
        if not songlist_comments:
            desc_ts_seconds = len(re.findall(r"\d{1,2}:\d{2}:\d{2}", local_source_text or ""))
            if desc_ts_seconds < 2:
                if not dry_run and review_source_text.strip():
                    return _queue_codex_review(
                        result,
                        [],
                        [],
                        review_source_text,
                        "codex_review",
                        upgrade_mode,
                        existing_rpid,
                        cache_dir.parent,
                    )
                result.status = "skipped_no_songs"
                result.detail = "未提取到有效歌曲（无结构化歌单评论，简介无秒级时间轴，暂无候选）"
                logger.info("[%s] %s", video.bvid, result.detail)
                return result
        # 逐个候选来源尝试本地规则；即使全部失败，原始来源仍由上方 Codex 队列接管。
        # 简介只在「评论区无歌单」时才是候选来源。接力/collab 的出演者时段表
        # (18:30 - 開会式 (シャノンch) / @shinozakishanon) 每行都带 / @handle，会被解析成
        # 歌名/歌手对，条数盖过真歌单评论（BV152pu6GEzJ：7 行出演表压过 6 行真歌单），
        # 所以存在结构化歌单评论时简介一律不参与竞争。
        desc_rank_source = "" if songlist_comments else local_source_text
        rank_comments = [_exclude_verified_luci_terminal_signoff(t, result.desc_profile)
                         for t in songlist_comments]
        for cand in clean.build_comment_songlist_ranked(rank_comments, desc_rank_source):
            cand = filter_song_candidates(cand)
            if not cand:
                continue
            if cand:
                items = cand
                source = "local"
                logger.info("[%s] 本地兜底采用次优来源（%d 首）", video.bvid, len(items))
                break

    # 6. 过滤条目：必须有时间戳；歌手字段按配置（默认放宽=允许只有歌名）；
    #    剔除拟声/碎片脏歌名（ｺｯ/ﾋﾟﾖ 等直播怪声标记）
    if config.require_artist():
        items = filter_song_candidates(items, require_artist=True)
    else:
        items = filter_song_candidates(items)
    result.song_count = len(items)
    result.source = source

    # 6b. No structured songs; archive was already checked above.
    if not dry_run and not items and review_source_text.strip():
        return _queue_codex_review(
            result,
            [],
            [],
            review_source_text,
            "codex_review",
            upgrade_mode,
            existing_rpid,
            cache_dir.parent,
        )
    if not items:
        if upgrade_mode:
            # 已发过低质量评论，但 YouTube 当前也没歌单 → 保留原样
            result.status = "already_posted"
            result.detail = f"rpid={existing_rpid} 升级检查：YouTube 无更全歌单，保留原评论"
            return result
        result.status = "skipped_no_songs"
        result.detail = f"未提取到有效歌曲（{result.detail or '本地规则无结果'}）"
        return result

    # 6c. 升级判定：已发低质量评论时，新歌单须严格多于已发、且至少达绝对下限
    #     （1 首散歌先发、完整 3 首歌单后来出现 → 直接升级，不再要求 +3）
    if upgrade_mode:
        existing_count = _count_own_songlist_lines(existing.message) if existing else 0
        if len(items) <= existing_count or len(items) < UPGRADE_THRESHOLD:
            result.status = "already_posted"
            result.detail = (
                f"rpid={existing_rpid} 升级检查：新提取 {len(items)} 首 vs 已发 {existing_count} 首，"
                f"未达升级条件（需多于已发且≥{UPGRADE_THRESHOLD} 首），保留原评论"
            )
            return result
        logger.info(
            "[%s] 质量升级：已发 %d 首 → 新歌单 %d 首，删旧发新",
            video.bvid, existing_count, len(items),
        )

    # 7. 格式化 + 发布（无空行，统一时间戳 NN. 歌名 - 歌手；超长自动楼中楼续写）
    # 多P视频（B 站单视频限 10 小时，超长直播会分 P）：每个P一条主评论，
    # 时间按各P时长切分，P2+ 的时间戳重算为 P 内相对时间。
    multi_page = len(pages) > 1
    if multi_page:
        durations = [int(p.get("duration") or 0) for p in pages]
        page_items = split_items_by_pages(items, durations)
        messages = []
        for k, pitems in enumerate(page_items, 1):
            if not pitems:
                logger.warning("[%s] P%d 无歌曲条目，跳过该P", video.bvid, k)
                continue
            messages.append(f"P{k}\n" + clean.format_song_items(pitems, include_timestamps=True))
        if not messages:
            result.status = "skipped_no_songs"
            result.detail = "多P切分后无有效歌曲"
            return result
    else:
        messages = [clean.format_song_items(items, include_timestamps=True)]

    if not dry_run:
        return _queue_codex_review(
            result,
            messages,
            items,
            review_source_text,
            source or "codex_review",
            upgrade_mode,
            existing_rpid,
            cache_dir.parent,
        )

    if dry_run:
        result.status = "dry_run"
        result.message = "\n---\n".join(messages)
        result.song_count = len(items)
        if upgrade_mode:
            result.detail = f"升级：删旧后发 {len(messages)} 条主评论（dry-run 不执行）"
        return result



def run_pipeline(
    mode: str = "incremental",
    dry_run: bool = True,
    limit: int = 0,
    specific_bvids: Optional[list[str]] = None,
) -> RunRecord:
    """执行管道。

    mode:
      - incremental: 只处理相对上次快照新增的视频 + 已处理集合之外且快照内的视频
      - full: 处理快照内所有未发布视频
      - specific: 只处理指定 bvid
    dry_run: True 时不真实发布（也不发飞书）
    limit: 最多处理 N 个视频（0=不限）
    """
    data_dir = config.data_dir()
    cache_dir = data_dir / "yt_raw"
    cache_dir.mkdir(parents=True, exist_ok=True)
    # cache_only 模式下 raw 是本轮 Action 刚写入的证据，入口不能清；
    # 其他模式仍在入口清掉旧内容，避免外部超时留下可采信缓存。
    if config.get("YOUTUBE_FETCH_MODE", "auto").lower() != "cache_only":
        _remove_content_caches([], cache_dir, dry_run)

    bili_comment.load_cookie_map()  # 启动时先验证发布凭据，process_video 再按视频加载
    review_pending_bvids = {
        str(item.get("bvid") or "")
        for item in review.list_comments(data_dir=data_dir, status="pending")
    }
    review_rejected_bvids = {
        str(item.get("bvid") or "")
        for item in review.list_comments(data_dir=data_dir, status="rejected")
    }
    recheck_bvids = review.deleted_bvids(data_dir) | review_pending_bvids
    posted = load_processed(data_dir) - recheck_bvids

    # 每次运行重置抓取失败通知去重（跨 cron 周期可再次提醒）
    _yt_fetch_failure_notified.clear()

    # 抓取合集
    logger.info("抓取合集视频列表...")
    videos = collections.fetch_all_collections()
    logger.info("合集共 %d 个视频", len(videos))

    # Track late exact archives even for already posted BVs; never replace their comments.
    if mode == "incremental" and not dry_run and config.get("ARCHIVE_AUTO_PUBLISH", "0") == "1" and config.song_serch_lyrics_root():
        from . import late_archive
        root = config.song_serch_lyrics_root()
        songlist_archive.ensure_fresh(root)
        try:
            late_archive.reconcile(root, data_dir, videos, posted, _fetch_bili_video_info, logger=logger)
        except Exception as exc:
            logger.warning("late archive scan failed; original pipeline continues: %s", exc)

    if mode == "specific" and specific_bvids:
        wanted = set(specific_bvids)
        candidates = [v for v in videos if v.bvid in wanted]
    elif mode == "incremental":
        snapshot = collections.load_snapshot()
        new_videos = collections.detect_new_videos(videos, snapshot)
        # 快照内但尚未发布过的也纳入（历史存量）
        known_bvids = snapshot.bvids()
        pending = [v for v in videos if v.bvid not in posted]
        candidates = new_videos + [v for v in pending if v.bvid in known_bvids and v.bvid not in {n.bvid for n in new_videos}]
        seen = set()
        deduped = []
        for v in candidates:
            if v.bvid in seen:
                continue
            seen.add(v.bvid)
            deduped.append(v)
        candidates = deduped
    else:  # full
        candidates = [v for v in videos if v.bvid not in posted]

    # rejected 是内容终态；只有显式 --bvid 重审才允许绕过。
    if mode != "specific":
        candidates = [
            v for v in candidates if v.bvid not in review_rejected_bvids
        ]

    # 历史存量不属于本次接手范围；显式 --bvid / CODEX_SCOPE_BVIDS 仍可越过日期边界。
    if not (mode == "specific" and specific_bvids):
        candidates = [
            v for v in candidates
            if config.in_codex_scope(v.bvid, part_date=v.part_date)
        ]

    archive_only_bvids = set()
    if config.get("YOUTUBE_FETCH_MODE", "auto").lower() == "cache_only":
        action_targets = youtube_cache_sync.action_round_targets(data_dir)
        if action_targets is not None:
            deferred = [video for video in candidates if video.yt_id not in action_targets]
            if deferred:
                logger.info(
                    "本轮 Action 未包含 %d 个后来出现的候选，延迟到下一轮: %s",
                    len(deferred),
                    ", ".join(f"{video.bvid}({video.yt_id})" for video in deferred),
                )
            candidates = [video for video in candidates if video.yt_id in action_targets]
            if not dry_run and config.get("ARCHIVE_AUTO_PUBLISH", "0") == "1" and config.song_serch_lyrics_root():
                root = config.song_serch_lyrics_root()
                songlist_archive.ensure_fresh(root)
                archive_ids = songlist_archive.auto_available_ids(root)
                for video in deferred:
                    if video.yt_id in archive_ids:
                        candidates.append(video)
                        archive_only_bvids.add(video.bvid)
    candidates.sort(key=lambda v: v.part_date, reverse=True)
    if limit > 0:
        candidates = candidates[:limit]
    logger.info("本轮候选 %d 个视频", len(candidates))

    results: list[VideoResult] = []
    for idx, video in enumerate(candidates, 1):
        logger.info("[%d/%d] 处理 %s (%s)", idx, len(candidates), video.bvid, video.part_date)
        if video.bvid in archive_only_bvids:
            result = process_video(video, cache_dir, dry_run, archive_only=True)
        else:
            result = process_video(video, cache_dir, dry_run)
        results.append(result)
        logger.info("  → %s (%d 首, %s)", result.status, result.song_count, result.detail or result.error)
        if result.status in {"posted", "ignored", "already_posted", "archive_auto_applied"} and not dry_run:
            posted.add(result.bvid)
            # 立即落盘：防止本轮后续处理崩溃（如 YouTube/B站接口异常）导致
            # save_processed 不执行，下轮 cron 重新发布同一视频（重复评论事故）
            # recheck 传入以确保重审视频仍按预期从账本移除（合并写入保留并发新增项）
            save_processed(data_dir, posted, recheck_bvids)
            if result.status == "posted":
                # 飞书通知（仅新投稿发布时；无新增/缺歌单不播报）
                brief = notify.build_success_brief(
                    files=[
                        "yt_comment_automation/pipeline.py",
                        "yt_comment_automation/bili_comment.py",
                        "data/processed.json",
                    ],
                    tests=[
                        f"cron_job.sh → {result.status}",
                        f"song_count={result.song_count}",
                    ],
                    bvid=result.bvid,
                    yt_link=f"https://youtu.be/{result.yt_id}",
                    posted_at=notify.beijing_now(),
                    song_count=result.song_count,
                    profile=result.desc_profile,
                    channel=notify.channel_label(result.desc_profile),
                    source_lines=result.source_lines,
                    final_message=result.message,
                )
                try:
                    ok, note = notify.send_feishu_message(brief)
                finally:
                    try:
                        terminal_brief = notify.build_comment_success_terminal_brief(
                            bvid=result.bvid,
                            yt_link=f"https://youtu.be/{result.yt_id}" if result.yt_id else "",
                            approved_messages=result.message,
                            channel=notify.channel_label(result.desc_profile),
                        )
                        terminal_sent, terminal_note = (
                            notify.send_terminal_success_message(terminal_brief)
                        )
                        if not terminal_sent:
                            logger.warning("  歌单成功终态通知失败: %s", terminal_note)
                    except Exception as err:  # noqa: BLE001
                        logger.warning(
                            "  歌单成功终态通知异常: %s", type(err).__name__
                        )
                logger.info("  飞书通知: %s %s", ok, note)
        elif result.status == "error" and not dry_run:
            brief = notify.build_failure_brief(
                files=[
                    "yt_comment_automation/pipeline.py",
                    "yt_comment_automation/yt_fetch.py",
                ],
                tests=[f"cron_job.sh → {result.status}: {result.error}"],
                bvid=result.bvid,
                reason=result.error,
                title=result.title,
                collection=result.collection,
                yt_link=f"https://youtu.be/{result.yt_id}" if result.yt_id else "",
                channel=notify.channel_label(result.desc_profile),
            )
            try:
                notify.send_feishu_message(brief)
            except Exception:  # noqa: BLE001
                pass
        time.sleep(1)

    # 内容处理完成后不保留任何原始 JSON、history 或抓取内容账本。
    _remove_content_caches(results, cache_dir, dry_run)

    # 保存快照与处理记录
    if not dry_run:
        collections.save_snapshot(videos)
        save_processed(data_dir, posted, recheck_bvids)
    run_record = RunRecord(
        run_at=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        total=len(candidates),
        results=[
            {
                "bvid": r.bvid,
                "yt_id": r.yt_id,
                "title": r.title,
                "part_date": r.part_date,
                "collection": r.collection,
                "status": r.status,
                "song_count": r.song_count,
                "source": r.source,
                "detail": r.detail,
                "error": r.error,
                "desc_profile": r.desc_profile,
                # 发布内容落盘：每日清洗复盘用它对比源时间戳行，无需回读 B 站
                "message": getattr(r, "message", ""),
            }
            for r in results
        ],
    )
    (data_dir / f"run_{run_record.run_at.replace(':', '').replace('+', '_')}.json").write_text(
        json.dumps(run_record.__dict__, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return run_record
