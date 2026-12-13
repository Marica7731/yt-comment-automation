"""给消息中心「回复我的」粉丝回复点赞（带游标翻页）。

规则（用户规格）：
- 从 msgfeed 第一页开始，按游标一直扫描到末页或 10 页安全上限；
  不能因为第一页全是已赞/重复就跳过后面可能存在的历史漏赞；
  游标参数 id/reply_time 来自用户 HAR 实录；
- 已赞跳过（跳过明细只进日志，不发飞书）；自己的回复排除；
- reply/action 是 toggle：只有确认「当前未赞」才发 action，绝不盲发（盲发会把赞取消）；
- 接口里 mid 是字符串：比较一律 str() 归一，否则自己排除永不生效；
- 待审核候选只写本地队列和日志，不发飞书；只有点赞执行结果才通知；
"""
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, '/opt/yt-comment-automation')
from yt_comment_automation import bili_comment, config
from yt_comment_automation import like_review
from yt_comment_automation.reply_state import reply_is_liked
from yt_comment_automation.req_pace import pace

OWNER_MID = "3546597260528367"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)

cookies = bili_comment.load_cookie_map()
csrf = cookies.get("bili_jct", "")

# 本地已赞集合：点赞成功即落盘，防重复。
DATA_DIR = config.data_dir()
STATE_PATH = DATA_DIR / "liked_rpids.json"
REVIEW_PATH = DATA_DIR / "like_review.json"
try:
    liked_set = set(json.loads(STATE_PATH.read_text(encoding="utf-8")))
except (OSError, ValueError):
    liked_set = set()
liked_set = {str(value) for value in liked_set}
existing_review = like_review.load_review(REVIEW_PATH)
review_statuses = {
    str(item.get("rpid")): str(item.get("status") or "pending")
    for item in existing_review.get("candidates") or []
    if not (
        str(item.get("status") or "") == "failed"
        and str(item.get("result") or "") in {"stale_list", "verify_unavailable"}
    )
}
root_id_by_rpid = {
    str(item.get("rpid")): str(item.get("root_id") or "")
    for item in existing_review.get("candidates") or []
    if item.get("root_id")
}
root_page_by_rpid = {
    str(item.get("rpid")): int(item["root_page"])
    for item in existing_review.get("candidates") or []
    if str(item.get("root_page") or "").isdigit()
}
review_candidates: dict[str, dict] = {}


def add_review_candidate(
    oid,
    rpid,
    content,
    source,
    bvid="",
    uri="",
    root_id="",
    root_page=None,
    commenter="",
):
    key = str(rpid)
    normalized_root_id = str(root_id or "")
    if normalized_root_id:
        root_id_by_rpid[key] = normalized_root_id
    try:
        normalized_root_page = int(root_page) if root_page else None
    except (TypeError, ValueError):
        normalized_root_page = None
    if normalized_root_page and normalized_root_page > 0:
        root_page_by_rpid[key] = normalized_root_page
    existing_status = review_statuses.get(key)
    if key in liked_set or key in review_candidates:
        return False
    if existing_status is not None and existing_status not in {"pending", "approved"}:
        return False
    review_candidates[key] = {
        "oid": oid,
        "rpid": rpid,
        "content": content[:200],
        "source": source,
        "bvid": bvid or "",
        "uri": uri or "",
        "commenter": str(commenter or "").strip(),
        "root_id": normalized_root_id or root_id_by_rpid.get(key, ""),
        "root_page": normalized_root_page or root_page_by_rpid.get(key),
    }
    if existing_status in {"pending", "approved"}:
        return True
    return existing_status is None

headers = {
    "User-Agent": UA,
    "Referer": "https://message.bilibili.com/",
    "Cookie": bili_comment.cookie_header(cookies),
}
our_root_rpid_cache = {}  # oid → 我们主评论 rpid（查楼中楼真实状态的 root）
item_uri = {
    item.get("oid"): str(item.get("uri") or "")
    for item in existing_review.get("candidates") or []
    if item.get("oid") is not None and item.get("uri")
}  # oid → 视频页 uri（楼中楼兜底时反查 bvid 用）

