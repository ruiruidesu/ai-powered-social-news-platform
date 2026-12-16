# AI Power Social News Platform

阶段：**Preliminary Implementation**。已采用 Contract-First Development 建立五个 Agent 的接口与独立的 Internal Orchestration Layer；具体业务目前只有 **Text Summarizer** 的既有口播生成流程可用。

既有 Text Summarizer 使用官方 Google Gemini Python SDK（google-genai）和 Pydantic，将新闻素材生成一份可人工审核的 30–60 秒英文口播草稿（长度由 AI 按新闻需要决定）。新增骨架使用普通 Python 类、TypedDict 和 dataclass，没有安装新依赖，没有 LangChain、LangGraph、工具循环、Evaluator 或自动改稿。

## 当前范围

现有 Text Summarizer 的独立运行方式一次模型调用输出六部分：

1. Story Angle：一句话新闻角度。
2. Voiceover Script：纯美式英语口播，30–60 秒，约 90–180 词。
3. Claim & Source Map：口播主张与事实/帖子 ID 或来源 URL 的对应表。
4. Visual Plan：4–6 个与口播文字对应的画面建议。
5. X Post：配合视频发在 X 上的事件摘要，开头一句抓眼球，≤280 字符、不含链接，并列出所依据的帖子/事实 ID。
6. Video Edit Script：竖屏 9:16 分镜剪辑脚本，4–12 个镜头按顺序完整覆盖口播；每个镜头有画面、屏幕字幕、转场和来源。时间由 Python 按每秒 3 词估算，最终以实际配音为准。

热点监测与帖子采集已由 News Collector 实现（见下文“Trend Monitor”）。当前不实现来源搜索、图片内容识别、单独的新闻摘要（news brief）、视频制作或真实发布。Orchestrator 只负责调用和传递数据，遇到未实现模块会明确失败，不能宣称全流程业务已经跑通。生成结果必须经过人工审核。词数不是音频时长保证，实际时长仍需配音验证。

## 五个 Agent 的职责与接口

| 编号与名称 | 类及方法 | Input → Output | 当前状态 |
| --- | --- | --- | --- |
| Agent 01 — News Collector | `detect(history)`、`collect(query)`、`run(trends, *, observed_at, history=())` | Trends 快照 → `TrendCandidate` 列表；关键词 → 原始 `CollectedPosts` | **已实现**：暴增检测、X recent search、互动量排序；定时、存储、冷却和预算在 `trend_monitor.py` |
| Agent 02 — Evidence Provider | `EvidenceProvider.run(collected_posts)` | 原始帖子 → `EvidenceResult` | `NotImplementedError`；预留跨来源核实、证据匹配、原始报道及最早可追溯来源研究 |
| Agent 03 — Text Summarizer | `TextSummarizer.run(collected_posts, *, topic, as_of, asset_root=None)` | 原始帖子 → `TextSummaryResult` | 口播复用现有实现；News Brief 和 Social Post Text 暂为 `None` |
| Agent 04 — Video Summarizer | `VideoSummarizer.run(voiceover_script, collected_posts)` | 口播＋原始帖子/媒体 → `ShortVideo` | `NotImplementedError`；TTS、截图、媒体选择、音画同步、字幕为未来内部步骤 |
| Agent 05 — Post Creator | `PostCreator(publisher).run(draft, approval)` | 社交文字＋视频（可选）＋原始来源/证据链接＋人工授权 → `PublishedXPost` | **已实现**：先检查授权，再用浏览器自动化发主帖和每个来源一条回复；可断点续传、不会重复发帖 |

Text Summarizer 另有三个明确的能力入口：

- `generate_voiceover(...) -> SummarizerResult`：返回完整的既有结果。
- `generate_news_brief(...) -> str`：尚未实现，抛出 `NotImplementedError`。
- `generate_social_post_text(...) -> str`：尚未实现，抛出 `NotImplementedError`。

适配器的 `run()` 只调用已实现的口播能力；不会为了填满字段而复制口播充当摘要或社交文字。`None` 在这里明确表示能力未实现，后续将单独开发。

## Trend Monitor（News Collector 的后台入口）

X 自己的算法已经负责把话题推上热榜，所以系统不自己挖掘热点，而是**定时保存 Trends 快照、比较变化**：话题突然上榜并在连续几个快照里持续上升，才说明它正在发酵，这时才去抓帖子。Trends 每次请求 $0.010，每小时一次约 $7/月；按条计费的帖子读取只在触发后发生，并受每日预算限制。

```text
定时任务（每小时） → 拉取 Trends → 存快照（SQLite） → 暴增检测
  → 无候选：结束
  → 有候选 → 冷却去重 → 写提醒 →（加 --collect 时）搜索帖子 → 按互动量排序 → posts.json
```

暴增检测（`news_collector/spike_detector.py`）是纯函数，在时间窗（默认 6 小时）内对每个当前上榜的话题计算：

| 信号 | 含义 |
| --- | --- |
| `new_entry` | 时间窗最早的快照里没有，后来才上榜 |
| `growth_ratio` | `tweet_count` 相对时间窗内首次出现时的倍数 |
| `rank_jump` | 相对首次出现时上升的名次 |
| `rising_streak` | 最近连续上升的快照数（上榜算一次；无 `tweet_count` 时看排名） |

