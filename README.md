# 监控室的老大爷（BiliNotify）

监控 B 站 UP 主（默认内置小缘 / hanser / 三无，**可在界面随时添加/移除任意 UP 主**）的 **开播 / 下播 / 新投稿 / 新动态**，以及毛怪俱乐部 **hanserLIVE** 的新帖子，去重后通过 QQ 小号推送到指定好友 / QQ 群。

- 单文件可执行程序：`监控室的老大爷.exe`（Windows x64，约 30 MB，已内置 Python 运行时、tkinter、Pillow 与 mpegts.js，无需另装环境）
- **桌面图形界面**：双击 exe 直接弹出窗口，状态卡片 + 按钮 + 列表，全部鼠标操作（无需命令行）
- 关闭窗口只收进右下角系统托盘（后台继续监控），右键托盘「退出程序」才真正退出；启动不弹控制台黑窗
- 顶栏「cos监控老大爷」一键打开多路直播同屏网页：多画面拖动/缩放、1/2/3/4 布局、每路独立静音+一键有声
- 也保留交互式命令行模式（`监控室的老大爷.exe run`）与问答题配置向导
- 自带滚动日志（`logs/`），方便出问题后定位
- 自带本地控制 API（`127.0.0.1:8790`）与机器可读工具清单 `ai/manifest.json`，方便其他 AI Agent 查询、改配置、排障
- 支持常驻运行时自动拉起 QQ 协议端（LLBot），掉线可重新扫码

