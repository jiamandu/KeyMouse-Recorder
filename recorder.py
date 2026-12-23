#!/usr/bin/python3 -s
"""Chinese desktop UI for user-initiated recording and playback on Ubuntu/X11."""
import math
import os
import signal
import sys
from time import monotonic

import gi
import cairo
gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, Gdk, GLib, Gio, Pango

import macro

CSS = b"""
#main {background-color: #f4f6fa; color: #17253b;}
#main label, #indicator label {font-family: "Noto Sans CJK SC", sans-serif; font-size: 14px;}
#main .title {font-size: 22px; font-weight: 700; color: #17253b;}
#main .hint {font-size: 13px; color: #50627b;}
#main .section {font-size: 15px; font-weight: 700; color: #17253b;}
#main .shortcut {background-color: #e1e8f5; border-radius: 6px; color: #284369;
                 padding: 4px 10px; font-size: 13px; font-weight: 600;}
#main .panel {background-color: white; border-radius: 12px; border: 1px solid #dbe2ec;
              padding: 17px 19px;}
#main .action {border-radius: 8px; box-shadow: none; background-image: none;
               border: none; font-weight: 600; text-shadow: none; padding: 10px 16px;}
#main .action label, #main .action image {color: #fff; -gtk-icon-shadow: none;}
#record {background-color: #c43646;}
#record:hover {background-color: #ac2938;}
#play {background-color: #215bc1;}
#play:hover {background-color: #164ba8;}
#loop {background-color: #007469;}
#loop:hover {background-color: #005e55;}
#main .action:disabled {background-color: #9aa9bf;}
#main .link, #main .link label {font-size: 13px; color: #2058b4; padding: 0;}
#main .status {font-size: 13px; color: #2a516c;}
#main .error {color: #b32033;}
#indicator {background-color: #152541;}
#indicator.record {background-color: #ab2335;}
#indicator.play {background-color: #174da4;}
#indicator.loop {background-color: #00665e;}
#indicator label {color: white; font-size: 14px; font-weight: 600; padding: 8px 15px;}
"""


def label(text, style="hint"):
    w = Gtk.Label(label=text, xalign=0)
    w.get_style_context().add_class(style)
    return w


def add(parent, child, expand=False):
    parent.pack_start(child, expand, expand, 0)
    return child


def button(title, icon, callback, name=None):
    widget = Gtk.Button.new_with_label(title)
    widget.set_image(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.BUTTON))
    widget.set_always_show_image(True)
    widget.connect("clicked", callback)
    if name:
        widget.set_name(name)
        widget.set_size_request(135, 44)
        widget.get_style_context().add_class("action")
    else:
        widget.set_relief(Gtk.ReliefStyle.NONE)
        widget.get_style_context().add_class("link")
    return widget


def panel(parent):
    box = add(parent, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10))
    box.get_style_context().add_class("panel")
    return box


def clock(seconds):
    m, s = divmod(max(0, math.ceil(seconds)), 60)
    return f"{m:02d}∶{s:02d}"