# 自家视频集合：自动发布记录 ∪ 合集快照作为已确认 BVID；msgfeed 出现的
# 未登记视频须先核对 view.owner.mid == OWNER_MID，再纳入评论区补扫。
# 补扫扫整个评论区，外人视频（我们只是观众）绝不能扫（10-01 误赞事故）。
# msgfeed 点赞不限视频：回复我们的都赞。
OWN_BVIDS: set[str] = set()
VIDEO_OWNER_CACHE: dict[str, bool] = {}


def snapshot_bvids(snapshot):
    """Read both the current top-level list and legacy {videos: [...]} schemas."""
    videos = (
        snapshot if isinstance(snapshot, list)
        else (snapshot.get("videos") if isinstance(snapshot, dict) else [])
    ) or []
    return {
        str(video["bvid"])
        for video in videos
        if isinstance(video, dict) and video.get("bvid")
    }


def recent_snapshot_bvids(snapshot, now=None, days=7):
    """Select own videos published within the recent snapshot date window."""
    videos = (
        snapshot if isinstance(snapshot, list)
        else (snapshot.get("videos") if isinstance(snapshot, dict) else [])
    ) or []
    today = datetime.fromtimestamp(
        time.time() if now is None else float(now), timezone(timedelta(hours=8))
    ).date()
    cutoff = today - timedelta(days=max(1, int(days)) - 1)
    result = set()
    for video in videos:
        if not isinstance(video, dict) or not video.get("bvid"):
            continue
        try:
            published = date.fromisoformat(str(video.get("part_date") or "")[:10])
        except ValueError:
            continue
        if cutoff <= published <= today:
            result.add(str(video["bvid"]))
    return result


BV_ALPHABET = "FcwAPNKTMug3GV5Lj7EJnHpWsx4tb8haYeviqBz6rkCy12mUSDQX9RdoZf"
BV_XOR_CODE = 23442827791579
BV_MASK_CODE = (1 << 51) - 1


def bvid_to_aid(bvid):
    """Convert a standard BVID to its numeric aid without an extra API call."""
    value = str(bvid or "")
    if len(value) != 12 or not value.startswith("BV1"):
        return None
    chars = list(value)
    chars[3], chars[9] = chars[9], chars[3]
    chars[4], chars[7] = chars[7], chars[4]
    encoded = 0
    for char in chars[3:]:
        digit = BV_ALPHABET.find(char)
        if digit < 0:
            return None
        encoded = encoded * 58 + digit
    aid = (encoded & BV_MASK_CODE) ^ BV_XOR_CODE
    return aid if aid > 0 else None


def bvids_to_oids(bvids):
    """Build the numeric video IDs for known own BVIDs without API lookups."""
    result = {}
    for bvid in bvids:
        oid = bvid_to_aid(bvid)
        if oid:
            result[str(bvid)] = oid
    return result


COMMENT_SWEEP_RECENT_WINDOW_SECONDS = 48 * 60 * 60


def reply_is_recent(reply, now=None):
    """Only enqueue fresh comments during the full-history video rotation."""
    try:
        ctime = int(reply.get("ctime"))
    except (AttributeError, TypeError, ValueError):
        return False
    current = time.time() if now is None else float(now)
    return ctime >= current - COMMENT_SWEEP_RECENT_WINDOW_SECONDS


def rotating_window(items, limit, slot, key):
    """Return a deterministic rotating slice so bounded scans do not starve tails."""
    ordered = sorted(items, key=key)
    if not ordered or int(limit) <= 0:
        return []
    count = min(int(limit), len(ordered))
    start = (max(0, int(slot)) * int(limit)) % len(ordered)
    return [ordered[(start + offset) % len(ordered)] for offset in range(count)]


def select_active_videos(
    video_oids, feed_video_oids, priority_bvids, max_videos, feed_limit, slot
):
    """Keep recent and feed-discovered videos immediate while rotating all others."""
    priority_videos = sorted(
        (item for item in video_oids.items() if item[0] in priority_bvids),
        key=lambda item: str(item[0]),
    )[:max_videos]
    priority_ids = {bvid for bvid, _ in priority_videos}
    feed_videos = [
        item for item in feed_video_oids.items() if item[0] not in priority_ids
    ][:min(feed_limit, max(0, max_videos - len(priority_videos)))]
    selected_ids = priority_ids | {bvid for bvid, _ in feed_videos}
    remaining_videos = [
        item for item in video_oids.items() if item[0] not in selected_ids
    ]
    rotation_limit = max_videos - len(priority_videos) - len(feed_videos)
    return priority_videos + feed_videos + rotating_window(
        remaining_videos,
        rotation_limit,
        slot,
        key=lambda item: str(item[0]),
    )


