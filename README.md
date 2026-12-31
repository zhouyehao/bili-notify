# BiliNotify

监控 B 站 3 位 UP 主（小缘 / hanser / 三无）的 **开播 / 下播 / 新投稿 / 新动态**，以及毛怪俱乐部 **hanserLIVE** 的新帖子，去重后通过 QQ 小号推送到指定好友 / QQ 群。

- 单文件可执行程序：`BiliMonitor.exe`（Windows，约 9 MB，Python 标准库零第三方依赖）
- 自带交互式命令行窗口 + 问答题配置向导
- 自带滚动日志（`logs/`），方便出问题后定位
- 自带本地控制 API（`127.0.0.1:8790`）与机器可读工具清单 `ai/manifest.json`，方便其他 AI Agent 查询、改配置、排障
- 支持常驻运行时自动拉起 QQ 协议端（LLBot），掉线可重新扫码

> 📦 **下载现成 exe**：到 [Releases](https://github.com/zhouyehao/bili-notify/releases/latest) 下载 `BiliMonitor.exe`（无需 Python 环境）。

> ⚠️ QQ 推送基于社区协议端 [LuckyLilliaBot](https://github.com/LuckyLilliaDev/LuckyLilliaBot)（NapCat 已停更后的替代品），属于非官方接入，**请使用 QQ 小号，不要用主号登录**。仅低频轮询公开页面，不群发、不营销、不自动回复。

---

## 目录

- [功能](#功能)
- [快速开始](#快速开始)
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
| B站 小缘 UID 5055（直播间 263605） | 开播 / 下播 / 新投稿 / 新动态 | 直播 60s；内容 180s |
| B站 hanser UID 11073（直播间 48743） | 同上 | 同上 |
| B站 三无 UID 284120（直播间 544622） | 同上 | 同上 |
| 毛怪俱乐部 hanserLIVE（uid 1） | 新帖子（多为直播预告） | 180s |

- 首次运行 / 重置后只建立**基线**，不会补推历史内容
- 同一事件只推一次（`state.json` 持久化去重）
- 推送内容包含：谁 → 做了什么 → 标题/摘要 → 直达链接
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

也可以直接运行 `BiliMonitor.exe setup` 走问答式向导。

### 3. 启动

- **双击 `BiliMonitor.exe`**（或 `BiliMonitor.exe run`）：启动常驻监控 + 控制 API + 交互命令行窗口
- 停止：在窗口输入 `exit`，或另开终端执行 `BiliMonitor.exe stop`
- 其他子命令：

```
BiliMonitor.exe run              # 常驻运行（默认）
BiliMonitor.exe setup            # 问答式配置向导
BiliMonitor.exe once [--dry]     # 只跑一轮；--dry 不发 QQ
BiliMonitor.exe test-push        # 发送一条测试消息
BiliMonitor.exe status           # 查看运行状态 JSON
BiliMonitor.exe logs -n 100 --source app|monitor|llbot
BiliMonitor.exe probe --mid 11073 # 探测各数据源是否可达
BiliMonitor.exe ai               # 输出 AI 工具清单 JSON
BiliMonitor.exe stop             # 停止运行中的实例
```

源码运行：`pip install -r requirements.txt`（仅打包需要 PyInstaller，日常运行无第三方依赖），然后 `python app.py run`。

## 交互命令

双击 exe 后，直接在窗口里输入命令回车：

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
  "bilibili": {"users": [{"name": "小缘", "mid": 5055, "room_id": 263605}]},
  "maoguai": {"uid": 1, "name": "hanserLIVE"},
  "push": {
    "onebot_http": "http://127.0.0.1:3000",
    "access_token": "OneBot HTTP 的访问令牌",
    "private_targets": [10001],
    "group_targets": []
  },
  "control": {"host": "127.0.0.1", "port": 8790, "token": ""},  // 控制 API；token 留空=本机免鉴权
  "qqbot": {"enabled": true, "dir": "../qqbot/llbot-cli", "webui_http": "http://127.0.0.1:3080", "account": "10002"},
  "interval_live": 60,
  "interval_content": 180
}
```

- `config.json`、`state.json`、`logs/`、`qqbot/` 都在 `.gitignore` 中，**不会上传到 GitHub**
- 含 QQ 号 / 令牌，请勿外传；`control.token` 建议非空

## AI Agent 接口

程序运行时在 `http://127.0.0.1:8790` 提供本地 JSON API，工具清单见 `ai/manifest.json`（也可 `GET /ai/manifest` 或 `BiliMonitor.exe ai` 获取）。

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

1. `BiliMonitor.exe status` 看 `llbot.onebot_ok` 是否为 `true`、`stats.source_errors` 有没有报错
2. 没收到消息：先 `test-push`，再看 `logs/monitor.log` 有没有 `推送失败`
3. QQ 掉线：`qq status` 看 `login` 是否为空；可能需要重新扫码（`/status` 会给出 `llbot.qrcode` 路径）
4. 数据源报错：`BiliMonitor.exe probe --mid 5055` 验证；B 站风控时动态/投稿会暂时失败，开播提醒不受影响

## 项目结构

```
BiliNotify/
├─ app.py             # 主程序：CLI、常驻、控制 API、LLBot 管理、交互命令、配置向导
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

等价于：

```bash
pip install pyinstaller
python -m PyInstaller --noconfirm --clean --onefile --console --name BiliMonitor --add-data "ai/manifest.json;ai" app.py
copy dist\BiliMonitor.exe .
```

打包后只需分发 `BiliMonitor.exe` + `config.json`（以及你的 LLBot 目录），目标机器无需安装 Python。

## 已知限制

- B 站**动态**接口风控较严，小缘 / 三无偶尔返回空列表（日志会记 `动态列表为空`），hanser 相对稳定；**投稿**接口偶发 412，下一轮自动重试
- 开播 / 下播、毛怪帖子接口稳定
- LLBot 属于社区协议端，账号有被风控风险，务必用小号
- 程序依赖本机运行：电脑关机 / 睡眠时不会监控；可迁移到常开的 Windows 服务器或云主机
- 毛怪俱乐部为单页应用，若站点改版需调整 `sources.py` 的 `fetch_maoguai`

## 许可

仅供个人学习与自用。
