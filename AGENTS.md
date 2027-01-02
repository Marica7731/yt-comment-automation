# AGENTS.md

这份文件告诉维护者怎样清洗评论、准备歌单并安全发布。改动前先读一遍。

## 先看这些文件

- `README.md`：项目是什么、怎样运行。
- `docs/AUTOMATION_BACKGROUND.md`：自动任务和网络边界。
- `docs/OPS_CURRENT.md`：现在使用的运行步骤。
- `docs/HANDOVER.md`：系统结构和重要经验。
- `RULES.md`：歌单清洗和发布的最终规则。

## Codex++ 和模型怎样分工

- Codex++ 是做事的 harness：它读取原始 JSON 和 `RULES.md`，安排清洗、检索和起草，再调用项目现有工具处理审核和发布。
- DeepSeek、MiMo 或本地模型是 Codex++ 可以使用的模型后端。换后端不等于换发布流程，也不自动改变发布权限。
- 不要把这个项目说成“模型只写候选”。按现有规则，Codex++ 会负责从原文到发布的整条流程。
- 无归档时，模型照常理解、检索、清洗和起草；对于精确可信 GitHub 归档，使用下述纯代码快通道，无需 AI 介入。
- 只要内容符合 `RULES.md`、通过现有审核命令和真实回读，就继续原有发布流程。不要再加一个与任务无关的人工审批步骤。

## 网络、账号和文件

- 所有 YouTube/B 站网络请求、评论发布和点赞 action 都经 WDC：`ssh -o BatchMode=yes vps-wdc`。
- 点赞由 WDC 的 `like_auto.py` 自己定时处理，Codex 不用逐条决定点赞。
- GitHub 仓库是 `Marica7731/yt-comment-automation`；WDC 工作目录是 `/opt/yt-comment-automation`。
- GitHub token 只从 WDC 的 `/root/.secrets/github-token` 读取并交给现有脚本。不要复制、打印或提交 token。
- 不要用手写的 `curl`、直接请求外部接口、改 crontab 或借用未授权的凭据来绕过项目工具。
- **YouTube 抓取只能由 GitHub Action 定时任务（`fetch-youtube.yml`，推送 `youtube_targets.txt` 或 `workflow_dispatch` 触发）执行。绝不在本地或任何非 Action 上下文手动直连 YouTube（含手动跑 `yt_fetch` / `youtube_action`、手写请求等）。** 手动直连会从本机 IP 直接打到 YouTube，既绕开定时的节奏与风控，又可能拿到截断/异常的响应，影响账号与后续抓取。任何需要 YouTube 原始数据的排查，只能读取 GitHub Action 已产出的缓存（仓库 `youtube-action-cache` 分支的 `youtube-action-payload.json` / `youtube-action-state.json`），不得重新发起线上请求。
- YouTube 原始简介只能来自当前视频主结果或专属简介面板的明确正文字段；缺正文或仅有加载占位时保留为空，禁止从推荐视频、片尾卡片、自动播放标题或全页时间戳碎片兜底。
- Innertube 原始评论证据保留已实际抓取的第一页 `raw.comments_response`、所有后续评论列表页 `raw.comment_page_responses` 与回复 `raw.reply_responses`（第一页不重复、未请求的页不补造；没有后续页时为空数组）。仅旧载荷缺字段或存在提取条目无嵌套原文时，按证据不完整处理，不为补证据额外直连、重抓或改变原抓取节奏。
- 不要删除或改名配置、workflow、`RULES.md`、原始数据或项目目录。只改完成当前任务需要的文件。
- 命令要有超时，不要无限等待。

## 评论状态和发布