条件：`rising_streak ≥ 2`，并且满足“新上榜”“增长 ≥ 2 倍”“排名上升 ≥ 10 名”之一。阈值都在 `SpikeConfig` 里。话题名会标准化（去 `#`、统一大小写），`#Earthquake` 和 `earthquake` 视为同一个。

默认值：只看美国（WOEID 23424977）、不过滤话题、**触发后只提醒不抓取**、每次最多读 50 条帖子、保留前 20 条、同一话题 24 小时冷却、24 小时内最多读 500 条帖子。

```powershell
# 每小时跑一次（只提醒）
.\.venv\Scripts\python.exe -m ai_power_social_news_platform.trend_monitor --env-file .env
# 提醒并抓帖子
.\.venv\Scripts\python.exe -m ai_power_social_news_platform.trend_monitor --env-file .env --collect
# 手动模式（PoC/演示）：跳过检测，直接按关键词抓帖子
.\.venv\Scripts\python.exe -m ai_power_social_news_platform.trend_monitor --env-file .env --keyword "Seattle food festival"
# 用保存的 Trends JSON 离线试跑，不需要 Token、不花钱
.\.venv\Scripts\python.exe -m ai_power_social_news_platform.trend_monitor --trends-file saved_trends.json
```

- 快照、触发记录和帖子读取量保存在 `state/trends.sqlite3`（Git 忽略）。
- 提醒写到 `outputs/trend_alerts/`，抓到的帖子写到 `outputs/collected/<时间>-<话题>/posts.json`，可直接作为 `main.py --input` 的输入。
- 帖子按 点赞×1 + 回复×1 + 转发×2 + 引用×2 排序；帖子对象原样保留，`includes` 只保留被选中帖子的作者和媒体，另加 `collection` 字段记录查询和排序方式。
- 定时运行可用 Windows 任务计划程序每小时执行上面第一条命令（工作目录设为项目根目录）。

## Post Creator（浏览器自动化发布）

发布是确定性的脚本，不需要 LLM。为了不产生 X API 发帖费用，Post Creator 用 Playwright 驱动一个**看得见的浏览器窗口**（Windows 默认用系统自带的 Edge），在你已登录的 X 网页上完成发帖。

> 注意：X 的服务条款限制非官方接口的自动化访问，使用网页自动化有账号被限制的风险。本项目是课程 demo，由账号所有者自行决定使用。脚本不隐藏自动化身份，也不绕过验证；X 要求验证时会暂停，等你在窗口里手动完成。

流程：打开发帖框 → 填文字 → 上传视频（可选）→ 点 Post → 拿到帖子链接 → 每个来源链接发一条回复（原始来源在前，最多 3 条）。

**不会重复发帖**：每份稿件在 `state/publish_log/` 有一份记录，逐步保存状态。

| 状态 | 含义 | 重跑时 |
| --- | --- | --- |
| `pending` | 还没点 Post | 打开页面/填写/上传失败可自动重试（默认 2 次） |
| `clicked` | 已点 Post，但没能确认结果 | **绝不自动再点**；你去 X 上看一眼，用 `--resolve-posted <链接>` 或 `--resolve-not-posted` 告诉脚本 |
| `done` | 已确认帖子链接 | 跳过 |

确认帖子链接的方式：优先读 X 的“已发送”提示里的链接；没有提示时，在当前页面（回复）或个人主页（主帖）里按文字查找，并排除之前已匹配过的帖子。

**浏览器从哪来**：默认由你自己打开。双击项目根目录的 `open_x_browser.bat`，会用**普通方式**打开 Edge，带一个专用配置（`state/x_browser_profile/`）和只在本机监听的调试端口 9333。第一次在这个窗口里登录 X，之后登录状态会一直保留。发帖时脚本只是连上这个窗口，开一个新标签页操作，结束后只关自己的标签页，窗口继续开着。

> 为什么不能直接用你平时的 Edge：Chromium 内核（Edge/Chrome 136 起）为了防止盗取 Cookie，禁止远程控制默认的浏览器配置，只能用单独的配置目录。

```powershell
.\.venv\Scripts\python.exe -m pip install playwright
# 1. 双击 open_x_browser.bat，在打开的 Edge 里登录 X（只需第一次），窗口保持打开
# 2. 课堂演示：填好内容、传好视频，但不点 Post
.\.venv\Scripts\python.exe -m ai_power_social_news_platform.post_creator --draft draft.json --dry-run
# 3. 真正发布：终端里先显示全部内容，输入 PUBLISH 批准后才发
.\.venv\Scripts\python.exe -m ai_power_social_news_platform.post_creator --draft draft.json
```

如果提示找不到窗口：先关掉所有用这个专用配置打开的 Edge 窗口，再双击 `open_x_browser.bat`。也可以加 `--launch` 让脚本自己启动浏览器（测试时使用）。

`draft.json`：

```json
{
  "social_post_text": "Breaking: ...",
  "video_path": "video.mp4",
  "original_source_links": ["https://..."],
  "supporting_evidence_links": ["https://..."]
}
```

`video_path` 可以为 `null`（只发文字＋证据回复），相对路径以 draft 文件所在目录为准。发帖前会按 X 的计数方式检查长度（链接算 23，中日韩字符算 2，上限 280）。页面元素定位集中在 `post_creator/x_browser.py` 的 `SELECTORS`，X 改版时只改这一处。

## Social News Desk（今日趋势 → 挑帖子 → 联网核实 → 写稿 → 审核）

前端（Next.js）、API（FastAPI）和三个后台程序共用本机的 PostgreSQL。每个程序用自己的数据库账号，权限只够做自己的事。

