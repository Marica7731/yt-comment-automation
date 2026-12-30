"""B站评论相关：cookie 加载、检测已有评论、发布评论。"""
from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass

from . import config

VIEW_API = "https://api.bilibili.com/x/web-interface/view"
REPLY_LIST_API = "https://api.bilibili.com/x/v2/reply"
REPLY_DETAIL_API = "https://api.bilibili.com/x/v2/reply/reply"
REPLY_ADD_API = "https://api.bilibili.com/x/v2/reply/add"
REPLY_DEL_API = "https://api.bilibili.com/x/v2/reply/del"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)


@dataclass
class BiliComment:
    rpid: str
    mid: str
    uname: str
    ctime: int
    like: int
    message: str


def load_cookie_map(path: str | None = None) -> dict[str, str]:
    """读取 biliup 格式 cookie JSON 或 Cookie 头文本。"""
    path = path or config.cookie_file()
    raw = open(path, encoding="utf-8").read().strip()
    if not raw:
        raise RuntimeError(f"cookie 文件为空: {path}")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return parse_cookie_header(raw)
    cookies: dict[str, str] = {}
    items = None
    if isinstance(data, dict):
        items = ((data.get("cookie_info") or {}).get("cookies")) or data.get("cookies")
        if isinstance(data.get("cookie"), str):
            cookies.update(parse_cookie_header(data["cookie"]))
    elif isinstance(data, list):
        items = data
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and item.get("name") and item.get("value"):
                cookies[str(item["name"])] = str(item["value"])
    elif isinstance(items, dict):
        cookies = {str(k): str(v) for k, v in items.items() if v}
    missing = [k for k in ("SESSDATA", "bili_jct", "DedeUserID") if not cookies.get(k)]
    if missing:
        raise RuntimeError(f"cookie 缺少必要字段: {', '.join(missing)}")
    return cookies


