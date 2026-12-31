# yt-comment-automation 交接文档

> 最后更新：2026-11-25。本文档面向接手本项目的维护者（人或代理），覆盖架构、部署、数据、机制、坑与验证纪律。接手前必读；当前调度以 `docs/OPS_CURRENT.md` 和 `docs/AUTOMATION_BACKGROUND.md` 为准。

## 1. 项目是什么

自动监控 B 站 6 个合集（直播/直播2/直播3/凛々咲/合集4/直播5，2026-10-25 快照为 660 个自家视频）里的 VTuber 歌枠投稿，抓取对应 YouTube 直播的评论区/简介中的时间戳歌单，清洗成规范格式后作为 B 站评论发布到视频下方，并附带源/发布双时间轴的飞书通知。附带两个附属任务：粉丝回复自动点赞、每日清洗复盘。

- 仓库：`https://github.com/Marica7731/yt-comment-automation`（public，master，无密钥；private.env 被 gitignore）
- 生产：WDC VPS `/opt/yt-comment-automation`；WDC 每小时 dispatch GitHub Action 并跑 cache-only 清洗/原有写入链路；Codex 只消费已完成轮次中需要语义审核的新增评论候选。点赞由 WDC 独立自动执行（每 20 分钟）；每日 22:00/04:00 运维窗口仅做相关评论排查和 cookie 登录健康检查，不审计点赞数据。
- 下游消费：`G:\codex-work\plugin` 的油猴插件 + `RULES.md` 共享确定性清洗规则。

## 2. 部署与调度全景（WDC）

| 任务 | cron | 命令 | 日志 |
|---|---|---|---|
| YouTube 增量 | `0 * * * *`（WDC） | `dev/wdc_incremental_cycle.sh` -> `dev/wdc_run_youtube_action.py` -> `cron_job.sh` | `logs/incremental_*.log`、`logs/run_*.log` |
| 粉丝点赞 | `*/20 * * * *`（WDC） | `like_auto.py --max-count 10 --rounds 8` | `logs/like_auto.log` |
| Codex 增量检查 | 每小时消费 WDC 已完成轮次 | 仅核对新增非归档评论候选，按原审核/发布门禁处理；无新增不重复 dispatch 或写入 | 当前会话 |
| 评论运维／登录健康 | 每日北京 22:00/04:00 | 按需诊断相关评论问题；点赞侧仅检查 cookie 登录与预期账号 | 评论相关日志与必要通知 |

- 运行时数据：`/opt/yt-comment-automation/data/`；飞书凭据：仅从 WDC `/opt/yt-comment-automation/private.env` 或进程环境读取 `FEISHU_APP_ID/FEISHU_APP_SECRET/MY_FEISHU_OPEN_ID`，常规通知使用 `yt-comment-automation`；验证通过的评论成功与实际点赞成功明细额外使用 `FEISHU_SUCCESS_APP_ID/FEISHU_SUCCESS_APP_SECRET/FEISHU_SUCCESS_UNION_ID` 发送给成功终态机器人；B 站 cookie：`private.env` 的 `BILI_COOKIE_FILE` 指向 `/opt/feishupy-vps-wdc-canary/runtime/biliup_cookies.json`；生产链只走 Codex 审核，不配置任何外部模型凭据，禁止读取旧 bridge。
- `private.env` 其他项：`COLLECTION_NAMES=直播,直播2,直播3,凛々咲,合集4,直播5`、`IGNORE_BVIDS`（7 个无歌单/非完整歌单视频，逗号分隔）、`OWNER_MID=3546597260528367`。
- 分P名称未包含日期和 YouTube ID 的合集，可在 `COLLECTION_DETAIL_METADATA_ANCHORS` 配置锚点，按视频详情的投稿日期和简介首行解析。
- **所有 B 站 API 请求必须带 cookie**（裸请求 412，换 UA 没用）。
- 本地对应仓库：`G:\codex-work\yt-comment-automation`。发布流程：本地改 → commit/push → WDC `git pull` → 实跑验证。

## 3. 数据文件清单（data/）

