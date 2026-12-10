# -*- coding: utf-8 -*-
"""
B 站直播弹幕助手
----------------
本地运行的小工具：识别你在 Edge 里正在看的 B 站直播间，输入文字即可发送弹幕。

启动后会开一个本地网页控制台（http://127.0.0.1:8765）。
不修改任何系统设置，不写注册表，所有数据保存在本文件夹内。
"""

import base64
import ctypes
import hashlib
import json
import os
import random
import re
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
import zlib
from collections import deque
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, quote, urlencode

import requests

try:
    import brotli
except Exception:
    brotli = None

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(BASE_DIR, "web")
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0")

MIN_INTERVAL = 3.0          # 手动发送最短间隔（秒），低于此值 B 站会直接拒收
LOOP_MIN_INTERVAL = 5.0     # 轮播最短间隔
AUTO_SEND_LIMIT = 10        # 自动发送上限：跟发/轮播/连发发满这么多条就自动停

# ---------------------------------------------------------------- DPAPI 加密


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD),
                ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes) -> _DATA_BLOB:
    buf = ctypes.create_string_buffer(data, len(data))
    return _DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))


def dpapi_encrypt(text: str) -> str:
    """用当前 Windows 账户的 DPAPI 加密，换台机器/换用户就解不开。"""
    try:
        data = text.encode("utf-8")
        out = _DATA_BLOB()
        ok = ctypes.windll.crypt32.CryptProtectData(
            ctypes.byref(_blob(data)), None, None, None, None, 0, ctypes.byref(out))
        if not ok:
            raise ctypes.WinError()
        try:
            raw = ctypes.string_at(out.pbData, out.cbData)
        finally:
            ctypes.windll.kernel32.LocalFree(out.pbData)
        return "dpapi:" + base64.b64encode(raw).decode()
    except Exception:
        return "plain:" + base64.b64encode(text.encode("utf-8")).decode()


def dpapi_decrypt(token: str) -> str:
    if token.startswith("plain:"):
        return base64.b64decode(token[6:]).decode("utf-8")
    if not token.startswith("dpapi:"):
        return ""
    try:
        raw = base64.b64decode(token[6:])
        out = _DATA_BLOB()
        ok = ctypes.windll.crypt32.CryptUnprotectData(
            ctypes.byref(_blob(raw)), None, None, None, None, 0, ctypes.byref(out))
        if not ok:
            return ""
        try:
            return ctypes.string_at(out.pbData, out.cbData).decode("utf-8")
        finally:
            ctypes.windll.kernel32.LocalFree(out.pbData)
    except Exception:
        return ""


# ---------------------------------------------------------------- 配置


DEFAULT_CONFIG = {
    "cookie": "",
    "uname": "",
    "uid": 0,
    "room_id": 0,          # 真实房间号
    "short_id": 0,         # URL 里的短号
    "room_title": "",
    "anchor": "",
    "presets": [
        "主播好厉害！",
        "这波操作可以",
        "来了来了",
    ],
    "loop_interval": 15,
}

_cfg_lock = threading.Lock()


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    cfg["presets"] = list(DEFAULT_CONFIG["presets"])
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                saved = json.load(f)
            cfg.update(saved)
        except Exception:
            pass
    return cfg


def save_config(cfg: dict) -> None:
    with _cfg_lock:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)


CFG = load_config()


def push_room_history(room_id, anchor="") -> None:
    """把看过的直播间记进历史，最近的排前面，最多留 20 条。"""
    try:
        rid = int(room_id)
        hist = [h for h in (CFG.get("room_history") or [])
                if int(h.get("room_id", 0)) != rid]
        hist.insert(0, {"room_id": rid, "anchor": (anchor or "").strip(),
                        "ts": time.time()})
        CFG["room_history"] = hist[:20]
    except Exception:
        pass


# ---------------------------------------------------------------- B 站接口