**第一次准备（只做一次）**，在仓库目录的 PowerShell 里：

```powershell
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -m ai_power_social_news_platform.db.setup     # 会问 postgres 密码和你的署名
cd frontend; npm install; cd ..
```

`db.setup` 会建库 `newsdesk`、跑迁移、建四个登录账号（api、orchestrator、collector、writer），并把连接串写进 `.env`（不会打印密码）。代码更新带来新迁移时再跑一次即可（密码会轮换，之后要重启所有后台程序）。再在 `.env` 里确认有 `X_BEARER_TOKEN=...`，以及写稿和核实用的 `GEMINI_API_KEY=...`、`GEMINI_MODEL=...`。可选：`TRENDS_INTERVAL_MINUTES`（默认 30）、`TRENDS_WOEID`（默认 23424977 美国）、`DAILY_BUDGET_USD`（默认 5：任意 24 小时内 X API 的美元花费上限，Trends 和读帖子合计，超出后 collect 会停下）。

**每次启动**：开五个 PowerShell 窗口，都先 `cd` 到仓库目录：

| 窗口 | 命令 | 作用 |
|---|---|---|
| 1 | `.\.venv\Scripts\python -m ai_power_social_news_platform.workers orchestrator` | 排任务、推进状态 |
| 2 | `.\.venv\Scripts\python -m ai_power_social_news_platform.workers collector` | 拉 X Trends、搜帖子（会花 X API 费用） |
| 3 | `.\.venv\Scripts\python -m ai_power_social_news_platform.workers writer` | 联网核实、收集素材、写稿（会花 Gemini 费用） |
| 4 | `.\.venv\Scripts\python -m ai_power_social_news_platform.workers studio` | 即梦做视频、发布到 X（用 `open_x_browser.bat` 打开的 Edge） |
| 5 | `.\.venv\Scripts\python -m ai_power_social_news_platform.api` | API，127.0.0.1:8000 |
| 6 | `cd frontend; npm run dev` | 打开 http://localhost:3000 |

writer 和 studio 分开：改了写稿或核实的代码只需重启 writer，不会打断正在等你在即梦点 Generate 的视频。studio 用 writer 的数据库登录，不用另建账号。

只想看界面、不想花 X 的钱：先别开窗口 2。

**挑完帖子以后**：

- 点 “Send to verification”：writer 让 Gemini 用 Google 搜索核实帖子里的每条主张，逐条判定 supported / refuted / not enough info，并保存证据链接。引用的网页会被下载并记录哈希；网站拒绝下载时，只有 Google 搜索确实返回过该网站才保留，并标为“仅搜索结果”。联网搜索要求 Gemini 项目开通付费（每月前 5000 次搜索免费），否则会报 429。
- 核实完停在 “Verified: pick assets, then write”，页面列出每条判定（有被反驳的或证据不足过半会提示）。你在下面的素材区挑好要用的素材，再点 “Write with the N picked assets”；或者放弃。
- 也可以点 “Skip verification, write from the posts”（核实中或核实失败后），稿子会把所有说法归到帖子名下。跳过会记录为你的决定。写稿前至少要选一个素材。
- **素材**在你确认所选帖子后就开始收集（和核实同时进行，由 writer 进程里单独的线程做），核实结束后再补一次，写稿前再补缺的；素材区的 “Collect again” 可以随时再收一次。收集的内容：
  - 所选帖子里的图片、视频、GIF（下载原文件），每条帖子的截图（X 官方嵌入卡片）；帖子里附带的链接（比如官方发布页）的网页截图。都不花 X API 的钱。
  - 核实时引用网页的截图，以及把引用原句高亮的截图。素材只用真实来源，系统不自己生成任何图片或卡片。
  - 核实那次调用顺带列出的“值得放进视频的页面”（官方公告、产品页、演示视频页、跑分页等，最多 8 个，附用途），逐个截图。不多一次模型调用。
  - 网站对自动浏览器弹出人机验证、要登录或拒绝访问时，只记录原因，不会去绕过。这些列在素材区最上面的 “Needs you”，写明链接、它支撑哪几条核实过的说法。网页类：先双击 `open_x_browser.bat` 打开你的 Edge，点 “1. Open in my Edge” 在那个窗口打开页面（有验证由你本人点），页面出来后点 “2. Capture”，系统截下整页和要高亮的原句，直接填进那几项。也可以 Win+Shift+S 截图后在那一项上按 Ctrl+V、拖文件进去，或点 “Upload yours”（选择窗口从“图片”文件夹打开）。上传的文件直接顶替那一项。
  素材存在 `state/assets/story-<id>/`，每个文件都记录来源、作者和哈希；一次最多收集约 5 分钟，没收集完、失败的下次再试。
