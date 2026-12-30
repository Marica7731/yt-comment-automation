# yt-comment-automation 定时任务背景

最后更新：2026-10-25

## 项目身份

- 项目名：`yt-comment-automation`
- 本地项目路径：`/Users/be/Documents/ChatGPT/yt-comment-automation`
- 远程生产：WDC `/opt/yt-comment-automation`
- GitHub：`Marica7731/yt-comment-automation`
- 目标：从 B 站自家合集视频对应的 YouTube 原始评论/简介中识别增量歌单，由 Codex 审核并发布；粉丝回复点赞由 WDC 独立自动化。
- 凭据：B 站 cookie、常规飞书凭据、成功终态机器人凭据（`FEISHU_SUCCESS_*`）和 YouTube key 只存 WDC `private.env` 或其指向的运行时文件；GitHub token 只存 WDC `/root/.secrets/github-token`。任何密钥值都不得写入仓库、日志、通知或 Agent 配置。

## 调度身份

- WDC `dev/wdc_incremental_cycle.sh` 每小时触发一次 GitHub Action，等待同轮 payload，同步到 WDC，再运行 cache-only 清洗。
- Codex 按小时消费 WDC 已完成的结果，只处理需要语义审核的新增评论候选，不为例行检查重复 dispatch 或运行写入链路。精确可信归档仍由 WDC 小时管线自动发布，无需 AI 审核；无新增候选时不例行审核或汇报。
- 每日北京时间 22:00 和 04:00 的既有运维窗口检查新增评论对应证据、必要的评论链路故障，以及 B 站 cookie 登录/账号归属是否有效。
- 点赞自动链不进入 Codex 数据审计；WDC 原有 20 分钟定时独立处理。
- 每次自动化运行先读取 `README.md`、本文件、`docs/OPS_CURRENT.md`、`docs/HANDOVER.md` 和 `RULES.md`。

## 网络与执行边界

1. 评论内容证据由 WDC 触发的 GitHub Action 同轮抓取；WDC 通过 `dev/wdc_run_youtube_action.py` dispatch 并同步结果。
2. WDC 消费 Action 结果时必须使用 `YOUTUBE_FETCH_MODE=cache_only`，不得在清洗阶段再次抓 YouTube。
3. 所有 B 站访问、评论发布、删除和点赞 action 必须经 `ssh -o BatchMode=yes vps-wdc` 在 WDC 执行。
4. Action 原始审核材料只信任 `data/incremental_audit/latest.json` 与 `previous.json`；内容审核必须亲自读取实际 JSON。
5. `data/yt_raw/*.info.json`、`history/`、`fetch_times.json` 与 `yt_comment_ids.json` 在管线入口和出口清空。
6. 每条命令必须有 bounded timeout，禁止无界等待。
7. 禁止手工 `curl` B 站、直连 B 站接口、修改 crontab 绕过项目脚本、外部 AI key 或未授权凭据。

## 增量审核规则

新视频必须同时满足“视频增量 + 时间戳歌单增量”才进入审核。已存在视频在以下任一情况重新审核：

1. 新增带时间戳的评论；
2. 原评论区接近整体替换；
3. 原带时间戳评论被编辑；
4. 原无时间戳评论变为有时间戳；
5. 简介中对应时间戳内容新增或被编辑。

只有原始评论或简介存在结构化歌曲列表时才可拟订发布文案。感谢语、观后感、反应短语、台词、日期/活动时间、零散梗和聊天时间点不是歌单。结构化 SETLIST 足以确认列出的歌名为歌曲；无歌手不是发布门槛，直接按无歌手格式发布。拿不准某行时可自行检索，能确认就发，检索不到也不得让其余已确认歌曲停在 pending。不得使用 `approve --use-draft`，最终 messages 必须由 Codex 阅读原始数据后重新拟订。