def parse_cookie_header(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in text.split(";"):
        if "=" not in part:
            continue
        name, _, value = part.partition("=")
        name = name.strip()
        value = value.strip()
        if name and value:
            out[name] = value
    return out


def cookie_header(cookies: dict[str, str]) -> str:
    return "; ".join(f"{k}={v}" for k, v in cookies.items())


def _request_json(url: str, cookies: dict[str, str], referer: str, data: dict | None = None) -> dict:
    # 跨进程共享节流：与 YouTube 抓取、点赞脚本共用同一个最小间隔时钟
    # （风控看的是出口 IP 的对外请求总速率，不是单进程速率）
    from .req_pace import pace

    pace(2.0)
    headers = {
        "User-Agent": UA,
        "Referer": referer,
        "Cookie": cookie_header(cookies),
    }
    body = None
    if data is not None:
        body = urllib.parse.urlencode(data).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=body, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def get_aid(bvid: str, cookies: dict[str, str]) -> int:
    data = _request_json(f"{VIEW_API}?bvid={bvid}", cookies, "https://www.bilibili.com/")
    if data.get("code") != 0:
        raise RuntimeError(f"view 接口异常 {bvid}: {data.get('message')}")
    return int(data["data"]["aid"])


def get_video_owner_mid(bvid: str, cookies: dict[str, str]) -> str:
    """通过带 cookie 的视频信息读取确认视频所属账号。"""
    data = _request_json(f"{VIEW_API}?bvid={bvid}", cookies, "https://www.bilibili.com/")
    if data.get("code") != 0:
        raise RuntimeError(f"view 接口异常 {bvid}: {data.get('message')}")
    owner_mid = str(((data.get("data") or {}).get("owner") or {}).get("mid") or "").strip()
    if not owner_mid:
        raise RuntimeError(f"view 接口缺少 owner.mid: {bvid}")
    return owner_mid


def list_comments(bvid: str, cookies: dict[str, str], max_pages: int = 3) -> list[BiliComment]:
    """拉取视频顶层评论（不包含楼中楼）。"""
    aid = get_aid(bvid, cookies)
    out: list[BiliComment] = []
    for page in range(1, max_pages + 1):
        url = f"{REPLY_LIST_API}?type=1&oid={aid}&sort=2&pn={page}&ps=20"
        data = _request_json(url, cookies, f"https://www.bilibili.com/video/{bvid}")
        if data.get("code") != 0:
            raise RuntimeError(f"评论列表接口异常 {bvid}: code={data.get('code')} msg={data.get('message')}")
        replies = ((data.get("data") or {}).get("replies")) or []
        if not replies:
            break
        for rep in replies:
            out.append(
                BiliComment(
                    rpid=str(rep.get("rpid", "")),
                    mid=str((rep.get("member") or {}).get("mid", "")),
                    uname=(rep.get("member") or {}).get("uname", ""),
                    ctime=int(rep.get("ctime", 0)),
                    like=int(rep.get("like", 0)),
                    message=(rep.get("content") or {}).get("message", "") or "",
                )
            )
    return out


def ensure_no_own_comment_for_publish(bvid: str, cookies: dict[str, str], max_pages: int = 3) -> None:
    """Fail closed on owner comments or incomplete top-level pagination before a POST."""
    _ensure_exact_own_comment_set(bvid, cookies, set(), max_pages)


def ensure_exact_own_comments_for_replacement(
    bvid: str, cookies: dict[str, str], expected_rpids: set[str], max_pages: int = 3
) -> None:
    """Require a complete top-level listing with exactly the authorized deletion targets."""
    if not expected_rpids or any(not re.fullmatch(r"[1-9][0-9]*", rpid) for rpid in expected_rpids):
        raise RuntimeError(f"{bvid} 缺少可确认的顶层删除目标")
    _ensure_exact_own_comment_set(bvid, cookies, expected_rpids, max_pages)


def _ensure_exact_own_comment_set(
    bvid: str, cookies: dict[str, str], expected_rpids: set[str], max_pages: int
) -> None:
    owner = str(config.owner_mid())
    if not owner or str(cookies.get("DedeUserID", "")) != owner:
        raise RuntimeError(f"{bvid} 评论账号校验失败，拒绝发布")
    aid = get_aid(bvid, cookies)
    if expected_rpids and (type(aid) is not int or aid <= 0):
        raise RuntimeError(f"{bvid} 非法视频 aid，拒绝替换")
    seen: set[str] = set()
    expected_count = None
    found_owner: set[str] = set()
    for page in range(1, max_pages + 1):
        url = f"{REPLY_LIST_API}?type=1&oid={aid}&sort=2&pn={page}&ps=20"
        data = _request_json(url, cookies, f"https://www.bilibili.com/video/{bvid}")
        payload = data.get("data") if isinstance(data, dict) and data.get("code") == 0 else None
        def incomplete():
            raise RuntimeError(f"{bvid} 评论列表未完整检查，拒绝发布")
        def check_owner(rep):
            if not isinstance(rep, dict):
                incomplete()
            member = rep.get("member")
            mid = str(member.get("mid") or "") if isinstance(member, dict) else ""
            rpid = str(rep.get("rpid") or "")
            if not mid or not rpid:
                incomplete()
            if mid == owner:
                if rpid not in expected_rpids:
                    raise RuntimeError(f"{bvid} 本账号已有其他评论，保留原样" if expected_rpids else f"{bvid} 本账号已有评论，保留原样")
                found_owner.add(rpid)
            return rpid
        if not isinstance(payload, dict) or "replies" not in payload:
            incomplete()
        replies = payload["replies"]
        upper = payload.get("upper")
        if isinstance(upper, dict) and upper.get("top") is not None:
            check_owner(upper["top"])
        meta = payload.get("page")
        if not isinstance(meta, dict):
            incomplete()
        count, size, num = meta.get("count"), meta.get("size"), meta.get("num")
        if (type(count) is not int or count < 0 or type(size) is not int
                or size != 20 or type(num) is not int or num != page):
            incomplete()
        if expected_count is None:
            expected_count = count
        elif expected_count != count:
            incomplete()
        if replies is None and count == 0:
            replies = []  # explicit null replies is only empty when page metadata proves zero
        if not isinstance(replies, list):
            incomplete()
        for rep in replies:
            rpid = check_owner(rep)
            if rpid in seen:
                incomplete()
            seen.add(rpid)
        if len(replies) != min(size, max(0, count - (page - 1) * size)):
            incomplete()
        if len(seen) == count:
            if found_owner != expected_rpids:
                raise RuntimeError(f"{bvid} 顶层删除目标未完整确认，拒绝替换")
            return
    raise RuntimeError(f"{bvid} 评论列表未完整检查，拒绝发布")


def find_own_comment(bvid: str, cookies: dict[str, str]) -> BiliComment | None:
    """检查本账号（owner）是否已在视频下发布过评论。

    判定：只要评论来自 owner mid 即视为已发过（不管内容、条数、格式）。
    因为自动化只会发歌单评论，rpid 存在 = 已发过 → 跳过，绝无死循环。
    """
    owner_mid = config.owner_mid()
    for comment in list_comments(bvid, cookies):
        if comment.mid == owner_mid:
            return comment
    return None


def find_own_comments(bvid: str, cookies: dict[str, str]) -> list[BiliComment]:
    """返回本账号在该视频下的全部顶层主评论（多P视频会发多条主评论）。"""
    owner_mid = config.owner_mid()
    return [cm for cm in list_comments(bvid, cookies) if cm.mid == owner_mid]


def find_comment_by_rpid(bvid: str, rpid: str, cookies: dict[str, str]) -> dict:
    """按记录的顶层 rpid 只读查询评论是否存在。"""
    clean_bvid = str(bvid or "").strip()
    clean_rpid = str(rpid or "").strip()
    if not re.fullmatch(r"BV[0-9A-Za-z]{10}", clean_bvid):
        raise ValueError(f"非法 bvid，拒绝查询: {bvid!r}")
    if not re.fullmatch(r"[1-9]\d*", clean_rpid):
        raise ValueError(f"非法 rpid，拒绝查询: {rpid!r}")

    aid = get_aid(clean_bvid, cookies)
    url = f"{REPLY_DETAIL_API}?type=1&oid={aid}&root={clean_rpid}&ps=49&pn=1"
    data = _request_json(url, cookies, f"https://www.bilibili.com/video/{clean_bvid}")
    result = {
        "rpid": clean_rpid,
        "exists": False,
        "code": int(data.get("code", -1)),
        "message": str(data.get("message") or ""),
    }
    if result["code"] != 0:
        return result

    payload = data.get("data") or {}
    candidates = [payload.get("root"), *(payload.get("replies") or [])]
    match = next((row for row in candidates if row and str(row.get("rpid", "")) == clean_rpid), None)
    if not match:
        result["message"] = "接口成功但未返回该 rpid"
        return result

    result.update(
        {
            "exists": True,
            "mid": str((match.get("member") or {}).get("mid", "")),
            "ctime": int(match.get("ctime", 0)),
            "like": match.get("like"),
            "reply_count": match.get("rcount"),
            "message": (match.get("content") or {}).get("message", "") or "",
        }
    )
    return result

def post_comment(bvid: str, message: str, cookies: dict[str, str]) -> dict:
    """发布评论到视频。返回接口响应 dict。"""
    aid = get_aid(bvid, cookies)
    bili_jct = cookies.get("bili_jct", "")
    if not bili_jct:
        raise RuntimeError("cookie 缺少 bili_jct，无法发布")
    payload = {
        "type": 1,
        "oid": aid,
        "message": message,
        "plat": 1,
        "csrf": bili_jct,
    }
    return _request_json(REPLY_ADD_API, cookies, f"https://www.bilibili.com/video/{bvid}", payload)


def delete_comment(bvid: str, rpid: str, cookies: dict[str, str]) -> dict:
    """删除本账号在指定视频下的评论；删除前强制复核归属。"""
    clean_bvid = str(bvid or "").strip()
    clean_rpid = str(rpid or "").strip()
    if not re.fullmatch(r"BV[0-9A-Za-z]{10}", clean_bvid):
        raise ValueError(f"非法 bvid，拒绝删除: {bvid!r}")
    if not re.fullmatch(r"[1-9]\d*", clean_rpid):
        raise ValueError(f"非法 rpid，拒绝删除: {rpid!r}")

    bili_jct = str(cookies.get("bili_jct") or "").strip()
    cookie_mid = str(cookies.get("DedeUserID") or "").strip()
    owner_mid = str(config.owner_mid()).strip()
    if not bili_jct:
        raise RuntimeError("cookie 缺少 bili_jct，拒绝删除")
    if not cookie_mid or cookie_mid != owner_mid:
        raise RuntimeError(
            f"cookie 账号 mid={cookie_mid or '缺失'} 与 OWNER_MID={owner_mid} 不一致，拒绝删除"
        )

    aid = get_aid(clean_bvid, cookies)
    if not isinstance(aid, int) or aid <= 0:
        raise RuntimeError(f"非法视频 aid，拒绝删除: {aid!r}")

    own_ids = {
        str(cm.rpid)
        for cm in list_comments(clean_bvid, cookies, max_pages=5)
        if str(cm.mid) == owner_mid
    }
    if clean_rpid not in own_ids:
        raise RuntimeError(
            f"目标 rpid={clean_rpid} 不属于账号 mid={owner_mid} 在 {clean_bvid} 下的评论，拒绝删除"
        )

    # 网络回读完成后再次核对全部关键入参，避免状态变化或串参。
    if clean_bvid != str(bvid).strip() or clean_rpid != str(rpid).strip():
        raise RuntimeError("删除入参在回读后发生变化，拒绝执行")
    if aid <= 0 or str(config.owner_mid()).strip() != cookie_mid:
        raise RuntimeError("删除归属状态在回读后发生变化，拒绝执行")

    # 发送前再次读取 aid 与本账号评论，防止串参、账号切换或目标转属。
    rechecked_aid = get_aid(clean_bvid, cookies)
    rechecked_owner = str(config.owner_mid()).strip()
    rechecked_ids = {
        str(cm.rpid)
        for cm in list_comments(clean_bvid, cookies, max_pages=5)
        if str(cm.mid) == rechecked_owner
    }
    if (
        rechecked_aid != aid
        or rechecked_owner != owner_mid
        or str(cookies.get("DedeUserID") or "").strip() != rechecked_owner
        or clean_rpid not in rechecked_ids
        or not re.fullmatch(r"BV[0-9A-Za-z]{10}", clean_bvid)
        or not re.fullmatch(r"[1-9]\d*", clean_rpid)
    ):
        raise RuntimeError("删除前二次归属复核失败，拒绝执行")

    payload = {
        "type": 1,
        "oid": aid,
        "rpid": clean_rpid,
        "csrf": bili_jct,
    }
    return _request_json(
        REPLY_DEL_API,
        cookies,
        f"https://www.bilibili.com/video/{clean_bvid}",
        payload,
    )


# B站评论长度上限（字符）。官方限制约 1000，保守取 900 留缓冲；
# 参考已发布成功的最长评论 889 字符。超过则自动切分为主评论 + 楼中楼续写。
COMMENT_LENGTH_LIMIT = 900


def split_message_by_lines(message: str, limit: int = COMMENT_LENGTH_LIMIT) -> list[str]:
    """把完整歌单按行切分为不超过 limit 字符的若干段。

    以行（歌曲条目）为单位切割，保持每行完整，不出现半行。
    """
    lines = [line for line in message.splitlines() if line.strip()]
    if not lines:
        return []
    segments: list[str] = []
    current: list[str] = []
    current_len = 0
    for line in lines:
        line_len = len(line)
        if current_len + line_len + 1 > limit and current:
            segments.append("\n".join(current))
            current = []
            current_len = 0
        current.append(line)
        current_len += line_len + 1
    if current:
        segments.append("\n".join(current))
    return segments


def post_comment_with_replies(bvid: str, message: str, cookies: dict[str, str]) -> list[dict]:
    """发布评论；若超长则第一条发主评论，后续段以楼中楼（回复）形式续写。

    返回每段的接口响应 dict 列表。
    注意：B 站对主评论发布后立即回复有限制（12006 没有该评论），
    楼中楼段发布前需延时并重试。
    """
    import time as _time

    segments = split_message_by_lines(message)
    if not segments:
        raise RuntimeError("评论内容为空")
    results: list[dict] = []
    root_rpid = ""
    for idx, segment in enumerate(segments):
        if idx == 0:
            resp = post_comment(bvid, segment, cookies)
        else:
            # 楼中楼回复：root/parent 指向主评论 rpid；发布前等待主评论生效
            aid = get_aid(bvid, cookies)
            bili_jct = cookies.get("bili_jct", "")
            payload = {
                "type": 1,
                "oid": aid,
                "message": segment,
                "root": root_rpid,
                "parent": root_rpid,
                "plat": 1,
                "csrf": bili_jct,
            }
            resp = None
            last_err = ""
            for attempt in range(3):
                _time.sleep(2 * (attempt + 1))  # 主评论刚发出，等待其生效
                resp = _request_json(REPLY_ADD_API, cookies, f"https://www.bilibili.com/video/{bvid}", payload)
                if resp.get("code") == 0:
                    break
                last_err = f"code={resp.get('code')} msg={resp.get('message')}"
                if resp.get("code") in {12006, -101, -403}:  # 可重试错误
                    continue
                break
            if resp is None:
                resp = {"code": -1, "message": f"楼中楼发布失败: {last_err}"}
        results.append(resp)
        if resp.get("code") != 0:
            break
        if idx == 0:
            root_rpid = str((resp.get("data") or {}).get("rpid", ""))
    return results