class Bili:
    def __init__(self):
        self.s = requests.Session()
        self.s.headers.update({
            "User-Agent": UA,
            "Referer": "https://live.bilibili.com/",
            "Origin": "https://live.bilibili.com",
            "Accept": "application/json, text/plain, */*",
        })
        self._apply_cookie()

    def _apply_cookie(self):
        if CFG.get("cookie"):
            for part in CFG["cookie"].split(";"):
                if "=" in part:
                    k, v = part.split("=", 1)
                    self.s.cookies.set(k.strip(), v.strip(), domain=".bilibili.com")

    def set_cookie(self, cookie_str: str):
        CFG["cookie"] = cookie_str
        self._apply_cookie()

    # ---- 登录 ----
    def qr_generate(self) -> dict:
        # 先访问一次主页，让 session 拿到 buvid3 等基础 cookie。
        # 缺了这些，扫码确认后 poll 会一直返回"未扫码"。
        try:
            self.s.get("https://www.bilibili.com/", timeout=10)
        except Exception:
            pass
        r = self.s.get("https://passport.bilibili.com/x/passport-login/web/qrcode/generate",
                       headers={"Referer": "https://www.bilibili.com/"},
                       timeout=15)
        d = r.json()
        if d.get("code") != 0:
            raise RuntimeError(d.get("message") or "获取二维码失败")
        log(f"[登录] 二维码已生成，会话基础Cookie {len(self.s.cookies)} 条")
        return d["data"]

    def qr_poll(self, key: str) -> dict:
        r = self.s.get("https://passport.bilibili.com/x/passport-login/web/qrcode/poll",
                       params={"qrcode_key": key},
                       headers={"Referer": "https://www.bilibili.com/"},
                       timeout=15)
        d = r.json()
        if d.get("code") != 0:
            # 接口层面出错（常见 -352 风控、-400 参数），如实返回给界面
            c = d.get("code")
            m = d.get("message") or "查询扫码状态失败"
            log(f"[登录] poll 接口报错 {c}：{m}")
            return {"code": c, "message": f"{m}（{c}）", "ok": False, "error": True}
        data = d["data"]
        code = data.get("code")

        # 状态有变化才写日志，避免刷屏
        if code != getattr(self, "_last_qr_code", None):
            label = {0: "扫码成功", 86101: "未扫码", 86090: "已扫码待确认",
                     86038: "二维码过期"}.get(code, f"未知状态 {code}")
            log(f"[登录] 扫码状态：{label}")
            self._last_qr_code = code

        # 0=成功 86101=未扫码 86090=已扫码待确认 86038=二维码过期
        result = {"code": code, "message": data.get("message", "")}
        if code != 0:
            return result

        # 扫码成功。凭据可能出现在两个地方，都要试：
        #   1) 响应里的 Set-Cookie（requests 已自动存进 session）
        #   2) 返回 url 的 query 参数（老格式）
        from_session = self._cookie_from_session()
        from_url = self._parse_login_url(data.get("url", ""))
        cookie_str = from_session or from_url
        log(f"[登录] 扫码通过：会话Cookie {len(from_session)} 字，url 取到 {len(from_url)} 字")

        if not cookie_str:
            result["ok"] = False
            result["message"] = "扫码成功，但没能取到登录凭据，请刷新二维码重试"
            return result

        CFG["cookie"] = cookie_str
        self._apply_cookie()
        save_config(CFG)

        info = self.nav()
        if not info:
            # 凭据拿不到有效登录态，明确报错而不是假装成功
            CFG["cookie"] = ""
            save_config(CFG)
            result["ok"] = False
            result["message"] = "取到的登录凭据无效，请刷新二维码重试"
            log("[登录] 凭据校验失败")
            return result

        CFG["uname"] = info.get("uname", "")
        CFG["uid"] = info.get("mid", 0)
        save_config(CFG)
        result["uname"] = CFG["uname"]
        result["ok"] = True
        return result

    def _cookie_from_session(self) -> str:
        """从会话里挑出登录相关的 cookie。B 站现在主要通过 Set-Cookie 下发。"""
        keep = ("SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5", "sid")
        found = {}
        for c in self.s.cookies:
            if c.name in keep:
                found[c.name] = c.value
        return "; ".join(f"{k}={v}" for k, v in found.items())

    @staticmethod
    def _parse_login_url(url: str) -> str:
        """扫码成功后 url 里带 SESSDATA / bili_jct / DedeUserID，解析成 Cookie 串。"""
        if not url:
            return ""
        q = parse_qs(urlparse(url).query)
        keep = ["SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5", "sid"]
        pairs = []
        for k in keep:
            if k in q and q[k]:
                pairs.append(f"{k}={q[k][0]}")
        return "; ".join(pairs)

    def nav(self):
        try:
            r = self.s.get("https://api.bilibili.com/x/web-interface/nav", timeout=10)
            d = r.json()
            if d.get("code") == 0 and d.get("data", {}).get("isLogin"):
                return d["data"]
        except Exception:
            pass
        return None

    def is_logged_in(self) -> bool:
        return self.nav() is not None

    # ---- 房间 ----
    def room_init(self, rid) -> int:
        r = self.s.get("https://api.live.bilibili.com/room/v1/Room/room_init",
                       params={"id": rid}, timeout=10)
        d = r.json()
        if d.get("code") != 0:
            raise RuntimeError(d.get("message") or "房间号无效")
        return d["data"]["room_id"]

    def room_info(self, room_id: int) -> dict:
        out = {"room_id": room_id, "title": "", "anchor": "", "live": 0,
               "online": 0, "area": ""}
        try:
            r = self.s.get("https://api.live.bilibili.com/room/v1/Room/get_info",
                           params={"room_id": room_id}, timeout=10)
            d = r.json()
            if d.get("code") == 0:
                data = d["data"]
                out["title"] = data.get("title", "")
                out["live"] = data.get("live_status", 0)
                out["online"] = data.get("online", 0)
                out["area"] = data.get("area_name", "")
                out["short_id"] = data.get("short_id", 0)
        except Exception:
            pass
        try:
            r = self.s.get("https://api.live.bilibili.com/live_user/v1/UserInfo/get_anchor_in_room",
                           params={"roomid": room_id}, timeout=10)
            d = r.json()
            if d.get("code") == 0:
                out["anchor"] = d["data"].get("info", {}).get("uname", "")
        except Exception:
            pass
        return out

    # ---- 表情 ----
    def get_emoticons(self, room_id: int) -> list:
        r = self.s.get("https://api.live.bilibili.com/xlive/web-ucenter/v2/emoticon/GetEmoticons",
                       params={"platform": "pc", "room_id": room_id},
                       headers={"Referer": f"https://live.bilibili.com/{room_id}"},
                       timeout=15)
        d = r.json()
        if d.get("code") != 0:
            raise RuntimeError(d.get("message") or "获取表情失败")
        out = []
        for pkg in (d.get("data") or {}).get("data") or []:
            items = []
            for e in pkg.get("emoticons") or []:
                url = (e.get("url") or "").replace("http://", "https://")
                name = e.get("emoji") or e.get("descript") or ""
                if not url:
                    continue
                items.append({
                    "name": name,
                    "unique": e.get("emoticon_unique") or "",
                    "url": url,
                    "bulge": e.get("bulge_display") or 0,
                })
            if items:
                out.append({"pkg": pkg.get("pkg_name") or "表情",
                            "type": pkg.get("pkg_type"),
                            "items": items})
        return out

    # ---- 发弹幕 ----
    def _wbi_key(self) -> str:
        now = time.time()
        cache = getattr(self, "_wbi_cache", None)
        if cache and now - cache["ts"] < 3600:
            return cache["key"]
        try:
            nav = self.s.get("https://api.bilibili.com/x/web-interface/nav", timeout=10).json()
            wbi = nav["data"]["wbi_img"]
            img = wbi["img_url"].rsplit("/", 1)[-1].split(".")[0]
            sub = wbi["sub_url"].rsplit("/", 1)[-1].split(".")[0]
            key = _mixin_key(img + sub)
            self._wbi_cache = {"ts": now, "key": key}
            return key
        except Exception:
            return ""

    def _wbi_sign(self, params: dict) -> dict:
        """给参数加 wts + w_rid（B 站 wbi 签名）。"""
        mixin = self._wbi_key()
        p = dict(params)
        if mixin:
            p["wts"] = int(time.time())
            p = dict(sorted(p.items()))
            query = urlencode(p)
            p["w_rid"] = hashlib.md5((query + mixin).encode()).hexdigest()
        return p

    def send_danmaku(self, room_id: int, text: str, emoticon: str = "",
                     emo_content: str = "") -> dict:
        jct = ""
        for part in (CFG.get("cookie") or "").split(";"):
            if part.strip().startswith("bili_jct="):
                jct = part.split("=", 1)[1].strip()
        if not jct:
            return {"ok": False, "code": -1, "message": "未登录，请先扫码登录"}

        # 表情时 msg 直接填表情编号（room_xxx / official_xxx），这是抓包确认的
        data = {
            "bubble": "0",
            "msg": emoticon if emoticon else text,
            "color": "16777215",
            "mode": "1",
            "fontsize": "25",
            "rnd": str(int(time.time())),
            "roomid": str(room_id),
            "csrf": jct,
            "csrf_token": jct,
            "data_extend": '{"trackid":"99998"}',
        }
        if emoticon:
            data["dm_type"] = "1"
            data["emoticonOptions"] = "{}"

        # 必须带 wbi 签名！没有签名时 B 站会把表情请求降级成普通文字
        params = self._wbi_sign({"web_location": "444.8"})
        headers = {"Referer": f"https://live.bilibili.com/{room_id}"}
        try:
            r = self.s.post("https://api.live.bilibili.com/msg/send",
                            params=params, data=data, headers=headers, timeout=15)
            d = r.json()
        except Exception as e:
            return {"ok": False, "code": -1, "message": f"网络错误：{e}"}

        code = d.get("code", -1)
        msg = d.get("message") or d.get("msg") or ""
        if code == 0:
            return {"ok": True, "code": 0, "message": "发送成功"}
        tips = {
            10030: "弹幕内容被拒绝（可能含敏感词或格式不符）",
            10031: "发送太频繁，歇一会儿再发",
            1003212: "弹幕过长或账号等级不足",
            -101: "账号未登录或登录已过期",
            -111: "csrf 校验失败，请重新登录",
            -400: "请求参数错误",
            -403: "被 B 站风控拦截，请降低频率",
            -412: "请求被风控拦截，请降低频率",
            1003217: "该直播间需要粉丝勋章才能发言",
            10203: "这个表情没有发送权限（可能需要粉丝团或舰长），换一个试试",
        }
        return {"ok": False, "code": code,
                "message": tips.get(code, f"发送失败（{code}）：{msg}")}