| 文件 | 用途 | 关键性 |
|---|---|---|
| `processed.json` | 已发布 bvid 集合（posted 立即落盘，防崩溃重复发） | 高 |
| `collections_snapshot.json` | 合集视频快照（list 结构，每轮覆盖） | 中 |
| `run_*.json` | 每轮运行明细，含 message 字段（发布内容落盘，复盘用） | 中 |
| `yt_raw/<ytid>.info.json` | 仅允许当前调用临时存在；管线结束必须删除 | 高 |
| `yt_raw/history/` | 禁止保留；每次处理结束整目录删除 | 高 |
| `yt_raw/fetch_times.json` | 处理结束清空；不得作为是否新抓的依据 | 高 |
| `yt_raw/yt_comment_ids.json` | 处理结束清空；不得跨轮影响内容判断 | 高 |
| `incremental_audit/latest.json` | Action 最新同轮原始 payload（description/comments/comment_entries） | 高 |
| `incremental_audit/previous.json` | Action 上一轮原始 payload，用于前后 JSON 审计 | 高 |
| `incremental_state.json` | 评论/简介哈希、时间戳标记与 review decision | 高 |
| `data/liked_rpids.json`（仓库根 data/） | 已点赞 rpid 集合（防 toggle 重复） | 高 |
| `codex_review/*.json` | 歌单待审核/已批准/已发布账本，直接触发不覆盖终态 | 高 |
| `like_review.json` | 无人值守点赞候选、批次、真实 action result | 高 |
| `deleted_dupes.json` | 历史清理记录 | 低 |

## 4. Codex 审核与执行链路

- WDC 每小时 dispatch GitHub Action，等待原始 payload，再由 `cron_job.sh` 以 cache-only 方式清洗并写入 `data/codex_review/<bvid>.json`；状态为 `pending` 时不发布。Action payload 未同步时跳过评论清洗并记录一次失败通知，避免拿旧缓存制造整轮缓存缺失错误。
- 评论候选、YouTube Action 目标和 `pending` 列表默认只覆盖 `CODEX_SCOPE_START_DATE`（默认 `2026-10-02`）及之后的视频；历史存量不进入每轮扫描。手工指定 `--bvid` 或 `CODEX_SCOPE_BVIDS` 可绕过日期边界。
- 点赞由 WDC `like_auto.py` 每 20 分钟独立处理：每次运行先扫描一次，再按最多 10 条分批处理本轮队列，批次之间不重扫；action 瞬时失败从 ledger 重试，最多 8 批。状态不可读或列表过期的候选只在后续扫描再次发现时重排队，避免空队列每 20 分钟重复失败通知。Codex/Dot 只检查配置的 B 站 cookie 是否仍登录预期账号；禁止读取 msgfeed、点赞队列、ledger、结果、成功计数或单条通知，不手工运行点赞命令或点赞审计。
- 审核文件是审计账本：`queue/merge` 不覆盖 `approved/applied/rejected`；执行前重新读取服务器真实点赞状态，状态不可确认宁可跳过。
- 云端不配置任何外部模型凭据；生产链不存在外部模型调用。
- 评论审核入口：`review_cli list/show/approve/apply`；点赞的现有动作路径属于 WDC 内部自动化，不是 Codex/Dot 的手工执行入口。
- 评论验收必须对照原始 `source_text`、生成草稿、最终发布文案和 B 站真实回读。禁止只看退出码、CLI 返回或代码是否执行成功。
- B 站没有可等待的“审核中”状态；已有 rpid 但顶层回读不到按驳回/未发布处理。发现敏感词、谐音关键词或角色名时，修正文案并用 `review_cli reapprove-rejected` 一次性重发。
- 纠正重发产生可见重复时，只能通过 `review_cli cleanup-retry-without-artist` 删除带敏感词的旧评论并保留修正版，仍受评论删除强门禁约束。

## 5. 关键机制与坑（按事故沉淀，改动前必读）

### 抓取（yt_fetch.py）
- **内容抓取必须同轮**：GitHub Action 每次 `force=True` 抓取并把原始 description/comments 放入单提交 payload；WDC 只读取该轮 `latest.json` / `previous.json`。旧 raw、history、fetch_times 和旧 Action payload 不可作为下一次内容依据。
- **全局请求节流 2 秒**：`req_pace.py` 跨进程共享时钟（fcntl 文件锁），YouTube 抓取与 B 站请求、点赞脚本共用。风控看出口 IP 总速率。
- **429 重试最多 5 次**（Retry-After 优先，退避 2/4/8/16/30s），任一次成功放行；飞书 429 通知一轮只发一条。
- 已验证主路径之一：`YOUTUBE_FETCH_BACKEND=official` 显式使用 YouTube Data API v3；key 只存 WDC
  `private.env`，不进 Git、不写 GitHub secret、不从本机请求 YouTube。2026-10-02 在 WDC 实测
  `videos.list`、`commentThreads.list` 均返回 HTTP 200、各 1 条数据；无 key 时明确报错，不做隐式降级。