- **选素材**：素材区每一项都有 “Use in the video” 开关，默认都不选（视频只有 30 秒到 1 分钟）。写稿只用你选中的素材。
- 写稿前，AI（Gemini，低清晰度以省钱）会先看一遍每个选中、还没看过的视频，按时间分段记下画面和说的话，存起来不重复看；素材卡片上 “What the AI saw” 可以查看。
- 写稿一次生成口播稿、X 帖子和分镜剪辑脚本：每个镜头都用一个选中的素材（编号 A12 这样），视频镜头写明用第几秒到第几秒（点时间可以直接播放那一段）。状态变成 “Script ready: confirm it”，停下来等你。上传自己的文件：图片或视频，最大 500 MB。
- 满意就点 “Confirm script, start creation”，进入 “Making video”（制作视频）阶段；确认时会记下每份稿子的指纹，确保做视频用的就是你确认过的版本。**视频生成还没实现**，这一阶段目前只会停在那里并写明尚未实现，可以点 “Back to the script” 回到文稿。
- 不满意可以写一句修改意见点 “Rewrite with this note”，writer 会带着你的意见和你选中的素材重写（要先选好）。视频做好后的最终审核（Final review）和发布还没接入 Desk。
- 只想补收集某个 story 的素材：`.\.venv\Scripts\python -m ai_power_social_news_platform.workers assets --story <id>`。

**测试**：需要数据库的测试默认跳过。用一个单独的测试库跑：

```powershell
.\.venv\Scripts\python -m ai_power_social_news_platform.db.setup --database newsdesk_test --env-file state\test.env
$env:NEWSDESK_TEST_ENV="state\test.env"; $env:NEWSDESK_TEST_ADMIN_URL="postgresql://postgres:<密码>@localhost/newsdesk_test"
.\.venv\Scripts\python -m unittest discover -s tests
```

测试会清空 `newsdesk_test` 里的数据，千万别指向 `newsdesk`。

## 即梦（Dreamina）视频与发布：全程

确认文稿后（Making video），studio 进程自动接手，用 `open_x_browser.bat` 打开的 Edge（先在里面登录即梦和 X）：

1. 填好即梦表单：设置、上传剪辑脚本用到的素材、逐镜头提示词。稿子页面显示“All assets are ready in Dreamina”、积分，和 **Open Dreamina in my Edge** 按钮。
2. **你在即梦里检查表单并点 Generate**（花积分的这一下始终由你点）。页面显示生成进度；超过 30 秒的稿子分几段，页面会写明第几段。
3. 生成完，视频下载到 `state/renders/story-<id>/`，稿子进入 Final review，页面上直接预览视频和 X 帖子。
4. 点 **Approve and publish to X**：记录你的批准（帖子文字、视频字节、来源回复的指纹），然后用 Post Creator 在你的 Edge 里发帖，再逐条回复支持核实结论的来源。发帖前会再核对视频和文字没变。也可以点 Make the video again 重新填表生成。
5. 看了视频想换设置（比如换模型）：直接在那段视频的即梦页面里改好，点 Regenerate。studio 每 15 秒看一眼你 Edge 里开着的即梦页面，发现新的生成就把稿子退回"制作视频"，页面上显示"正在跟进你在即梦里的重新生成"和进度；生成完下载这一段，其他段原样保留，重新拼好后回到最终审核。即梦那边失败了会提示你，可以再点 Regenerate（继续跟进），或点 **Use the previous video** 回到之前的视频。判断生成状态靠页面元素的属性，不靠文字，所以 Edge 把即梦翻译成中文也没关系。某一段比剧本短很多（比如换模型后时长被重置成 4 秒）时，最终审核会提醒。

需要在 `.env` 里写 `FFMPEG=...ffmpeg.exe`（ffmpeg 不在 PATH 时）。

## 即梦（Dreamina）视频：命令行

`video_maker` 把一篇稿子的剪辑脚本和你选中的素材填进即梦网页的 AI Video 表单，用的是 `open_x_browser.bat` 打开的那个 Edge 窗口（先在里面登录即梦）。

```powershell
$env:FFMPEG="C:\path\to\ffmpeg.exe"   # ffmpeg 不在 PATH 里时
# 只打印提示词和素材，不碰浏览器
.\.venv\Scripts\python -m ai_power_social_news_platform.video_maker --story 1 --show
# 填好表单就停：模型、9:16、480P、时长、上传素材、写提示词；不点生成，不花积分
.\.venv\Scripts\python -m ai_power_social_news_platform.video_maker --story 1
# 填好后显示积分，终端里输入 yes 才点生成；只对已确认文稿的稿子（rendering）
.\.venv\Scripts\python -m ai_power_social_news_platform.video_maker --story 1 --generate
```

- 默认设置：Dreamina Seedance 2.5 Draft、Omni reference、9:16、480P，时长取剪辑脚本长度。即梦一次最多生成 30 秒。剪辑脚本超过 30 秒时，内容不压缩：按镜头分界切成几段（每段不超过 30 秒，离平均分最近的分界处切，不切断镜头），每段只上传自己镜头用到的素材，各自填表、各由你点一次 Generate，最后用 ffmpeg 拼成一个视频。已生成好的段在这一轮里保留，失败重试不会再花积分；点 Make the video again 则重新生成。命令行用 `--part N` 填第 N 段。
- 只上传剪辑脚本里用到、且你选中的素材，文件名就是素材编号（A26.png），提示词里用 `@A26` 引用。
- 即梦的上传规则：图片比例不能超过 1:2.5，视频总长不能超过 30 秒。脚本用 ffmpeg 处理副本（原文件不动）：太长的截图两边加黑边，视频剪到剪辑脚本选的那几秒。副本在 `outputs/dreamina/story-<id>/`。
- 提示词逐个镜头写明时间、素材、画面、字幕和旁白，并要求原样展示素材、不重画、不编造文字。即梦仍然是生成模型，成片要人看过再用。

## 系统数据流