try:
    _p = json.loads((DATA_DIR / "processed.json").read_text(encoding="utf-8"))
    OWN_BVIDS.update(_p.get("posted") or [])
except (OSError, ValueError):
    pass
_snap = []
try:
    _snap = json.loads((DATA_DIR / "collections_snapshot.json").read_text(encoding="utf-8"))
    OWN_BVIDS.update(snapshot_bvids(_snap))
except (OSError, ValueError):
    pass


def _bvid_from_uri(uri: str) -> str | None:
    m = re.search(r"/video/(BV[0-9A-Za-z]{10})", uri or "")
    return m.group(1) if m else None


def is_own_video(bvid: str | None) -> bool:
    clean_bvid = str(bvid or "").strip()
    if not clean_bvid:
        return False
    if clean_bvid in OWN_BVIDS:
        return True
    if clean_bvid in VIDEO_OWNER_CACHE:
        return VIDEO_OWNER_CACHE[clean_bvid]
    try:
        owner_mid = bili_comment.get_video_owner_mid(clean_bvid, cookies)
    except Exception as err:  # noqa: BLE001
        print(f"  ⚠️视频归属复核失败 {clean_bvid}: {err}", flush=True)
        VIDEO_OWNER_CACHE[clean_bvid] = False
        return False
    is_owned = str(owner_mid or "").strip() == OWNER_MID
    VIDEO_OWNER_CACHE[clean_bvid] = is_owned
    if is_owned:
        OWN_BVIDS.add(clean_bvid)
        print(f"  ✓视频归属核验通过 {clean_bvid}，纳入评论区补扫", flush=True)
    return is_owned


def collect_video_oids(items):
    """Collect own-video oids from every msgfeed page, not just the final page."""
    video_oids = {}
    for it in items:
        ii = it.get("item") or {}
        bvid = _bvid_from_uri(ii.get("uri", ""))
        if bvid and is_own_video(bvid) and ii.get("subject_id") is not None:
            video_oids[bvid] = ii["subject_id"]
    return video_oids


def remember_liked(rpid):
    """Persist an externally liked reply so later runs cannot toggle it off."""
    key = str(rpid)
    if key not in liked_set:
        liked_set.add(key)
        save_liked_set()


BASE_MSGFEED = (
    "https://api.bilibili.com/x/msgfeed/reply?platform=web&build=0&mobi_app=web&web_location=0.0"
)
MSGFEED_MAX_PAGES = 10
COMMENT_LIST_SORT = 0  # 按时间排序，避免新评论被高回复数评论挤出前几页。
COMMENT_LIST_PAGE_SIZE = 20
COMMENT_SWEEP_MAX_PAGES = 5
COMMENT_SWEEP_MAX_TOP_LEVEL_VIDEOS = 70
COMMENT_SWEEP_MAX_TOP_LEVEL_PAGES = 70
COMMENT_SWEEP_MAX_NESTED_PAGES = 8
COMMENT_SWEEP_MAX_TOTAL_PAGES = (
    COMMENT_SWEEP_MAX_TOP_LEVEL_PAGES + COMMENT_SWEEP_MAX_NESTED_PAGES
)
COMMENT_NESTED_PAGE_SIZE = 20
OWN_VIDEO_PRIORITY_DAYS = 3
OWN_VIDEO_PRIORITY_MAX = 20
MSGFEED_VIDEO_PRIORITY_MAX = 10
SWEEP_ROTATION_SECONDS = 20 * 60
MSGFEED_SWEEP_WINDOW_SECONDS = 24 * 60 * 60
MSGFEED_SWEEP_FALLBACK_PAGES = 3
PRIORITY_OWN_BVIDS = recent_snapshot_bvids(_snap, days=OWN_VIDEO_PRIORITY_DAYS)


def top_level_reply_list_url(oid, pn):
    """Build a chronological top-level reply page URL for a video."""
    return (
        f"https://api.bilibili.com/x/v2/reply?type=1&oid={oid}"
        f"&sort={COMMENT_LIST_SORT}&ps={COMMENT_LIST_PAGE_SIZE}&pn={pn}"
    )