- YouTube 抓取主链路：WDC 每小时运行 `dev/wdc_incremental_cycle.sh`。
  该脚本用 `/root/.secrets/github-token` 调 GitHub API dispatch `repository_dispatch`，
  轮询 `youtube-action-cache` 的单提交 payload，再经 `youtube_cache_sync` 写入 WDC。
  Action 按 3 秒最小间隔抓取并生成 `latest.json` / `previous.json` / `incremental_state.json`；
  WDC `cron_job.sh` 使用 `YOUTUBE_FETCH_MODE=cache_only`，内容证据是该轮 Action 原始返回值。
- **自适应翻页**：评论按 `commentId`（缺失回退文本 sha1）对账，第 1 页有新评论才翻下一页，某页全旧即停——但**仅限已发布视频的升级复查**（early_stop=True）；未发布视频必须抓满 5 页（歌单被闲聊顶到后面页时，提前停=永远抓不回）。上限 5 页=100 条触达。
- 缓存不保留：每次内容处理结束清空 `yt_raw/*.info.json`、整个 `history/`、`fetch_times.json` 与 `yt_comment_ids.json`；发布与否都不留原始内容缓存。
- 简介提取必须认 `attributedDescription`（新版 YouTube 页面正文在这，simpleText 常为空）。
- 评论排序优先「新しい順」（sortFilterSubMenuRenderer 的 continuation token），热门排序会漏置顶歌单。

### 清洗（clean.py / rules.py）
- **区间行**（`0:12:01 - 0:16:36 コネクト / ClariS`）必须整行保留取开始时间，且**起止都输出**（ParsedSong.timestamp_end_seconds，输出 `0:12:01-0:16:36 01. …`）；三种形态：同行/歌名在下行/结束时间在下行。已识别的编号歌名/歌手另起一行后，完整独立时间行（如 `0:12:01〜0:16:36`）也保留有效起止；仅在同一时间行以明确区间分隔符连接两个合法且递增时钟时采用结束时间，无标签的独立第二时钟、缺失或异常结束不猜补。
- **「emoji+序号」前缀**（`🎸01. 0:05:03 …`、`🎸EN.`/`🎸EX.` 返场/加唱）要组合剥离，序号剥完必须剩时间戳开头才生效（保护 8.8/4.3.2.1 数字歌名）。
- **树形表格歌单**（序号+TAB+可空时间戳列，可能拆两条评论）本地草稿可能缺空时间戳行，原始来源仍交 Codex 审核。
- 裸歌名判定：单字汉字（奏/虹/桜）是真歌名不能因长度拒；1-3 字纯平假名（まで）是残片要拒（3 字假名真歌名如 すずめ 交给 Codex 依原始来源判断）。
- MC/环节行结尾（紹介/説明/コーナー/待ち/コール）、社交账号行（X：handle/status/数字）、宣伝/告知 直接拒。
- 候选来源排序键 = **(带歌手数, 秒级时间戳数, 条数)**——接力时段表/预告文条数多但无歌手无秒级，天然沉底；绝不能按条数排。
- 无结构化歌单评论时，简介必须含 ≥2 个秒级时间戳（H:MM:SS）才允许本地兜底（钟点时段表/预告文的结构性闸门）。
- 歌名 >40 字符判脏（预告文/标题残片）。
- 提取入口 `html.unescape`（YouTube 源带 &#39; 等）。
- 双重编号剥离（`14.あなたの夜…`）、全角 ／ 优先于半角 / 作分隔、歌名内半角 /（ハロ/ハワユ，两侧假名）不切。

### 发布与 B 站（bili_comment.py / pipeline.py）
- **B 站 reply 读接口返回的 message 是 HTML 转义的**（'→&#39;）——校验自己评论先 unescape 再比对，读回有 &#39; 不是发错。
- reply/action 点赞是 **toggle**：只有确认服务器当前未赞才发。判态用顶层评论列表的 `action` 字段（**reaction 恒 null 是陷阱**）；mid 一律 str() 归一比较（接口给字符串）。
- 超长评论主评论+楼中楼续写；多 P 视频每 P 一条主评论（时间戳按 pages[].duration 重算，区间标签会退化为开始时间——已知降级）。
- 升级模式：已发 <3 首时复查，新歌单严格多于已发且 ≥3 首才删旧发新；新投稿每轮 force 重抓，老投稿 2 小时 TTL。
- 忽略列表 `IGNORE_BVIDS` 现有 7 个：BV1MW3R6vEoE,BV17KGK62EyU,BV1VERyBnEG6,BV1WAYb6zEoE,BV1one569EZt,BV18ZaZ6hE2F,BV1ZehV6LEMc。

