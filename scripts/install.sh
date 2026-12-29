#!/usr/bin/env bash
# PhonePad 一键安装脚本（树莓派 / Linux 桌面）
#
# 用法：
#   curl -fsSL https://cdn.jsdelivr.net/gh/AI-ZH/phonepad@v1.4.1/scripts/install.sh | bash
# 或 GitHub 源：
#   curl -fsSL https://raw.githubusercontent.com/AI-ZH/phonepad/main/scripts/install.sh | bash
#
# 可选环境变量：
#   PHONEPAD_HOME     安装目录（默认 ~/.local/share/phonepad）
#   PHONEPAD_REF      源码分支或标签（默认 main）
#   PHONEPAD_REPO     源码仓库（默认 AI-ZH/phonepad）
#   PHONEPAD_CDN      优先使用的 CDN 前缀（默认 https://cdn.jsdelivr.net/gh/<repo>@<ref>）
#   PHONEPAD_BIN_DIR  命令安装目录（默认 ~/.local/bin）
#
# 说明：只安装到当前用户目录，不污染系统 Python；需要图形桌面（X11 或 Wayland 均可）才能控制鼠标。

set -euo pipefail

say()  { printf '\033[1;36m[PhonePad]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[PhonePad]\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31m[PhonePad]\033[0m %s\n' "$*" >&2; exit 1; }

PREFIX="${PHONEPAD_HOME:-$HOME/.local/share/phonepad}"
APP_DIR="$PREFIX/app"
VENV_DIR="$PREFIX/venv"
REPO="${PHONEPAD_REPO:-AI-ZH/phonepad}"
REF="${PHONEPAD_REF:-main}"
CDN="${PHONEPAD_CDN:-https://cdn.jsdelivr.net/gh/$REPO@$REF}"
BIN_DIR="${PHONEPAD_BIN_DIR:-$HOME/.local/bin}"
BIN="$BIN_DIR/phonepad"
ARCH="$(uname -m)"
FILES=(phonepad.py pairing.py autostart.py gestures.py backends.py requirements.txt static/index.html)

# ---------- 需要 root 权限时用 sudo ----------
run_root() {
  if [ "$(id -u)" -eq 0 ]; then
    "$@"
  elif command -v sudo >/dev/null 2>&1; then
    sudo "$@"
  else
    return 1
  fi
}

apt_install() {
  command -v apt-get >/dev/null 2>&1 || return 1
  say "补装系统依赖：$*（可能需要输入 sudo 密码）"
  run_root apt-get update -qq || true
  run_root env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "$@"
}

# 带短超时的下载：网络不通时最多等十几秒就换下一个源，不会像 git clone 那样卡住
fetch_file() {
  curl -fsSL --connect-timeout 6 --max-time 40 --retry 1 --retry-delay 1 "$1" -o "$2"
}

# ---------- 1. 确保有 Python 3.9+ ----------
PY="$(command -v python3 || true)"
if [ -z "$PY" ]; then
  apt_install python3 python3-venv python3-pip || die "未找到 python3，请先安装 Python 3.9+ 后重试"
  PY="$(command -v python3 || true)"
fi
[ -n "$PY" ] || die "未找到 python3。"
if ! "$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)'; then
  die "需要 Python 3.9 或更高版本，当前是：$("$PY" --version 2>&1)"
fi
say "Python：$("$PY" --version 2>&1)（$ARCH）"

# ---------- 2. 准备虚拟环境（缺 python3-venv 时自动补装） ----------
if [ ! -x "$VENV_DIR/bin/python" ]; then
  if ! "$PY" -m venv "$VENV_DIR" >/dev/null 2>&1; then
    rm -rf "$VENV_DIR"
    apt_install python3-venv python3-pip || true
    "$PY" -m venv "$VENV_DIR" || die "无法创建虚拟环境（Debian/Ubuntu/树莓派可先执行：sudo apt install python3-venv）"
  fi
fi

