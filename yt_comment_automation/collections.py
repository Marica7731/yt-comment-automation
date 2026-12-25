"""B站合集（ugc_season）抓取：读取合集内全部视频，检测新增/变化。

接口：https://api.bilibili.com/x/web-interface/view?bvid=<anchor>
返回 data.ugc_season.sections[].episodes[].bvid / title / page.part
part 字段内嵌 [YYYY-MM-DD][YouTubeID] 前缀，可解析出投稿日期与油管视频 ID。
"""
from __future__ import annotations

import json
import logging
import re
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from . import bili_comment, config, yt_fetch

logger = logging.getLogger("yt_comment_automation")

VIEW_API = "https://api.bilibili.com/x/web-interface/view"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)

PART_RE = re.compile(r"^\[(\d{4}-\d{2}-\d{2})\]\[([\w-]{11})\](.*)$", re.S)
P_PAGE_RE = re.compile(r"^P\d+$", re.I)


@dataclass
class CollectionVideo:
    collection: str
    section: str
    bvid: str
    title: str
    part_date: str = ""
    yt_id: str = ""
    raw_part: str = ""
    metadata_checked_at: float = 0.0

    def key(self) -> str:
        return self.bvid


@dataclass
class CollectionSnapshot:
    videos: list[CollectionVideo] = field(default_factory=list)

    def bvids(self) -> set[str]:
        return {v.key() for v in self.videos}


def _headers_with_cookie() -> dict[str, str]:
    """B 站合集抓取请求头：完整 UA + Referer，尽量带 cookie。

    WDC 出口在 2026-09 起对无 cookie 的 view API 请求返回 412（风控），
    带 cookie 后恢复 200（bili_comment 实测）。cookie 加载失败时回退无 cookie，
    保持接口兼容（本地开发无 cookie 时仍可跑）。
    """
    headers = {"User-Agent": UA, "Referer": "https://www.bilibili.com/"}
    try:
        cookies = bili_comment.load_cookie_map()
        if cookies:
            headers["Cookie"] = bili_comment.cookie_header(cookies)
    except Exception as err:  # noqa: BLE001
        logger.warning("合集抓取 cookie 加载失败，使用无 cookie 请求: %s", err)
    return headers


def _fetch_json(url: str, retries: int = 3) -> dict:
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=_headers_with_cookie())
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as err:  # noqa: BLE001
            last_err = err
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"接口请求失败: {url}: {last_err}")


def _date_from_pubdate(value: object) -> str:
    """把 B 站 Unix 投稿时间转换为中国时区的日期。"""
    try:
        timestamp = int(value or 0)
        if timestamp <= 0:
            return ""
        return datetime.fromtimestamp(
            timestamp, tz=timezone(timedelta(hours=8))
        ).date().isoformat()
    except (OverflowError, OSError, TypeError, ValueError):
        return ""


def _fetch_unformatted_page_metadata(bvid: str) -> tuple[str, str]:
    """P001/P002 这类页面名不含日期和 YouTube ID，从视频详情补齐。"""
    data = _fetch_json(f"{VIEW_API}?bvid={bvid}")
    if data.get("code") != 0:
        raise RuntimeError(f"视频详情接口异常 {bvid}: {data.get('message')}")
    body = data.get("data") or {}
    part_date = _date_from_pubdate(body.get("pubdate"))
    yt_id = yt_fetch.extract_description_first_line_youtube_url(
        str(body.get("desc") or "")
    )
    return part_date, yt_id