```mermaid
flowchart LR
    X[X Trends API JSON] --> NC[News Collector]
    NC --> EP[Evidence Provider]
    NC --> TS[Text Summarizer]
    NC -->|Collected Posts / Raw Media| VS[Video Summarizer]
    TS -->|Voiceover Script| VS
    TS -->|Social Post Text| PC[Post Creator]
    VS -->|Short Video| PC
    EP -->|Original Source Links / Evidence Links| PC
    TS --> HR[Human Review & Approval]
    VS --> HR
    EP --> HR
    HR -->|Explicit Approval| PC
    PC --> PX[Published X Post]
```

Human Review & Approval 是独立边界，不是第六个 Agent。News Brief 保留在 Text Summarizer 结果及审核材料中，不强制作为其他模块的前置依赖。

`orchestrator.py` 中的 `Orchestrator` 是独立系统控制层，不属于五个 Agent。它通过构造函数接收五个 Agent 实例，采用普通对象组合。原来的 `pipeline.Pipeline` 是同一类的兼容别名，不存在第二套编排逻辑。

控制层提供以下入口：

1. `run_to_review(...)`：调用 News Collector，然后进入下游准备流程；不会发布。
2. `run_from_posts(...)`：从已有原始帖子进入流程。Evidence Provider 和 Text Summarizer 分别收到原始 JSON 的独立副本，彼此不接收对方的输出。目前同步顺序执行，不实现并发。
3. `prepare_review(posts, *, text, evidence)`：也可接收分别计算好的两个分支结果，调用 Video Summarizer，返回 `ReviewPackage`。
4. `publish(review, approval)`：独立调用点，只有传入明确且与待发布内容匹配的人工决定，才会进入 Post Creator。当前 Post Creator 仍未实现。

同步完整流程先调用 Evidence Provider，目的是在占位模块处尽早失败，避免随后无意义的付费 LLM 请求；这不构成“研究结果必须成为 Text Summarizer 输入”的依赖。Text Summarizer 原有 CLI 及新适配器均可完全独立运行。

所有异常保留给调用方处理，不转换为虚假成功。当前没有定时器、历史数据库、任务队列或状态持久化。

未来能力仅预留扩展位置，不增加空的框架或运行参数：

| 能力 | 扩展位置 | 当前行为 |
| --- | --- | --- |
| 条件触发 | `run_to_review/run_from_posts` 的调用边界 | 调用方显式调用 |
| 并行执行 | `run_from_posts` 中 Evidence Provider 与 Text Summarizer 的两个独立分支 | 同步顺序执行，数据契约无需改变 |
| 状态管理 | 显式输入、返回的 `ReviewPackage` 及独立 `publish` 边界 | 无全局运行状态、数据库或恢复机制 |
| 错误处理 | 各 Agent 调用边界 | 异常原样向上传播，停止后续依赖步骤；不自动重试或跳过 |

Agent 不导入或调用 Orchestrator，因此可以分别开发和测试。Human Review & Approval 仍在控制层之外作出决定，由控制层检查后才允许进入发布步骤。

## 数据契约与工程决策

- **保留原始数据**：`CollectedPosts` 是 `TypedDict`，只记录已知的 `data/includes/meta` 结构，不重写 X JSON、不丢弃未知扩展字段、不将其强制转换为 VerifiedNews。样本中的空平台 ID 保持为空。
- **轻量结构**：`contracts.py` 用原生 dataclass 定义模块结果，用 TypedDict 定义证据条目。它们主要提供类型契约，不是完整运行时 API 校验器；尚未明确的业务字段留待后续讨论。
- **旁路元数据**：`topic`、`as_of` 是调用参数；调用方明确传入，不推断、不塞入原始 X 响应。趋势观察时间与历史数据通过 `observed_at`、`TrendSnapshot` 传递。
- **EvidenceResult**：包含 `verified_claims`、`supporting_evidence`、`original_sources`；具体主张通过 `evidence_ids` 对应证据的 `id`。原始来源可带发布者、时间和最早可追溯标记；骨架不生成或认证这些内容。
- **TextSummaryResult**：包含 `voiceover_script`、预留的 `news_brief/social_post_text` 和 `voiceover_details`。后者保留完整既有结果及 provenance，避免其他 Agent 依赖现有内部 Pydantic 类。
- **ShortVideo**：只返回最终视频 `file_path`，不把语音、截图或字幕扩展成独立 Agent 输出。占位代码不会生成 MP4。
- **审核与发布分开**：`PublicationDraft` 保存待发布文字、视频引用、原始来源和证据链接；`ReviewPackage` 同时保留文本结果和证据供人工审阅。`HumanApproval` 显式记录审核人、决定和被审阅的稿件；拒绝、缺失、空审核人或稿件不匹配会被阻止。系统不自动构造批准。
- **发布结果**：`PublishedXPost` 预留真实 `post_id`、`post_url` 和来源回复 ID。当前从不伪造这些回执。
- **适配而非重构**：新增 `text_summarizer/adapter.py`，原来的 `TextSummarizerAgent`、Schema、Prompt、Style Profile、配置、CLI、原始样本和原有测试均保持不动。
- **依赖注入**：Orchestrator 接收实例，测试可以替换为 Mock；各 Agent 只共享契约，不读取其他 Agent 的内部状态。无抽象基类、注册中心或 Agent Framework。

审核对象是轻量数据记录，不是完整的身份认证系统。真正发布实现前，还需由实际审核入口确认审核人身份，并确认视频文件内容未改变；本次不实现这些基础设施。

## 系统骨架的使用方式