`rejected` 和忽略都是只能由用户明确授权的终态。Codex 与自动心跳无权自行拒绝或忽略候选；原始抓取没有结构化歌单时必须保持 `pending`，继续检查 song_serch_lyrics 等现有来源并等待新证据。未经用户同意的旧拒绝项必须用 `review_cli reopen-rejected` 恢复待审。

`review_cli reject` 与 `review_cli mark-user-owned` 都必须提供用户明确同意的原话并记录在审核文件中；缺少授权时命令直接失败。

## 评论发布与删除

- 发布必须经过 `review_cli approve --messages-file`，再执行 `review_cli apply`。
- 只有 `verification.ok=true` 且 B 站实时回读通过才算成功。
- `applied_unverified` 必须同轮对比原始输入、最终文案和真实回读；已有 rpid 但顶层回读不到时按驳回/未发布处理。
- 可见重复或敏感旧评论的删除只能走 `review_cli cleanup-retry-without-artist` -> `review.py` -> `bili_comment.delete_comment`。
- 删除前后必须复核 `bvid`、正整数 `rpid`、`bili_jct`、`DedeUserID == OWNER_MID`、`aid`、账号归属和目标内容；任一不确定即不删。
- 用户明确要求只删除时使用 `--delete-only`，删除后禁止自动重发。

## 点赞自动化

- WDC 每 20 分钟运行 `like_auto.py --max-count 10 --rounds 8`。
- 每次运行先扫描一次，再从本轮队列分批执行；批次之间不重复扫描。
- 每个 toggle action 前都复核当前真实点赞状态。实时确认未赞后刷新旧候选时间；复核不可用时不执行。
- 点赞动作之间保持 8 秒间隔，action 瞬时失败从 ledger 重试，最多 8 批；列表过期或实时状态不可读的候选留在 ledger，只有新扫描再次发现时才重新排队。
- Codex/Dot 不审核、触发或审计点赞；仅检查配置的 B 站 cookie 是否仍登录预期账号。禁止读取 msgfeed、点赞队列、ledger、成功记录、计数或单条通知，禁止手工运行点赞命令或点赞审计。登录失效或账号不匹配才报告 cookie 问题，不触发点赞作业。

## 运维审计

每日 22:00 和 04:00：

1. 有新增普通评论候选时，读取实际同轮 `latest.json` 与 `previous.json` 及相关评论链路日志；无新增候选不做例行内容审核。
2. 必要时运行 `dev/incremental_audit.py` 诊断评论链路可复现异常，核对原始 JSON、哈希状态和新增 review candidate。
3. 仅核对相关新增评论的清洗输入/输出、发布 verification、rpids 和 B 站真实回读，不为检查重复触发小时写入任务。
4. 点赞侧仅核对 cookie 登录健康与账号归属，不读取点赞数据、日志、队列或成功记录，也不运行点赞命令或审计。
5. 对可复现评论缺陷做最小修复、补回归测试、按原流程提交、推送、部署并通知。
6. 排查评论问题时按需复核其 raw/history 残留与 Git 工作树；不要求点赞队列归零。

## 通知边界

- 评论发布、删除、不可恢复的评论失败、原始数据门禁异常或代码修复遵循 WDC `notify.send_feishu_message` 报告流程。点赞动作的现有通知由 WDC 自行发送，不要求 Codex 检查、转述或单独审计点赞结果。
- 评论通知使用项目紧凑格式；点赞、429、崩溃和修复可附技术审计字段。
- 同一异常在没有新动作或状态变化时只通知一次。
- 没有待办、没有实际 action 且没有未解释异常时保持安静。

## 文档入口

- `README.md`：项目简介、使用方式、配置和安全边界。
- `docs/OPS_CURRENT.md`：当前调度和运维分工。
- `docs/HANDOVER.md`：架构、部署、数据、机制和事故经验。
- `RULES.md`：清洗和发布规则的唯一权威源。
- `AGENTS.md`：长期约束、权威入口和凭据位置。