def fetch_collection_videos(anchor_bvid: str, collection_name: str, *, prior_metadata=None) -> list[CollectionVideo]:
    data = _fetch_json(f"{VIEW_API}?bvid={anchor_bvid}")
    if data.get("code") != 0:
        raise RuntimeError(f"合集接口异常 {anchor_bvid}: {data.get('message')}")
    season = (data.get("data") or {}).get("ugc_season") or {}
    videos: list[CollectionVideo] = []
    page_metadata: dict[str, tuple[str, str, float]] = {}
    prior_metadata = prior_metadata or {}
    for section in season.get("sections", []) or []:
        for ep in section.get("episodes", []) or []:
            bvid = ep.get("bvid") or ""
            title = ep.get("title") or ""
            raw_part = ((ep.get("page") or {}).get("part")) or ""
            m = PART_RE.match(raw_part)
            checked_at = 0.0
            if m:
                part_date, yt_id = m.group(1), m.group(2)
            elif bvid:
                # Every non-standard page label needs actual video metadata, not just P001 or selected collections.
                # A positive detail result may be reused for six hours; unknown/failed lookup is retried next cycle.
                previous = prior_metadata.get(bvid)
                if bvid not in page_metadata:
                    if (previous and previous.raw_part == raw_part and previous.part_date and previous.yt_id
                            and 0 <= time.time() - previous.metadata_checked_at < 21600):
                        page_metadata[bvid] = (previous.part_date, previous.yt_id, previous.metadata_checked_at)
                    else:
                        try:
                            day, source = _fetch_unformatted_page_metadata(bvid)
                            page_metadata[bvid] = (day, source, time.time())
                        except Exception as err:
                            logger.warning("%s detail metadata failed; keep candidate for next cycle: %s", bvid, err)
                            page_metadata[bvid] = ("", "", 0.0)
                part_date, yt_id, checked_at = page_metadata[bvid]
                if not part_date or not yt_id:
                    logger.warning("%s detail metadata incomplete (date=%s, source=%s); retain for retry", bvid, bool(part_date), bool(yt_id))
            else:
                part_date, yt_id = "", ""
            videos.append(
                CollectionVideo(
                    collection=collection_name,
                    section=section.get("title", ""),
                    bvid=bvid,
                    title=title,
                    part_date=part_date,
                    yt_id=yt_id,
                    raw_part=raw_part,
                    metadata_checked_at=checked_at,
                )
            )
    return videos


def fetch_all_collections() -> list[CollectionVideo]:
    videos: list[CollectionVideo] = []
    anchors = config.collection_anchors()
    names = config.collection_names()
    prior_metadata = {v.bvid: v for v in load_snapshot().videos}
    for idx, anchor in enumerate(anchors):
        name = names[idx] if idx < len(names) else f"collection-{anchor}"
        videos.extend(fetch_collection_videos(anchor, name, prior_metadata=prior_metadata))
    return videos


def save_snapshot(videos: list[CollectionVideo], path=None) -> None:
    path = path or (config.data_dir() / "collections_snapshot.json")
    payload = [
        {
            "collection": v.collection,
            "section": v.section,
            "bvid": v.bvid,
            "title": v.title,
            "part_date": v.part_date,
            "yt_id": v.yt_id,
            "raw_part": v.raw_part,
            "metadata_checked_at": v.metadata_checked_at,
        }
        for v in videos
    ]
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def load_snapshot(path=None) -> CollectionSnapshot:
    path = path or (config.data_dir() / "collections_snapshot.json")
    if not path.is_file():
        return CollectionSnapshot()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return CollectionSnapshot()
    videos = [
        CollectionVideo(
            collection=item.get("collection", ""),
            section=item.get("section", ""),
            bvid=item.get("bvid", ""),
            title=item.get("title", ""),
            part_date=item.get("part_date", ""),
            yt_id=item.get("yt_id", ""),
            raw_part=item.get("raw_part", ""),
            metadata_checked_at=float(item.get("metadata_checked_at") or 0),
        )
        for item in payload
    ]
    return CollectionSnapshot(videos=videos)


def detect_new_videos(current: list[CollectionVideo], previous: CollectionSnapshot) -> list[CollectionVideo]:
    """返回相比上次快照新增的视频（按 part_date 降序）。"""
    known = previous.bvids()
    new = [v for v in current if v.key() not in known]
    new.sort(key=lambda v: v.part_date, reverse=True)
    return new