> 📦 **下载现成 exe**：到 [Releases](https://github.com/zhouyehao/bili-notify/releases/latest) 下载 `JianKongLaoDaYe.exe`（即 监控室的老大爷.exe，因 GitHub 资产名不支持中文而用拼音命名；无需 Python 环境，下载后可自行改回中文名）。

> ⚠️ QQ 推送基于社区协议端 [LuckyLilliaBot](https://github.com/LuckyLilliaDev/LuckyLilliaBot)（NapCat 已停更后的替代品），属于非官方接入，**请使用 QQ 小号，不要用主号登录**。仅低频轮询公开页面，不群发、不营销、不自动回复。

---

## 目录

- [功能](#功能)
- [快速开始](#快速开始)
- [图形界面](#图形界面)
- [交互命令](#交互命令)
- [配置文件说明](#配置文件说明)
- [AI Agent 接口](#ai-agent-接口)
- [日志与排障](#日志与排障)
- [项目结构](#项目结构)
- [自行打包 exe](#自行打包-exe)
- [已知限制](#已知限制)

---

## 功能

| 来源 | 监控内容 | 检查频率（可改） |
|---|---|---|
| B站 小缘 UID 5055（直播间 263605） | 开播 / 下播 / 新投稿 / 新动态 | 直播 40s；内容 60s |
| B站 hanser UID 11073（直播间 48743） | 同上 | 同上 |
| B站 三无 UID 284120（直播间 544622） | 同上 | 同上 |
| 毛怪俱乐部 hanserLIVE（uid 1） | 新帖子（多为直播预告） | 60s |

- 首次运行 / 重置后只建立**基线**，不会补推历史内容；界面新添加的 UP 主**加完立刻**静默建基线（直播/投稿/动态），历史内容不补推，但加完之后新发的投稿/动态/开播都会正常推送
- 界面可添加任意 UP 主（昵称搜索 / UID / 空间链接 / 直播间链接），加一个就多一张直播卡片，也可随时移除
- 同一事件只推一次（`state.json` 持久化去重）
- 推送内容包含：谁 → 做了什么 → 标题/摘要 + 图片，**不附网址链接**
- **新动态**：标题单独用【】夹住并与正文分行；有图（图文/视频动态）时把图片按原比例缩成等比缩略图（最大宽 640，最多 6 张）随消息一起发到 QQ；纯文字/转发/投票等无图动态只发文字
- **开播提醒**：附带直播间封面（等比不裁剪）；下播/新投稿/毛怪帖子同样去链接，投稿附封面
- 图片下载失败会自动退回纯文本发送，不影响文字送达
- 支持同时推送多个好友和多个 QQ 群
- 推送失败会写入日志并计入 `stats.push_fail`，不影响下一轮

## 快速开始

### 1. 准备 QQ 协议端（只需一次）

1. 下载 [LuckyLilliaBot CLI Windows 版](https://github.com/LuckyLilliaDev/LuckyLilliaBot/releases)，解压到本项目同级目录 `../qqbot/llbot-cli`（或改 `config.json` 的 `qqbot.dir` 指向你的目录）
2. 首次启动 LLBot，按它提示在插件市场安装 `@luckylillia-dev/plugin-nt-protocol` 和 `@luckylillia-dev/plugin-onebot11`
3. 到 `https://auth.luckylillia.com` 获取 Auth Token（微信扫码登录 → 填用途申请 → 生成 Token），写入
   `qqbot/llbot-cli/bin/llbot/data/plugin-data/@luckylillia-dev+plugin-nt-protocol/auth_token.txt`
4. 开启 OneBot 11 HTTP 服务：编辑 `qqbot/llbot-cli/bin/llbot/data/instances/default/plugins.json`，在 `@luckylillia-dev/plugin-onebot11` 的 `config` 中加入：

   ```json
   {"connect":[{"type":"http","host":"127.0.0.1","port":3000,"token":"自己设一个随机串","messageFormat":"array","enable":true}]}
   ```

5. 在 `@luckylillia-dev/plugin-nt-protocol` 的 `config` 中加入 `{"autoLoginUin":"你的QQ小号"}`，这样重启后自动恢复登录
6. 首次启动 LLBot 后用手机 QQ 小号扫码登录；登录状态会保存在本机

> 之后 BiliNotify 检测到 OneBot 未运行会自动拉起 LLBot。

### 2. 配置 BiliNotify

把 `config.example.json` 复制为 `config.json`，填入：

- `push.onebot_http`：默认 `http://127.0.0.1:3000`
- `push.access_token`：上面 OneBot HTTP 的 token
- `push.private_targets`：接收推送的 QQ 好友号（数组）
- `push.group_targets`：接收推送的 QQ 群号（数组，可空）
- `qqbot.account`：机器人小号 QQ（仅显示核对用）
- `qqbot.dir`：LLBot 目录，相对 `config.json` 或绝对路径

也可以直接运行 `监控室的老大爷.exe setup` 走问答式向导。

### 3. 启动

- **双击 `监控室的老大爷.exe`**：直接进入桌面图形界面（默认），后台同时启动常驻监控 + 控制 API + QQ 协议端守护
- 想要程序化/无窗口运行：`监控室的老大爷.exe run`（命令行常驻）；其他子命令：

```
监控室的老大爷.exe                 # 图形界面（默认，双击即此模式）
监控室的老大爷.exe gui             # 图形界面（同上，可显式指定）
监控室的老大爷.exe run             # 命令行常驻运行（无窗口）
监控室的老大爷.exe setup           # 问答式配置向导
监控室的老大爷.exe once [--dry]    # 只跑一轮；--dry 不发 QQ
监控室的老大爷.exe test-push       # 发送一条测试消息
监控室的老大爷.exe status          # 查看运行状态 JSON
监控室的老大爷.exe logs -n 100 --source app|monitor|llbot
监控室的老大爷.exe probe --mid 11073 # 探测各数据源是否可达
监控室的老大爷.exe ai              # 输出 AI 工具清单 JSON
监控室的老大爷.exe stop            # 停止运行中的实例
```

源码运行：`pip install -r requirements.txt`（仅打包需要 PyInstaller，日常运行无第三方依赖），然后 `python app.py`（图形界面）或 `python app.py run`。
源码运行图形界面需要带 tkinter 的 Python（Windows 官方安装包自带；本机系统 Python 3.12 即可）。

## 图形界面

窗口里能做的事（全部按钮/鼠标操作，改动立即生效并写回 `config.json`）：

- **直播状态卡片**：每个关注对象一张卡（小缘 / hanser / 三无 …），显示 `直播中`（红点，带分区与已播时长）/ `轮播中（非直播）`（黄点）/ `未开播`（灰点）+ 标题 + `打开直播间` 按钮 + `移除` 按钮；卡片 3 列自动换行、多了可滚动
- **添加 UP 主**：卡片区右上角 `＋ 添加 UP 主` 打开窗口，可输入昵称搜索（列出候选、显示粉丝数/认证）、直接填 UID、或粘贴 `space.bilibili.com/<uid>` 主页链接 / `live.bilibili.com/<房间号>` 直播间链接；选中后点 `添加并开始监控`（或双击候选）即新增一张卡片，首轮静默建基线，随后与新加对象一起正常检测
- **顶栏**：`监控中` 状态、`QQ 在线` 状态、`暂停监控 / 继续监控`、`立即检测`、`测试推送`、`重置基线`
- **推送目标**：好友 QQ / QQ 群 列表 + 输入框 + `添加` / `删除选中`；`从 QQ 拉取好友列表…` 弹窗双击好友即可加入或移除（自动去重）
- **内容监控**：显示投稿/动态/毛怪开关与上次检查时间、最近数据源错误
- **频率/开关**页：开播检测间隔、开播中复查间隔（只针对正在直播的人，用于检测下播）、内容检测间隔；投稿 / 动态 / 毛怪帖子开关
- **QQ 协议端**页：运行状态、登录小号、WebUI/OneBot 地址；`启动协议端`、`停止协议端`、`查看登录二维码`（弹出二维码图供手机扫码）、`打开协议端网页`、保存自动登录小号
- **概览**页：运行时长、推送成功/失败计数、上次检查/推送时间、控制 API、文件路径
- **日志**页：选择 app / monitor / llbot，实时滚动刷新，`打开日志目录`
- **AI 接口**页：控制 API 地址、全部端点清单、一键复制
- **窗口右上角 X**：只把窗口收进右下角**系统托盘**（首次会气泡提示），监控继续在后台跑，不会真的退出
- **右下角托盘图标**（`tray.py`，纯 ctypes 实现，无第三方依赖）：左键单击/双击恢复主窗口；右键菜单 `显示主窗口` / `退出程序` —— **退出程序只能从托盘右键菜单（或关闭弹窗的「是」）触发**，退出时会先移除托盘图标、停止监控与控制 API、停掉本程序拉起的 QQ 协议端，并强制结束进程（不留后台残留）

直播检测策略：

| 检测 | 频率（默认） | 范围 |
|---|---|---|
| 开播检测 | 每 60 秒 | 全部 UP 主，轻量查 `room/v1/Room/get_info`（失败退回 `getRoomInfoOld`） |
| 下播检测 | 每 30 秒 | 仅当前**直播中**的 UP 主；检测到 0 后推送【下播】并停止复查 |
| 内容检测 | 每 180 秒 | 投稿 / 动态 / 毛怪帖子（可单独开关） |

> 轮播（live_status=2）不算开播，不会误报【开播】。

## 交互命令（命令行模式 `监控室的老大爷.exe run`）

在命令行窗口里输入命令回车：

| 指令 | 作用 |
|---|---|
| `status` | 查看运行状态：各 UP 是否直播、推送成功/失败次数、QQ 小号在线状态、最近数据源错误 |
| `targets` | 查看推送好友 / 群 |
| `friend add <QQ>` / `friend del <QQ>` | 增删推送好友（立即生效并落盘） |
| `group add <群号>` / `group del <群号>` | 增删推送群 |
| `freq` / `freq live <秒>` / `freq content <秒>` | 查看 / 修改检查频率 |
| `users` / `user add <名称> <mid> [room_id]` / `user del <mid>` | 管理监控的 B 站 UP 主 |
| `maoguai <uid>` | 修改毛怪俱乐部监控对象 uid |
| `qq status` / `qq start` / `qq stop` | 查看 / 启动 / 停止 QQ 协议端 |
| `qq account <QQ号>` | 设置自动登录的 QQ 小号（下次重启协议端生效） |
| `test [文字]` | 发送测试消息到所有推送目标 |
| `poll` | 立即触发一轮检查（后台执行） |
| `logs [app\|monitor\|llbot] [行数]` | 查看日志末尾 |
| `reset` | 清空去重状态，下轮只重建基线（不补推历史） |
| `config` | 打印当前配置 JSON |
| `setup` | 进入问答式配置向导 |
| `exit` | 停止程序并退出 |

## 配置文件说明

见 `config.example.json`，关键字段：

```jsonc
{
  "bilibili": {"users": [{"name": "小缘", "mid": 5055, "room_id": 263605}],
              "watch_videos": true, "watch_dynamics": true},
  "maoguai": {"uid": 1, "name": "hanserLIVE", "enabled": true},
  "push": {
    "onebot_http": "http://127.0.0.1:3000",
    "access_token": "OneBot HTTP 的访问令牌",
    "private_targets": [10001],
    "group_targets": []
  },
  "control": {"host": "127.0.0.1", "port": 8790, "token": ""},  // 控制 API；token 留空=本机免鉴权
  "qqbot": {"enabled": true, "dir": "../qqbot/llbot-cli", "webui_http": "http://127.0.0.1:3080", "account": "10002"},
  "interval_live": 60,          // 开播检测（全员）
  "interval_live_active": 30,   // 开播中复查（仅直播中的人，用于测下播）
  "interval_content": 180       // 投稿 / 动态 / 毛怪帖子
}
```

- `bilibili.watch_videos` / `bilibili.watch_dynamics` / `maoguai.enabled` 可分别关掉投稿 / 动态 / 毛怪帖子监控（缺省均为开启）
- `interval_live_active` 控制“开播后复查下播”的频率，缺省 30 秒；缺省值兼容旧版 config（不写也能跑）
- `config.json`、`state.json`、`logs/`、`qqbot/` 都在 `.gitignore` 中，**不会上传到 GitHub**
- 含 QQ 号 / 令牌，请勿外传；`control.token` 建议非空

## AI Agent 接口

程序运行时在 `http://127.0.0.1:8790` 提供本地 JSON API，工具清单见 `ai/manifest.json`（也可 `GET /ai/manifest` 或 `监控室的老大爷.exe ai` 获取）。

常用接口：

```bash
# 状态
curl http://127.0.0.1:8790/status

# 改配置（深合并，热生效；例：加推送群 / 改频率）
curl -X POST http://127.0.0.1:8790/config -H "Content-Type: application/json" \
  -d '{"push":{"group_targets":[123456]},"interval_live":30}'

# 发测试消息
curl -X POST http://127.0.0.1:8790/test-push -d '{"text":"hello"}'

# 立即轮询一轮（同步，可能耗时 30~90 秒）
curl -X POST http://127.0.0.1:8790/poll -d '{"content":true}'

# 看日志 / 探测数据源 / 重启状态
curl "http://127.0.0.1:8790/logs?source=monitor&lines=50"
curl -X POST http://127.0.0.1:8790/probe -d '{"mid":11073}'
curl -X POST http://127.0.0.1:8790/qqbot/start
curl -X POST http://127.0.0.1:8790/shutdown
```

若配置了 `control.token`，请求需带 `X-API-Token: <token>` 或 `?token=<token>`。API 默认仅监听 `127.0.0.1`，不对外网开放。

接口列表：`/health`、`/ai/manifest`、`/status`、`/config`(GET/POST/PATCH)、`/state`、`/logs`、`/probe`、`/test-push`、`/poll`、`/baseline/reset`、`/qqbot/status|start|stop`、`/shutdown`。

## 日志与排障

| 文件 | 内容 | 轮转 |
|---|---|---|
| `logs/app.log` | 程序启动、控制 API 调用、配置变更、推送测试、异常堆栈 | 2MB × 4 |
| `logs/monitor.log` | 每轮基线、开播/下播/新投稿/新动态/毛怪帖子、推送结果、数据源错误 | 1MB × 4 |
| `logs/llbot.log` | QQ 协议端输出（扫码登录、掉线、错误） | 由 LLBot 追加 |

排查顺序建议：

1. `监控室的老大爷.exe status` 看 `llbot.onebot_ok` 是否为 `true`、`stats.source_errors` 有没有报错
2. 没收到消息：先 `test-push`，再看 `logs/monitor.log` 有没有 `推送失败`
3. QQ 掉线：`qq status` 看 `login` 是否为空；可能需要重新扫码（`/status` 会给出 `llbot.qrcode` 路径）
4. 数据源报错：`监控室的老大爷.exe probe --mid 5055` 验证；B 站风控时动态/投稿会暂时失败，开播提醒不受影响

## 项目结构

```
BiliNotify/
├─ app.py             # 主程序：CLI、常驻、控制 API、LLBot 管理、交互命令、配置向导
├─ gui.py             # 桌面图形界面（tkinter / 标准库，无第三方依赖）：卡片、添加/移除 UP、推送目标、频率、协议端、日志
├─ tray.py            # Windows 系统托盘图标（ctypes + Shell_NotifyIconW）：右键菜单 显示主窗口 / 退出程序
├─ monitor.py         # 监控核心：轮询、去重、推送（线程安全、支持热更配置）
├─ sources.py         # 4 个数据源采集（B站直播/投稿/动态、毛怪帖子）
├─ wbi.py             # B 站匿名 cookie + WBI 签名
├─ notify.py          # OneBot 11 推送封装
├─ logutil.py         # 滚动日志初始化
├─ paths.py           # 运行时目录/版本
├─ ai/manifest.json   # AI Agent 工具清单
├─ config.example.json
├─ build.bat          # PyInstaller 一键打包
├─ README.md
```

## 自行打包 exe

```bat
build.bat
```

> 打包图形界面 exe 需要**带 tkinter 的 Python**（Windows 官网安装包默认带；例如系统 Python 3.12/3.13）。若用无 tkinter 的嵌入式 Python 打包，exe 仍可运行但会退回命令行模式。

等价于：

```bash
pip install pyinstaller
python -m PyInstaller --noconfirm --clean --onefile --windowed --icon "assets\app.ico" --name BiliMonitor --add-data "ai/manifest.json;ai" --add-data "assets\app.ico;assets" --add-data "web;web" app.py
copy dist\BiliMonitor.exe 监控室的老大爷.exe
```

打包后只需分发 `监控室的老大爷.exe` + `config.json`（以及你的 LLBot 目录），目标机器无需安装 Python。

## 已知限制

- B 站**动态**单个接口风控较严（`polymer/feed/space` 经常 code=0 但 items 为空）：现已**双接口合并去重**——`polymer/feed/space`（带时间戳、含视频动态）+ `opus/feed/space`（图文专用、稳定）任一成功即可，失败时再退避重试一次；**投稿**接口偶发 412，下一轮自动重试
- 开播 / 下播、毛怪帖子接口稳定
- LLBot 属于社区协议端，账号有被风控风险，务必用小号
- 程序依赖本机运行：电脑关机 / 睡眠时不会监控；可迁移到常开的 Windows 服务器或云主机
- 毛怪俱乐部为单页应用，若站点改版需调整 `sources.py` 的 `fetch_maoguai`

## 许可

仅供个人学习与自用。