def nested_reply_list_url(oid, root_id, pn=1):
    """Build a reply-detail page URL for one top-level comment thread."""
    return (
        f"https://api.bilibili.com/x/v2/reply/reply?type=1&oid={oid}"
        f"&root={root_id}&ps={COMMENT_NESTED_PAGE_SIZE}&pn={pn}"
    )


def fetch_nested_reply_page(oid, root_id, pn=1):
    pace(2.0)
    url = nested_reply_list_url(oid, root_id, pn)
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def nested_reply_page_count(reply_count):
    try:
        count = int(reply_count)
    except (TypeError, ValueError):
        return 0
    if count <= 0:
        return 0
    return (count + COMMENT_NESTED_PAGE_SIZE - 1) // COMMENT_NESTED_PAGE_SIZE


def nested_reply_page_tasks(bvid, oid, reply):
    """Queue every detail page beyond the inline preview for a comment thread."""
    root_id = reply.get("rpid")
    preview = reply.get("replies") or []
    try:
        reply_count = int(reply.get("rcount") or 0)
    except (TypeError, ValueError):
        reply_count = 0
    if not root_id or reply_count <= len(preview):
        return []
    page_count = nested_reply_page_count(reply_count)
    return [(bvid, oid, root_id, pn) for pn in range(1, page_count + 1)]


def save_liked_set():
    try:
        STATE_PATH.write_text(json.dumps(sorted(liked_set)), encoding="utf-8")
    except OSError as err:
        print(f"  ⚠️已赞集合写盘失败（不影响本次点赞）: {err}", flush=True)


def fetch_msgfeed_page(cursor_id=None, cursor_time=None):
    """拉一页「回复我的」；带游标参数即翻下一页（参数名来自用户 HAR 实录）。"""
    pace(2.0)
    url = BASE_MSGFEED
    if cursor_id is not None and cursor_time is not None:
        url += f"&id={cursor_id}&reply_time={cursor_time}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    d = data.get("data") or {}
    return d.get("items") or [], d.get("cursor") or {}


def fetch_msgfeed_pages(
    fetch_page=fetch_msgfeed_page,
    max_pages=MSGFEED_MAX_PAGES,
    include_cursors=False,
):
    """Scan every msgfeed page until the cursor ends or the safety cap is hit."""
    cursor_id = cursor_time = None
    pages = []
    cursors = []
    for _ in range(max_pages):
        items, cursor = fetch_page(cursor_id, cursor_time)
        pages.append(items)
        cur = cursor or {}
        cursors.append(cur)
        if cur.get("is_end"):
            break
        next_id, next_time = cur.get("id"), cur.get("time")
        if next_id is None or next_time is None:
            break
        cursor_id, cursor_time = next_id, next_time
    return (pages, cursors) if include_cursors else pages


def recent_msgfeed_sweep_pages(cursors, now=None):
    """Select feed pages containing recent activity plus one boundary page."""
    page_count = len(cursors)
    if not page_count:
        return set()

    selected = {0}
    cutoff = (time.time() if now is None else float(now)) - MSGFEED_SWEEP_WINDOW_SECONDS
    last_recent = None
    missing_timestamp = False
    for page_index, cursor in enumerate(cursors):
        try:
            page_time = float((cursor or {}).get("time"))
        except (TypeError, ValueError):
            selected.add(page_index)
            missing_timestamp = True
            continue
        if page_time >= cutoff:
            selected.add(page_index)
            last_recent = page_index
        elif last_recent is not None:
            selected.add(page_index)
            break

    if last_recent is None or missing_timestamp:
        selected.update(range(min(MSGFEED_SWEEP_FALLBACK_PAGES, page_count)))
    return selected


def resolve_from_msgfeed(oid, rpid):
    """Use a fresh msgfeed entry as the fallback for folded/unlisted replies."""
    cursor_id = cursor_time = None
    for _ in range(10):
        items, cursor = fetch_msgfeed_page(cursor_id, cursor_time)
        for entry in items:
            inner = entry.get("item") or {}
            if str(inner.get("subject_id")) != str(oid):
                continue
            if str(inner.get("source_id")) != str(rpid):
                continue
            state = inner.get("like_state")
            if state is not None:
                return state == 1
        if cursor.get("is_end"):
            break
        cursor_id, cursor_time = cursor.get("id"), cursor.get("time")
    return None