下列代码展示真实适配器的接法；执行 `text.run(...)` 会调用既有 LLM，不是 Mock：

```python
import json
from pathlib import Path
from ai_power_social_news_platform.config import Settings
from ai_power_social_news_platform.text_summarizer import GeminiLLMClient, TextSummarizerAgent
from ai_power_social_news_platform.text_summarizer.adapter import TextSummarizer

posts = json.loads(Path("data/posts_eva_yi_xie.json").read_text(encoding="utf-8"))
existing_agent = TextSummarizerAgent(GeminiLLMClient(Settings.from_env(".env")))
text = TextSummarizer(existing_agent)
result = text.run(
    posts,
    topic="Eva Yi Xie detention and social media reactions",
    as_of="2026-11-23",
    asset_root=Path.cwd(),
)
print(result.voiceover_script)
assert result.news_brief is None
assert result.social_post_text is None
```

Orchestrator 的组装本身不会启动任务或发请求：

```python
from ai_power_social_news_platform.news_collector import NewsCollector
from ai_power_social_news_platform.evidence_provider import EvidenceProvider
from ai_power_social_news_platform.video_summarizer import VideoSummarizer
from ai_power_social_news_platform.post_creator import PostCreator
from ai_power_social_news_platform.orchestrator import Orchestrator

orchestrator = Orchestrator(NewsCollector(), EvidenceProvider(), text, VideoSummarizer(), PostCreator())
# 目前调用 orchestrator.run_from_posts(...) 会在 Evidence Provider 处明确报未实现。
# 原来的 main.py 不使用 Orchestrator，继续保持 Text Summarizer 独立运行。
# 旧代码仍可 from ai_power_social_news_platform.pipeline import Pipeline。
```

## 项目结构

```text
main.py                                  # 直接运行入口
open_x_browser.bat                       # 双击：用专用配置打开 Edge，供 Post Creator 连接
ai_power_social_news_platform/
  __init__.py
  __main__.py                            # CLI 参数、调用与错误退出
  config.py                              # 环境变量及显式本地配置文件
  contracts.py                           # 新增：跨 Agent 轻量数据契约
  orchestrator.py                        # 独立控制层：同步调用、分支汇合、审核/发布边界
  pipeline.py                            # 兼容名称：Pipeline = Orchestrator
  review.py                              # 新增：独立人工授权检查
  trend_monitor.py                       # 定时轮询入口：快照、检测、冷却、预算、提醒/抓取
  news_collector/
    __init__.py
    agent.py                             # News Collector：detect / collect / run，互动量排序
    spike_detector.py                    # 暴增检测（纯函数）及阈值配置
    snapshot_store.py                    # SQLite：快照、触发记录、帖子读取量
    x_client.py                          # X API 只读客户端（Trends、recent search），仅标准库
  evidence_provider/
    __init__.py
    agent.py                             # 新增：Evidence Provider 接口
  text_summarizer/
    __init__.py                          # 公共 Python 接口
    adapter.py                           # 新增：Text Summarizer 的系统接口适配器
    agent.py                             # 一次生成及输出引用检查
    schemas.py                           # Pydantic 输入/输出契约
    input_loader.py                      # JSON 读取、适配、原始来源映射
    context_loader.py                    # 原文加载与上下文组装
    llm_client.py                        # 官方 SDK、超时和 API 错误处理
    output_writer.py                     # JSON 保存和 Markdown 渲染
    README.md                            # 模块需求与使用说明
    prompts/system_prompt.md             # 原始任务指令
    prompts/style_profile.md             # 原始风格规范
  video_summarizer/
    __init__.py
    agent.py                             # 新增：Video Summarizer 接口
  post_creator/
    __init__.py
    __main__.py                          # 命令行：--login / --dry-run / 发布 / --resolve-*
    agent.py                             # Post Creator：人工授权检查后调用 publisher
    publisher.py                         # 分步发布、状态记录、重试与“不重复发帖”规则
    x_browser.py                         # Playwright 驱动 x.com（SELECTORS 集中在此）
data/posts_eva_yi_xie.json                # 首份原始测试素材，未经改写
tests/test_text_summarizer.py             # 离线测试，使用模拟 HTTP
tests/test_pipeline_contracts.py          # 新增：适配器、数据流与审核边界测试
tests/test_orchestrator.py                # 控制层别名、失败传播及运行隔离测试
tests/test_news_collector.py              # 暴增检测、快照存储、帖子排序、X 客户端、Trend Monitor
tests/test_post_creator.py                # 发布逻辑（假驱动）＋真实浏览器对本地假 X 网站的端到端测试
tests/fake_x_site.py                      # 本地模拟 X 发帖页面，用于测试，不需要账号
outputs/                                 # 每次运行独立目录，Git 忽略
requirements.txt                         # 经本机验证的直接依赖版本
.env.example                             # 空密钥模板及所选模型
.env                                     # 已有本地配置，Git 忽略
.gitignore
README.md
.git/                                    # 已有 Git 仓库
.venv/                                   # 已有独立环境，Git 忽略
```

正式项目名称为 **AI Power Social News Platform**；原文中的 Storytelling Agent 是 Text Summarizer Agent 的旧称。原始文件保留旧标题以保持内容完整。已有磁盘项目目录保持不动；Python 包名已从 `ai_powered_social_news_platform` 改为 `ai_power_social_news_platform`。

