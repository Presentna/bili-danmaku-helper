"""B 站小工具箱的本地终端显示和 Edge 窗口对齐。"""
import ctypes
from ctypes import wintypes as wt
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
import webbrowser

PINK = "1;38;2;255;132;173"
BLUE = "1;38;2;93;204;255"
INK = "1;38;2;236;244;255"
DIM = "38;2;154;179;208"
GREEN = "38;2;107;227;188"
_ansi = False
_console = None
_theme = None
_theme_lock = threading.Lock()
RULE = "38;2;64;104;138"
# Win32 的颜色表使用 BGR。索引色可让既有日志随主题更新，无需清除屏幕。
_SLOTS = {PINK:"95", BLUE:"96", GREEN:"92", DIM:"90", INK:"97", RULE:"94"}
_PALETTES = {
    "dark": {0:0x241910, 7:0xf3e7dd, 8:0xd0b39a, 9:0x8a6840,
             10:0xbce36b, 11:0xffcc5d, 13:0xad84ff, 15:0xfff4ec},
    "light": {0:0xfff9f5, 7:0x4e3824, 8:0x7b6750, 9:0xe3cbb2,
              10:0x547a0b, 11:0xb97b00, 13:0x7140df, 15:0x3c2820},
}


def _color(value, code):
    if _theme:
        code = _SLOTS.get(code, code)
    return f"\033[{code}m{value}\033[0m" if _ansi else value


def _safe(value):
    return re.sub(r'[\x00-\x1f\x7f-\x9f]', " ", str(value))


def _cells(s):
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)


def banner(url, who, directory):
    width = min(100, max(34, shutil.get_terminal_size((80, 24)).columns - 6))
    pad = "   "
    rule = _color("━━━", PINK) + _color("━━━", BLUE) + _color("─" * max(3, width - 6), RULE)
    print()
    print(pad + _color("     \\   /      ", BLUE) + _color("bilibili", PINK))
    print(pad + _color("   ╭───────╮    ", BLUE) + _color("B 站小工具箱", INK))
    print(pad + _color("   │", BLUE) + _color(" >   < ", PINK) + _color("│    ", BLUE)
          + _color("弹幕助手  /  表情包抓取", DIM))
    print(pad + _color("   ╰───────╯    ", BLUE))
    print(pad + rule)
    print()
    label = _color("●  服务已启动", GREEN)
    if _cells(url) + 20 < width:
        print(pad + label + "    " + _color(url, BLUE))
    else:
        print(pad + label + "\n" + pad + _color(url, BLUE))
    print()
    print(pad + _color("账号    ", DIM) + _safe(who or "未登录，可在网页扫码"))
    folder = _safe(directory)
    if _cells(folder) + 8 > width:
        folder = os.path.join("…", os.path.basename(os.path.dirname(folder)), os.path.basename(folder))
    print(pad + _color("保存到  ", DIM) + folder)
    print()
    print(pad + rule)
    print(pad + _color("运行日志", INK) + _color("    保持此窗口开启，按 Ctrl+C 退出", DIM))
    print(flush=True)


def log_line(msg):
    value = _safe(msg)
    color = PINK if any(x in value for x in ("错误", "失败", "异常")) else BLUE
    print("   " + _color(time.strftime("%H:%M:%S"), DIM) + _color("  ›  ", color)
          + value, flush=True)


class _ScreenInfo(ctypes.Structure):
    _fields_ = [("size", wt.ULONG), ("grid", wt._COORD), ("cursor", wt._COORD),
                ("attrs", wt.WORD), ("view", wt.SMALL_RECT), ("largest", wt._COORD),
                ("popup", wt.WORD), ("fullscreen", wt.BOOL), ("colors", wt.DWORD * 16)]


def set_theme(name):
    global _theme
    if _console is None or name not in _PALETTES:
        return False
    with _theme_lock:
        if name == _theme:
            return True
        k, output, hwnd = _console
        info = _ScreenInfo()
        info.size = ctypes.sizeof(info)
        if not k.GetConsoleScreenBufferInfoEx(output, ctypes.byref(info)):
            return False
        for index, value in _PALETTES[name].items():
            info.colors[index] = value
        info.view.Right += 1
        info.view.Bottom += 1
        before = _rect(hwnd)
        if not k.SetConsoleScreenBufferInfoEx(output, ctypes.byref(info)):
            return False
        _theme = name
        # 某些 conhost 版本更新调色板时会自动吸附到整字符宽度。
        if before and before != _rect(hwnd):
            _align(hwnd, before)
        return True