def resolve_real_liked(oid, rpid, root_id=None, root_page=None):
    """读该条评论的真实点赞状态。

    有 root_id/root_page 时精确查楼中楼页；缺少定位信息时查视频顶层评论，
    再回退自有主评论和 msgfeed。up_action.like/reaction 是当前评论的实时状态。
    返回 True=已赞 False=未赞 None=所有来源都查不到（复核失败宁漏勿撤）。
    """
    try:
        root = str(root_id or "") or root_id_by_rpid.get(str(rpid), "")
        page_hint = root_page or root_page_by_rpid.get(str(rpid))
        try:
            page_hint = int(page_hint) if page_hint else None
        except (TypeError, ValueError):
            page_hint = None

        if not root:
            root = our_root_rpid_cache.get(oid, "")
        if not root:
            m_bv = re.search(r"/video/(BV[0-9A-Za-z]{10})", item_uri.get(oid, ""))
            if m_bv:
                own_c = bili_comment.find_own_comment(m_bv.group(1), cookies)
                if own_c:
                    root = our_root_rpid_cache[oid] = own_c.rpid

        if root:
            if page_hint:
                page_numbers = [page_hint]
            else:
                first = fetch_nested_reply_page(oid, root, 1)
                data = first.get("data") or {}
                replies = data.get("replies") or []
                for rp in replies:
                    if str(rp.get("rpid")) == str(rpid):
                        return reply_is_liked(rp)
                page = data.get("page") or {}
                root_reply = data.get("root") or {}
                count = page.get("count") or root_reply.get("rcount") or len(replies)
                total_pages = min(
                    max(1, nested_reply_page_count(count)),
                    COMMENT_SWEEP_MAX_PAGES,
                )
                page_numbers = range(2, total_pages + 1)
            for page_number in page_numbers:
                dd = fetch_nested_reply_page(oid, root, page_number)
                for rp in ((dd.get("data") or {}).get("replies")) or []:
                    if str(rp.get("rpid")) == str(rpid):
                        return reply_is_liked(rp)

        for pn in range(1, COMMENT_SWEEP_MAX_PAGES + 1):
            pace(2.0)
            list_url = top_level_reply_list_url(oid, pn)
            req_d = urllib.request.Request(list_url, headers=headers)
            with urllib.request.urlopen(req_d, timeout=30) as resp_d:
                dd = json.loads(resp_d.read().decode("utf-8"))
            replies = (dd.get("data") or {}).get("replies") or []
            for rp in replies:
                if str(rp.get("rpid")) == str(rpid):
                    return reply_is_liked(rp)
            if len(replies) < COMMENT_LIST_PAGE_SIZE:
                break
        return resolve_from_msgfeed(oid, rpid)
    except Exception as detail_err:  # noqa: BLE001
        print(f"  ⚠️状态复核失败 rpid={rpid}: {detail_err}", flush=True)
        return None


