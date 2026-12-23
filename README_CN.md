# Cloud Desk（云桌）

**一个本地页面，看清你同时在跑的所有编程 Agent。** 四个终端里的 Claude Code、两个仓库上的 Codex、一个 Antigravity 窗口：打开第一眼就是“谁在等我”，接着是其他 Agent 正在做什么、每个项目停在哪里、下一步是什么、提交了什么、一共花了多少钱，一页看完。

[![License: MIT](https://img.shields.io/badge/License-MIT-emerald.svg)](LICENSE)
[![Zero Dependencies](https://img.shields.io/badge/依赖数-0-38bdf8.svg)](server.py)
[![Python >= 3.9](https://img.shields.io/badge/python-%3E%3D3.9-brightgreen.svg)](server.py)
[![English](https://img.shields.io/badge/docs-English-blue.svg)](README.md)

> **100% 本地运行 · 只读 · 仅用 Python 标准库 · 单个 HTML 文件**

<p align="center"><img src="assets/demo.gif" alt="26 秒看完 Cloud Desk（演示数据）：首页、会话步骤、项目卡片、周时间线、花费" width="900"><br><sub>演示数据，用 <a href="https://github.com/glassboxlab/demo-director">demo-director</a> 按 <a href="assets/demo.script.json"><code>assets/demo.script.json</code></a> 录制</sub></p>

## 为什么需要它

多项目、多 Agent 并行时，工作记录散落在 `~/.claude`、`~/.codex`、`~/.gemini` 下成百上千个会话文件里，还有每个仓库的 git 记录和笔记。Cloud Desk 原地读取这些文件，回答你真正关心的问题：

- 现在哪些 Agent 在运行？哪些在等我回复？
- 今天、这周，每个项目都做了什么？
- 每个项目停在哪里，下一步是什么？
- Token 和（估算的）花费都去了哪里？

## 30 秒上手

```bash
git clone https://github.com/glassboxlab/cloud-desk.git
cd cloud-desk

python3 server.py --demo     # 演示数据，不读取你电脑上的任何内容
python3 server.py            # 读取你自己的 Claude Code / Codex / Antigravity 会话
```

装了 Node 的话也可以不克隆仓库：

```bash
npx @glassboxlab/cloud-desk --demo
npx @glassboxlab/cloud-desk
```

（npm 包运行的是同一个 Python 服务，待办和 `config.json` 存在 `~/.cloud-desk`。）

页面会自动在浏览器中打开（<http://127.0.0.1:7788>）。无需安装、无需 `pip`、无需构建，Python 3.9 及以上即可。如果还没有找到任何 Agent 会话，页面会列出它读取了哪些目录，并说明如何指向你自己的项目目录。

可选参数：`--port 8000`、`--no-open`（不自动打开浏览器）。7788 端口被占用时会改用下一个空闲端口并打印出来。默认在 `~/code` 下识别项目，见下文“配置”。

### 怎么看这个页面

<p align="center"><img src="assets/screenshot-home.png" alt="Cloud Desk 首页（演示数据）：两个 Agent 在等你、三个在工作、今日待办和项目卡片" width="900"></p>

每个运行中的会话处于三种状态之一，页面按这个顺序排列：

| 状态 | 含义 |
| :--- | :--- |
| **Needs you** | 停在权限确认上，你批准或拒绝之前它无法继续；卡片上显示它想运行的命令。 |
| **Your turn** | 这一轮已完成，在等你回复；卡片上显示它说了什么、问了你什么。 |
| **Working** | 正在执行任务；显示当前步骤和计划进度。已结束这一轮但后台命令还在跑的会话也算在这里，直到命令跑完。 |

浏览器标签页会显示等待数量，例如 `(2) Cloud Desk`。点一下铃铛，有 Agent 开始等你时还会弹出桌面通知。点开任意会话可以看到完整步骤，并有**复制恢复命令**按钮（在对应目录下执行 `claude --resume <id>` 或 `codex resume <id>`）。

## 功能

| 页面 | 内容 |
| :--- | :--- |
| **Home 首页** | 一句话回答“有没有事在等我”；等你的会话及其问题；工作中的会话及当前步骤；今天的 Agent 时长、提交数和花费；今日待办；今天或昨天的**回顾**（做了什么、提交了什么、完成和到期的待办），可一键复制成 Markdown 用于站会；每个项目一张卡片：最近的会话、最新交接笔记里的**下一步**（没有笔记则显示最近提交）、14 天活跃度、会话数、花费、分支和未提交文件。可按名称筛选，按最近、花费或名称排序。点击卡片查看该项目的笔记、提交和全部会话。 |
| **Live 运行中** | 每个运行中的会话一张卡片：你问了什么、当前步骤、计划进度、它说了什么、问了你什么。在任何页面都每 5 秒检查一次。 |
| **To-dos 待办** | 简单列表：今天 / 本周 / 以后，带项目标签和截止日期；可添加、原地编辑、移动、勾选。最近一天内结束的 Agent 会话会自动记入“已完成”（每个会话只记一次）。 |
| **Timeline 时间线** | 周总结（每天的 Agent 时长、时间花在哪些项目、完成了什么）和日视图：按项目着色的小时条，以及会话、提交、笔记、已完成待办合并的时间流。 |
| **Usage 用量** | 按天、项目、模型、工具统计 Token 和估算花费，可选 7 / 30 / 90 天。 |
| **Search 搜索** | 一个搜索框覆盖会话标题与提问、交接笔记和待办。按 `/` 聚焦，用方向键和回车打开结果。 |

另有会话详情面板（Claude Code 会话的完整步骤：提问、回复、工具调用、失败步骤）、解释页面的帮助面板（`?`）、深浅色主题、适配手机的布局，以及用于截图的 `--demo` 模式。

### 快捷键

| 按键 | 作用 |
| :--- | :--- |
| `1` – `5` | 首页、运行中、待办、时间线、用量 |
| `/` | 搜索（`↑` `↓` `Enter` 选择结果） |
| `←` `→` | 时间线上的前一天 / 后一天 |
| `n` | 新建待办 |
| `r` | 刷新 |
| `t` | 深浅色主题 |
| `Esc` | 关闭面板或搜索 |
| `?` | 帮助和快捷键 |

### 交接笔记

如果你的 Agent 在每个项目的 `md-files/` 目录里写笔记（例如 `md-files/2026-05-04-rate-limits.md`），最新的一篇会显示在项目卡片上。“下一步”取自 *Next steps / Open / To-do / Remaining* 等标题下的列表项、未勾选的 `- [ ]`，以及简洁日志里的 `next:` 行。

### 花费

花费是按 [`prices.json`](prices.json) 中**公开 API 价格估算**的（模型 ID 最长前缀匹配），适合比较项目和日期；订阅套餐的实际计费方式不同。没有价格的模型按 $0 计，并在 Usage 页列出，方便补充。

计算规则：

- **每次计费的回复只算一次。** 被拆成多行日志的 Claude Code 回复只算一次；Claude Code 复制到新会话文件里的历史（分叉、恢复会话、移动文件夹）只计入原来的那个会话。
- **子 Agent。** Claude Code 把每个子 Agent 的工作写进单独的文件（`<会话>/subagents/*.jsonl`），其 Token 计入发起它的会话。Codex 的子 Agent 线程（带 `parent_thread_id`）同样处理，不单独列为会话。
- **按缓存时长计费。** 5 分钟缓存写入按价格表中的缓存写入价；1 小时缓存写入按输入价的 2 倍（Anthropic 的规则），价格表给出第五个数时以它为准。
- **快速模式**（`speed: "fast"`）按 2 倍计价，显示为 `model (fast)`。
- **Codex** 记录的是累计值，Cloud Desk 取其增量，缓存命中的输入计为缓存读取。
- **Antigravity** 中没有写模型的行，按该会话的模型计价，否则按 Antigravity 设置里选择的模型（可在配置中用 `agyModel` 覆盖）；Usage 页会注明。
- `anthropic/claude-opus-5.5` 这类路由 ID 会与 `claude-opus-5-5` 合并。

## 隐私

- **所有数据都留在本机。** 无网络请求、无遥测、无 API Key、不调用任何大模型。桌面通知默认关闭，点铃铛后才开启，由你自己的浏览器弹出。
- 对 `~/.claude`、`~/.codex`、`~/.gemini` 和项目文件夹**只读**（只运行 `git log` / `git status` 这类不写入的命令）。
- 自身状态（待办、扫描缓存）存放在 `./data/`，已被 git 忽略。
- 服务只绑定 `127.0.0.1`，并拒绝 `Host` 不是 `localhost` / `127.0.0.1` 的请求（防 DNS 重绑定）；写操作还要求 JSON 请求体和同源 `Origin`，其他网站无法修改你的待办。
- 笔记只能从项目根目录下的 `md-files/` 中读取。

## 配置

默认即可使用。可用环境变量或 `data/config.json`（参考 [`config.example.json`](config.example.json)）覆盖：

| 设置 | 环境变量 | 默认值 |
| :--- | :--- | :--- |
| 项目根目录 | `CLOUD_DESK_ROOTS`（用 `:` 分隔） | `~/code` |
| 端口 | `CLOUD_DESK_PORT` | `7788` |
| 数据目录 | `CLOUD_DESK_DATA` | `./data` |
| Claude Code / Codex / Gemini 目录 | `CLOUD_DESK_CLAUDE`、`CLOUD_DESK_CODEX`、`CLOUD_DESK_GEMINI` | `~/.claude`、`~/.codex`、`~/.gemini` |
| 包含多个项目的文件夹（再往下分一层） | config.json 中的 `containers` | 无 |
| 笔记文件夹名 | `notesDir` | `md-files` |
| 结束的会话自动记为已完成待办 | `autoDoneTodos` | `true` |
| 忽略路径包含某字符串的会话 | `ignore` | 无 |
| Antigravity 中未写模型的行按哪个模型计价 | `agyModel` | Antigravity 设置中的模型 |

会话归属于它所在根目录下的第一层文件夹：`~/code/api-gateway/src` 属于项目 `api-gateway`（根目录嵌套时取最深的一个）。

## 工作原理

会话文件只完整解析一次；扫描器把每个文件读到的字节位置和解析状态保存在 `data/scan-cache.json`，文件增长时只读新增的行，重启后也不必重读。文件若被改写而非追加，则从头重读。格式异常的行会被跳过，不会导致出错。在一台约有 3.5 GB 会话文件（约 2,400 个会话）的笔记本上实测：首次扫描约 6 秒，重启约 0.1 秒，没有新内容时刷新约 20 毫秒。

## 测试

```bash
python3 -m unittest discover -s tests
```

## 开源协议

MIT © GlassBox Lab Contributors（透明盒实验室）