BILI = Bili()

# 房间信息缓存，避免界面每几秒刷新就重复请求 B 站
_room_cache = {"key": None, "ts": 0.0, "data": None}
_room_cache_lock = threading.Lock()


def room_info_cached(room_id: int, ttl: float = 30.0) -> dict:
    now = time.time()
    with _room_cache_lock:
        if (_room_cache["key"] == room_id
                and _room_cache["data"] is not None
                and now - _room_cache["ts"] < ttl):
            return _room_cache["data"]
    data = BILI.room_info(room_id)
    with _room_cache_lock:
        _room_cache.update(key=room_id, ts=time.time(), data=data)
    return data


# 表情包缓存（表情包很少变，缓存久一点）
_emo_cache = {"room": None, "ts": 0.0, "data": None}
_emo_lock = threading.Lock()


def emoticons_cached(room_id: int, ttl: float = 300.0) -> list:
    now = time.time()
    with _emo_lock:
        if (_emo_cache["room"] == room_id
                and _emo_cache["data"] is not None
                and now - _emo_cache["ts"] < ttl):
            return _emo_cache["data"]
    data = BILI.get_emoticons(room_id)
    with _emo_lock:
        _emo_cache.update(room=room_id, ts=time.time(), data=data)
    return data


# ---------------------------------------------------------------- Edge 识别

def _find_edge_windows():
    """返回 [(hwnd, uia_control)]，只保留 msedge.exe 的顶层窗口。"""
    import uiautomation as auto
    try:
        import psutil
    except Exception:
        psutil = None

    result = []
    root = auto.GetRootControl()
    for w in root.GetChildren():
        if (w.ClassName or "") != "Chrome_WidgetWin_1":
            continue
        if psutil:
            try:
                if psutil.Process(w.ProcessId).name().lower() != "msedge.exe":
                    continue
            except Exception:
                continue
        result.append((w.NativeWindowHandle, w))
    return result


def _read_address_bar(win):
    """从 Edge 窗口里读出地址栏文本。地址栏失焦时会显示简化 URL，够用。"""
    import uiautomation as auto

    candidates = []
    # 1) Chromium 地址栏固定 AutomationId
    for aid in ("view_1021", "view_1022"):
        try:
            c = auto.Control(searchFromControl=win, AutomationId=aid, searchDepth=25)
            if c.Exists(0.3):
                candidates.append(c)
        except Exception:
            pass
    # 2) 按名称
    for name in ("地址和搜索栏", "Address and search bar", "搜索或输入 Web 地址"):
        try:
            c = win.EditControl(Name=name, searchDepth=25)
            if c.Exists(0.3):
                candidates.append(c)
        except Exception:
            pass
    # 3) 兜底：窗口里第一个 Edit
    try:
        c = win.EditControl(searchDepth=25)
        if c.Exists(0.3):
            candidates.append(c)
    except Exception:
        pass

    for c in candidates:
        try:
            v = c.GetValuePattern().Value
            if v:
                return v.strip()
        except Exception:
            continue
    return ""


def _foreground_hwnd() -> int:
    return ctypes.windll.user32.GetForegroundWindow()


def detect_room_from_edge():
    """识别 Edge 当前在看的 B 站直播间。返回 (url, short_id) 或抛异常。"""
    # UIAutomation 依赖 COM，本函数运行在 HTTP 工作线程里，必须自己初始化
    try:
        ctypes.windll.ole32.CoInitializeEx(None, 0x2)   # COINIT_APARTMENTTHREADED
    except Exception:
        pass

    wins = _find_edge_windows()
    if not wins:
        raise RuntimeError("没有找到正在运行的 Edge 窗口，请先把 Edge 打开并停在直播间页面")

    fg = _foreground_hwnd()
    wins.sort(key=lambda x: 0 if x[0] == fg else 1)

    texts = []
    for hwnd, w in wins:
        try:
            t = _read_address_bar(w)
            if t:
                texts.append(t)
        except Exception:
            continue

    if not texts:
        raise RuntimeError("读不到 Edge 地址栏。请点一下 Edge 窗口让它在前台，然后重试")

    for t in texts:
        m = re.search(r"live\.bilibili\.com/(?:blanc/|h5/)?(\d+)", t, re.I)
        if m:
            return t, int(m.group(1))

    # 地址栏可能被简化成只剩域名，尝试从标题里捞房间号（B站标题不含房间号，直接报错）
    raise RuntimeError(
        "Edge 当前页面不是 B 站直播间。请在 Edge 里打开直播间页面后重试。\n"
        f"（读到的地址栏内容：{texts[0][:80]}）"
    )


# ---------------------------------------------------------------- 轮播

class Loop:
    def __init__(self):
        self.thread = None
        self.running = False
        self.interval = 15.0
        self.items = []
        self.cursor = 0
        self.count = 0
        self.last_msg = ""
        self.stop_event = threading.Event()

    def start(self, interval: float, items: list):
        self.stop()
        self.interval = max(LOOP_MIN_INTERVAL, float(interval))
        self.items = [x for x in items if x.strip()]
        self.cursor = 0
        self.count = 0
        self.running = True
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def stop(self):
        self.running = False
        self.stop_event.set()
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=1.5)
        self.thread = None

    def _run(self):
        while not self.stop_event.is_set():
            if not self.items:
                self.running = False
                return
            text = self.items[self.cursor % len(self.items)]
            self.cursor += 1
            try:
                res = send_with_cooldown(text, from_loop=True)
                self.count += 1
                self.last_msg = text if res.get("ok") else f"（失败）{text}"
                log(f"[轮播] {text} → {res.get('message')}")
                if self.count >= AUTO_SEND_LIMIT:
                    log(f"[轮播] 已发 {self.count} 条，达到上限 {AUTO_SEND_LIMIT}，自动停止")
                    self.running = False
                    return
            except Exception as e:
                log(f"[轮播] 出错：{e}")
            wait = self.interval + random.uniform(-0.15, 0.15) * self.interval
            if self.stop_event.wait(max(LOOP_MIN_INTERVAL, wait)):
                return
        self.running = False