def send_like(oid, rpid):
    pace(2.0)
    payload = {"oid": oid, "type": 1, "rpid": rpid, "action": 1, "csrf": csrf}
    body = urllib.parse.urlencode(payload).encode()
    req2 = urllib.request.Request(
        "https://api.bilibili.com/x/v2/reply/action",
        data=body,
        headers={**headers, "Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(req2, timeout=30) as resp2:
        return json.loads(resp2.read().decode("utf-8"))


try:
    from yt_comment_automation import notify
    def save_review_candidates() -> dict:
        payload = like_review.merge_candidates(review_candidates.values(), REVIEW_PATH)
        counts = like_review.summarize(payload)
        return {
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "count": counts.get("pending", 0),
            "total": counts.get("total", 0),
            "counts": counts,
            "candidates": list(review_candidates.values()),
        }

    def apply_approved_likes(path: str) -> dict:
        """执行 Codex 审核通过的点赞；每次 action 前重新确认当前未赞。"""
        def resolve_candidate(oid, rpid):
            return resolve_real_liked(
                oid,
                rpid,
                root_id=root_id_by_rpid.get(str(rpid), ""),
                root_page=root_page_by_rpid.get(str(rpid)),
            )

        return like_review.apply_approved(
            resolve_candidate,
            send_like,
            path,
            liked_set=liked_set,
            save_liked_set=save_liked_set,
            sleep=time.sleep,
        )

    RUN_TS = notify.beijing_now()
except Exception:  # noqa: BLE001
    RUN_TS = time.strftime("%Y-%m-%d %H:%M:%S")
if len(sys.argv) >= 3 and sys.argv[1] == "--apply":
    apply_result = apply_approved_likes(sys.argv[2])
    liked_n = apply_result.get("liked", 0)
    skipped_n = apply_result.get("skipped", 0)
    failed_n = apply_result.get("failed", 0)
    summary = f"汇总: 点赞 {liked_n} | 已赞跳过 {skipped_n} | 失败 {failed_n}"
    print(summary, flush=True)
    if liked_n or failed_n:
        try:
            notify.send_feishu_message(
                notify.build_like_action_brief(
                    apply_result.get("executed", []),
                    summary=summary,
                    files=[
                        "like_fans.py",
                        "yt_comment_automation/like_review.py",
                        "data/like_review.json",
                        "data/liked_rpids.json",
                    ],
                    tests=[
                        "action 前 resolve_real_liked 真实点赞状态复核",
                        f"like_fans.py --apply → 点赞 {liked_n} | 跳过 {skipped_n} | 失败 {failed_n}",
                    ],
                    failures=[
                        f"rpid={row.get('rpid', '')} result={row.get('result', row.get('status', ''))} error={row.get('error', '')}"
                        for row in apply_result.get("executed", [])
                        if row.get("status") == "failed" or row.get("result") in {"exception", "api_error", "verify_unavailable"}
                    ],
                )
            )
        except Exception as err:  # noqa: BLE001
            print(f"飞书通知失败: {err}", flush=True)
    if liked_n:
        try:
            success_brief = notify.build_like_success_brief(
                apply_result.get("executed", [])
            )
            if success_brief:
                sent, detail = notify.send_terminal_success_message(success_brief)
                if not sent:
                    print(f"点赞成功终态通知失败: {detail}", flush=True)
        except Exception as err:  # noqa: BLE001
            print(
                f"点赞成功终态通知异常: {type(err).__name__}",
                flush=True,
            )
    raise SystemExit(0 if failed_n == 0 else 1)

print(f"==== 点赞任务 run {RUN_TS} ====", flush=True)

liked, skipped_liked, skipped_self, failed = [], [], [], []


def process_items(items):
    """处理一页 msgfeed 条目，返回本页新增或待刷新候选数。"""
    new_likes = 0
    for it in items:
        replyer = str((it.get("user") or {}).get("mid") or "")
        item = it.get("item") or {}
        content = item.get("source_content", "")
        rpid = item.get("source_id")
        oid = item.get("subject_id")

        # 自己的回复：排除并落日志（mid 一律按字符串比较）
        if replyer == OWNER_MID:
            skipped_self.append(content)
            print(f"  ⊘自己排除 mid={replyer} {content[:30]!r}", flush=True)
            continue

        if item.get("like_state") == 1:
            skipped_liked.append(content)
            if str(rpid) not in liked_set:
                liked_set.add(str(rpid))
                save_liked_set()
            print(f"  =已赞跳过 rpid={rpid} {content[:30]!r}", flush=True)
            continue
        key = str(rpid)
        existing_status = review_statuses.get(key)
        if key in liked_set or existing_status == "applied":
            real = resolve_real_liked(oid, rpid, root_id=item.get("root_id", ""))
            if real is True:
                if key not in liked_set:
                    liked_set.add(key)
                    save_liked_set()
                skipped_liked.append(content)
                print(f"  =已赞跳过 rpid={rpid} {content[:30]!r}", flush=True)
                continue
            if real is None:
                skipped_liked.append(content)
                print(f"  ?复核不到按跳过(宁漏勿撤) rpid={rpid} {content[:30]!r}", flush=True)
                continue
            if key in liked_set:
                liked_set.discard(key)
                save_liked_set()
            if existing_status == "applied":
                try:
                    like_review.reopen_applied_unliked(
                        [rpid],
                        "消息中心显示未赞且实时复核确认未赞",
                        REVIEW_PATH,
                    )
                except (KeyError, RuntimeError, ValueError) as err:
                    print(f"  ⚠️已执行候选恢复失败 rpid={rpid}: {err}", flush=True)
                    continue
                review_statuses[key] = "pending"
            print(f"  ↻复核确认未赞，补赞 rpid={rpid} {content[:30]!r}", flush=True)

        created = add_review_candidate(
            oid,
            rpid,
            content,
            "msgfeed",
            _bvid_from_uri(item.get("uri", "")) or "",
            item.get("uri", ""),
            root_id=item.get("root_id", ""),
            root_page=item.get("root_page"),
            commenter=(it.get("user") or {}).get("uname")
            or (it.get("user") or {}).get("name", ""),
        )
        if not created:
            continue
        new_likes += 1
        if review_statuses.get(str(rpid)) is None:
            print(f"  ⋯待审核 rpid={rpid} {content[:30]!r}", flush=True)
    return new_likes


def process_sweep_reply(oid, bvid, reply, root_id="", root_page=None):
    """Reconcile comment-sweep hits against their live like flag and local state."""
    mid = str((reply.get("member") or {}).get("mid") or "")
    if mid == OWNER_MID or not reply_is_recent(reply):
        return False

    rpid = reply.get("rpid")
    key = str(rpid)
    content = (reply.get("content") or {}).get("message", "")
    if reply_is_liked(reply):
        remember_liked(rpid)
        return False

    existing_status = review_statuses.get(key)
    if key in liked_set:
        liked_set.discard(key)
        save_liked_set()

    if existing_status == "applied":
        try:
            like_review.reopen_applied_unliked(
                [rpid],
                "评论区实时状态确认未赞",
                REVIEW_PATH,
            )
        except (KeyError, RuntimeError, ValueError) as err:
            print(f"  ⚠️已执行候选恢复失败 rpid={rpid}: {err}", flush=True)
            return False
        review_statuses[key] = "pending"
        print(f"  ↻评论区复核确认未赞，恢复候选 rpid={rpid}", flush=True)

    created = add_review_candidate(
        oid,
        rpid,
        content,
        f"sweep:{bvid}",
        bvid,
        root_id=root_id,
        root_page=root_page,
        commenter=(reply.get("member") or {}).get("uname", ""),
    )
    if created and existing_status is None:
        print(f"  ⋯待审核(评论区补扫 {bvid}) rpid={rpid} {content[:30]!r}", flush=True)
    return created


# 1. 游标翻页：完整扫描到末页或安全上限，避免第一页已赞掩盖后续漏赞。
all_items = []
sweep_items = []
pages, page_cursors = fetch_msgfeed_pages(include_cursors=True)
sweep_page_indices = recent_msgfeed_sweep_pages(page_cursors)
for page, items in enumerate(pages, 1):
    all_items.extend(items)
    print(f"第{page}页消息: {len(items)} 条", flush=True)
    for it in items:
        ii = it.get("item") or {}
        if ii.get("subject_id") is not None:
            item_uri[ii["subject_id"]] = ii.get("uri", "")
    page_new_likes = process_items(items)
    # 近24小时消息页中的视频都补扫折叠评论；其他历史页仅在发现未赞项时加入。
    if page - 1 in sweep_page_indices or page_new_likes:
        sweep_items.extend(items)
page_count = len(pages)
total_items = len(all_items)

# 2. 评论区补扫：折叠评论（纯表情等）可能不进 msgfeed，msgfeed 聚合也只显示
#    同会话最新一条。消息流可能滞后，因此所有已知自家视频都进入轮换补扫。
feed_video_oids = collect_video_oids(sweep_items)
video_oids = bvids_to_oids(OWN_BVIDS)
for bvid, oid in feed_video_oids.items():
    video_oids.setdefault(bvid, oid)

sweep_page_limit_hits = []
nested_page_task_map = {}
run_slot = int(time.time() // SWEEP_ROTATION_SECONDS)
active_videos = select_active_videos(
    video_oids,
    feed_video_oids,
    PRIORITY_OWN_BVIDS,
    COMMENT_SWEEP_MAX_TOP_LEVEL_VIDEOS,
    MSGFEED_VIDEO_PRIORITY_MAX,
    run_slot,
)
sweep_pages_scanned = 0
top_level_pages_scanned = 0
for pn in range(1, COMMENT_SWEEP_MAX_PAGES + 1):
    next_active_videos = []
    for video_index, (bvid, oid) in enumerate(active_videos):
        if top_level_pages_scanned >= COMMENT_SWEEP_MAX_TOP_LEVEL_PAGES:
            break
        try:
            pace(2.0)
            sweep_pages_scanned += 1
            top_level_pages_scanned += 1
            sweep_url = top_level_reply_list_url(oid, pn)
            req3 = urllib.request.Request(sweep_url, headers=headers)
            with urllib.request.urlopen(req3, timeout=30) as resp3:
                d3 = json.loads(resp3.read().decode("utf-8"))
        except Exception as sweep_err:  # noqa: BLE001
            print(f"  ⚠️评论区读取失败 {bvid} pn={pn}: {sweep_err}", flush=True)
            continue
        replies = (d3.get("data") or {}).get("replies") or []
        for rp in replies:
            process_sweep_reply(oid, bvid, rp)
            root_rpid = rp.get("rpid")
            preview_replies = rp.get("replies") or []
            for child in preview_replies:
                process_sweep_reply(
                    oid, bvid, child, root_id=root_rpid, root_page=1
                )
            for task in nested_reply_page_tasks(bvid, oid, rp):
                task_key = (str(oid), str(task[2]), int(task[3]))
                nested_page_task_map.setdefault(task_key, task)
        if len(replies) == COMMENT_LIST_PAGE_SIZE:
            if pn < COMMENT_SWEEP_MAX_PAGES:
                next_active_videos.append((bvid, oid))
            else:
                sweep_page_limit_hits.append(bvid)
    active_videos = next_active_videos
    if (
        top_level_pages_scanned >= COMMENT_SWEEP_MAX_TOP_LEVEL_PAGES
        or not active_videos
    ):
        break

selected_nested_tasks = rotating_window(
    list(nested_page_task_map.values()),
    min(
        COMMENT_SWEEP_MAX_NESTED_PAGES,
        max(0, COMMENT_SWEEP_MAX_TOTAL_PAGES - sweep_pages_scanned),
    ),
    run_slot,
    key=lambda task: (
        int(task[3]),
        str(task[0]),
        str(task[1]),
        str(task[2]),
    ),
)
nested_pages_scanned = 0
for bvid, oid, root_id, root_page in selected_nested_tasks:
    try:
        sweep_pages_scanned += 1
        nested_pages_scanned += 1
        detail_data = fetch_nested_reply_page(oid, root_id, root_page)
    except Exception as detail_err:  # noqa: BLE001
        print(
            f"  ⚠️楼中楼读取失败 {bvid} root={root_id} pn={root_page}: {detail_err}",
            flush=True,
        )
        continue
    if detail_data.get("code") not in (None, 0):
        print(
            f"  ⚠️楼中楼接口返回错误 {bvid} root={root_id} pn={root_page} "
            f"code={detail_data.get('code')}",
            flush=True,
        )
        continue
    nested_replies = (detail_data.get("data") or {}).get("replies") or []
    for child in nested_replies:
        process_sweep_reply(
            oid, bvid, child, root_id=root_id, root_page=root_page
        )

if sweep_page_limit_hits:
    print(
        "⚠️评论区补扫达到单视频页数上限的数量: "
        f"{len(sweep_page_limit_hits)} / {len(video_oids)}",
        flush=True,
    )
print(
    f"评论区补扫: 视频 {len(video_oids)} 个 / 页面 {sweep_pages_scanned} 页 "
    f"(顶层 {top_level_pages_scanned} / 楼中楼 {nested_pages_scanned})",
    flush=True,
)
print(
    f"评论区来源: 消息中心视频 {len(feed_video_oids)} / 已知自家视频 "
    f"{len(OWN_BVIDS)} (近3天优先 {min(len(PRIORITY_OWN_BVIDS), OWN_VIDEO_PRIORITY_MAX)} "
    f"/ 消息中心优先 {MSGFEED_VIDEO_PRIORITY_MAX})",
    flush=True,
)

review_payload = save_review_candidates()
review_summary = f"点赞候选待 Codex 审核: {review_payload['count']} 条，文件: {REVIEW_PATH}"
print(review_summary, flush=True)
print(f"翻页: {page_count} 页 / {total_items} 条", flush=True)