# ---------- 3. 下载源码（CDN 逐文件 → GitHub 压缩包，均带超时） ----------
mkdir -p "$PREFIX"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

say "下载源码（$REPO @ $REF）..."
ok=0
for f in "${FILES[@]}"; do
  mkdir -p "$TMP/app/$(dirname "$f")"
  if fetch_file "$CDN/$f" "$TMP/app/$f" 2>/dev/null; then
    ok=1
  else
    ok=0
    break
  fi
done

if [ "$ok" != "1" ]; then
  rm -rf "$TMP/app" "$TMP/src.tar.gz"
  say "CDN 不可用，改从 GitHub 下载源码压缩包（最多等 90 秒）..."
  if curl -fsSL --connect-timeout 8 --max-time 90 \
      "https://github.com/$REPO/archive/refs/heads/$REF.tar.gz" -o "$TMP/src.tar.gz" 2>/dev/null \
    || curl -fsSL --connect-timeout 8 --max-time 90 \
      "https://github.com/$REPO/archive/refs/tags/$REF.tar.gz" -o "$TMP/src.tar.gz" 2>/dev/null; then
    mkdir -p "$TMP/app"
    tar -xzf "$TMP/src.tar.gz" -C "$TMP/app" --strip-components=1 2>/dev/null || true
  fi
fi

if [ ! -f "$TMP/app/phonepad.py" ] || [ ! -f "$TMP/app/static/index.html" ]; then
  die "源码下载失败。请检查树莓派网络后重试，或先在别的电脑下载源码再拷贝过来运行 scripts/install.sh"
fi
rm -rf "$APP_DIR"
mkdir -p "$PREFIX"
mv "$TMP/app" "$APP_DIR"
say "源码就绪（$(du -sh "$APP_DIR" | cut -f1)）"

