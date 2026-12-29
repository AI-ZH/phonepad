# PhonePad · 把触屏手机变成电脑的触控板 / 鼠标

手机**不用装 App**，扫码即用：电脑上跑一个 Python 小服务，手机浏览器打开页面就是一块多指触控板，
通过局域网 WebSocket 实时控制电脑的鼠标、滚轮和键盘。

> **PhonePad** turns any touchscreen phone into a wireless trackpad / mouse for your computer — nothing to install on the phone: run the Python server, scan the QR code with your camera, and the browser page becomes a multi-touch trackpad (move, tap, long-press drag, two-finger scroll, right/middle click) plus a keyboard remote. Works on Windows / macOS / Linux (X11 and Wayland via kernel uinput) over your LAN with a 4-digit pairing code.

```
 手机浏览器（static/index.html，多指触控板 + 键盘 + 设置）
        │  WebSocket（同一 Wi-Fi，带 4 位配对码）
        ▼
 phonepad.py（aiohttp：HTTP 页面 + /ws + 启动打印二维码）
        │  gestures.py：轻点 / 滑动 / 长按拖拽 / 双指滚动 / 多指轻点
        ▼
 backends.py（pynput 注入系统鼠标键盘；--dry-run 时只打印动作）
```

## 功能

- **单指**：滑动移动光标、轻点左键、长按约 0.45 秒进入拖拽（再拖、松手结束）
- **双指**：滑动滚动（自然滚动方向，可反转）、轻点右键
- **三指**：轻点中键
- 轻点有抖动容差，不会因为手指轻微抖动把光标带偏
- 底部 **左键 / 右键** 快捷按钮，以及 **键盘** 面板：输入文字发送到电脑（Windows 与中文自动走剪贴板粘贴，
  电脑开着中文输入法也不会把 `hhhhh123` 拼成「哈哈哈哈哈」）、30 个快捷键芯片（Esc、Enter、方向键、Ctrl+C/V/X/Z/A/S、Alt+Tab、Win、F5、F11、音量/媒体键等）
- 右上角设置：光标灵敏度、滚动速度、反转滚动方向、震动反馈（设置保存在电脑端，重连后保留）
- **手机发起连接**：手机打开页面点「发起连接」，电脑弹置顶确认窗（或终端提示），按 `Enter` 允许、`A` 始终信任、`Esc` 拒绝
- **记住信任设备**：选过「始终信任」的手机下次打开页面自动连上；可在手机设置里「忘记授权」
- **常驻监听 / 开机自启**：默认关闭；可在手机设置里打开「电脑开机自动待命」，或终端 `phonepad --autostart on`
- 配对码保存在本机（默认 4 位 hex），重启后不变，旧的扫码链接继续有效；断线自动重连
- Windows / macOS / Linux 通用（Linux 桌面 Wayland 用内核 uinput 虚拟鼠标，X11 用 pynput）

## 界面截图

手机端（390×844 视口）：

| 触控板 | 多指触控 |
| --- | --- |
| ![触控板](screenshots/01-pad.png) | ![多指触控](screenshots/02-touch.png) |

| 键盘与快捷键 | 设置 |
| --- | --- |
| ![键盘面板](screenshots/03-keyboard.png) | ![设置](screenshots/04-settings.png) |

## 快速开始（选一种）