LOOP = Loop()


class Repeat:
    """悬浮窗用的单条重复发送。和主面板轮播各自独立，互不干扰。"""

    def __init__(self):
        self.thread = None
        self.running = False
        self.text = ""
        self.emoticon = ""
        self.interval = 10.0
        self.count = 0
        self.stop_event = threading.Event()

    def start(self, text: str, interval: float, emoticon: str = "", emo_name: str = ""):
        self.stop()
        self.text = text
        self.emoticon = emoticon
        self.emo_name = emo_name or ""
        self.interval = max(LOOP_MIN_INTERVAL, float(interval))
        self.count = 0
        self.running = True
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def stop(self):
        self.running = False
        self.stop_event.set()
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=1.5)
        self.thread = None

    def _run(self):
        while not self.stop_event.is_set():
            if not self.text and not self.emoticon:
                self.running = False
                return
            try:
                res = send_with_cooldown(self.text, from_loop=True,
                                         emoticon=self.emoticon, emo_content=self.emo_name)
                self.count += 1
                shown = (self.emo_name or "表情") if self.emoticon else self.text
                log(f"[悬浮窗] {shown} → {res.get('message')}")
                if self.count >= AUTO_SEND_LIMIT:
                    log(f"[自动发送] 已发 {self.count} 条，达到上限 {AUTO_SEND_LIMIT}，自动停止")
                    self.running = False
                    return
            except Exception as e:
                log(f"[悬浮窗] 出错：{e}")
            wait = self.interval + random.uniform(-0.1, 0.1) * self.interval
            if self.stop_event.wait(max(LOOP_MIN_INTERVAL, wait)):
                return
        self.running = False


REPEAT = Repeat()


# ---------------------------------------------------------------- 弹幕监听

MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49,
    33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16, 24, 55, 40,
    61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11,
    36, 20, 34, 44, 52
]


def _mixin_key(orig: str) -> str:
    return "".join(orig[i] for i in MIXIN_KEY_ENC_TAB)[:32]