两个 Few-shot Examples 已在此前根据用户要求删除，目前不在项目或运行时上下文中。本次骨架开发保留现状，没有恢复或重新创建 Examples，也未改变现有提示文件。

## 环境和安装

已在 Windows PowerShell、Python 3.14.3 上验证。现有 `.venv` 无需重新创建。从项目根目录执行：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe main.py --help
```

直接依赖：`google-genai==3.9.0`、`pydantic==2.14.4`、`playwright==1.63.0`（仅 Post Creator 需要；未安装时浏览器测试自动跳过）。pip 会安装它们必要的传递依赖；版本记录针对直接依赖，不是完整环境锁文件。

## 配置

支持环境变量 `GEMINI_API_KEY`、`GEMINI_MODEL`（密钥在 Google AI Studio 创建）。也可将 `.env.example` 复制为 `.env`，用本机编辑器填写密钥，然后显式传入 `--env-file .env`。若 `.env` 已存在，请直接编辑，不要覆盖已有配置。

```text
GEMINI_API_KEY=
GEMINI_MODEL=
```

- `GEMINI_MODEL` 填 Google AI Studio 模型列表里的模型 ID；实际可用取决于账户权限。旧的 `OPENAI_*` 键仍被接受但不再读取。
- 环境变量优先于配置文件，包括空的环境变量；如需使用文件中的值，请先清除同名环境变量。
- `.env` 不自动搜索。文件只支持上面两个键、单行 `KEY=VALUE`、整行 `#` 注释和可选外层引号。
- 不支持变量展开、`export`、行内注释或多行值；不会执行文件内容，也不会修改全局环境。
- `.env` 已被 Git 忽略。不要把密钥放进源码、新闻 JSON、模板或聊天。
- SDK 使用 Gemini Developer API 的默认官方地址，不接受第三方代理地址；日志不输出密钥或服务端错误正文。

## 先检查输入，不调用模型

首次样本的主题和截止日期已由用户确认，但不作为 Agent 的固定输入或默认值：

```powershell
.\.venv\Scripts\python.exe main.py --input data/posts_eva_yi_xie.json --topic "Eva Yi Xie detention and social media reactions" --as-of 2026-11-23 --asset-root . --check-input
```

预期：6 条帖子、5 个素材引用、2 份运行时上下文文件。当前没有随样本提供 5 张图片，所以报告缺失；文本素材仍可用于生成。`--check-input` 不需要 Key，不发 API 请求，也不创建输出文件。

相对图片路径默认以输入 JSON 的目录为基准；样本内使用 `data/media/...`，因此从项目根目录运行时显式指定 `--asset-root .`。程序只检查路径是否存在，不读取或理解图片内容，也不下载远程 URL。

## 真实生成

本地配置就绪后执行：

```powershell
.\.venv\Scripts\python.exe main.py --input data/posts_eva_yi_xie.json --topic "Eva Yi Xie detention and social media reactions" --as-of 2026-11-23 --asset-root . --env-file .env
```

也支持 `python -m ai_power_social_news_platform` 加同样的参数。

成功后在 `outputs/<UTC时间>-<随机后缀>/` 保存：

- `result.json`：`content`、`video_edit_script`（带估算时间的分镜）、`input`、`provenance`、`metadata`。
- `result.md`：六部分人工审核文档。

可用 `--output-dir outputs/my-run` 指定一个**尚不存在**的运行目录。已有目录会在调用 API 前被拒绝，避免重复调用后覆盖旧结果。API 错误、拒绝、截断、结构错误或引用错误均以非零退出码结束，不作为成功结果导出。

## 通用输入格式

标准输入接受 `NewsInput`、符合该模型的 Python 字典，或对应的 JSON 文件。例如下面只是接口示例，不是真实新闻测试数据：

```json
{
  "topic": "A library opens",
  "as_of": "2026-11-23",
  "facts": [
    {
      "id": "F1",
      "text": "A library opened on Monday.",
      "source_urls": ["https://example.org/library"]
    }
  ],
  "posts": [],
  "visual_assets": [],
  "source_notes": []
}
```

- `topic` 必填；`as_of` 必须是 ISO 日期或带时区的 ISO 时间。
- `facts` 和 `posts` 至少一项非空。事实需要 ID、非空文字和来源 URL。
- 帖子包含 `id`、`text`，可带 `original_id`、`author`、`created_at`、`lang`、`source_url`、`url_origin`、`metadata`。帖子原文不被翻译或改写。
- 素材包含 `id`、`kind`（`image`、`video`、`source`），可带 `source_refs`、`local_path`、`url`、`description`、`availability`。
- 素材 `availability` 为 `available`、`missing` 或 `unverified`。文件加载时可依据文件是否存在更新；内存调用不检查文件系统。
- 事实、帖子和素材的 ID 在一次输入中必须全局唯一。未知标准字段会报错，扩展帖子元数据请放入 `metadata`。
- 本阶段只有两种明确格式：标准新闻对象和 `data/includes/meta` 帖子集合。其他结构不会被猜测或静默转换。

帖子集合需要另外传 `topic`、`as_of`。适配器为帖子分配 `P1` 等 ID，为素材分配 `A1` 等 ID，保留原始内容与 JSON 指针；缺失值继续保留为 null。由平台 ID 构造的 X 链接会标记为 `constructed`，不表示已验证链接或事实。

## Python 调用与未来集成

