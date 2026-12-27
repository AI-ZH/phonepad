#!/usr/bin/env bash
# PhonePad 一键安装脚本（树莓派 / Linux 桌面）
#
# 用法：
#   curl -fsSL https://raw.githubusercontent.com/AI-ZH/phonepad/main/scripts/install.sh | bash
# 国内加速：
#   curl -fsSL https://cdn.jsdelivr.net/gh/AI-ZH/phonepad@main/scripts/install.sh | bash
#
# 可选环境变量：
#   PHONEPAD_HOME     安装目录（默认 ~/.local/share/phonepad）
#   PHONEPAD_REF      源码分支或标签（默认 main）
#   PHONEPAD_REPO     源码仓库（默认 AI-ZH/phonepad）
#   PHONEPAD_BIN_DIR  命令安装目录（默认 ~/.local/bin）
#
# 说明：只安装到当前用户目录，不污染系统 Python；需要图形桌面（X11）才能控制鼠标。

set -euo pipefail

say()  { printf '\033[1;36m[PhonePad]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[PhonePad]\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31m[PhonePad]\033[0m %s\n' "$*" >&2; exit 1; }

PREFIX="${PHONEPAD_HOME:-$HOME/.local/share/phonepad}"
APP_DIR="$PREFIX/app"
VENV_DIR="$PREFIX/venv"
REPO="${PHONEPAD_REPO:-AI-ZH/phonepad}"
REF="${PHONEPAD_REF:-main}"
BIN_DIR="${PHONEPAD_BIN_DIR:-$HOME/.local/bin}"
BIN="$BIN_DIR/phonepad"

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
  say "安装系统依赖：$*（可能需要输入 sudo 密码）"
  run_root apt-get update -qq || true
  run_root env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "$@"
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

# ---------- 2. 准备虚拟环境（缺 python3-venv 时自动补装） ----------
if [ ! -x "$VENV_DIR/bin/python" ]; then
  if ! "$PY" -m venv "$VENV_DIR" >/dev/null 2>&1; then
    rm -rf "$VENV_DIR"
    apt_install python3-venv python3-pip || true
    "$PY" -m venv "$VENV_DIR" || die "无法创建虚拟环境（Debian/Ubuntu/树莓派可先执行：sudo apt install python3-venv）"
  fi
fi

# ---------- 3. 下载源码 ----------
say "下载源码（$REPO @ $REF）..."
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$PREFIX"

if command -v git >/dev/null 2>&1; then
  git clone --depth 1 --branch "$REF" "https://github.com/$REPO.git" "$TMP/src" >/dev/null 2>&1 || true
fi
if [ ! -f "$TMP/src/phonepad.py" ]; then
  rm -rf "$TMP/src"
  say "git 不可用或拉取失败，改为下载源码包..."
  URLS=(
    "https://github.com/$REPO/archive/refs/heads/$REF.tar.gz"
    "https://github.com/$REPO/archive/refs/tags/$REF.tar.gz"
    "https://codeload.github.com/$REPO/tar.gz/refs/heads/$REF"
  )
  OK=0
  for u in "${URLS[@]}"; do
    if curl -fsSL --connect-timeout 15 --max-time 180 "$u" -o "$TMP/src.tar.gz" 2>/dev/null; then
      mkdir -p "$TMP/src"
      if tar -xzf "$TMP/src.tar.gz" -C "$TMP/src" --strip-components=1 2>/dev/null && [ -f "$TMP/src/phonepad.py" ]; then
        OK=1
        break
      fi
      rm -rf "$TMP/src"
    fi
  done
  [ "$OK" = "1" ] || die "源码下载失败，请检查网络后重试（或先 git clone https://github.com/$REPO.git 再运行其中的 scripts/install.sh）"
fi

rm -rf "$APP_DIR"
mv "$TMP/src" "$APP_DIR"

# ---------- 4. 安装 Python 依赖 ----------
say "安装 Python 依赖..."
"$VENV_DIR/bin/python" -m pip install --quiet --disable-pip-version-check --upgrade pip >/dev/null 2>&1 || true
if ! "$VENV_DIR/bin/python" -m pip install --quiet --disable-pip-version-check -r "$APP_DIR/requirements.txt"; then
  say "默认源较慢或失败，改用清华镜像重试..."
  "$VENV_DIR/bin/python" -m pip install --quiet --disable-pip-version-check -r "$APP_DIR/requirements.txt" \
    -i https://pypi.tuna.tsinghua.edu.cn/simple || die "依赖安装失败，请检查网络后重试"
fi

# ---------- 5. 生成 phonepad 命令 ----------
mkdir -p "$BIN_DIR"
cat > "$BIN" <<EOF
#!/bin/sh
exec "$VENV_DIR/bin/python" "$APP_DIR/phonepad.py" "\$@"
EOF
chmod +x "$BIN"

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
if [ -n "${WAYLAND_DISPLAY:-}" ] && [ -z "${DISPLAY:-}" ]; then
  warn "检测到当前是 Wayland 会话：pynput 只支持 X11。"
  warn "树莓派：sudo raspi-config → Advanced Options → Wayland → X11，重启后在登录界面选 X11 会话。"
fi
if ! command -v xclip >/dev/null 2>&1 && ! command -v xsel >/dev/null 2>&1; then
  echo "可选：想用手机发送中文（走剪贴板粘贴）的话，装一个 xclip： sudo apt install xclip"
fi
echo "启动： phonepad        （加 --dry-run 可只打印动作不控制鼠标）"
echo "注意：需要在有图形桌面的系统上运行（Raspberry Pi OS Desktop，不支持 Lite 无桌面版）。"