class _WS:
    """够用就行的 WebSocket 客户端，只支持 B 站弹幕这种二进制帧场景。"""

    def __init__(self, host, port, path="/sub"):
        self.host = host
        self.port = port
        self.path = path
        self.sock = None
        self.buf = b""

    def connect(self, timeout=15):
        raw = socket.create_connection((self.host, self.port), timeout=timeout)
        ctx = ssl.create_default_context()
        self.sock = ctx.wrap_socket(raw, server_hostname=self.host)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (
            f"GET {self.path} HTTP/1.1\r\n"
            f"Host: {self.host}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "Origin: https://live.bilibili.com\r\n"
            f"User-Agent: {UA}\r\n"
            "\r\n"
        )
        self.sock.sendall(req.encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("WebSocket 握手失败")
            head += chunk
        status_line = head.split(b"\r\n", 1)[0]
        if b" 101 " not in status_line:
            raise ConnectionError("WebSocket 握手被拒：" +
                                  status_line.decode("utf-8", "ignore"))
        self.buf = head.split(b"\r\n\r\n", 1)[1]

    def _recv_n(self, n, deadline):
        while len(self.buf) < n:
            if time.time() > deadline:
                raise TimeoutError
            self.sock.settimeout(1.0)
            try:
                chunk = self.sock.recv(65536)
            except socket.timeout:
                continue
            if not chunk:
                raise ConnectionError("连接已关闭")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def send(self, data: bytes, opcode: int = 2):
        mask = os.urandom(4)
        n = len(data)
        if n < 126:
            hdr = struct.pack("!BB", 0x80 | opcode, 0x80 | n)
        elif n < 65536:
            hdr = struct.pack("!BBH", 0x80 | opcode, 0x80 | 126, n)
        else:
            hdr = struct.pack("!BBQ", 0x80 | opcode, 0x80 | 127, n)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        self.sock.sendall(hdr + mask + masked)

    def recv_frame(self, deadline):
        b1, b2 = self._recv_n(2, deadline)
        opcode = b1 & 0x0F
        masked = b2 & 0x80
        n = b2 & 0x7F
        if n == 126:
            n = struct.unpack("!H", self._recv_n(2, deadline))[0]
        elif n == 127:
            n = struct.unpack("!Q", self._recv_n(8, deadline))[0]
        mask = self._recv_n(4, deadline) if masked else None
        payload = self._recv_n(n, deadline) if n else b""
        if mask:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        return opcode, payload

    def close(self):
        try:
            if self.sock:
                self.sock.close()
        except Exception:
            pass


def _pack(body: bytes, op: int) -> bytes:
    return struct.pack("!IHHII", 16 + len(body), 16, 1, op, 1) + body


def _unpack(data: bytes):
    off = 0
    while off + 16 <= len(data):
        plen, hlen, ver, op, _ = struct.unpack("!IHHII", data[off:off + 16])
        if plen <= 0 or off + plen > len(data):
            break
        body = data[off + hlen:off + plen]
        try:
            if ver == 2 and body:
                yield from _unpack(zlib.decompress(body))
            elif ver == 3 and body and brotli is not None:
                yield from _unpack(brotli.decompress(body))
            else:
                yield op, body
        except Exception:
            pass
        off += plen


class DanmuListener:
    """连直播间弹幕流，统计频率；超过阈值且冷却已过时，自动跟发一条。"""

    def __init__(self):
        self.thread = None
        self.running = False
        self.stop_event = threading.Event()
        self.room_id = 0
        self.window = 10.0
        self.threshold = 15
        self.cooldown = 60.0
        self.texts = []
        self.emoticon = ""       # 非空时，超频跟发改成只发这个表情
        self.mode = "echo"       # echo=复读热门弹幕 / text=固定文字 / emoticon=固定表情
        self._echoed = deque(maxlen=60)   # 已经复读过的内容，避免重复
        self.recent = deque()    # (时间, 内容)
        self.recent_emos = deque(maxlen=400)   # (时间, 表情编号)
        self.stream = deque(maxlen=40)
        self.total = 0
        self.auto_count = 0
        self.last_auto = 0.0
        self.rate = 0
        self.lock = threading.Lock()
        self.emoticons = {}      # 从弹幕流里收集到的、别人真实发出去的表情
        self._wbi = {"ts": 0.0, "key": ""}

    # ---- 对外 ----
    def start(self, room_id, window, threshold, cooldown, texts, emoticon="", mode="echo"):
        self.stop()
        self.room_id = int(room_id)
        self.window = max(3.0, float(window))
        self.threshold = max(2, int(threshold))
        self.cooldown = max(10.0, float(cooldown))
        self.texts = [t.strip() for t in texts if str(t).strip()]
        self.emoticon = (emoticon or "").strip()
        self.mode = mode if mode in ("echo", "echo_emoticon", "text", "emoticon") else "echo"
        self._echoed.clear()
        with self.lock:
            self.recent.clear()
            self.stream.clear()
            self.total = 0
            self.auto_count = 0
            self.last_auto = 0.0
            self.rate = 0
        self.running = True
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def stop(self):
        self.running = False
        self.stop_event.set()
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=2.5)
        self.thread = None

    def status(self):
        with self.lock:
            emos = sorted(self.emoticons.values(), key=lambda x: -x["count"])[:40]
            return {
                "running": self.running,
                "total": self.total,
                "rate": self.rate,
                "auto_count": self.auto_count,
                "limit": AUTO_SEND_LIMIT,
                "stream": list(self.stream)[-14:],
                "window": self.window,
                "threshold": self.threshold,
                "cooldown": self.cooldown,
                "texts": self.texts,
                "emoticon": self.emoticon,
                "mode": self.mode,
                "emoticons": emos,
            }

    # ---- 内部 ----
    def _wbi_key(self) -> str:
        now = time.time()
        if self._wbi["key"] and now - self._wbi["ts"] < 3600:
            return self._wbi["key"]
        try:
            nav = BILI.s.get("https://api.bilibili.com/x/web-interface/nav", timeout=10).json()
            wbi = nav["data"]["wbi_img"]
            img = wbi["img_url"].rsplit("/", 1)[-1].split(".")[0]
            sub = wbi["sub_url"].rsplit("/", 1)[-1].split(".")[0]
            key = _mixin_key(img + sub)
            self._wbi = {"ts": now, "key": key}
            return key
        except Exception:
            return ""

    def _danmu_info(self) -> dict:
        # 没有 buvid3 的话先访问主页补上，缺它可能拿到无效 token
        if not any(c.name == "buvid3" for c in BILI.s.cookies):
            try:
                BILI.s.get("https://www.bilibili.com/", timeout=10)
            except Exception:
                pass
        params = {"id": self.room_id, "type": 0, "wts": int(time.time())}
        mixin = self._wbi_key()
        if mixin:
            params = dict(sorted(params.items()))
            query = urlencode(params)
            params["w_rid"] = hashlib.md5((query + mixin).encode()).hexdigest()
        r = BILI.s.get("https://api.live.bilibili.com/xlive/web-room/v1/index/getDanmuInfo",
                       params=params,
                       headers={"Referer": f"https://live.bilibili.com/{self.room_id}"},
                       timeout=15)
        d = r.json()
        if d.get("code") != 0:
            raise RuntimeError(f"获取弹幕服务器失败（{d.get('code')}）")
        return d["data"]

    def _run(self):
        while not self.stop_event.is_set():
            try:
                self._loop()
            except Exception as e:
                if self.running:
                    log(f"[监听] 连接异常：{e}")
            if self.stop_event.wait(4):
                return

    def _loop(self):
        info = self._danmu_info()
        token = info.get("token") or ""
        hosts = info.get("host_list") or []
        if not hosts:
            raise RuntimeError("没有可用的弹幕服务器")
        host = hosts[0]["host"]
        port = hosts[0]["wss_port"]
        ws = _WS(host, port)
        ws.connect()
        try:
            # uid 必须是登录账号的真实 UID，填 0 会被服务器直接断开
            buvid = ""
            for c in BILI.s.cookies:
                if c.name == "buvid3":
                    buvid = c.value
            auth = {"uid": int(CFG.get("uid") or 0),
                    "roomid": self.room_id,
                    "protover": 3,
                    "platform": "web",
                    "type": 2,
                    "key": token,
                    "buvid": buvid}
            ws.send(_pack(json.dumps(auth).encode("utf-8"), 7))
            last_hb = time.time()
            log(f"[监听] 已连接弹幕服务器（房间 {self.room_id}）")
            while not self.stop_event.is_set():
                if time.time() - last_hb > 28:
                    ws.send(_pack(b"", 2))
                    last_hb = time.time()
                try:
                    op, payload = ws.recv_frame(time.time() + 2)
                except TimeoutError:
                    continue
                if op == 8:
                    raise ConnectionError("服务器主动断开")
                if op == 9:
                    ws.send(payload, opcode=10)
                    continue
                if op in (1, 2):
                    for op2, body in _unpack(payload):
                        if op2 == 5 and body:
                            self._handle(body)
        finally:
            ws.close()

    def _handle(self, body: bytes):
        try:
            d = json.loads(body)
        except Exception:
            return
        cmd = d.get("cmd") or ""
        if not cmd.startswith("DANMU_MSG"):
            return
        info = d.get("info") or []
        if len(info) < 3:
            return
        text = str(info[1]) if len(info) > 1 else ""
        user = ""
        try:
            user = info[2][1]
        except Exception:
            pass
        self._collect_emoticon(info)
        if text:
            self._on_danmaku(user, text)

    def _collect_emoticon(self, info):
        """从弹幕的 extra 里捞别人发成功的表情，攒成可用列表。"""
        try:
            extra_raw = (info[0][15] or {}).get("extra") or ""
        except Exception:
            return
        if not extra_raw:
            return
        try:
            ex = json.loads(extra_raw)
        except Exception:
            return
        eu = (ex.get("emoticon_unique") or "").strip()
        if not eu:
            return
        content = (ex.get("content") or "").strip()
        with self.lock:
            rec = self.emoticons.get(eu)
            if rec:
                rec["count"] += 1
            else:
                self.emoticons[eu] = {
                    "unique": eu,
                    "content": content,
                    "name": content.strip("[]"),
                    "count": 1,
                }
            self.recent_emos.append((time.time(), eu))

    def _on_danmaku(self, user, text):
        now = time.time()
        payload = None
        with self.lock:
            self.total += 1
            self.stream.append(f"{user}：{text}")
            self.recent.append((now, text))
            while self.recent and now - self.recent[0][0] > self.window:
                self.recent.popleft()
            self.rate = len(self.recent)

            if now - self.last_auto >= self.cooldown:
                if self.mode == "echo":
                    cand = self._pick_echo()
                    if cand:
                        self.last_auto = now
                        self._echoed.append(cand)
                        payload = ("echo", cand)
                elif self.mode == "echo_emoticon":
                    cand = self._pick_echo_emoticon()
                    if cand:
                        self.last_auto = now
                        self._echoed.append(cand)
                        payload = ("echo_emo", cand)
                elif self.rate >= self.threshold:
                    self.last_auto = now
                    payload = ("fixed", "")
        if payload:
            threading.Thread(target=self._auto_send, args=payload, daemon=True).start()

    def _pick_echo(self):
        """从最近窗口里挑一条被刷起来的弹幕（同一条出现 >= threshold 次）。"""
        now = time.time()
        cnt = {}
        for ts, t in self.recent:
            if now - ts > self.window:   # 双保险：窗口外的旧弹幕不参与
                continue
            t = (t or "").strip()
            if len(t) < 2 or len(t) > 20:
                continue
            if t.startswith("["):        # 表情弹幕跳过
                continue
            cnt[t] = cnt.get(t, 0) + 1
        if not cnt:
            return ""
        for txt, n in sorted(cnt.items(), key=lambda x: -x[1])[:5]:
            if n >= self.threshold and txt not in self._echoed:
                return txt
        return ""

    def _pick_echo_emoticon(self):
        """从最近窗口里挑一个被刷起来的表情（同一个表情出现 >= threshold 次）。"""
        now = time.time()
        cnt = {}
        for ts, eu in self.recent_emos:
            if now - ts > self.window:
                continue
            cnt[eu] = cnt.get(eu, 0) + 1
        if not cnt:
            return ""
        for eu, n in sorted(cnt.items(), key=lambda x: -x[1])[:5]:
            if n >= self.threshold and eu not in self._echoed:
                return eu
        return ""

    def _emo_name(self, eu):
        rec = self.emoticons.get(eu)
        if rec:
            return rec.get("name") or rec.get("content") or ""
        return ""

    def _auto_send(self, kind="fixed", content=""):
        if kind == "echo":
            log(f"[监听] 「{content}」被刷起来了，跟着发一条")
            send_with_cooldown(content, from_loop=True)
            with self.lock:
                self.auto_count += 1
                reached = self.auto_count >= AUTO_SEND_LIMIT
            if reached:
                log(f"[监听] 已跟发 {self.auto_count} 条，达到上限 {AUTO_SEND_LIMIT}，自动停止监听")
                self.stop()
            return
        if kind == "echo_emo":
            name = self._emo_name(content) or content
            log(f"[监听] 表情「{name}」被刷起来了，跟着发一个")
            send_with_cooldown("", from_loop=True, emoticon=content, emo_content=name)
            with self.lock:
                self.auto_count += 1
                reached = self.auto_count >= AUTO_SEND_LIMIT
            if reached:
                log(f"[监听] 已跟发 {self.auto_count} 条，达到上限 {AUTO_SEND_LIMIT}，自动停止监听")
                self.stop()
            return
        if self.emoticon:
            name = self._emo_name(self.emoticon) or self.emoticon
            log(f"[监听] 弹幕过热（{self.rate} 条 / {int(self.window)} 秒），自动跟发：表情「{name}」")
            send_with_cooldown("", from_loop=True, emoticon=self.emoticon, emo_content=name)
            with self.lock:
                self.auto_count += 1
                reached = self.auto_count >= AUTO_SEND_LIMIT
            if reached:
                log(f"[监听] 已跟发 {self.auto_count} 条，达到上限 {AUTO_SEND_LIMIT}，自动停止监听")
                self.stop()
            return
        if not self.texts:
            log("[监听] 弹幕过热，但没有设置跟发内容")
            return
        txt = random.choice(self.texts)
        log(f"[监听] 弹幕过热（{self.rate} 条 / {int(self.window)} 秒），自动跟发：{txt}")
        send_with_cooldown(txt, from_loop=True)
        with self.lock:
            self.auto_count += 1
            reached = self.auto_count >= AUTO_SEND_LIMIT
        if reached:
            log(f"[监听] 已跟发 {self.auto_count} 条，达到上限 {AUTO_SEND_LIMIT}，自动停止监听")
            self.stop()