```python
from ai_power_social_news_platform.config import Settings
from ai_power_social_news_platform.text_summarizer import (
    NewsInput, GeminiLLMClient, TextSummarizerAgent,
    load_news_input, prepare_news, save_result,
)

agent = TextSummarizerAgent(GeminiLLMClient(Settings.from_env(".env")))

# 文件接口：返回包含标准输入与来源追溯信息的 PreparedNews。
prepared = load_news_input(
    "data/posts_eva_yi_xie.json",
    topic="Eva Yi Xie detention and social media reactions",
    as_of="2026-11-23",
    asset_root=".",
)
result = agent.run(prepared)
print(result.content.voiceover_script)
save_result(result, "outputs/manual-run")  # 目录必须尚不存在

# 上游已给出标准字典时，可直接调用：
# result = agent.run(standard_news_dict)
# result = agent.run(NewsInput.model_validate(standard_news_dict))

# 上游给出原始帖子字典时，先适配：
# prepared = prepare_news(raw_posts_dict, topic="...", as_of="2026-11-23")
# result = agent.run(prepared)

# 下游无需读取临时文件：
# result.content.voiceover_script
# result.content.visual_plan
# result.content.x_post.text
# result.video_edit_script  # 带 start_s/end_s 估算时间
# result.content.claim_source_map
# result.model_dump(mode="json")
# result.model_dump_json(indent=2)
```

`run()` 不读取新闻文件或写生成结果；它会读取固定提示词文件。使用同一个实例可连续处理不同事件，每次创建全新请求，不共享对话历史。文件读取和写出由独立函数负责。

## 上下文与输出契约

三份运行时文档全文加载：System Prompt、Style Profile、`prompts/x_post_and_edit_script.md`（X 帖子和剪辑脚本的要求）。模块需求 README 不送入模型。

经确认，LLM 响应的**传输格式**由 Markdown 改为严格 JSON Schema；原始文档不改写，而在 System 消息后追加明确的格式适配说明。Gemini 按 `GeneratedContent` 的 JSON Schema 返回，Python 再校验一遍并确定性地渲染 Markdown 六部分。

```text
content.story_angle: str
content.voiceover_script: str
content.claim_source_map: [{claim, source_refs}]
content.visual_plan: [{spoken_text, suggestion, source_refs}]  # 4–6 项
content.x_post: {text, source_refs}  # ≤280 字符，无链接
content.edit_script: [{voiceover, visual, on_screen_text, transition, source_refs}]  # 4–12 个镜头
```

`claim_source_map` 只能引用输入事实/帖子 ID 或其来源 URL。画面可以另外引用非缺失的素材 ID/URL；示意图允许空引用。`spoken_text` 必须是口播的精确非空子串。剪辑脚本各镜头的 `voiceover` 必须按顺序首尾相接地切分整段口播，不能跳过、重复或改写。

`provenance` 保存原始输入、标准化输入对应的来源索引、原始文件位置和 SHA-256。内部来源 ID 必须结合本次输入摘要值使用，不能跨事件把两个 `P1` 当成同一帖子。`metadata` 保存模型、响应 ID、提示词与格式适配文本摘要、词数及人工审核标记，不保存 API Key。

## 校验边界与失败行为

- Pydantic 检查结构；Python 检查来源引用、画面对应文字与素材状态。
- 词数为程序估算，90–180 词（30–60 秒）是目标，超出时提示人工检查，不自动重写。
- 不检查新闻事实是否真实、引用是否在语义上支持主张，也不保证风格与口播时长。人工审核仍不可省略。
- 单次请求最多发送 120,000 个上下文字符；超过时明确报错，不静默截断。这不是精确 token 预算。
- SDK 超时为 120 秒，最多 2 次 SDK 网络/服务端重试；拒绝和内容错误不会触发自动改稿。`store=False`，无会话续接或工具调用。
- 401 表示官方接口未接受凭据；请更新本机密钥。403/404 等错误可能涉及权限或模型配置，应依据账户设置检查。不要反复用失效密钥重试。

## 测试

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m pip check
```

测试使用标准库 `unittest`，包括 SDK 实际序列化/解析与模拟 HTTP 的完整 CLI 到文件链路。它们不使用本机真实密钥，不访问网络，不产生真实新闻稿。测试通过不等于真实模型试跑成功；真实试跑必须单独报告。

Post Creator 开发后共 81 项离线测试通过（新增 23 项：其中 10 项用真实 Chromium 对本地假 X 网站跑完整发布流程，覆盖视频上传、页面加载失败重试、确认丢失不重复发帖、未登录、验证暂停、命令行 dry-run 与批准，以及连接用户自己打开的浏览器、只关闭自己的标签页）。

Trend Monitor 开发后共 58 项离线测试通过（新增 22 项，使用假 X 客户端，不访问网络、不花钱）。

此前骨架开发验证：原有 20 项测试、12 项契约测试及 4 项控制层测试，共 36 项离线测试通过。新测试中的采集、研究、视频、发布和人工决定均是明确的测试替身；生产占位模块依然抛出 `NotImplementedError`。测试覆盖原始 JSON 完整传递、分支隔离、适配器对既有结果的保留、尚未实现字段、发布前人工授权边界、兼容别名及异常传播。

本次没有真实 LLM、X、Gemini 或视频 API 调用，没有真实发布。既有新闻样本的 `--check-input` 通过；原有独立生成路径通过模拟 HTTP 测试验证。未来继续改进口播质量仍从 `text_summarizer/agent.py`、`context_loader.py` 和 `prompts/` 入手，而非修改 Pipeline。
