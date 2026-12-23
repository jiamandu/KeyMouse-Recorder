"""Local, timed X11 macros. Only the visible GTK controller starts sessions."""
import json
import os
import struct
import sys
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from time import monotonic, sleep

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
from Xlib import X, XK, display, error
from Xlib.ext import record, xtest

DIRECTORY = Path.home() / "键鼠录制"
MAX_SECONDS = 3600
# The common X11 wire fields of Key, Button and Motion device events.
WIRE = struct.Struct("=BB2xI12xhh8x")
RANGE = dict(core_requests=(0, 0), core_replies=(0, 0),
             ext_requests=(0, 0, 0, 0), ext_replies=(0, 0, 0, 0),
             delivered_events=(0, 0), device_events=(X.KeyPress, X.MotionNotify),
             errors=(0, 0), client_started=False, client_died=False)
KEYS = {"kd": X.KeyPress, "ku": X.KeyRelease}
BUTTONS = {"bd": X.ButtonPress, "bu": X.ButtonRelease}


def save(data):
    DIRECTORY.mkdir(mode=0o700, exist_ok=True)
    dest = DIRECTORY / datetime.now().strftime("%Y-%m-%d_%H-%M-%S_%f.json")
    fd, tmp = tempfile.mkstemp(dir=DIRECTORY, prefix=".saving-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, separators=(",", ":"))
        os.replace(tmp, dest)
    finally:
        Path(tmp).unlink(missing_ok=True)
    return dest


def load(path, screen, stop_code):
    if path.is_symlink() or not path.is_file():
        raise ValueError("找不到该录制文件。")
    with path.open(encoding="utf-8") as f:
        data = json.load(f)
    bad = ValueError("文件格式不正确，无法回放。")
    if not isinstance(data, dict) or data.get("format") != "desktop-macro-1":
        raise bad
    if data.get("screen") != screen:
        raise ValueError("屏幕尺寸和录制时不同，请先恢复原来的显示设置。")
    ms, events = data.get("duration_ms"), data.get("events")
    if (type(ms) is not int or not 0 <= ms <= MAX_SECONDS * 1000
            or not isinstance(events, list) or not events):
        raise bad
    previous = 0
    for e in events:
        if not isinstance(e, list) or len(e) < 3 or type(e[1]) is not str:
            raise bad
        t, kind, *args = e
        if not all(type(n) is int for n in (t, *args)) or not previous <= t <= ms:
            raise bad
        previous = t
        if kind in KEYS:
            if len(args) != 1 or not 8 <= args[0] <= 255 or args[0] == stop_code:
                raise bad
        elif kind == "m" or kind in BUTTONS:
            if kind in BUTTONS and (len(args) != 3 or not 1 <= args[0] <= 255):
                raise bad
            if kind == "m" and len(args) != 2:
                raise bad
            x, y = args[-2:]
            if not (0 <= x < screen[0] and 0 <= y < screen[1]):
                raise bad
        else:
            raise bad
    return data


class Controls:
    """Reserve only F8, from the start of the countdown until completion."""
    def __init__(self):
        self.d = display.Display()
        self.root = self.d.screen().root
        self.f8 = self.d.keysym_to_keycode(XK.XK_F8)
        self.poll_at = 0
        try:
            if not all(self.d.has_extension(s) for s in ("RECORD", "XTEST")):
                raise RuntimeError("当前桌面不支持 X11 录制与回放。")
            if not self.f8:
                raise RuntimeError("没有找到 F8 键。")
            # GNOME reserves Alt+F8. A wildcard grab would then fail even
            # for bare F8. Keep Ctrl/Shift and lock-state variants separate.
            errors = {}
            variants = X.LockMask | X.Mod2Mask | X.Mod3Mask | X.ControlMask | X.ShiftMask
            for mask in range(256):
                if mask & ~variants:
                    continue
                errors[mask] = error.CatchError()
                self.root.grab_key(self.f8, mask, False, X.GrabModeAsync,
                                   X.GrabModeAsync, onerror=errors[mask])
            self.d.sync()
            if errors[0].get_error():
                raise RuntimeError("F8 已被其他程序占用，请先关闭冲突的快捷键。")
            self.screen = self.size()
        except Exception:
            self.d.close()
            raise

    def size(self):
        geometry = self.root.get_geometry()
        return [geometry.width, geometry.height]

    def stopped(self):
        while self.d.pending_events():
            event = self.d.next_event()
            if event.type == X.KeyPress and event.detail == self.f8:
                return True
        # A menu or window switcher may have a temporary keyboard grab.
        now = monotonic()
        if now >= self.poll_at:
            self.poll_at = now + 0.025
            if self.f8_down():
                return True
        return False

    def f8_down(self):
        return bool(self.d.query_keymap()[self.f8 // 8] & (1 << (self.f8 % 8)))

    def ready(self):
        if self.size() != self.screen:
            raise RuntimeError("屏幕尺寸已改变，请恢复显示设置再试。")
        p = self.root.query_pointer()
        if any(self.d.query_keymap()) or p.mask & (X.Button1Mask | X.Button2Mask |
                                                  X.Button3Mask | X.Button4Mask | X.Button5Mask):
            raise RuntimeError("倒计时结束时请松开键盘和鼠标按钮，然后重试。")
        return p.root_x, p.root_y

    def finish_stop_key(self):
        # A normal tap should not leak an unmatched F8 release to the target.
        deadline = monotonic() + 0.14
        while self.f8_down():
            if monotonic() >= deadline:
                self.d.ungrab_keyboard(X.CurrentTime)
                break
            sleep(0.004)

    def close(self):
        try:
            self.finish_stop_key()
        finally:
            self.d.close()


class Recording:
    def __init__(self, controls, seconds):
        self.c = controls
        x, y = controls.ready()
        self.events = [[0, "m", x, y]]
        self.limit = seconds * 1000
        self.cutoff = None
        self.problem = None
        self.enabled = threading.Event()
        self.stream = display.Display()
        self.ctx = controls.d.record_create_context(0, [record.AllClients], [RANGE])
        controls.d.sync()
        self.started = monotonic()
        self.worker = threading.Thread(target=self._read, daemon=True)
        self.worker.start()
        if not self.enabled.wait(1) or self.problem:
            self.end()
            raise RuntimeError("无法启动录制，请检查 X11 会话。")

    def _read(self):
        try:
            self.stream.record_enable_context(self.ctx, self._receive)
        except Exception as exc:
            self.problem = exc
        finally:
            self.enabled.set()
            self.stream.close()

    def _receive(self, reply):
        if reply.category == record.StartOfData:
            self.base = reply.server_time
            self.started = monotonic()
            self.enabled.set()
            return
        if reply.category != record.FromServer or self.cutoff is not None:
            return
        for kind, code, timestamp, x, y in WIRE.iter_unpack(reply.data):
            # Server milliseconds wrap after about 49 days.
            delta = (timestamp - self.base) & 0xffffffff
            if delta > 0x7fffffff:
                delta = 0
            t = max(delta, self.events[-1][0])
            if t > self.limit:
                self.cutoff = self.limit
                break
            if kind in (X.KeyPress, X.KeyRelease):
                if code == self.c.f8:
                    self.cutoff = t
                    break
                e = [t, "kd" if kind == X.KeyPress else "ku", code]
            elif kind in (X.ButtonPress, X.ButtonRelease):
                e = [t, "bd" if kind == X.ButtonPress else "bu", code, x, y]
            elif kind == X.MotionNotify:
                e = [t, "m", x, y]
                if self.events[-1][:2] == [t, "m"]:
                    self.events[-1] = e
                    continue
            else:
                continue
            self.events.append(e)

    def end(self):
        elapsed = round((monotonic() - self.started) * 1000)
        self.c.d.record_disable_context(self.ctx)
        self.c.d.sync()
        self.worker.join(1)
        self.c.d.record_free_context(self.ctx)
        self.c.d.sync()
        if self.worker.is_alive() or self.problem:
            raise RuntimeError("录制连接中断，未生成文件。")
        if len(self.events) <= 1:
            return None
        duration = self.cutoff if self.cutoff is not None else min(self.limit, elapsed)
        return {"format": "desktop-macro-1", "screen": self.c.screen,
                "duration_ms": max(duration, self.events[-1][0]), "events": self.events}


class Playback:
    def __init__(self, controls, data):
        controls.ready()
        self.c = controls
        self.d = controls.d
        self.events = data["events"]
        self.limit = data["duration_ms"]
        self.pos = 0
        self.held = {}
        self.started = monotonic()

    def move(self, x, y):
        xtest.fake_input(self.d, X.MotionNotify, root=self.c.root.id, x=x, y=y)

    def step(self, elapsed):
        # Schedule against the original start time so delays never accumulate.
        start = self.pos
        while self.pos < len(self.events) and self.pos - start < 64:
            t, kind, *a = self.events[self.pos]
            if t > elapsed:
                break
            if kind == "m":
                self.move(*a)
            else:
                code = a[0]
                if kind in BUTTONS:
                    self.move(*a[1:])
                    event_type = BUTTONS[kind]
                else:
                    event_type = KEYS[kind]
                xtest.fake_input(self.d, event_type, detail=code)
                pair = (kind[0], code)
                if kind.endswith("d"):
                    self.held[pair] = None
                else:
                    self.held.pop(pair, None)
            self.pos += 1
        if self.pos != start:
            self.d.flush()
        return self.pos == len(self.events) and elapsed >= self.limit

    def end(self):
        # Also run on F8, UI shutdown, or a recording that ended mid-drag.
        finish_grab = True
        for key_or_button, code in reversed(self.held):
            # Deliver the key-up to the target, not our active F8 grab.
            if key_or_button == "k" and finish_grab:
                self.d.flush()
                self.c.finish_stop_key()
                finish_grab = False
            release = X.KeyRelease if key_or_button == "k" else X.ButtonRelease
            xtest.fake_input(self.d, release, detail=code)
        self.held.clear()
        self.d.sync()