| 你的电脑 | 最快方式 |
| --- | --- |
| Windows，不想装 Python | 去 [Releases](https://github.com/AI-ZH/phonepad/releases) 下载 `PhonePad.exe`，双击运行 |
| Windows / macOS / Linux，已有 Python 3.9+ | `pip install -r requirements.txt && python phonepad.py`（Windows 也可双击 `start.bat`） |
| 树莓派 / Linux 桌面 | 一行安装脚本：`curl -fsSL https://raw.githubusercontent.com/AI-ZH/phonepad/main/scripts/install.sh \| bash`，然后运行 `phonepad` |

### 方式一：Windows 免 Python（`PhonePad.exe`）

1. 打开 [Releases](https://github.com/AI-ZH/phonepad/releases) 下载最新版 `PhonePad.exe`
   —— 单文件，内置 Python 运行时和手机网页，**不用装 Python、不用 pip**。
2. 双击运行，弹出的窗口里就是二维码和手机访问地址。
3. 首次运行若出现「Windows 已保护你的电脑」（SmartScreen，exe 未做代码签名）→ 点「更多信息 → 仍要运行」；
   防火墙弹窗勾选「专用网络」并允许。
4. 可以把它复制到桌面或固定到任务栏，以后双击即用。

> 想继续用源码版：`winget install Python.Python.3.12` 装好 Python 后，双击 `start.bat` 即可。

### 方式二：有 Python 的电脑（Windows / macOS / Linux）

要求：电脑有 **Python 3.9+**，手机和电脑连**同一个 Wi-Fi**。

```bash
git clone https://github.com/AI-ZH/phonepad.git
cd phonepad
pip install -r requirements.txt
python phonepad.py
```

macOS / Linux 若 `python` 不可用请改用 `python3`。Windows 也可以直接双击 `start.bat`（会自动检查并安装依赖）。

### 方式三：树莓派 / Linux 桌面（一键脚本）

```bash
# GitHub 源
curl -fsSL https://raw.githubusercontent.com/AI-ZH/phonepad/main/scripts/install.sh | bash
# 国内网络可用 jsDelivr 镜像
curl -fsSL https://cdn.jsdelivr.net/gh/AI-ZH/phonepad@main/scripts/install.sh | bash
```

脚本只装到当前用户目录（`~/.local/share/phonepad` 下的独立 venv），不会污染系统 Python；装完生成 `phonepad` 命令：

```bash
phonepad                 # 启动，终端打印二维码和地址
phonepad --listen        # 常驻监听：不打印二维码，等手机发起连接
phonepad --port 9000
phonepad --autostart on  # 开启开机自启（默认关闭）；status 查看，off 关闭
```

- 系统没有 `python3` 或 `python3-venv` 时会自动 `sudo apt-get install` 补齐，可能需要输入 sudo 密码。
- 重新运行同一句命令即可升级；卸载：`rm -rf ~/.local/share/phonepad ~/.local/bin/phonepad`。
- 需要 **Raspberry Pi OS Desktop（有图形界面）**，Lite 无桌面版没有图形光标可控制。
- 树莓派 OS 默认的 **Wayland 桌面（labwc）可以直接用**：脚本会自动配置 `/dev/uinput` 权限（需要输入一次 sudo 密码），PhonePad 检测到 Wayland 会自动改用内核级 uinput 虚拟鼠标键盘，不需要切回 X11；如果启动时报 `/dev/uinput` 无权限，重新登录或重启一次即可（也可临时 `sudo setfacl -m u:$USER:rw /dev/uinput`）。
- 想用手机发中文（剪贴板粘贴）：Wayland 装 `wl-clipboard`，X11 装 `xclip`：`sudo apt install wl-clipboard xclip`。
  电脑开着中文输入法时，PhonePad 检测到组词状态也会改用剪贴板粘贴，避免字母被拼成汉字。
- **开机自启默认关闭**，装完不会偷偷加自启；需要时在手机 App 设置里打开「电脑开机自动待命」，或执行 `phonepad --autostart on`。
- 64 位 Ubuntu 22.04+ / Debian 12+ 也可以直接从 [Releases](https://github.com/AI-ZH/phonepad/releases) 下载单文件 `phonepad-linux-x64`：
  `chmod +x phonepad-linux-x64 && ./phonepad-linux-x64`。

启动后终端会打印二维码和地址，例如 `http://192.168.1.8:8765/?k=ab12`：

1. 手机相机 / 微信「扫一扫」扫描终端里的二维码，在浏览器打开（iOS 用 Safari，Android 用 Chrome / 系统浏览器）
2. 也可以手动在手机浏览器输入终端打印的地址
3. 状态变成「● 电脑名」即可开始控制

## 连接方式（v1.4.0）

### 方式 A：扫码直连（最快）

扫描电脑终端 / 窗口里的二维码（地址里带 `?k=配对码`），打开即连，无需确认。
配对码保存在本机，重启电脑后二维码里的配对码不变，手机收藏的扫码链接仍然有效。
如果旧书签/旧二维码里的配对码已经失效（例如从 v1.3 升级上来），v1.4.1 起手机会自动切换到「发起连接」页面，
点一下并在电脑上按 `Enter` 或 `A` 就能重新连上，不需要重新扫码（旧页面需刷新一次才会加载新逻辑）。

### 方式 B：手机发起 + 电脑键盘确认

1. 手机浏览器打开 `http://<电脑IP>:8765/`（不带 `?k=`，可存为书签 / 添加到主屏幕）
2. 输入手机名字，点「发起连接」，手机会显示一个 2 位核对码和 30 秒倒计时
3. 电脑会弹出置顶确认窗（没有图形/弹窗失败时退回终端提示），显示手机名字和核对码：
   - `Enter`：仅本次允许
   - `A`：允许并始终信任这台手机（下次自动连接）
   - `Esc`：拒绝（手机端提示被拒绝，可重试）
4. 超时（默认 30 秒，可用 `--pair-timeout` 调整）未确认会自动拒绝；同一时间只处理一个请求

选过「始终信任」后，手机本地只保存一份设备令牌（电脑只保存它的 SHA-256，不存明文），
下次打开页面自动免确认连接；在手机设置里点「忘记授权」可撤销本机信任。

### 常驻监听与开机自启（默认关闭）

- 手动常驻监听：`phonepad --listen`（后台等待手机发起 / 已信任手机自动重连，不打印二维码；`Ctrl+C` 退出）
- 开启开机自启：手机连接后在设置里打开「电脑开机自动待命」，或终端执行 `phonepad --autostart on`
  （开关写入的是**下次登录自动启动**；当前窗口请保持运行或最小化，直接关掉窗口会立刻断开手机）
- 查看状态 / 关闭：`phonepad --autostart status`、`phonepad --autostart off`
  - Linux 写入 `~/.config/phonepad/autostart.sh` 和 `~/.config/autostart/phonepad-listener.desktop`，日志在 `~/.config/phonepad/listen.log`
  - Windows 写入启动文件夹 `PhonePad.vbs`（隐藏窗口启动 `PhonePad.exe --listen --no-qr`）
  - macOS 写入 `~/Library/LaunchAgents/com.phonepad.listener.plist`
- 已在常驻监听时再次运行 `phonepad`，会直接打印现有监听地址并把二维码显示出来，不会起第二个实例
- 安装脚本不会默认添加自启，需要时用上面任一方式开启即可

## 手势一览

| 手势 | 效果 |
| --- | --- |
| 单指滑动 | 移动光标（滑满整个触控板 ≈ 移动一个屏幕，可调灵敏度） |
| 单指轻点 | 左键单击 |
| 单指长按后拖动 | 按住左键拖拽（拖文件、选文字、拖动窗口），松手结束 |
| 双指滑动 | 上下滚动；水平滑动可横向滚动 |
| 双指轻点 | 右键单击 |
| 三指轻点 | 中键单击 |

> 长按开始时手机会轻震一下，表示已经"按住左键"。

## 命令行参数

| 参数 | 说明 |
| --- | --- |
| `--port 8765` | 监听端口（默认 8765，被占用会自动顺延） |
| `--host 0.0.0.0` | 监听地址；默认所有网卡，改成 `127.0.0.1` 则只允许本机访问 |
| `--sensitivity 1.0` | 初始光标灵敏度（0.2 ~ 4.0，手机设置里也能调） |
| `--scroll-sensitivity 1.0` | 初始滚动速度 |
| `--invert-scroll` | 反转滚动方向（传统鼠标滚轮方向） |
| `--name 书房电脑` | 手机上显示的电脑名称（默认用系统主机名） |
| `--token ab12` | 本次临时指定配对码；默认使用保存在本机配置目录的固定配对码（首次生成 4 位 hex） |
| `--no-token` | 关闭配对码校验（局域网内任何人都能控制，不推荐） |
| `--listen` | 常驻监听模式（配合自启动 / 等手机发起连接；不打印二维码） |
| `--autostart on\|off\|status` | 开启 / 关闭 / 查看开机自启（默认关闭） |
| `--pair-timeout 30` | 手机发起连接时等待电脑确认的秒数（默认 30） |
| `--version` | 显示版本号 |
| `--backend auto` | 鼠标后端：`auto` 自动选（Linux Wayland 用 uinput，其余用 pynput）；`uinput` Linux 内核虚拟输入；`pynput` 传统后端 |
| `--dry-run` | 不真正控制鼠标，只在终端打印动作，用于调试 / 无图形环境 |
| `--no-qr` | 不在终端打印二维码 |
| `-v` | 输出调试日志 |

## 平台说明

- **Windows**：首次启动 Windows 防火墙会弹窗，勾选「专用网络」并允许；如果当时点了取消，到
  「Windows 安全中心 → 防火墙和网络保护 → 允许应用通过防火墙」里把 `python.exe`（用 exe 版则是 `PhonePad.exe`）勾上即可。
  高分屏已按物理像素换算坐标。文字输入优先走剪贴板粘贴，开着中文 / 日文输入法也能原样输入字母数字。
- **macOS**：需要在「系统设置 → 隐私与安全性 → 辅助功能」里勾选运行它的终端（或 Python / PhonePad）；
  首次发送中文时系统会请求控制剪贴板的权限，允许即可。命令用 `python3`。
- **Linux / 树莓派**：自动选择后端——Wayland 会话用 **uinput 内核虚拟鼠标键盘**（`/dev/uinput`，安装脚本会自动配置 udev 规则 + input 组 + 当前会话 ACL），X11 会话用 pynput；也可用 `--backend uinput|pynput` 手动指定。
  发送中文：Wayland 需要 `wl-clipboard`（`wl-copy`），X11 需要 `xclip`/`xsel` 或 `python3-tk`。
  中文输入法处于组词状态时，普通字母也会自动改走剪贴板粘贴，避免被拼成拼音/汉字。
- **手机端**：页面需要保持在前台（浏览器安全限制），手机自动熄屏后重新点亮、页面还在就能继续用。
  局域网是 HTTP，浏览器不开放 Wake Lock，无法靠页面阻止熄屏；要锁屏/后台控制只能做原生 App。

## 安全说明

- 服务只面向局域网。扫码直连要校验配对码（`?k=xxxx`）；手机发起连接必须有人在电脑上按键盘确认，别人不能凭手机号/设备名直接连上。
- 配对码保存在本机配置目录（Linux/macOS：`~/.config/phonepad/`，Windows：`%APPDATA%\PhonePad\`），默认 4 位 hex，重启不变；想换码删掉 `token` 文件即可。
- 信任设备只保存设备令牌的 SHA-256（`trusted.json`，最多 32 台），可随时 `--autostart off` 或删 `trusted.json` 清空信任。
- 在公共 Wi-Fi / 合租房等环境使用时，建议保持开机自启关闭，不用时直接 Ctrl+C 退出。
- 建议在 Windows 防火墙里把 Python 的网络访问限制为「专用网络」。

## 常见问题

- **一直显示「连不上电脑」**：确认手机和电脑在同一个 Wi-Fi（不是访客网络）；路由器开了 AP 隔离 / 客户端隔离时设备互不可见；
  Windows 检查防火墙；可以先用电脑浏览器打开终端打印的地址自测。
- **提示「配对码不正确 · 请重新扫码」**：配对码每次启动会变，扫终端里最新的二维码；地址中 `?k=` 后面就是配对码。
- **光标太慢 / 太快**：右上角齿轮拖「光标灵敏度」，或启动时 `--sensitivity 1.4`。
- **滚动方向和习惯相反**：设置里打开「反转滚动方向」（或 `--invert-scroll`）。
- **手机打 `hhhhh123`，电脑显示「哈哈哈哈哈」**（v1.4.0 已修复）：Windows 中文输入法会把逐键字母截去组词；
  现在 Windows 下发文字统一走剪贴板粘贴（剪贴板不可用时用 Unicode 字符直发兜底），Linux 检测到输入法组词也会改用粘贴。
  更新到 v1.4.0 即可。若目标软件禁止粘贴，请改用快捷键芯片或先把电脑输入法切到英文。
- **中文输入不生效**：中文是通过「写剪贴板 + Ctrl/Cmd+V」粘贴的，个别禁止粘贴的软件里请改用快捷键芯片。
- **长按没进入拖拽**：要按住不动约 0.45 秒（手机会震动）；手指先移动了就会按「移动光标」处理。
- **鼠标键像被按住**：页面切走、断线时会自动松开；异常时刷新手机页面或重连一次即可。

## 项目结构

```
phonepad/
├── phonepad.py            入口：CLI、二维码、HTTP + WebSocket 服务、连接审批
├── pairing.py             配对码持久化、信任设备、常驻运行探测、键盘确认（置顶窗口/终端）
├── autostart.py           跨平台开机自启（XDG / Windows 启动文件夹 / LaunchAgent）
├── gestures.py            手势状态机（纯逻辑，可单测）
├── backends.py            鼠标键盘后端：PynputBackend / UinputBackend / DryRunBackend
├── static/index.html      手机端页面（单文件，无外部依赖）
├── tests/
│   ├── test_gestures.py   手势单元测试
│   ├── test_uinput.py     Linux uinput 虚拟鼠标/键盘后端测试（Wayland 兼容）
│   ├── test_server.py     WebSocket 协议集成测试（aiohttp TestClient）
│   ├── test_connect.py    手机发起连接 / 键盘确认 / 信任设备 / 自启动测试
│   ├── test_keyboard_input.py  Windows 输入法规避 / Linux 输入法检测 / 安装默认不启自启
│   ├── e2e_playwright.py  端到端：真实鼠标注入 + 手机视口 + CDP 触摸事件
│   └── _click_probe.py    E2E 辅助：接收真实点击的 Tk 探针窗口
├── screenshots/           界面截图
├── scripts/install.sh     树莓派 / Linux 一键安装脚本（独立 venv + phonepad 命令 + 桌面图标 + uinput 权限配置）
├── requirements.txt
├── start.bat              Windows 双击启动（自动检查/安装依赖）
├── LICENSE                MIT
└── .github/workflows/
    ├── tests.yml          CI：3.10 / 3.11 / 3.12 跑单元与协议测试
    └── release.yml        推送 v* 标签时打包 PhonePad.exe 与 phonepad-linux-x64 并发布 Release
```

## 测试

```bash
# 单元测试 + 协议集成测试（94 项，不需要图形界面）
python -m unittest discover -s tests -v

# 端到端（需要一个可用的图形显示和 playwright + chromium）
python tests/e2e_playwright.py
```

端到端测试会启动真实服务（pynput 注入 X11 鼠标），用手机视口运行页面并通过 CDP 注入触摸：
验证单指滑动位移与屏幕比例一致、轻点 / 双指轻点 / 三指轻点分别触发左 / 右 / 中键、双指上划触发滚轮、
长按拖拽按下并释放左键、设置同步到服务端等。

## 协议（便于自行扩展）

WebSocket：`ws://<电脑IP>:<端口>/ws?k=<配对码>`（扫码直连），或
`ws://<电脑IP>:<端口>/ws?request=1&device_id=<id>&name=<手机名>`（手机发起，需电脑确认）。消息均为 JSON：

| 方向 | 消息 |
| --- | --- |
| 手机 → 电脑 | `{"type":"pointer","action":"down\|move\|up\|cancel","id":1,"x":0.5,"y":0.5}`（x/y 为触控板内归一化坐标） |
| 手机 → 电脑 | `{"type":"click","button":"left\|right\|middle"}` |
| 手机 → 电脑 | `{"type":"key","keys":["ctrl","c"]}`、`{"type":"text","text":"你好"}` |
| 手机 → 电脑 | `{"type":"config","sensitivity":1.2,"scroll_sensitivity":1.0,"invert_scroll":false}`、`{"type":"ping","t":123}` |
| 手机 → 电脑 | `{"type":"autostart_get"}`、`{"type":"autostart_set","enabled":true}`（查询 / 设置开机自启） |
| 电脑 → 手机 | `{"type":"welcome","device":"书房电脑","platform":"win32","config":{...}}`、`{"type":"pong","t":123}`（信任连接带 `trusted:true`） |
| 电脑 → 手机 | `{"type":"pending","code":"42","timeout":30,"device":"手机名"}`（等待电脑确认） |
| 电脑 → 手机 | `{"type":"rejected","reason":"rejected\|timeout\|busy"}`；`{"type":"auth_failed"}`（信任失效，需重新发起） |
| 电脑 → 手机 | `{"type":"autostart","supported":true,"enabled":false,"detail":"...","message":"..."}` |
| 电脑 → 手机 | `{"type":"gesture","name":"left\|right\|middle\|drag\|drop"}`（用于震动反馈） |

手势识别放在电脑端 `gestures.py` 的 `GestureEngine`，手感参数集中在一个 `GestureConfig` 里；
换控制后端只需实现 `backends.BaseBackend` 的 `move/press/release/click/scroll/key/type_text`。

## 许可

[MIT](LICENSE) © 2026 AI-ZH