- 无归档发布必须先运行 `review_cli approve --messages-file`，再运行 `review_cli apply`；精确可信归档由定时管线直接调用同一记账/发布实现，不进行 AI 内容审查。
- 只有命令报告 `verification.ok=true`，并且从真实页面读回内容一致，才算发布成功。
- 每次首次评论实际提交之前（归档或普通审核均适用），重新核对本账号已有评论。已存在则原样保留；读取失败、分页不完整或超过扫描上限不视为无评论，保留草稿。
- 按 `RULES.md` 逐首判断时间戳：一首有开始和结束时间就保留区间；只有开始时间就只保留开始时间。  编号歌名/歌手后另起一行的合法明确起止区间也必须保留；仅有结束标、无效或不明确的结束时间不得猜补。
- あかつき るき（投稿简介精确 `@akatsukiluci`）的结构化评论尾部，多场实际核实无署名的 `ヴァイ` / `メリクリスヴァイ` 为告别语。仅同源末尾且前面至少两首明确歌手的词条才从候选移除；已署名、中段、其他频道及原始 JSON 全保留，不回改旧评论。
- 原始歌单中明确的独立返场编号 `En.`（大小写不限）紧跟有效时间戳时保留实际歌曲；串烧总标题不冒充独立歌曲，已逐曲明确时标的组成曲可保留。
- 结构化歌单里的歌曲没有歌手也可以发布。个别行无法确认时只省略那一行；只有来源不是结构化歌单，或主要歌曲本身无法确认时，整条才保持 `pending` 并继续检索。
- 无归档的 `approve` 前必须逐行语义复核，不能照搬 draft：证实标题别名才归正（参照 RULES.md R20）；商品名/广告名称和关联歌曲不是演唱证据。单行有疑义，记下理由并从候选省略，不猜歌名、不影响其余已确认行。
- 原始 SET LIST 明示歌曲/杂谈图例时按 RULES.md R21 在通用清洗前识别分类；只排除同一来源明确标记的杂谈，不能因标题中的 emoji 或词语误伤歌曲。原始 JSON 和逐行语义审核照常保留。 R24 仅排除同源有完整编号/段落证据的具体直播环节；无证据的裸标题保留供语义审核。正式标题符号和歌名本体斜杠按 R09/R13 保留，已分字段不再次拆分。
- `song_serch_lyrics` 按精确 YouTube ID 自动提供归档歌单。 **归档优先**：同时存在归档与评论/简介歌单时，优先采用归档起止时间版索引；仅无可靠结束时保留开始。归档有效且首次发评时，每小时 WDC 原有锁内直接自动发布（`archive-auto`），无需同轮原始 JSON、AI 审核或另行批准。校验精确 ID、时长、索引格式、账号及未发评状态，保留原始起止时间；异常仅保留待查，不自动重复发布或升级删除旧评论。即使本轮该 ID 不在 YouTube Action 抓取目标中，也只处理归档通道。无归档时才保持现在的原始 JSON 复核和重试流程。
- 合集抓取：标准日期/YouTube ID 前缀之外，所有非标准分P名都必须通过真实视频详情的发布时间及简介首行补齐，不再仅限 P001 或配置合集。已确认正向详情可缓存六小时；无ID或接口失败保留待下轮重查，不以标题猜测。归档校验记录具体原因码（包括尾部小幅时长偏差，仍不自动放宽），待绑定、保护、首次发布分别记账。
- 迟到归档：对精确归档索引指纹独立记账。2026-12-28 起，已有本账号评论一律原样保留，与内容、数量、是否互动无关；归档更新不删、不补发、不触发升级，旧升级草稿不执行。没有对应 BV 的归档保持待绑定；无自有评论时才走现有首次发布门禁。
- 找不到歌曲、歌手不明、来源不清或暂时写不出时，保持 `pending`，继续检索或等用户决定。不能把它偷偷标成已解决。
- `rejected` 表示用户同意忽略。只有拿到用户这次明确同意的原话，才能运行 `review_cli reject`。
- 旧的拒绝项若没有用户同意的原话，用 `reopen-rejected` 恢复。
- `user_owned` 表示用户同意把内容归用户所有。运行 `review_cli mark-user-owned` 时要记录用户明确同意的原话。
- 删除评论只能用项目已有的删除流程。归属不清楚时不要删除。
- 不要为“更安全”额外拦住已通过以上规则和检查的正常发布，也不要跳过无归档审核、归档确定性校验或真实回读。

- Explicit delete-and-republish is a separately authorized operation: first verify full pagination, exact own top-level IDs and old content, and valid changed replacement text. Persist deletion/POST reconciliation receipts; uncertain replacement may not be automatically retried. See docs/OPS_CURRENT.md.
