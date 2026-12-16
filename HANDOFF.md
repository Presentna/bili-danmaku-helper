# B站小工具箱 · 交接说明

> 给接手的人 / AI 看的项目说明。写于 2026-12-12。
> ⚠️ 文末有「敏感文件」一节，打包给别人之前务必先看。

---

## 1. 这是什么

一个跑在 Windows 本机的 B 站小工具集，**纯 Python 标准库 + requests**，不依赖框架。
启动后开一个本地 HTTP 服务（默认 `http://127.0.0.1:8765`），用浏览器当界面。

目前两块功能：

| 模块 | 做什么 |
|---|---|
| 弹幕助手 | 识别 Edge 里正在看的直播间 → 发弹幕 / 发表情 / 预设轮播 / 监听弹幕流并自动跟发 / 半透明悬浮窗 |
| 表情包抓取 | 按关键词搜视频 → 翻评论区热评 → 抽出网友发的 `.gif` → MD5 去重下载，可设目标张数 |

技术栈故意做得很土：单文件 HTTP server、原生 JS、无构建步骤。好处是拷到任何装了 Python 的机器双击就能跑。

---

## 2. 文件都在哪

### 主程序（这是核心，改代码只改这里）

```
E:\AI管家\对话结果\B站弹幕助手\
```