# ---------- 4. 安装 Python 依赖 ----------
say "安装依赖（aiohttp / pynput / qrcode / pyperclip / evdev，约 30~90 秒，请稍候）..."
PIP_PY="$VENV_DIR/bin/python"
PIP_OPTS=(--quiet --disable-pip-version-check --timeout 25 --retries 2)
# 只有 32 位树莓派系统（armv7l/armv6l）才附加 piwheels（官方源没有 armv7l 轮子）；
# aarch64 的 PyPI 官方/镜像本身就有预编译轮子，少查一个源更稳、更快。
EXTRA_INDEX=()
case "$ARCH" in
  armv7l|armv6l) EXTRA_INDEX=(--extra-index-url https://www.piwheels.org/simple) ;;
esac
# 依次尝试国内多个 PyPI 镜像，最后回退官方源；某个源断连（RemoteDisconnected）时自动换下一个
MIRRORS=(
  "https://pypi.tuna.tsinghua.edu.cn/simple"
  "https://mirrors.aliyun.com/pypi/simple"
  "https://pypi.mirrors.ustc.edu.cn/simple"
  "https://pypi.org/simple"
)
# Linux 上把 evdev 单独安装：万一树莓派上没有对应 Python 版本的轮子，也只会退回到 apt 的 python3-evdev，
# 不会拖累 aiohttp 等核心依赖的安装。
REQ_FILE="$APP_DIR/requirements.txt"
if [ "$(uname -s)" = "Linux" ]; then
  REQ_FILE="$APP_DIR/.requirements-core.txt"
  grep -v '^evdev' "$APP_DIR/requirements.txt" > "$REQ_FILE" || true
fi
PIP_OK=0
for m in "${MIRRORS[@]}"; do
  say "尝试镜像：$m"
  if "$PIP_PY" -m pip install "${PIP_OPTS[@]}" "${EXTRA_INDEX[@]}" -i "$m" -r "$REQ_FILE"; then
    PIP_OK=1
    break
  fi
  warn "该源不可用或不稳定，换下一个..."
done
rm -f "$APP_DIR/.requirements-core.txt"
if [ "$PIP_OK" != "1" ]; then
  # 最后兜底：直接用系统 apt 的 Python 包（Debian / 树莓派官方源里这些都带）
  warn "所有 PyPI 镜像都失败了，尝试用系统 apt 包兜底..."
  if apt_install python3-aiohttp python3-pynput python3-qrcode python3-pyperclip python3-evdev; then
    rm -rf "$VENV_DIR"
    "$PY" -m venv --system-site-packages "$VENV_DIR" || die "无法重建虚拟环境"
    "$VENV_DIR/bin/python" -c 'import aiohttp, pynput, qrcode, pyperclip' \
      || die "apt 安装的依赖仍不可用，请检查树莓派的网络（DNS / 代理）后重试"
    say "已通过系统 apt 包安装依赖"
  else
    die "依赖安装失败。请检查树莓派网络后重新运行安装命令（已下载的源码和虚拟环境会复用，不会重来）"
  fi
fi
if [ "$(uname -s)" = "Linux" ] && ! "$PIP_PY" -c 'import evdev' >/dev/null 2>&1; then
  say "补充安装 Wayland 支持依赖 evdev ..."
  _ev_ok=0
  for m in "${MIRRORS[@]}"; do
    if "$PIP_PY" -m pip install "${PIP_OPTS[@]}" "${EXTRA_INDEX[@]}" -i "$m" 'evdev>=1.6'; then
      _ev_ok=1
      break
    fi
    warn "该源没装上 evdev，换下一个..."
  done
  if [ "$_ev_ok" != "1" ]; then
    warn "pip 装 evdev 失败，改用系统 apt 包 python3-evdev..."
    if apt_install python3-evdev; then
      sed -i 's/^include-system-site-packages = false/include-system-site-packages = true/' "$VENV_DIR/pyvenv.cfg" 2>/dev/null || true
      "$PIP_PY" -c 'import evdev' >/dev/null 2>&1 \
        && say "已启用系统 python3-evdev（Wayland 虚拟鼠标可用）" \
        || warn "evdev 仍不可用：Wayland 下可能无法控制鼠标，可稍后手动 sudo apt install python3-evdev"
    else
      warn "evdev 安装失败：Wayland 下可能无法控制鼠标，可稍后手动 sudo apt install python3-evdev"
    fi
  fi
fi

# ---------- 4.6 Wayland 兼容：配置 /dev/uinput 虚拟鼠标权限（仅 Linux 桌面 / 树莓派） ----------
if [ "$(uname -s)" = "Linux" ] && [ -d /sys/class/misc ] && [ -z "${PHONEPAD_SKIP_UINPUT:-}" ]; then
  say "配置 Wayland 虚拟鼠标权限（需要 sudo，可能要输入登录密码）..."
  _ui_ok=0
  if [ -e /dev/uinput ]; then
    _ui_ok=1
  elif run_root modprobe uinput >/dev/null 2>&1 && [ -e /dev/uinput ]; then
    _ui_ok=1
  fi
  if [ "$_ui_ok" = "1" ]; then
    echo "uinput" | run_root tee /etc/modules-load.d/uinput.conf >/dev/null 2>&1 || true
    RULE='KERNEL=="uinput", SUBSYSTEM=="misc", GROUP="input", MODE="0660", OPTIONS+="static_node=uinput"'
    echo "$RULE" | run_root tee /etc/udev/rules.d/60-phonepad-uinput.rules >/dev/null 2>&1 || true
    run_root udevadm control --reload-rules >/dev/null 2>&1 || true
    run_root udevadm trigger /sys/class/misc/uinput >/dev/null 2>&1 || true
    run_root usermod -aG input "$(id -un)" >/dev/null 2>&1 || true
    run_root setfacl -m "u:$(id -un):rw" /dev/uinput >/dev/null 2>&1 || true
    if [ -w /dev/uinput ]; then
      say "Wayland 虚拟鼠标已就绪（/dev/uinput 当前可写）"
    else
      warn "/dev/uinput 权限已写入配置，但当前会话还不能直接写：重新登录或重启后生效"
    fi
  else
    warn "系统未能加载 uinput 模块（容器或精简系统常见），跳过 Wayland 虚拟鼠标配置；X11 下仍可用"
  fi
fi

# ---------- 5. 生成 phonepad 命令 ----------
mkdir -p "$BIN_DIR"
cat > "$BIN" <<EOF
#!/bin/sh
exec "$VENV_DIR/bin/python" "$APP_DIR/phonepad.py" "\$@"
EOF
chmod +x "$BIN"

# ---------- 5.5 有桌面环境时生成桌面图标（树莓派等） ----------
DESKTOP_DIR=""
if command -v xdg-user-dir >/dev/null 2>&1; then
  DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
fi
if [ -z "$DESKTOP_DIR" ] || [ "$DESKTOP_DIR" = "$HOME" ]; then
  [ -d "$HOME/Desktop" ] && DESKTOP_DIR="$HOME/Desktop"
fi
if [ -n "$DESKTOP_DIR" ] && [ -d "$DESKTOP_DIR" ]; then
  # 桌面入口的包装脚本：程序退出或出错时停住窗口，方便看报错
  LAUNCHER="$PREFIX/phonepad-desktop.sh"
  cat > "$LAUNCHER" <<EOF
#!/bin/sh
"$VENV_DIR/bin/python" "$APP_DIR/phonepad.py" "\$@"
rc=\$?
echo
echo "PhonePad 已退出（退出码 \$rc）。按回车关闭此窗口。"
read -r _
EOF
  chmod +x "$LAUNCHER"
  ENTRY="$DESKTOP_DIR/phonepad.desktop"
  cat > "$ENTRY" <<EOF
[Desktop Entry]
Type=Application
Name=PhonePad 手机触控板
Comment=把触屏手机变成电脑触控板 / 鼠标
Exec=$LAUNCHER
Icon=computer
Terminal=true
Categories=Utility;
EOF
  chmod +x "$ENTRY"
  gio set "$ENTRY" metadata::trusted true >/dev/null 2>&1 || true
  say "桌面图标已创建：$ENTRY"
fi

# ---------- 6. 收尾提示 ----------
say "安装完成 ✓  已装到：$PREFIX"
echo
case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *)
    warn "提示：$BIN_DIR 不在 PATH 中，先执行下面这行（或重新打开终端）："
    echo "    echo 'export PATH=\"$BIN_DIR:\$PATH\"' >> ~/.bashrc && source ~/.bashrc"
    ;;
