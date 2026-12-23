#!/usr/bin/env bash
set -eu
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"

show_error() {
    printf '%s\n' "$1" >&2
    if [[ ! -t 2 && -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]] && command -v zenity >/dev/null; then
        zenity --error --no-markup --title="键鼠录制器" --text="$1" 2>/dev/null || true
    fi
    exit 1
}

if [[ "${XDG_SESSION_TYPE:-}" == wayland || ( -n "${WAYLAND_DISPLAY:-}" && "${XDG_SESSION_TYPE:-}" != x11 ) ]]; then
    show_error "当前是 Wayland 会话。请保存工作并注销，在登录界面选择 Ubuntu on Xorg 后重新登录。"
fi
[[ -n "${DISPLAY:-}" ]] || show_error "请在有图形界面的 Ubuntu Xorg 桌面中启动。"
[[ -r ./macro.py && -r ./recorder.py && -r ./lib/Xlib/__init__.py && -r ./lib/six.py ]] || show_error "文件不完整，请先将整个压缩包解压到同一个文件夹。"
export GDK_BACKEND=x11
if ! /usr/bin/python3 -EsB - <<'PY'
import sys
if sys.version_info < (3, 8):
    sys.exit(1)
import gi, cairo
gi.require_version("Gtk", "3.0")
gi.require_foreign("cairo")
from gi.repository import Gtk
PY
then
    show_error "请在终端安装所需的系统组件，再启动程序。
sudo apt install python3 python3-gi python3-cairo python3-gi-cairo gir1.2-gtk-3.0"
fi
exec /usr/bin/python3 -EsB ./recorder.py