### 点赞（like_auto.py 调 like_fans.py，由 WDC cron 每 20 分钟触发）
- msgfeed「回复我的」游标翻页：响应 `cursor{id,time}`，下一页参数 `id` + `reply_time`（实测所得，勿猜其他参数名）；**必须完整扫描到末页或 10 页安全上限**，不能因第一页全是已赞/重复就停止，否则会漏掉后续页的新回复。
- msgfeed 点赞不限视频（回复我们的=别人回复我们）；**评论区补扫只限经确认属于本账号的视频**。优先使用 `processed.json` 与 `collections_snapshot.json` 中的 BVID；消息列表出现未登记视频时，通过现有带 cookie 的 view 请求核对 `owner.mid == OWNER_MID` 后才纳入补扫。归属查询失败或属于其他账号时跳过补扫，避免扫到外部视频。
- `collections_snapshot.json` 当前实际格式是顶层 list，不是 `{"videos": [...]}`；加载器同时兼容两种结构。消息列表中未登记的 BVID 还会通过 view.owner.mid 核实归属后决定是否补扫。
- 本节描述 WDC 点赞程序的内部行为；它自身读取必要的原始 msgfeed、实时状态和账本并完成动作门禁。Codex/Dot 不读取这些批次输入或输出、不走点赞审计，仅负责 cookie 登录健康与预期账号检查。
- 每个点赞 action 前都读取 B 站当前状态：已赞则落账跳过，未赞才执行 toggle；读不到状态就失败退出，不盲发。实时确认未赞会刷新候选的 `fetched_at`，旧候选可安全继续处理。
- 真实点赞 action 之间保持 8 秒间隔，跨批次也适用；点赞成功即写 `liked_rpids.json`。批次复用本轮扫描结果，action 瞬时失败从 ledger 重试，不重复跑完整 msgfeed/评论区扫描；状态不可读或列表过期的失败项只有被新扫描再次发现时才恢复。
- 批次上限由 `--max-count` 控制；超出上限的已批准候选保留在队列，后续批次继续处理。无法实时复核的候选保持失败状态并可见，不报告为无事可做。
- 飞书通知只有标题一个 👍，明细纯文本不折叠，仅有点赞动作才发；跳过明细只进 stdout 日志。

### 通知（notify.py）
- 成功通知采用紧凑格式：B站/YouTube 链接、状态、歌曲数、标题、合集、commit；清洗部分只汇总原始/最终行数、排除分类计数和 Codex 调整分类计数；源时间戳只保留首尾各 5 行节选；最后展示实际发布内容、verification 与 rpids。不附主播简介、完整简介、本地草稿或逐条删除/修改/新增记录。
- 评论失败通知沿用同一紧凑结构，只在“原因”后补充非重复的失败详情。429、崩溃、点赞动作与代码修复通知继续保留各自的技术审计字段。
- 崩溃通知：cli 包 try/except（正式运行）+ 直接触发脚本检查退出码兜底。

### 评论删除安全

- 唯一允许的删除入口是 `review_cli cleanup-retry-without-artist` 调用 `review.py`，最终只由 `bili_comment.delete_comment` 发送 `reply/del`；禁止手工 `curl`、临时脚本和任何绕过该入口的调用。
- 用户明确要求删除已发布评论时，可在同一入口使用 `--delete-only`；该模式仍执行完整归属和内容回读，成功后记录 `deleted` 终态，不自动重发。
- `delete_comment` 强制校验 `bvid/rpid/bili_jct`、cookie `DedeUserID == OWNER_MID`、正数 `aid`，并要求目标 `rpid` 出现在该视频的本账号评论列表。发送前再读一次 `aid` 和归属列表；全部一致才允许请求。
- 归属回读失败、翻页无法覆盖目标、账号或视频变化、入参无法唯一确认时必须中止，不删除、不重试手工路径。其他用户的评论无论内容或状态如何都不得删除。
- 实际删除必须读取项目脚本返回值并保留结果；任何部分失败都要报告，禁止用笼统成功掩盖。

### 复盘（daily_clean_review.py）
- 对比缓存源时间戳行 vs run json message：被洗掉的源行原文列飞书。匹配必须归一（多版本 SETLIST 的分隔符/序号/时间戳差异），歌名段命中即算保留。列出的缺失行含大量本就该洗掉的行（START/宣伝/框架行），人工扫一眼判断真误杀。

## 6. 验证纪律（血泪沉淀，违反必出事故）