LISTENER = DanmuListener()


# ---------------------------------------------------------------- 发送（带冷却）

_send_lock = threading.Lock()
_last_send = [0.0]


def send_with_cooldown(text: str, from_loop: bool = False, emoticon: str = "",
                       emo_content: str = "") -> dict:
    text = (text or "").strip()
    if not emoticon:
        if not text:
            return {"ok": False, "message": "弹幕内容不能为空"}
        if len(text) > 20:
            return {"ok": False, "message": "B 站弹幕最多 20 个字"}

    with _send_lock:
        gap = time.time() - _last_send[0]
        need = LOOP_MIN_INTERVAL if from_loop else MIN_INTERVAL
        if gap < need:
            time.sleep(need - gap)
        room_id = CFG.get("room_id") or 0
        if not room_id:
            return {"ok": False, "message": "还没有识别直播间"}
        res = BILI.send_danmaku(int(room_id), text, emoticon, emo_content)
        _last_send[0] = time.time()
    shown = (emo_content or "表情") if emoticon else text
    log(f"[发送] {shown} → {res.get('message')}")
    return res


# ---------------------------------------------------------------- 日志

_logs = []
_log_lock = threading.Lock()
LOG_PATH = os.path.join(BASE_DIR, "运行日志.txt")


def log(msg: str):
    line = f"{time.strftime('%m-%d %H:%M:%S')}  {msg}"
    with _log_lock:
        _logs.append(line)
        if len(_logs) > 300:
            del _logs[:100]
    try:
        print(line, flush=True)
    except Exception:
        pass
    # 同时落盘，出问题时可以直接看文件排查
    try:
        if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > 1024 * 1024:
            os.remove(LOG_PATH)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


# ---------------------------------------------------------------- 二维码

def make_qr_data_uri(url: str) -> str:
    """优先用 segno（若已安装）生成本地二维码，否则返回空串让前端用 JS 画。"""
    try:
        import segno
        import io
        buf = io.BytesIO()
        segno.make(url, error="m").save(buf, kind="png", scale=6, border=2)
        return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    except Exception:
        return ""


# ---------------------------------------------------------------- HTTP 服务

