# yt-comment-automation

给 B 站合集视频的评论区自动发布「YouTube 时间戳歌轴」评论的工具。

> WDC 每小时触发 GitHub Action 抓取视频与评论区原始 JSON；Codex 增量心跳当前未启用，恢复时按每小时检查增量并推进待审、运维与修复。只有“视频增量 + 时间戳歌单增量/四类重审条件”同时成立时才进入内容审核。点赞由 WDC 独立脚本每 20 分钟自动执行。

B 站投稿简介第一行通常是 `https://youtu.be/<id>`（对应油管原视频）。本项目自动：

1. **检测合集更新**：读取 B 站 UGC 合集（ugc_season）全部视频，对比上次快照找出新增
2. **抓取油管评论区**：无 cookie，纯 urllib 拉取评论 + 简介 + 章节
3. **增量判定与审核队列**：GitHub Action 返回同轮原始 JSON，WDC 清洗并写入 `data/codex_review/*.json`；单视频抓取失败时按精确 YouTube ID 检查远端归档歌单，可信精确归档直接自动发布，无归档才进入审核队列
4. **本地规则生成草稿**：结构化来源先由本地规则生成候选，无法确定的原始时间戳交给 Codex 复核
5. **审核后发布 + 飞书通知**：Codex 批准后由 WDC 发布；超长评论自动切分主评论 + 楼中楼续写
   （B 站链接 / 油管链接 / 评论时间 / 歌曲数量）
   验证通过的评论终态只发送 ✅、B 站/YouTube 链接、最终歌单、rpids 和报告时间；点赞终态只发送成功条目的 rpid/content 行。

YouTube 内容证据来自 WDC 触发的 GitHub Action 同轮原始返回；`dev/wdc_incremental_cycle.sh`
负责 dispatch、等待 payload、同步和 cache-only 清洗。`latest.json` / `previous.json` 保留前后两份
原始审核材料；每次内容处理结束后仍清空
`data/yt_raw/*.info.json`、`history/`、`fetch_times.json` 和 `yt_comment_ids.json`，下一轮没有旧内容可读。
单个 Action 视频失败会出现在同轮 payload 的 `failures` 中，即使整个 Action 显示成功。
此时 WDC 仍会按 YouTube ID 检查已配置的 `song_serch_lyrics` 只读归档；精确可信命中直接发布并真实回读，无归档保留待重抓。
官方 YouTube Data API 是另一条已验证主路径：`YOUTUBE_FETCH_BACKEND=official`
显式启用，key 只存 WDC `private.env`。2026-10-02 已在 WDC 实测
`videos.list` 与 `commentThreads.list` 均返回 HTTP 200；不使用未配置的 GitHub secret。

## 目录结构

```
yt_comment_automation/
  collections.py   B站合集抓取 + 新增检测
  yt_fetch.py      油管评论/简介抓取（无 cookie；内容结果仅在当前调用内存中使用）
  clean.py         本地规则清洗：时间戳/歌名/歌手提取
  bili_comment.py  B站评论：cookie 加载、已有评论检测、发布
  notify.py        飞书文本与文件消息
send_feishu_file.py  通过本项目飞书机器人发送本地文件
  pipeline.py      管道编排（增量/全量/指定）
  cli.py           命令行入口
  incremental.py   原始评论/简介哈希与四类重审触发
  config.py        配置（环境变量 + private.env）
dev/
  wdc_incremental_cycle.sh  WDC 每小时 Action 周期
  incremental_audit.py      原始前后 JSON 一致性审计
  like_success_audit.py     点赞队列/成功率审计
tests/
  test_clean.py    清洗规则单元测试
```

补充文档：

- `docs/AUTOMATION_BACKGROUND.md`：独立定时任务的持久背景与每轮流程。
- `docs/HANDOVER.md`：部署、数据、验证纪律和历史事故交接。
- `RULES.md`：评论清洗规则权威文档。

## 使用