def configure(title, icon, managed):
    """不修改用户已有终端的窗口尺寸、调色板或标题。"""
    global _ansi, _console
    if not sys.stdout or not sys.stdout.isatty():
        return None
    if os.name != "nt":
        _ansi = "NO_COLOR" not in os.environ
        return None
    k = ctypes.WinDLL("kernel32")
    k.GetStdHandle.restype = wt.HANDLE
    output = wt.HANDLE(k.GetStdHandle(-11))
    mode = wt.DWORD()
    if k.GetConsoleMode(output, ctypes.byref(mode)):
        _ansi = bool(k.SetConsoleMode(output, mode.value | 4)) and (managed or "NO_COLOR" not in os.environ)
    k.GetConsoleWindow.restype = wt.HWND
    hwnd = k.GetConsoleWindow()
    if not managed or not hwnd:
        return None
    u = ctypes.WinDLL("user32")
    if not u.IsWindowVisible(hwnd):
        return None  # 共享 Windows Terminal 页签等伪控制台
    k.SetConsoleTitleW(title)
    if _ansi:
        _console = (k, output, hwnd)
        set_theme("light")
    if os.path.isfile(icon):
        u.LoadImageW.restype = wt.HANDLE
        u.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        for size, kind in ((16, 0), (32, 1)):
            image = u.LoadImageW(None, icon, 1, size, size, 0x10)
            if image:
                u.SendMessageW(hwnd, 0x80, kind, image)
    return hwnd


def _edge_window(title):
    """只寻找当前展示本工具的 Edge 顶层窗口，浏览器本身不做调整。"""
    u = ctypes.WinDLL("user32")
    k = ctypes.WinDLL("kernel32")
    k.OpenProcess.restype = wt.HANDLE
    matches = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def check(hwnd, _):
        if not u.IsWindowVisible(hwnd) or u.IsIconic(hwnd):
            return True
        buf = ctypes.create_unicode_buffer(512)
        u.GetClassNameW(hwnd, buf, len(buf))
        if buf.value != "Chrome_WidgetWin_1":
            return True
        u.GetWindowTextW(hwnd, buf, len(buf))
        if title not in buf.value:
            return True
        pid = wt.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        handle = k.OpenProcess(0x1000, False, pid.value)
        if handle:
            try:
                n = wt.DWORD(len(buf))
                if k.QueryFullProcessImageNameW(wt.HANDLE(handle), 0, buf, ctypes.byref(n)):
                    if os.path.basename(buf.value).lower() == "msedge.exe":
                        matches.append(hwnd)
                        return False
            finally:
                k.CloseHandle(wt.HANDLE(handle))
        return True

    u.EnumWindows(check, 0)
    return matches[0] if matches else None


def _rect(hwnd):
    r = wt.RECT()
    if not ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(r)):
        return None
    return (r.left, r.top, r.right - r.left, r.bottom - r.top)


def _align(console, bounds):
    """按系统字体的整字符格对齐，保留用户手动调整的高度及窗口前后次序。"""
    u = ctypes.windll.user32
    current = _rect(console)
    if not current or not bounds or u.IsZoomed(console) or u.IsIconic(console):
        return False
    x, y, w, h = bounds
    if w < 300 or h < 160:
        return False
    height = min(current[3], h)
    top = max(y, min(current[1], y + h - height))
    return bool(u.SetWindowPos(console, 0, x, top, w, height, 0x0014))


def _track(console, title):
    # DPI 感知限于本线程，避免更改房间识别使用的坐标系。
    u = ctypes.WinDLL("user32")
    if hasattr(u, "SetThreadDpiAwarenessContext"):
        u.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    previous = edge = None
    started = time.monotonic()
    while u.IsWindow(console):
        # 用户可关闭网页后再从快捷方式打开。重新识别时只匹配本工具。
        if not edge or not u.IsWindow(edge):
            previous = None
            edge = _edge_window(title)
            if not edge:
                time.sleep(.2 if time.monotonic() - started < 12 else 2)
                continue
        if not u.IsIconic(edge):
            bounds = _rect(edge)
            if bounds and (bounds[0],bounds[2]) != previous and _align(console, bounds):
                previous = (bounds[0],bounds[2])
        time.sleep(.55)


def open_edge(url, console, title):
    if os.name == "nt":
        for key in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
            folder = os.environ.get(key)
            if not folder:
                continue
            executable = os.path.join(folder, "Microsoft", "Edge", "Application", "msedge.exe")
            if not os.path.isfile(executable):
                continue
            try:
                # 新窗口保留直播间的活动标签，以便读取该窗口的地址栏。
                subprocess.Popen([executable, "--new-window", url], close_fds=True)
            except OSError:
                continue
            if console:
                threading.Thread(target=_track, args=(console, title), daemon=True).start()
            return
    webbrowser.open(url)