class Handler(BaseHTTPRequestHandler):
    server_version = "BiliDanmaku/1.0"

    def log_message(self, fmt, *args):
        pass

    # ---------- 工具 ----------
    def _send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _json(self, obj, code: int = 200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send(code, body, "application/json; charset=utf-8")

    def _body(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0:
                return {}
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return {}

    # ---------- GET ----------
    def do_GET(self):
        path = urlparse(self.path).path
        try:
            if path in ("/", "/index.html"):
                fp = os.path.join(WEB_DIR, "index.html")
                with open(fp, "rb") as f:
                    self._send(200, f.read(), "text/html; charset=utf-8")
                return
            if path.startswith("/static/") or path.endswith((".js", ".css", ".png", ".ico")):
                # 只允许访问 web 目录下的文件名，防目录穿越
                safe = os.path.basename(path)
                fp = os.path.join(WEB_DIR, safe)
                if os.path.isfile(fp):
                    ctype = {
                        ".js": "application/javascript; charset=utf-8",
                        ".css": "text/css; charset=utf-8",
                        ".png": "image/png",
                        ".ico": "image/x-icon",
                    }.get(os.path.splitext(safe)[1].lower(), "application/octet-stream")
                    with open(fp, "rb") as f:
                        self._send(200, f.read(), ctype)
                    return
            if path == "/api/status":
                self._json(self.status_payload())
                return
            if path == "/api/logs":
                with _log_lock:
                    self._json({"logs": list(_logs)})
                return
            if path == "/api/listen/status":
                self._json(LISTENER.status())
                return
            if path == "/api/room/info":
                q = parse_qs(urlparse(self.path).query)
                rid = int(q.get("room_id", ["0"])[0] or 0)
                if not rid:
                    self._json({"ok": False, "message": "缺少 room_id"})
                    return
                self._json({"ok": True, **BILI.room_info(rid)})
                return
            if path == "/api/emoticons":
                q = parse_qs(urlparse(self.path).query)
                raw = (q.get("room_id", [""])[0] or "").strip()
                rid = int(raw) if raw.isdigit() else int(CFG.get("room_id") or 0)
                if not rid:
                    self._json({"ok": False, "message": "还没有识别直播间", "packages": []})
                    return
                pkgs = emoticons_cached(rid)
                total = sum(len(p["items"]) for p in pkgs)
                self._json({"ok": True, "packages": pkgs, "total": total})
                return
            if path == "/api/emoimg":
                # 表情图片代理：PowerShell 那边直连 B 站图片有 TLS 问题，改从本地取
                q = parse_qs(urlparse(self.path).query)
                u = (q.get("u", [""])[0] or "").strip()
                if not u.startswith("http"):
                    self._send(400, b"bad url", "text/plain")
                    return
                try:
                    r = requests.get(u, timeout=10, headers={
                        "Referer": "https://live.bilibili.com/",
                        "User-Agent": UA,
                    })
                    ctype = r.headers.get("Content-Type") or "image/png"
                    self._send(200, r.content, ctype)
                except Exception:
                    self._send(404, b"", "text/plain")
                return
            if path == "/api/room/history":
                items = CFG.get("room_history") or []
                self._json({"ok": True, "items": items,
                            "current": CFG.get("room_id")})
                return
            self._send(404, b"not found", "text/plain")
        except Exception as e:
            log(f"GET {path} 出错：{e}")
            self._json({"ok": False, "message": str(e)}, 500)

    # ---------- POST ----------
    def do_POST(self):
        path = urlparse(self.path).path
        try:
            if path == "/api/login/qr":
                d = BILI.qr_generate()
                self._json({"ok": True, "key": d["qrcode_key"], "url": d["url"],
                            "qr": make_qr_data_uri(d["url"])})
                return
            if path == "/api/login/poll":
                body = self._body()
                res = BILI.qr_poll(body.get("key", ""))
                if res.get("code") == 0:
                    log(f"登录成功：{res.get('uname') or ''}")
                self._json({"ok": True, **res})
                return
            if path == "/api/logout":
                CFG["cookie"] = ""
                CFG["uname"] = ""
                CFG["uid"] = 0
                BILI.set_cookie("")
                BILI.s.cookies.clear()
                save_config(CFG)
                self._json({"ok": True})
                return
            if path == "/api/room/detect":
                url, short_id = detect_room_from_edge()
                real = BILI.room_init(short_id)
                info = room_info_cached(real, ttl=0)
                CFG["room_id"] = real
                CFG["short_id"] = short_id
                CFG["room_title"] = info.get("title", "")
                CFG["anchor"] = info.get("anchor", "")
                push_room_history(real, info.get("anchor", ""))
                save_config(CFG)
                log(f"识别到直播间 {short_id} → {real}（{info.get('anchor')}）")
                self._json({"ok": True, "url": url, "short_id": short_id, **info})
                return
            if path == "/api/room/set":
                body = self._body()
                raw = str(body.get("input", "")).strip()
                if not raw:
                    self._json({"ok": False, "message": "请输入直播间链接或房间号"})
                    return
                m = re.search(r"live\.bilibili\.com/(?:blanc/|h5/)?(\d+)", raw, re.I)
                rid = int(m.group(1)) if m else int(re.sub(r"\D", "", raw) or 0)
                if not rid:
                    self._json({"ok": False, "message": "没看懂这个房间号"})
                    return
                real = BILI.room_init(rid)
                info = room_info_cached(real, ttl=0)
                CFG["room_id"] = real
                CFG["short_id"] = rid
                CFG["room_title"] = info.get("title", "")
                CFG["anchor"] = info.get("anchor", "")
                push_room_history(real, info.get("anchor", ""))
                save_config(CFG)
                log(f"手动设置直播间 {rid} → {real}")
                self._json({"ok": True, "short_id": rid, **info})
                return
            if path == "/api/room/history/clear":
                CFG["room_history"] = []
                save_config(CFG)
                self._json({"ok": True})
                return
            if path == "/api/danmaku/send":
                body = self._body()
                res = send_with_cooldown(body.get("text", ""),
                                         emoticon=(body.get("emoticon") or "").strip(),
                                         emo_content=(body.get("emo_content") or "").strip())
                self._json(res)
                return
            if path == "/api/presets":
                body = self._body()
                items = [str(x).strip() for x in (body.get("presets") or []) if str(x).strip()]
                CFG["presets"] = items
                save_config(CFG)
                self._json({"ok": True, "presets": items})
                return
            if path == "/api/loop/start":
                body = self._body()
                items = [str(x).strip() for x in (body.get("items") or []) if str(x).strip()]
                if not items:
                    self._json({"ok": False, "message": "请至少选一条文案"})
                    return
                if not CFG.get("room_id"):
                    self._json({"ok": False, "message": "还没有识别直播间"})
                    return
                LOOP.start(float(body.get("interval", 15)), items)
                log(f"轮播开始：{len(items)} 条，间隔 {LOOP.interval:.0f} 秒")
                self._json({"ok": True})
                return
            if path == "/api/loop/stop":
                LOOP.stop()
                log("轮播已停止")
                self._json({"ok": True})
                return
            if path == "/api/repeat/start":
                body = self._body()
                text = str(body.get("text", "")).strip()
                emoticon = str(body.get("emoticon", "")).strip()
                if not text and not emoticon:
                    self._json({"ok": False, "message": "内容不能为空"})
                    return
                if not CFG.get("room_id"):
                    self._json({"ok": False, "message": "还没有识别直播间"})
                    return
                REPEAT.start(text, float(body.get("interval", 10)), emoticon,
                             str(body.get("emo_name", "") or "").strip())
                shown = (emo_content or "表情") if emoticon else text
                log(f"悬浮窗自动发送开始：{shown}，间隔 {REPEAT.interval:.0f} 秒")
                self._json({"ok": True, "interval": REPEAT.interval})
                return
            if path == "/api/repeat/stop":
                REPEAT.stop()
                log("悬浮窗自动发送已停止")
                self._json({"ok": True})
                return
            if path == "/api/listen/start":
                body = self._body()
                if not CFG.get("room_id"):
                    self._json({"ok": False, "message": "还没有识别直播间"})
                    return
                texts = body.get("texts") or CFG.get("presets") or []
                w = float(body.get("window", 10) or 10)
                th = int(body.get("threshold", 15) or 15)
                cd = float(body.get("cooldown", 60) or 60)
                emo = str(body.get("emoticon", "") or "").strip()
                mode = str(body.get("mode", "echo") or "echo").strip()
                LISTENER.start(CFG["room_id"], w, th, cd, texts, emo, mode)
                if mode == "echo":
                    what = f"复读文字（同一条出现 {th} 次）"
                elif mode == "echo_emoticon":
                    what = f"复读表情（同一个出现 {th} 次）"
                elif emo:
                    what = f"表情 {emo}"
                else:
                    what = f"{len(texts)} 条文案"
                log(f"弹幕监听已开启：{w:.0f} 秒窗口，冷却 {cd:.0f} 秒，跟发 {what}")
                self._json({"ok": True})
                return
            if path == "/api/float":
                ps1 = os.path.join(WEB_DIR, "float.ps1")
                if not os.path.isfile(ps1):
                    self._json({"ok": False, "message": "找不到悬浮窗脚本 float.ps1"})
                    return
                try:
                    logf = open(os.path.join(WEB_DIR, "float_log.txt"), "w",
                                encoding="utf-8", errors="replace")
                    subprocess.Popen(
                        ["powershell", "-NoProfile", "-WindowStyle", "Hidden",
                         "-ExecutionPolicy", "Bypass", "-File", ps1],
                        stdout=logf, stderr=logf,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    log("悬浮窗已启动")
                    self._json({"ok": True})
                except Exception as e:
                    self._json({"ok": False, "message": f"启动失败：{e}"})
                return
            if path == "/api/listen/config":
                body = self._body()
                with LISTENER.lock:
                    if body.get("window") is not None:
                        LISTENER.window = max(3.0, float(body["window"]))
                    if body.get("threshold") is not None:
                        LISTENER.threshold = max(2, int(body["threshold"]))
                    if body.get("cooldown") is not None:
                        LISTENER.cooldown = max(10.0, float(body["cooldown"]))
                    if body.get("texts") is not None:
                        LISTENER.texts = [str(t).strip() for t in body["texts"]
                                          if str(t).strip()]
                    if body.get("emoticon") is not None:
                        LISTENER.emoticon = str(body["emoticon"] or "").strip()
                    if body.get("mode") is not None:
                        m = str(body["mode"] or "echo").strip()
                        LISTENER.mode = m if m in ("echo", "echo_emoticon", "text", "emoticon") else "echo"
                    if LISTENER.mode == "echo":
                        what = f"复读文字（同一条出现 {LISTENER.threshold} 次）"
                    elif LISTENER.mode == "echo_emoticon":
                        what = f"复读表情（同一个出现 {LISTENER.threshold} 次）"
                    elif LISTENER.emoticon:
                        what = f"表情 {LISTENER.emoticon}"
                    else:
                        what = f"{len(LISTENER.texts)} 条文案"
                    log(f"监听参数已更新：{LISTENER.window:.0f} 秒窗口，"
                        f"冷却 {LISTENER.cooldown:.0f} 秒，跟发 {what}")
                self._json({"ok": True})
                return
            if path == "/api/listen/stop":
                LISTENER.stop()
                log("弹幕监听已停止")
                self._json({"ok": True})
                return
            self._send(404, b"not found", "text/plain")
        except Exception as e:
            log(f"POST {path} 出错：{e}")
            self._json({"ok": False, "message": str(e)}, 500)

    # ---------- 状态 ----------
    def status_payload(self):
        info = None
        if CFG.get("room_id"):
            info = room_info_cached(int(CFG["room_id"]))
        return {
            "ok": True,
            "logged_in": bool(CFG.get("cookie")),
            "uname": CFG.get("uname", ""),
            "room_id": CFG.get("room_id", 0),
            "short_id": CFG.get("short_id", 0),
            "room_title": CFG.get("room_title", ""),
            "anchor": CFG.get("anchor", ""),
            "room_live": (info or {}).get("live", 0),
            "room_online": (info or {}).get("online", 0),
            "presets": CFG.get("presets", []),
            "loop_interval": CFG.get("loop_interval", 15),
            "loop_running": LOOP.running,
            "loop_count": LOOP.count,
            "repeat_running": REPEAT.running,
            "repeat_count": REPEAT.count,
            "limit": AUTO_SEND_LIMIT,
            "listen": LISTENER.status(),
        }


def pick_port(start=8765, tries=20) -> int:
    for p in range(start, start + tries):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    raise RuntimeError("找不到可用端口")


def already_running(port: int) -> bool:
    try:
        r = requests.get(f"http://127.0.0.1:{port}/api/status", timeout=0.8)
        return r.status_code == 200
    except Exception:
        return False


def main():
    if already_running(8765):
        webbrowser.open("http://127.0.0.1:8765/")
        print("=" * 62)
        print("  检测到助手已经在运行，已为你打开控制台。")
        print("")
        print("  如果你刚更新过程序、但界面还是旧的：")
        print("  请先关掉之前那个黑色窗口（或任务管理器里结束 python.exe），")
        print("  然后再重新双击「启动.bat」。")
        print("=" * 62)
        input("按回车关闭本窗口...")
        return

    port = pick_port()
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    httpd.daemon_threads = True
    url = f"http://127.0.0.1:{port}/"

    banner = f"""
  ┌──────────────────────────────────────────────┐
  │        B 站直播弹幕助手  已启动              │
  │                                              │
  │   控制台地址：{url:<32s}│
  │   关闭本窗口即退出                           │
  └──────────────────────────────────────────────┘
"""
    try:
        print(banner, flush=True)
    except Exception:
        pass

    if "--no-browser" not in sys.argv:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已退出。")
    finally:
        LOOP.stop()
        REPEAT.stop()
        LISTENER.stop()
        httpd.server_close()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        input("\n启动失败，按回车关闭...")
