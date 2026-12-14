# AI Exam Sheet · 互动答题卡（Web 工作台 + MCP 插件 + AI Skill）

> **把聊天里的出题需求变成「点开就能做的本地交互式答题卡」**：支持电脑与鸿蒙/安卓/iPad 平板触控笔手写演算、作答期不泄题、交卷统一标红绿与原文定位、一键回传错题和手写草稿图给 AI 批改讲评，形成完整的「出卷 → 做题 → 判分 → 看图批改 → 变式复练」学习闭环。

![作答态界面](screenshots/01_answering.png)
![交卷判分与解析定位界面](screenshots/02_graded.png)

## 项目简介：解决了什么问题？

直接让 AI 在聊天框里出题通常有 4 个痛点：
1. 题目和答案混在对话里容易提前剧透，缺少考场沉浸感；
2. 填空、多选、听力音频、几何矢量图在纯文本聊天中体验差；
3. 数学推导或圈画很难在平板上用触控笔直接演算并交回给 AI 批改；
4. 错题无法结构化沉淀，难以按薄弱点继续出变式复练卷。

**AI Exam Sheet** 用**零第三方必需依赖**的纯本地架构解决以上问题，既可以作为独立 Web 答题卡运行，也可以通过标准 **MCP 插件** 或 **CLI + Skill** 接入 OpenBot、Claude Desktop、Cursor、Antigravity 等任意 AI 客户端。

```mermaid
flowchart LR
    A["聊天提需求 / 发笔记 PDF"] --> B["AI Skill 规范命题<br/>不剧透答案与听力原文"]
    B --> C["MCP 插件 / CLI<br/>严格校验 + 合成听力 + 拉起服务"]
    C --> D["电脑直达链接 / 平板桌面图标<br/>全屏自动打开最新试卷"]
    D --> E["作答 / 标疑 / 触控笔防误触手写<br/>跨设备同步进度"]
    E --> F["交卷统一判分标红绿<br/>解锁解析与原文/音频定位"]
    F --> G["一键回传成绩与手写草稿 PNG<br/>AI 读图批改并出薄弱点复练卷"]
```

## 核心功能

- **协议层（JSON Schema v1.0）**：统一规范单选、多选、判断、多空填空（支持等价写法与数值容差）、简答/推导（带采分点），以及阅读材料、带句级时间戳的听力材料和矢量 SVG 配图（内建安全标签白名单）。
- **交互层（单文件本地 Web 答题卡）**：
  - 作答期只记录选择、填空、标疑、划除干扰项与手写笔迹，**不提示对错也不泄露听力原文**；
  - 交卷后统一判分、标红绿、展开解析与干扰项拆解，点击「原文定位」自动高亮依据句并精准跳转听力音频时间点（服务端完整支持 HTTP Range）；
  - 专为平板与触控笔设计：**卷面笔划圈画（防误触）**、**多页草稿演算板**、**题下手写留稿区**、**平板特大字号**、浅色纸感 / 护眼深色双主题；
  - 支持标准 Web App 清单（PWA 图标与全屏模式），**添加到平板桌面后点图标即全屏进入最新试卷**，切回页面自动检测并横幅提醒新试卷；
  - 电脑与平板进度及笔迹通过本地服务实时同步。
- **插件层（标准 MCP stdio + 同源 CLI）**：
  - 暴露 8 个工具：`ensure_server`、`get_exam_protocol`、`create_exam`、`list_exams`、`delete_exam`、`generate_listening_audio`、`get_submission`、`list_submissions`；
  - 调用 `create_exam` 时自动完成语义校验、落盘并按需在后台拉起本地 Web 服务；
  - 内置多说话人听力合成（优先 `edge-tts` + `ffmpeg`，离线环境在 Windows 下自动回退本机 `System.Speech`）并生成精确到句的 `[startSec, endSec]` 时间戳。
- **技能层（便携 Skill）**：`skills/exam-sheet/` 规范了 AI 出卷默认策略、Unicode 数学排版、听力防剧透、手写稿看图给步骤分与错题复练闭环。

## 目录结构

