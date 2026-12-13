"""给消息中心「回复我的」粉丝回复点赞（带游标翻页）。

规则（用户规格）：
- 从 msgfeed 第一页开始，按游标一直扫描到末页或 10 页安全上限；
  不能因为第一页全是已赞/重复就跳过后面可能存在的历史漏赞；
  游标参数 id/reply_time 来自用户 HAR 实录；
- 已赞跳过（跳过明细只进日志，不发飞书）；自己的回复排除；
- reply/action 是 toggle：只有确认「当前未赞」才发 action，绝不盲发（盲发会把赞取消）；
- 接口里 mid 是字符串：比较一律 str() 归一，否则自己排除永不生效；
- 只从消息中心「回复我的」提醒生成候选；不轮扫视频评论区；
- 待审核候选只写本地队列和日志，不发飞书；只有点赞执行结果才通知；
"""
import json
import re
import sys
import time
import urllib.parse
import urllib.request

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
comment_metadata_by_rpid: dict[str, dict] = {}


def remember_comment_metadata(reply):
    """Keep metadata already returned by live comment-state verification."""
    if not isinstance(reply, dict):
        return
    rpid = str(reply.get("rpid") or "").strip()
    if not rpid:
        return
    metadata = {}
    member = reply.get("member") or {}
    if isinstance(member, dict):
        commenter = str(member.get("uname") or "").strip()
        if commenter:
            metadata["commenter"] = commenter
    try:
        ctime = int(reply.get("ctime") or 0)
    except (TypeError, ValueError):
        ctime = 0
    if ctime > 0:
        metadata["ctime"] = ctime
    content = reply.get("content") or {}
    if isinstance(content, dict):
        message = str(content.get("message") or "").strip()
        if message:
            metadata["content"] = message
    if metadata:
        comment_metadata_by_rpid.setdefault(rpid, {}).update(metadata)


def attach_like_comment_metadata(rows):
    """Enrich successful-like rows from comment objects read during verification."""
    for row in rows:
        if not isinstance(row, dict):
            continue
        metadata = comment_metadata_by_rpid.get(str(row.get("rpid") or ""), {})
        for field in ("commenter", "content"):
            if not str(row.get(field) or "").strip() and metadata.get(field):
                row[field] = metadata[field]
        if metadata.get("ctime"):
            row["ctime"] = metadata["ctime"]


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


def _bvid_from_uri(uri: str) -> str | None:
    m = re.search(r"/video/(BV[0-9A-Za-z]{10})", uri or "")
    return m.group(1) if m else None


def msgfeed_commenter(entry):
    """Read the commenter display name from Bilibili msgfeed user fields."""
    item = entry.get("item") or {}
    users = (entry.get("user"), item.get("user"), item.get("member"))
    for user in users:
        if not isinstance(user, dict):
            continue
        for field in ("nickname", "uname", "name"):
            name = str(user.get(field) or "").strip()
            if name:
                return name
    return ""


BASE_MSGFEED = (
    "https://api.bilibili.com/x/msgfeed/reply?platform=web&build=0&mobi_app=web&web_location=0.0"
)
MSGFEED_MAX_PAGES = 10
COMMENT_LIST_SORT = 0
COMMENT_LIST_PAGE_SIZE = 20
COMMENT_VERIFY_MAX_PAGES = 5
COMMENT_NESTED_PAGE_SIZE = 20


def top_level_reply_verification_url(oid, pn):
    """Build a page URL used only to verify an existing msgfeed candidate."""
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
):
    """Scan only the Bilibili message-center feed, up to its cursor/page cap."""
    cursor_id = cursor_time = None
    pages = []
    for _ in range(max_pages):
        items, cursor = fetch_page(cursor_id, cursor_time)
        pages.append(items)
        cur = cursor or {}
        if cur.get("is_end"):
            break
        next_id, next_time = cur.get("id"), cur.get("time")
        if next_id is None or next_time is None:
            break
        cursor_id, cursor_time = next_id, next_time
    return pages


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
                        remember_comment_metadata(rp)
                        return reply_is_liked(rp)
                page = data.get("page") or {}
                root_reply = data.get("root") or {}
                count = page.get("count") or root_reply.get("rcount") or len(replies)
                total_pages = min(
                    max(1, nested_reply_page_count(count)),
                    COMMENT_VERIFY_MAX_PAGES,
                )
                page_numbers = range(2, total_pages + 1)
            for page_number in page_numbers:
                dd = fetch_nested_reply_page(oid, root, page_number)
                for rp in ((dd.get("data") or {}).get("replies")) or []:
                    if str(rp.get("rpid")) == str(rpid):
                        remember_comment_metadata(rp)
                        return reply_is_liked(rp)

        for pn in range(1, COMMENT_VERIFY_MAX_PAGES + 1):
            pace(2.0)
            list_url = top_level_reply_verification_url(oid, pn)
            req_d = urllib.request.Request(list_url, headers=headers)
            with urllib.request.urlopen(req_d, timeout=30) as resp_d:
                dd = json.loads(resp_d.read().decode("utf-8"))
            replies = (dd.get("data") or {}).get("replies") or []
            for rp in replies:
                if str(rp.get("rpid")) == str(rpid):
                    remember_comment_metadata(rp)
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

        result = like_review.apply_approved(
            resolve_candidate,
            send_like,
            path,
            liked_set=liked_set,
            save_liked_set=save_liked_set,
            sleep=time.sleep,
            eligible_sources={"msgfeed"},
        )
        attach_like_comment_metadata(result.get("executed") or [])
        return result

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
    """处理一页消息中心提醒，只从其中生成点赞候选。"""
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
            commenter=msgfeed_commenter(it),
        )
        if not created:
            continue
        if review_statuses.get(str(rpid)) is None:
            print(f"  ⋯待审核 rpid={rpid} {content[:30]!r}", flush=True)


# 只从消息中心「回复我的」提醒发现点赞候选，不轮扫视频评论区。
pages = fetch_msgfeed_pages()
page_count = len(pages)
total_items = 0
for page, items in enumerate(pages, 1):
    total_items += len(items)
    print(f"第{page}页消息: {len(items)} 条", flush=True)
    for it in items:
        item = it.get("item") or {}
        if item.get("subject_id") is not None:
            item_uri[item["subject_id"]] = item.get("uri", "")
    process_items(items)

review_payload = save_review_candidates()
review_summary = f"点赞候选待 Codex 审核: {review_payload['count']} 条，文件: {REVIEW_PATH}"
print(review_summary, flush=True)
print(f"翻页: {page_count} 页 / {total_items} 条", flush=True)