esac
if [ -n "${WAYLAND_DISPLAY:-}" ] || [ "${XDG_SESSION_TYPE:-}" = "wayland" ]; then
  echo "当前是 Wayland 会话：PhonePad 会自动使用 uinput 虚拟鼠标（无需切回 X11）。"
  echo "如启动时提示 /dev/uinput 无权限，重新登录或重启一次即可。"
fi
if ! command -v xclip >/dev/null 2>&1 && ! command -v xsel >/dev/null 2>&1 && ! command -v wl-copy >/dev/null 2>&1; then
  echo "可选：想用手机发送中文（走剪贴板粘贴）的话，装一个剪贴板工具："
  echo "      sudo apt install wl-clipboard xclip"
fi
echo "启动： phonepad        （加 --dry-run 可只打印动作不控制鼠标）"
echo "常驻监听（开机自启）：默认关闭。可在手机 App 设置里打开「电脑开机自动待命」，"
echo "                        或终端运行 phonepad --autostart on|off|status。"
echo "连接方式：双击桌面图标可看二维码（扫码直连）；手机打开 http://<电脑IP>:8765/ 点「发起连接」，电脑按 Enter 允许。"
echo "注意：需要在有图形桌面的系统上运行（Raspberry Pi OS Desktop，不支持 Lite 无桌面版）。"