```text
ai-exam-sheet/
├── server.py                         # 零依赖本地 Web 服务（静态页面、Range 音频、跨设备同步、回传落盘、二维码）
├── start-server.bat                  # Windows 前台启动脚本
├── start-silent.vbs                  # Windows 静默后台启动脚本（可放进开机启动）
├── plugin.json                       # 便携插件清单
├── mcp_config.example.json           # 标准 MCP 客户端配置模板
├── .env.example                      # 环境变量配置模板（无需任何 API Key）
├── requirements.txt                  # 核心零依赖说明
├── requirements-optional.txt         # 可选增强依赖（二维码 / 在线听力 TTS）
├── pyproject.toml                    # Python 项目元数据与可选依赖分组
├── LICENSE                           # MIT 开源协议
├── plugin/
│   ├── exam_mcp_server.py            # 零依赖标准 MCP stdio 服务（8 个工具）
│   ├── validator.py                  # 试卷规范化、语义校验与 SVG 白名单过滤
│   ├── audio_builder.py              # 多说话人听力 WAV 与句级时间戳合成
│   └── cli.py                        # 非 MCP 宿主或终端使用的同源 CLI
├── skills/
│   └── exam-sheet/
│       ├── SKILL.md                  # AI 出卷与错题讲评 Skill
│       └── references/
│           └── exam-protocol.md      # 协议字段与题型速查
├── schema/
│   ├── exam.schema.json              # 试卷结构 JSON Schema
│   └── submission.schema.json        # 交卷回传 JSON Schema
├── web/
│   ├── answer-sheet.html             # 自包含单文件前端工作台
│   ├── manifest.webmanifest          # 桌面图标与全屏启动清单
│   ├── icon.svg / icon-192.png / icon-512.png / favicon.ico
├── exams/
│   └── sample-mixed-exam.json        # 内置 8 题综合演示卷（听力/阅读/判断/填空/几何推导）
├── media/
│   └── sample-listening.wav          # 演示卷配套听力音频（43.7 秒）
├── screenshots/                      # 文档预览截图
├── state/                            # 运行期跨设备同步进度（已加入 .gitignore）
└── submissions/                      # 运行期交卷摘要、JSON 与手写草稿 PNG（已加入 .gitignore）
```

## 环境要求

- **必需环境**：Python **3.10+**（核心 Web 服务、MCP 插件、CLI 与校验引擎仅使用标准库，**零第三方必需依赖**）。
- **可选增强**（不装也能完整运行核心功能）：
  - `qrcode`（BSD 协议）：在网页 `⚙ 设置` 中生成平板直连二维码；
  - `edge-tts`（LGPL-3.0 协议）+ 外部命令 `ffmpeg`：调用 `generate_listening_audio` 时合成更自然的在线神经语音听力（不安装时，Windows 下自动回退离线 `System.Speech`）。

## 快速启动（从零开始）

### 1. 克隆项目

```bash
git clone https://github.com/fanuuyh/ai-exam-sheet.git
cd ai-exam-sheet
```

（可选）如需启用内置二维码与在线听力语音合成：

```bash
pip install -r requirements-optional.txt
```

### 2. 启动本地答题卡服务

```bash
python server.py
```

Windows 用户也可直接双击 `start-server.bat`（前台带日志窗口）或 `start-silent.vbs`（无窗口后台运行）。

启动后在电脑浏览器打开：
- `http://127.0.0.1:18765/`（默认会自动载入题库中最新的一套试卷；首次运行为内置 8 题综合演示卷）。

### 3. 鸿蒙 / 安卓 / iPad 平板桌面一键图标（只需配置一次）

1. 让平板与电脑连在同一 Wi-Fi（或使用 USB 共享网络）。
2. 在电脑打开答题卡右上角 `⚙ 设置`，用平板扫描其中的二维码（或手动输入显示的局域网地址，例如 `http://<电脑局域网IP>:18765/`；同局域网若支持 mDNS，也可优先尝试 `http://<电脑主机名>.local:18765/` 以避免换 IP）。
3. 在平板浏览器（如华为浏览器）点右上角 `···` → **添加到桌面**，确认名称 **「答题卡」**。
4. 以后每次 AI 出完新卷，直接点平板桌面图标即可全屏进入最新试卷；建议顺手在 `⚙ 设置` 中把字号调为 **平板特大** 并勾选 **仅手写笔绘写**。

### 4. 接入 AI 客户端（MCP 插件 + Skill）

1. 复制 `mcp_config.example.json` 为 `mcp_config.json`（该文件已被 `.gitignore` 忽略），把 `/path/to/ai-exam-sheet` 替换为你的本地目录路径，并将 `exam-sheet` 配置段合并进客户端（OpenBot、Claude Desktop、Cursor、Antigravity 等）的 MCP 配置中。
2. 将 `skills/exam-sheet/` 目录导入或挂载到客户端的 Skills 目录。
3. 直接在聊天里说：
   - 出题：「按这份笔记出 6 道微积分导数题（3 单选、2 填空、1 推导），做成答题卡发链接给我。」
   - 讲评：做完点击 **交卷判分** → **回传 Agent** → **一键直传本地服务**，然后告诉 AI：「我交卷了，帮我讲评错题并看下我的手写推导。」