```bash
# 0. 配置（复制 private.env.example → private.env 填入真实值；敏感项也可用环境变量）
cp private.env.example private.env

# 1. 只读扫描：列出合集视频与新增
python -m yt_comment_automation.cli scan

# 2. 干跑：处理 N 个视频但不发布不通知（预览将发布的评论）
python -m yt_comment_automation.cli dry-run --limit 3

# 3. 指定视频干跑
python -m yt_comment_automation.cli dry-run --bvid BV1ixuN6AExD

# 4. 正式运行：增量（只处理新增 + 未发布存量），写入 Codex 审核队列
python -m yt_comment_automation.cli run --mode incremental

# 5. 正式运行：全量（处理快照内所有未发布视频），写入 Codex 审核队列
python -m yt_comment_automation.cli run --mode full

# 6. Codex 审核命令（在 WDC 运行；批准后再执行 apply）
python -m yt_comment_automation.review_cli list --status pending
python -m yt_comment_automation.review_cli record-check --bvid BV1xxx --source wdc:latest --source song_serch_lyrics:2026-10-25 --result no_structured_songlist --detail "已查，未找到结构化歌单"
python -m yt_comment_automation.review_cli approve --bvid BV1xxx --messages-file messages.json
python -m yt_comment_automation.review_cli apply --bvid BV1xxx
python -m yt_comment_automation.review_cli reconcile-published --bvid BV1xxx --rpid 123456789
python -m yt_comment_automation.review_cli mark-user-owned --bvid BV1xxx --reason "用户确认忽略" --user-approval "用户原话"
python -m yt_comment_automation.review_cli reopen-rejected --bvid BV1xxx --reason "恢复未经用户确认的拒绝"

# 7. 历史维护 CLI 示例（非 Codex/Dot 的例行操作；不主动执行）
# 点赞生产作业只由 WDC 的既有定时触发；Dot 仅维护 cookie 登录健康。
python3 like_auto.py --max-count 10 --rounds 8
python -m yt_comment_automation.like_review_cli reopen-rejected --rpid 123 --reason "恢复未经用户确认的拒绝"
```

`rejected` is a user-authorized terminal state. The CLI requires the user's explicit approval text and refuses to reject without it; automated heartbeats must leave unresolved candidates `pending` instead.

The same terminal-state gate applies to the like review queue: `like_review_cli reject` requires `--user-approval`, and `reopen-rejected` restores old unapproved rejections without starting a like action.

`record-check` records bounded WDC/song_serch_lyrics source checks without changing a pending item's state. Pending refreshes preserve the latest check and its bounded history, so a missing structured list is visible as reviewed evidence instead of an untracked stale item.

`review_cli apply` publishes and verifies the Bilibili comment before sending the Feishu notice. Its JSON output and saved review item include the song count, published `rpids`, segment count, comment verification, and `feishu_notification` status (`sent`, `failed`, `unknown`, or `not_attempted`) with response detail. An `unknown` notification is not retried automatically because the message may already have been delivered.

## 配置项（private.env / 环境变量）

| 变量 | 说明 |
|---|---|
| `BILI_COOKIE_FILE` | B站投稿 cookie（biliup 格式 JSON，含 SESSDATA/bili_jct/DedeUserID） |
| `COLLECTION_ANCHORS` | 合集锚点 BV 号，逗号分隔（合集内任意视频 BV 号） |
| `COLLECTION_NAMES` | 合集显示名（可选） |
| `OWNER_MID` | 发布账号 mid（用于跳过已发布检测） |
| `CODEX_SCOPE_START_DATE` | Codex 接手范围起始日期，默认 `2026-10-02`；只处理该日及之后的视频 |
| `CODEX_SCOPE_BVIDS` | 手工点名、必须纳入范围的 BVID，逗号分隔 |
| `FEISHU_APP_ID` / `FEISHU_APP_SECRET` / `MY_FEISHU_OPEN_ID` | 当前项目 `yt-comment-automation` 飞书机器人；不读取旧 bridge |
| `YOUTUBE_API_KEY` | 已在 WDC 实测通过的 YouTube Data API v3 key；只存 WDC `private.env`，不写入 Git 或 GitHub Actions secret |
| `YOUTUBE_FETCH_BACKEND` | `official`（显式启用已验证 API 主路径）、`auto`（Innertube，429 且有 key 时恢复） |
| `YOUTUBE_FETCH_MODE` | WDC 管线固定 `cache_only`；内容来自同轮 Action payload |
| `SONG_SERCH_LYRICS_ROOT` | WDC 上 `song_serch_lyrics` 只读克隆路径；按精确 YouTube ID 提供归档歌单备用来源 |
| `YOUTUBE_REQUEST_MIN_GAP_SECONDS` | YouTube 相邻请求最小间隔；GitHub Action workflow 使用 3 秒 |
| `DRY_RUN` | 默认 1 只干跑（CLI run 命令读取） |