| 文件 | 行数 | 职责 |
|---|---|---|
| `danmaku_assistant.py` | 1999 | **全部后端**。HTTP server、B 站接口封装、WebSocket 弹幕流、抓图子进程管理、配置读写 |
| `web/index.html` | 1240 | **全部前端**。HTML + CSS + JS 写在一个文件里，没有构建 |
| `web/qrcode.min.js` | — | 本地二维码库（断网也能扫码登录） |
| `web/float.ps1` | — | 悬浮窗，PowerShell + WinForms 原生窗口（浏览器画中画无法透明，所以没用网页方案） |
| `gif_fetch/bili.py` | 175 | 抓图底层：wbi 签名、评论接口、全局限速与冷却 |
| `gif_fetch/bili_gif.py` | 330 | 抓图主程序：搜索 → 翻评论 → 抽 GIF → 去重下载 → 生成 manifest 和缩略图总览 |
| `web/app.ico` | — | 程序图标（灰泽满Hazel 头像，多尺寸） |
| `web/avatar_hazel.png` | — | 顶栏 logo，512×512 |
| `make_shortcut.py` | — | 用 ctypes 直调 IShellLink 生成带图标的 `.lnk`（一次性工具，可删） |
| `B站小工具箱.lnk` | — | 双击启动的快捷方式 |
| `启动.bat` | — | 备用启动器，自动找 Python、装依赖 |
| `config.json` | — | **运行时配置（含登录凭证，见第 7 节）** |
| `抓取结果\` | — | 抓下来的图，按关键词分文件夹 |

### 独立命令行版（早期版本，功能等价）

```
E:\AI管家\对话结果\bili_gif\
```

`bili.py` + `bili_gif.py` 是同一套代码的独立版，可以直接在命令行跑：

```bash
python bili_gif.py "关键词1,关键词2" --target 100 --pages 3 --gap 15 --batch 5 --rest 200
```

同目录还有 `probe_rate.py`（风控阈值实测脚本）、`scan2.py` / `probe.py`（早期探测脚本）、`输出\`（约 400MB 的历史抓图结果）。

**主程序和这份是重复代码**。如果继续开发，建议只保留 `B站弹幕助手\gif_fetch\` 一份，把独立版删掉。

### 技能包（WorkBuddy 用）

```
C:\Users\LENOVO\.workbuddy-ai\skills\bili-gif-fetch\
├─ SKILL.md              给 AI 看的技能说明（含风控实测数据、参数表）
└─ scripts\              同一套 bili.py / bili_gif.py
```

如果只是给 GPT 看代码，这个目录可以忽略。

---

## 3. 架构

```
┌──────────────────────────────────────────────┐
│  浏览器  http://127.0.0.1:8765               │
│  web/index.html（原生 JS，轮询 /api/*）       │
└───────────────┬──────────────────────────────┘
                │ JSON over HTTP
┌───────────────▼──────────────────────────────┐
│  danmaku_assistant.py                        │
│  ├─ Handler(BaseHTTPRequestHandler)  路由    │
│  ├─ Bili           B 站接口 + wbi 签名       │
│  ├─ _WS            手写 WebSocket 客户端     │
│  ├─ DanmuListener  弹幕流 + 自动跟发         │
│  ├─ Loop / Repeat  轮播 / 连发               │
│  └─ GifJob         抓图任务（子进程管理）     │
└───────────────┬──────────────────────────────┘
                │ subprocess.Popen（抓图时）
┌───────────────▼──────────────────────────────┐
│  gif_fetch/bili_gif.py                       │
│  stdout 逐行读回 → 解析"累计 N/M" → 进度条    │
└──────────────────────────────────────────────┘
```

**为什么抓图用子进程而不是线程**：可以真停掉（terminate），不会因为阻塞请求卡住主服务。

---

## 4. HTTP 接口一览

### 状态 / 登录
| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/status` | 全量状态（登录、房间、轮播、监听、各默认参数） |
| GET | `/api/logs` | 运行日志 |
| POST | `/api/login/qr` | 取登录二维码 |
| POST | `/api/login/poll` | 轮询扫码结果 |
| POST | `/api/logout` | 退出登录 |
| POST | `/api/settings` | 保存 loop_interval / auto_interval / listen_cfg |

### 直播间
| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/room/detect` | 读 Edge 地址栏识别直播间 |
| POST | `/api/room/set` | 手动设定房间号 |
| GET | `/api/room/history` | 看过的直播间 |
| GET | `/api/room/info` | 房间详情 |

### 弹幕
| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/danmaku/send` | 发弹幕 / 发表情 |
| GET | `/api/emoticons` | 房间可用表情（三类：通用 / UP主 / 房间专属） |
| GET | `/api/emoimg` | 表情图代理（PowerShell 那边直连 B 站图片有 TLS 问题） |
| POST | `/api/loop/start` `/stop` | 预设轮播 |
| POST | `/api/listen/start` `/stop` `/config` | 弹幕监听 + 跟发 |
| POST | `/api/float` | 开悬浮窗 |

### 表情包抓取
| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/gif/defaults` | 读默认参数 |
| POST | `/api/gif/defaults` | 存默认参数 |
| POST | `/api/gif/start` | 启动抓取任务 |
| POST | `/api/gif/stop` | 停止 |
| GET | `/api/gif/status` | 进度 + 结果列表 + 最近日志 |
| GET | `/api/gif/file?p=gifs/x.gif` | 取图（路径限定在 outdir 内） |
| GET | `/api/gif/open` | 资源管理器打开结果目录 |
| GET | `/favicon.ico` | 图标 |

---

## 5. 配置项（config.json）

```jsonc
{
  "cookie": "...",              // 登录凭证，DPAPI 加密后存储
  "uname": "...", "uid": 0,
  "room_id": 0, "short_id": 0,
  "room_title": "", "anchor": "",
  "presets": ["...", "..."],    // 预设文案
  "loop_interval": 15,          // 轮播间隔
  "auto_interval": 10,          // 自动发送间隔
  "listen_cfg": { "window": 10, "threshold": 3, "cooldown": 60 },
  "gif": {
    "keyword": "", "target": 100, "pages": 3,
    "gap": 15, "interval": 3,
    "batch": 5, "rest": 200, "min_like": 0
  },
  "room_history": [ { "room_id": 0, "anchor": "", "ts": 0 } ]
}
```

`load_config()` 对 `gif` / `listen_cfg` 做**嵌套逐键合并**，老配置不会把新键冲掉——加新配置项时记得同步 `DEFAULT_CONFIG` 和合并逻辑。

---

## 6. 抓图模块的关键知识（踩过的坑，别重复踩）

### 接口
- 搜索：`x/web-interface/search/type`，**无需签名**
- 评论：必须用 `x/v2/reply/wbi/main`，要 wbi 签名
- **老接口 `x/v2/reply` 已废**：只回 3 条，且**不带 `pictures` 字段**
- 图片在 `content.pictures[].img_src`；`content.emote` 是小表情，不是图
- 请求必须带 `Referer: https://www.bilibili.com/`

### wbi 签名（`bili.py` 已实现）
1. `GET /x/web-interface/nav` 取 `wbi_img.img_url` / `sub_url`
2. 取文件名拼成 raw，按 64 位混表 `MIXIN_TAB` 重排，取前 32 位作为 mixin key
3. 参数按 key 排序 + `wts` 时间戳，`md5(query + mixin_key)` = `w_rid`

### 风控（实测数据，重要）
| 场景 | 结果 |
|---|---|
| 间隔 1.2 秒 + 快速切换视频 | **十几到二十次请求内被降级**（大评论区只回 3 条，且谎报 `is_end=true`） |
| 同视频内 3 秒间隔连发 20 次 | 完全正常 |
| 6 秒间隔、172 万评论的大视频连发 20 次 | 完全正常 |
| 3 个视频各自单独请求（间隔 10 秒） | 全正常 |

**真正的触发点是「快速切换不同视频」**，不是单纯发得多。有效参数：
- 同视频内 3 秒
- **换视频 ≥ 12 秒**
- 每 15 次请求强制歇 60 秒（`bili.py` 的 `_throttle()` 内置）
- 目标 100 张以上时必须分批：`--batch 5 --rest 200`

**坑**：B 站会下发匿名 `buvid3` cookie，**加上反而被降级到只回 3 条**。登录态只能带 `SESSDATA`。

### 抓取质量
- 评论里的 GIF 是网友随手发的，**不一定全是目标角色**，需要人工过一遍缩略图总览
- 热门角色命中率约 85~90%，冷门主题低很多
- 楼中楼只能拿到主响应里内嵌的前几条
- 搜索结果被刷量垃圾视频污染，靠「标题含表情包/动图/梗 + 评论数」排序过滤

---

## 7. ⚠️ 敏感文件（给别人之前先处理）

**这些文件里有真实 B 站登录凭证（SESSDATA），等同于账号密码：**

| 文件 | 说明 |
|---|---|
| `B站弹幕助手\config.json` | 有 `cookie` 字段 |
| `bili_gif\sessdata.txt` | 裸 SESSDATA |
| `.workbuddy-ai\skills\bili-gif-fetch\scripts\sessdata.txt` | 裸 SESSDATA |

处理方式（任选）：
1. 打包前把这三个文件删掉或清空
2. 或者先把它们加进压缩包的排除列表
3. `config.json` 已在 `.gitignore` 里，不会进 git；但**打包 zip 上传会带出去**

如果只是想给 GPT 看代码，只给 `danmaku_assistant.py`、`web/index.html`、`gif_fetch/*.py` 就够了，`config.json` 和 `抓取结果\` 完全不需要。

---

## 8. 当前状态 / 待改进

**已完成**
- 弹幕助手全套（登录、识别、发送、表情、轮播、监听跟发、悬浮窗）
- 表情包抓取（配额制、进度条、缩略图预览、默认参数持久化）
- 改名「B站小工具箱」、灰泽满头像图标、控制台彩色横幅、带图标快捷方式

**已知问题**
1. `danmaku_assistant.py` 近 2000 行单文件，路由是一长串 `if path == ...`，该拆了
2. 前端 1240 行单文件，同样该拆
3. 主程序和 `bili_gif\` 独立版代码重复
4. 抓图结果的「非角色图剔除」目前靠人工，没做自动识别
5. `抓取结果\` 和 `bili_gif\输出\` 两套目录并存，没有统一
6. 悬浮窗依赖 PowerShell，杀软可能误报

**可以做的方向**
- 抓图结果自动去重跨批次（现在只按单次任务去重）
- 加一个「图库」页，把历史抓的图统一管理、打标签
- 支持 B 站动态（dynamic）评论区的图
- 把 B 站接口层抽成独立包，弹幕和抓图共用

---

## 9. 运行环境

- Windows 10 / 11
- Python 3.9+（开发机用 3.13）
- 依赖：`requests`、`uiautomation`（读 Edge 地址栏）、`brotli`（弹幕流解压）
- 可选：`Pillow`（生成缩略图总览，缺了会自动跳过）
- 双击 `B站小工具箱.lnk` 或 `启动.bat` 启动