class Indicator(Gtk.Window):
    """A click-through, non-focusing banner, even when changing applications."""
    def __init__(self):
        super().__init__(type=Gtk.WindowType.POPUP)
        self.set_name("indicator")
        self.set_accept_focus(False)
        self.set_focus_on_map(False)
        self.set_keep_above(True)
        self.set_skip_taskbar_hint(True)
        self.stick()
        self.text = Gtk.Label()
        self.add(self.text)
        self.set_size_request(304, 40)
        self.input_shape_combine_region(cairo.Region())

    def show_countdown(self, parent):
        d = self.get_display()
        monitor = d.get_monitor_at_window(parent.get_window()) or d.get_monitor(0)
        bounds = monitor.get_geometry()
        self.move(bounds.x + (bounds.width - 304) // 2, bounds.y + 6)
        self.show_all()
        self.get_window().input_shape_combine_region(cairo.Region(), 0, 0)

    def set_state(self, state, message):
        style = self.get_style_context()
        for name in ("record", "play", "loop"):
            if name == state:
                if not style.has_class(name):
                    style.add_class(name)
            else:
                style.remove_class(name)
        if self.text.get_text() != message:
            self.text.set_text(message)


class Window(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="键鼠录制器")
        self.set_name("main")
        self.set_icon_name("input-keyboard")
        self.set_resizable(False)
        self.set_position(Gtk.WindowPosition.CENTER)
        self.connect("delete-event", self.on_close)
        self.controls = self.session = None
        self.source = None
        self.banner = Indicator()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.set_border_width(22)
        self.add(box)
        head = add(box, Gtk.Box(spacing=10))
        add(head, label("键鼠录制与回放", "title"), True)
        add(head, label("F8  随时停止", "shortcut"))
        add(box, label("点击后有 3 秒准备时间，请切换到目标窗口并松开按键。"))

        rec = panel(box)
        settings = add(rec, Gtk.Box(spacing=10))
        add(settings, label("跨窗口录制", "section"), True)
        add(settings, label("最长"))
        self.duration = add(settings, Gtk.SpinButton.new_with_range(1, macro.MAX_SECONDS, 1))
        self.duration.set_value(60)
        self.duration.set_numeric(True)
        self.duration.set_width_chars(5)
        self.duration.set_increments(1, 30)
        self.duration.set_tooltip_text("可输入 1 到 3600 秒，也可以按 F8 提前停止。")
        add(settings, label("秒  "))
        self.start_btn = add(settings, button("开始录制", "media-record-symbolic",
                                             lambda _: self.begin("record"), "record"))
        add(rec, label("将记录按键、鼠标轨迹、点击和滚轮。请勿输入密码或验证码。"))

        play = panel(box)
        heading = add(play, Gtk.Box(spacing=12))
        add(heading, label("本机录制文件", "section"), True)
        add(heading, button("打开文件夹", "folder-open-symbolic", self.open_folder))
        row = add(play, Gtk.Box(spacing=12))
        self.selector = add(row, Gtk.ComboBoxText(), True)
        for cell in self.selector.get_cells():
            cell.set_property("ellipsize", Pango.EllipsizeMode.MIDDLE)
        self.play_btn = add(row, button("回放一次", "media-playback-start-symbolic",
                                        lambda _: self.begin("play"), "play"))
        loop = add(play, Gtk.Box(spacing=8))
        add(loop, label("轮数"))
        self.rounds = add(loop, Gtk.Entry())
        self.rounds.set_width_chars(5)
        self.rounds.set_placeholder_text("不限")
        self.rounds.set_input_purpose(Gtk.InputPurpose.DIGITS)
        self.rounds.set_tooltip_text("可填回放总轮数。留空时持续循环，按 F8 停止。")
        add(loop, label("间隔"))
        self.gap = add(loop, Gtk.SpinButton.new_with_range(0, 3600, 0.1))
        self.gap.set_digits(1)
        self.gap.set_width_chars(5)
        self.gap.set_numeric(True)
        self.gap.set_increments(0.1, 1)
        self.gap.set_tooltip_text("每轮结束后等待的秒数。设为 0 即连续回放。")
        add(loop, label("秒"), True)
        self.loop_btn = add(loop, button("循环回放", "media-playlist-repeat-symbolic",
                                         lambda _: self.begin("loop"), "loop"))
        add(play, label("轮数留空时持续回放，按 F8 停止。请先还原窗口和页面状态。"))
        self.status = add(box, label("就绪   ·   录制仅保存在本机", "status"))
        self.status.set_line_wrap(True)
        self.status.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.status.set_max_width_chars(52)
        self.files = []
        self.reload()
        self.connect("focus-in-event", self.focused)
        self.show_all()

    def on_close(self, *_):
        if self.controls:
            self.finish("已停止")
        self.banner.destroy()
        return False

    def focused(self, *_):
        if not self.controls:
            self.reload()
        return False

    def report(self, message, failed=False):
        cls = self.status.get_style_context()
        (cls.add_class if failed else cls.remove_class)("error")
        self.status.set_text(message)

    def reload(self, newest=None):
        selected = self.selector.get_active()
        prev = self.files[selected] if 0 <= selected < len(self.files) else None
        files = sorted(macro.DIRECTORY.glob("*.json"), reverse=True)
        if self.selector.get_active() >= 0 and files == self.files and not newest:
            return
        self.files = files
        self.selector.remove_all()
        for path in self.files:
            name = path.stem
            if len(name) == 26 and name[-7] == "_":
                name = name[:10] + "    " + name[11:19].replace("-", ":")
            self.selector.append_text(name)
        if not self.files:
            self.selector.append_text("暂无录制")
        for widget in self.play_btn, self.loop_btn, self.selector:
            widget.set_sensitive(bool(self.files))
        chosen = newest or prev
        self.selector.set_active(files.index(chosen) if chosen in files else 0)

    def open_folder(self, _):
        try:
            macro.DIRECTORY.mkdir(mode=0o700, exist_ok=True)
            Gio.AppInfo.launch_default_for_uri(macro.DIRECTORY.as_uri(), None)
        except Exception as exc:
            self.report(f"无法打开文件夹。{exc}", True)

    def begin(self, mode):
        if self.controls:
            return
        self.mode = mode
        self.data = None
        self.completed = 0
        self.total = 1
        self.interval = 0
        try:
            self.duration.update()
            self.seconds = self.duration.get_value_as_int()
            if mode == "loop":
                count = self.rounds.get_text().strip()
                if count and (not count.isdecimal() or int(count) < 1):
                    self.rounds.grab_focus()
                    self.report("轮数请填写正整数，或留空持续回放。", True)
                    return
                self.total = int(count) if count else None
                self.gap.update()
                self.interval = self.gap.get_value()
            if os.environ.get("XDG_SESSION_TYPE") == "wayland":
                raise RuntimeError("请使用 Xorg 桌面会话。")
            if mode == "record":
                macro.DIRECTORY.mkdir(mode=0o700, exist_ok=True)
            self.controls = macro.Controls()
            if mode != "record":
                item = self.files[self.selector.get_active()]
                self.data = macro.load(item, self.controls.screen, self.controls.f8)
            self.banner.set_state("", "请切换到目标窗口")
            self.banner.show_countdown(self)
            self.hide()
            self.start_at = monotonic() + 3
            self.next_size_check = self.start_at
            self.tick()
        except Exception as exc:
            self.finish(str(exc), True)

    def wait_for_round(self, now):
        remaining = self.start_at - now
        if self.completed:
            self.banner.set_state("loop", f"已完成 {self.completed} 轮    {remaining:.1f} 秒后继续    F8 停止")
        else:
            title = {"record": "开始录制", "play": "开始回放", "loop": "开始循环回放"}[self.mode]
            self.banner.set_state("", f"{math.ceil(remaining)} 秒后{title}     F8 取消")
        self.source = GLib.timeout_add(max(1, min(12, math.ceil(remaining * 1000))), self.tick)
        return False

    def end_round(self):
        self.completed += 1
        if self.mode == "play":
            return self.finish("回放已完成")
        if self.total is not None and self.completed >= self.total:
            return self.finish(f"循环回放已完成，共 {self.completed} 轮")
        # Release all simulated keys/buttons before waiting. Keep the F8 grab
        # and yield to GTK even for zero gap or a zero-duration recording.
        self.session.end()
        self.session = None
        self.start_at = monotonic() + self.interval
        self.source = GLib.timeout_add(1, self.tick)
        return False

    def tick(self):
        self.source = None
        try:
            now = monotonic()
            stopped = self.controls.stopped()
            if stopped and self.mode == "loop" and (self.completed or self.session):
                return self.finish(f"循环已停止，已完整回放 {self.completed} 轮")
            if now >= self.next_size_check:
                if self.controls.size() != self.controls.screen:
                    return self.finish("屏幕尺寸已改变，已停止", True, discard=True)
                self.next_size_check = now + 0.25
            if self.session is None:
                if stopped:
                    return self.finish("已取消，未执行操作")
                if now < self.start_at:
                    return self.wait_for_round(now)
                if self.mode == "record":
                    self.session = macro.Recording(self.controls, self.seconds)
                else:
                    self.session = macro.Playback(self.controls, self.data)
            s = self.session
            now = monotonic()
            elapsed = (now - s.started) * 1000
            left = clock((s.limit - elapsed) / 1000)
            if self.mode == "record":
                if stopped or elapsed >= s.limit or s.cutoff is not None or not s.worker.is_alive():
                    return self.finish("录制结束")
                self.banner.set_state("record", f"●  录制中    剩余 {left}     F8 停止")
                delay = 12
            else:
                if stopped:
                    return self.finish("已中止回放")
                if s.step(elapsed):
                    return self.end_round()
                if self.mode == "loop":
                    number = str(self.completed + 1)
                    if self.total is not None:
                        number += f"/{self.total}"
                    self.banner.set_state("loop", f"循环  第 {number} 轮    剩余 {left}    F8 停止")
                else:
                    self.banner.set_state("play", f"▶  回放中    剩余 {left}     F8 停止")
                until = s.events[s.pos][0] if s.pos < len(s.events) else s.limit
                delay = max(1, min(10, math.ceil(until - (monotonic() - s.started) * 1000)))
            self.source = GLib.timeout_add(delay, self.tick)
        except Exception as exc:
            self.finish(str(exc), True, discard=True)
        return False

    def finish(self, message, failed=False, discard=False):
        if self.source:
            GLib.source_remove(self.source)
            self.source = None
        result = None
        try:
            if self.session:
                result = self.session.end()
                if self.mode == "record" and not result and not failed:
                    message = "未检测到操作，没有生成文件"
        except Exception as exc:
            message, failed = str(exc), True
        finally:
            if self.controls:
                self.controls.close()
            self.controls = self.session = self.data = None
            self.banner.hide()
        newest = None
        if result and not discard:
            try:
                newest = macro.save(result)
                seconds = result["duration_ms"] / 1000
                message = f"已保存 {seconds:.2f} 秒的操作，已选中新录制的文件"
            except Exception as exc:
                message, failed = f"保存失败。{exc}", True
        self.reload(newest)
        self.report(message, failed)
        self.show()
        self.present()
        return False


def activate(app):
    windows = app.get_windows()
    window = windows[0] if windows else Window(app)
    if not window.controls:
        window.present()


def main():
    GLib.set_application_name("键鼠录制器")
    provider = Gtk.CssProvider()
    provider.load_from_data(CSS)
    Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), provider,
                                             Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    app = Gtk.Application(application_id="local.desktop.MacroRecorder")
    app.connect("activate", activate)
    def stop():
        for window in app.get_windows():
            window.close()
        return False
    for sig in (signal.SIGINT, signal.SIGTERM):
        GLib.unix_signal_add(GLib.PRIORITY_HIGH, sig, stop)
    return app.run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