## 飞书文件发送

需要把本地结果文件交付给当前用户时，可在 WDC 仓库根目录运行：

```bash
python3 send_feishu_file.py /absolute/path/to/result.md
```

此入口使用本项目 `private.env` 中的 `FEISHU_APP_ID`、`FEISHU_APP_SECRET` 和 `MY_FEISHU_OPEN_ID`；不复用其他项目或时间线机器人的配置。文件先经 `im/v1/files` 上传，再以 `msg_type=file` 发给配置的收件人。文件必须非空且不超过 30 MB。消息发送 API 不提供幂等键；若发送请求超时、回执不明，不要直接重跑，应先核对飞书消息状态。该入口只发送附件，不发布 B 站评论。

机器人还需申请并开通 `im:resource:upload` 或 `im:resource` 应用身份权限；缺少权限时，文件上传接口会返回 `99991672`。发送器会在错误回执中显示 HTTP 状态、飞书错误码和缺失权限，便于直接处理应用权限配置。

## 评论格式与发布规则

- 每行严格 `时间戳 NN. 歌名 - 歌手`（例：`0:03:55 01. バラライカ - 月島きらり`）
- 无空行；无歌手条目可直接输出为 `时间戳 NN. 歌名`。结构化 SETLIST 足以确认列出的歌名为歌曲；歌手信息按需补充，不要求额外检索，也不得因缺歌手卡住整条歌单
- 时间戳统一 `H:MM:SS` 带小时位，全角转半角
- 超过 900 字符自动切分：第一条发主评论，后续段以楼中楼（root/parent 回复）续写

## 跳过与幂等

- 已发布过「时间戳歌轴评论」的视频自动跳过（按 owner mid + 评论内容含 ≥3 条时间戳编号判定）
- 处理记录存 `data/processed.json`，合集快照存 `data/collections_snapshot.json`，可安全重跑
- 油管原始 JSON 不保留到下一轮；管线结束即清空 `data/yt_raw` 与 history

## 机密与安全

- `private.env`、`runtime/`、`data/` 已在 `.gitignore` 中排除，**不会上传任何 cookie / API Key / IP**
- WDC GitHub token 存在 `/root/.secrets/github-token`，不得写入仓库、日志或通知
- 私人 GitHub 仓库读取和 Action dispatch 使用现有 token/SSH，不再要求用户重复提供凭据
- 无第三方运行时依赖（标准库 urllib/re/json），测试用 pytest
- 评论删除只允许通过本项目的 `review_cli cleanup-retry-without-artist` / `review.py` 调用 `bili_comment.delete_comment`；禁止手工 `curl`、直连 `reply/del` 或绕过门禁的脚本。
- 需要只删除不重发时使用 `review_cli cleanup-retry-without-artist --delete-only`；仍执行 bvid/rpid/cookie/账号归属和目标内容回读门禁。
- 删除前必须校验标准 `bvid`、正整数 `rpid`、`bili_jct`、cookie `DedeUserID == OWNER_MID`，并两次回读视频 `aid` 与目标 `rpid` 的账号归属；目标必须是同一视频下本账号评论。任何一项无法确认即拒绝删除。
- 不得删除其他人的评论，也不得用删除动作做网络测试；无法完整验证归属时保持原状并报告。

## 2026-12-25 归档自动发布

WDC 原有每小时任务优先使用精确 YouTube ID 的 GitHub 归档起止索引，对未发评稿件直接代码发布，无需 AI 审核，保留已有评论和真实回读。无有效归档沿用原始 JSON 审核。详见 AGENTS.md、RULES.md、docs/OPS_CURRENT.md。

所有非标准分P名必须读取真实视频详情补齐日期及来源ID；正向详情缓存6小时，缺失来源保留重查。迟到归档独立追踪，不受已发布账本阻塞。