1. **评论脚本部署后必须验证**；重大评论管线改动验证两轮稳态，但日常检查仍消费 WDC 原有小时作业。此原则不授权手工触发点赞或审计点赞结果；点赞代码测试使用离线 mock/回归，生产动作仍由 WDC 原有定时独立负责。
2. 代码改动先 `python -m py_compile` + `pyflakes` + `pytest tests/`，以本次实际收集与通过数量记录；重构后必跑 pyflakes（多P改造曾遗留 NameError 崩 28 小时）。
3. Python 写文件用 Write 工具，禁止 heredoc 嵌码（Git Bash 引号会毁 f-string）；复杂逻辑写脚本文件跑，不塞 `python -c`。
4. **禁止编造 API 的 host/路径/参数**：参数不确定就自己抓包看真实请求（浏览器 HAR/服务端实测），抓不到就明说没依据。HTTP 200 ≠ 参数正确（编造参数被静默忽略返回首页同款数据），必须比对返回内容。
5. 诊断先看日志/cache 再下结论；用户贴的飞书通知可能滞后于已做的修复；汇报时间必须换算北京时间。
6. WDC 连接：本机 paramiko 直连为主（凭据 `D:/Download/HostDZire WDC.md` 两行格式：IP+密码；runner 脚本 `dev/_wdc_run_fix_likes.py` 自带 3 次重试）；直连异常时的备用通道：Git Bash `ssh -F "C:/Users/终焉/.ssh/config" jp`（密钥登录）+ jp 上 sshpass 跳板（用完删 /tmp/wdcpw）。注意 Git Bash 的 ssh 写不进中文用户名的 known_hosts，加 `-o UserKnownHostsFile=/dev/null -o StrictHostKeyChecking=accept-new`。

## 7. dev/ 工具速查

- `dev/_wdc_run_fix_likes.py <本地脚本>`：通用 WDC 执行器（上传 /tmp/_wdc_task.py 执行回显）。
- `dev/_mock_test_like_fans.py`、`dev/_mock_paginated_likes.py`：like_fans 决策逻辑 mock 测试（stub urlopen，11+7 项断言）。
- 旧模型基准工具已移除；规则变更只能通过代码审查、测试和 Codex 审核完成。
- `dev/_like_audit.py`：历史人工对账工具（范围大于 msgfeed）；不是 Codex/Dot 运维入口，禁止挂 cron 或例行调用。
- 其余 `_wdc_*.py` 为历次事故的排查探针，可读可删。

## 8. 已知限制与未做事项

- 本地兜底不支持树形表格歌单的无时间戳行；原始来源仍会进入 Codex 审核，由审核者决定是否补发。
- Codex 审核是发布前人工/代理决策点，未批准的候选不会产生网络 action；审核文件损坏时必须先修复账本。
- 多 P 普通审核歌单的同 P 有效区间重基起止时间；跨 P 或越过本 P 结尾的区间仅显示可靠起点，原始全局区间保留在审核来源并记录警示。归档自动通道使用独立分组逻辑。
- msgfeed 聚合只显示同会话最新一条，旧回复靠评论区补扫兜底（补扫限自家视频，外人视频下的折叠回复覆盖不到）。
- 点赞 msgfeed 翻页上限 10 页（200 条触达），超过安全上限的更深历史消息不会在当轮扫描；评论区补扫仍只覆盖确认属于本账号的视频。
- 3 字纯假名真歌名（すずめ）本地路径拒收，交由 Codex 依据原始来源审核。
- 歌单 run 日志只留 10 小时，长期审计靠 data/run_*.json（约保留 1 个月）。

### 回读驳回与异常整改

- 事故模式：原发布 rpid 存在，但独立回读为 0；旧规则把它当成“隐藏/审核中”并禁止重发，导致敏感词内容无法纠正。该状态实际就是驳回/未发布。
- 整改时必须同时看输入、输出和真实结果：原始时间戳含 `鹿乃子のこ(潘めぐみ), 虎視虎子(藤田咲)`，输出应为 `潘めぐみ, 藤田咲`；仅核对命令退出不能发现这种内容错误。
- 心跳遇到异常必须补救；可识别的内容错误要修正并受门禁重发，代码缺陷要补规则、回归测试和提交，不能退化为只读验收。

## 9. 文档索引

- `README.md`：项目简介
- `docs/AUTOMATION_BACKGROUND.md`：独立定时任务的持久背景、网络边界和每轮流程
- `RULES.md`：R01-R19 清洗规则权威文档（本地/插件共用）
- `docs/feishu-notify-tutorial.md`：飞书通知通用教程
- `CODEX_GOAL.md`：目标跟踪约定（完成后重命名归档）
- `tests/`：回归测试集，数量以完整 pytest 的实际收集结果为准