不支持 MCP 的客户端或终端用户，可直接通过同源 CLI 调用：

```bash
python plugin/cli.py ensure-server
python plugin/cli.py protocol
python plugin/cli.py create exams/sample-mixed-exam.json
python plugin/cli.py list
python plugin/cli.py submission
```

## 配置说明

复制 `.env.example` 为 `.env` 即可按需调整（系统环境变量优先级高于 `.env`）：

| 变量名 | 默认值 | 说明 |
| --- | --- | --- |
| `EXAM_SHEET_HOST` | `0.0.0.0` | 监听网卡地址；仅本机使用时改为 `127.0.0.1` |
| `EXAM_SHEET_PORT` | `18765` | 本地 Web 服务端口 |
| `EXAM_SHEET_HOME` | 仓库根目录 | 自定义试卷、音频、同步进度与交卷落盘目录 |
| `EXAM_SHEET_FFMPEG` | 自动探测 | 自定义 `ffmpeg` 可执行路径（留空自动查找 `PATH` 与当前 Python 环境） |
| `EXAM_SHEET_PYTHONW` | `pythonw.exe` | Windows `start-silent.vbs` 使用的无窗口 Python 路径 |

### Windows 开机静默自启（可选）

将 `start-silent.vbs` 的快捷方式放进 Windows 启动目录（按 `Win + R` 输入 `shell:startup` 回车）即可在登录系统后后台静默启动服务；若服务已在运行，重复启动会自动安静退出。

## 常见问题与实机踩坑总结

1. **平板浏览器打不开局域网地址怎么办？**
   - **防火墙拦截**：在 Windows 防火墙放行 TCP `18765` 端口（专用/公用网络按当前连接选择）。
   - **路由器/热点开启了 AP 隔离**：热点或公共 Wi-Fi 常会禁止同网设备互访，关闭 AP 隔离，或改用数据线开启 **USB 共享网络**；支持开发者调试的鸿蒙/安卓设备也可用端口转发：
     - 鸿蒙：`hdc rport tcp:18765 tcp:18765`，平板直接访问 `http://127.0.0.1:18765/`；
     - 安卓：`adb reverse tcp:18765 tcp:18765`，平板直接访问 `http://127.0.0.1:18765/`。
   - **代理或虚拟网卡干扰**：`server.py` 已自动过滤 Clash/Mihomo TUN（`198.18.0.0/15`）及 VMware/VirtualBox/Hyper-V 虚拟网卡地址；同时请确认平板浏览器或代理规则跳过了局域网私有网段。
2. **鸿蒙平板在卷面上用手指滑不动页面，或滑动时留下看不见的笔画？**
   - 切勿在平板上长期停留在顶部工具栏的 **「🖊 自由圈画(鼠/触)」**（尤其是选中 **橡皮** 时），该模式会拦截手指触屏用于涂画。
   - 推荐停在 **「✒️ 笔划圈画(防误触)」** 模式：触控笔直接压感圈画，手指照常上下滑屏翻页。
3. **鸿蒙系统手写转文字在填空框里偶尔多录一遍（如 `4.8` 变成 `4.84.8`）？**
   - 这是系统级全局手写输入法偶发重复提交导致的，交卷前建议快速复核一下填空输入框内容，或直接写在题下手写草稿区由 AI 看图批改。
4. **电脑换 Wi-Fi 后平板桌面图标失效怎么办？**
   - 优先使用局域网固定域名 `http://<电脑主机名>.local:18765/` 建桌面图标，或在家庭路由器里给电脑绑定固定局域网 IP；临时换网时在电脑 `⚙ 设置` 重新扫码即可。
5. **安全提醒**
   - 本服务定位为个人本机/局域网学习工具，未内置登录鉴权，**请勿直接暴露到公网**（例如不要用公网隧道直接反代 `18765` 端口）。

## 开源协议

本项目主体代码基于 [MIT License](LICENSE) 开源（核心零第三方依赖）。

可选增强组件未打包进本仓库，仅在用户自行安装后按需调用：
- `qrcode`：BSD License
- `edge-tts`：LGPL-3.0
- 外部命令行 `ffmpeg`：LGPL / GPL（取决于用户本机安装构建版本）
