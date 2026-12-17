# -*- coding: utf-8 -*-
"""
B 站小工具箱
----------------
本地运行的小工具：识别你在 Edge 里正在看的 B 站直播间，输入文字即可发送弹幕。

启动后默认使用本地地址 http://127.0.0.1:8765/，端口被占用时自动顺延。
抓取结果和账号配置保存在项目目录。外观偏好保存在浏览器本地存储。
"""

import base64
import copy
import math
import tempfile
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
import zlib
from collections import deque
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, urlencode

import requests

try:
    import brotli
except Exception:
    brotli = None

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(BASE_DIR, "web")
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
GIF_DIR = os.path.join(BASE_DIR, "gif_fetch")        # 内置的抓取脚本
GIF_OUT_ROOT = os.path.join(BASE_DIR, "抓取结果")     # 抓下来的图放这儿

APP_NAME = "B站小工具箱"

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
    except Exception as exc:
        raise RuntimeError("Windows 登录凭据加密失败，未覆盖原配置") from exc


def dpapi_decrypt(token: str) -> str:
    try:
        if token.startswith("plain:"):
            return base64.b64decode(token[6:], validate=True).decode("utf-8")
        if not token.startswith("dpapi:"):
            return token  # 旧版直接保存的登录串，下次成功保存时迁移。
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
    "auto_interval": 10,
    "listen_cfg": {"window": 10, "threshold": 3, "cooldown": 60},
    # 表情包抓取的默认参数（界面上可改，点「存为默认」写回这里）
    "gif": {
        "keyword": "",
        "target": 100,      # 目标张数
        "pages": 3,         # 每个视频翻几页热评
        "gap": 15,          # 换视频间隔（秒）
        "interval": 3,      # 同视频请求间隔（秒）
        "batch": 5,         # 每扫几个视频长休一次
        "rest": 200,        # 长休秒数
        "min_like": 0,      # 评论点赞下限
    },
    # 每日发送计数（按自然日重置），用于「今日弹幕」统计
    "daily_sends": {"date": "", "counts": {}},
    # 每天 15:00 自动全部补满（记录上次自动执行的日期）
    "auto_fill_schedule": {"last_date": ""},
}

_cfg_lock = threading.RLock()
# 仅串行化登录会话变更与正在提交的请求。排队等待和冷却不阻塞切换。
_session_lock = threading.RLock()
_target_revision = 0


_unreadable_cookie = None
_config_load_failed = False


def load_config() -> dict:
    global _unreadable_cookie, _config_load_failed
    _unreadable_cookie = None
    _config_load_failed = False
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8-sig") as f:
            saved = json.load(f)
        if not isinstance(saved, dict):
            raise ValueError("配置应为对象")
    except FileNotFoundError:
        return cfg
    except (OSError, ValueError):
        _config_load_failed = True
        return cfg
    for key in ("gif", "listen_cfg"):
        values = saved.pop(key, None)
        if isinstance(values, dict):
            cfg[key].update(values)
    cfg.update(saved)
    token = cfg.get("cookie")
    if not isinstance(token, str):
        _config_load_failed = True
        cfg["cookie"] = ""
    elif token:
        cfg["cookie"] = dpapi_decrypt(token)
        if not cfg["cookie"]:
            # 换过 Windows 账户时仍可调整界面参数，原密文一直保留至重新登录。
            _unreadable_cookie = token
    if not cfg["cookie"]:
        cfg.update(uname="", uid=0)
    return cfg


def save_config(cfg: dict, *, clear_login=False) -> None:
    global _unreadable_cookie
    with _cfg_lock:
        if _config_load_failed:
            raise RuntimeError("配置文件无法读取，请先检查 config.json。原文件已保留")
        saved = copy.deepcopy(cfg)
        cookie = saved.get("cookie")
        if cookie:
            saved["cookie"] = dpapi_encrypt(cookie)
        elif _unreadable_cookie and not clear_login:
            saved["cookie"] = _unreadable_cookie
        # 临时文件与配置文件放在同一卷。写入中断仍保有上一次完整配置。
        tmp = None
        try:
            with tempfile.NamedTemporaryFile("w", dir=os.path.dirname(CONFIG_PATH),
                                             encoding="utf-8", delete=False) as f:
                tmp = f.name
                json.dump(saved, f, ensure_ascii=False, indent=2, allow_nan=False)
            os.replace(tmp, CONFIG_PATH)
            if cookie or clear_login:
                _unreadable_cookie = None
        finally:
            if tmp and os.path.isfile(tmp):
                os.unlink(tmp)


CFG = load_config()


def _send_target():
    with _cfg_lock:
        return (int(CFG.get("room_id") or 0), CFG.get("uid"), _target_revision)


def _commit_config(*, clear_login=False, **changes):
    """所有路由先保存候选配置，成功后才更新内存、停止旧目标的任务。"""
    global _target_revision
    with _cfg_lock:
        changed = clear_login or any(key in changes and CFG.get(key) != changes[key]
                                     for key in ("room_id", "uid", "cookie"))
        save_config({**CFG, **changes}, clear_login=clear_login)
        CFG.update(changes)
        if changed:
            _target_revision += 1  # 切回同一个房间也不恢复此前排队的请求。
            LOOP.stop()
            REPEAT.stop()
            AUTOFILL.stop("直播间或登录账号已变更，补满已停止")
            LISTENER.stop()
            LISTENER.clear_room()
            with _emo_lock:
                _emo_cache.update(room=None, ts=0.0, data=None)


def _set_room(real, short_id, info):
    with _cfg_lock:
        rid = int(real)
        anchor = str(info.get("anchor") or "").strip()
        hist = [h for h in (CFG.get("room_history") or [])
                if isinstance(h, dict) and str(h.get("room_id")) != str(rid)]
        hist.insert(0, {"room_id": rid, "anchor": anchor, "ts": time.time()})
        _commit_config(room_id=rid, short_id=short_id, anchor=anchor,
                       room_title=info.get("title", ""), room_history=hist[:20])


# ---------------------------------------------------------------- 今日发送统计


def _today_str():
    return time.strftime("%Y-%m-%d")


def _daily_counts(today):
    daily = CFG.get("daily_sends")
    if not isinstance(daily, dict) or daily.get("date") != today:
        return {}
    counts = daily.get("counts")
    return counts if isinstance(counts, dict) else {}


def _count_for(counts, room_id):
    try:
        return max(0, int(counts.get(str(room_id), 0)))
    except (TypeError, ValueError, OverflowError):
        return 0


def _record_send(room_id):
    """成功发送后立即累计；写入失败时保留本次运行内的计数。"""
    with _cfg_lock:
        today = _today_str()
        counts = dict(_daily_counts(today))
        counts[str(room_id)] = _count_for(counts, room_id) + 1
        CFG["daily_sends"] = {"date": today, "counts": counts}
        try:
            save_config(CFG)
            return True
        except (OSError, RuntimeError, TypeError, ValueError):
            return False


def _today_count(room_id):
    with _cfg_lock:
        return _count_for(_daily_counts(_today_str()), room_id)


def _room_id(value):
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return 0


_stats_room_cache = {}
_stats_room_lock = threading.Lock()
_stats_refreshing = False
_STATS_ROOM_TTL = 120.0
_STATS_FAILED_TTL = 20.0
_LIVE_LABELS = {0: "未开播", 1: "直播中", 2: "轮播"}


def _cached_stats_room(room_id, max_age=_STATS_ROOM_TTL):
    """读取当前会话和统计缓存中较新的一条，过期或查询失败保持未知。"""
    with _room_cache_lock:
        current = (_room_cache["ts"], _room_cache["data"]) if _room_cache["key"] == room_id else None
    with _stats_room_lock:
        result = _stats_room_cache.get(room_id)
    if current and current[1] and (not result or current[0] > result[0]):
        result = current
    if result:
        stamp, info = result
        ttl = _STATS_ROOM_TTL if info.get("live") in _LIVE_LABELS else _STATS_FAILED_TTL
        if time.time() - stamp < min(ttl, max_age):
            return info
    return None


def _query_stats_room(room_id):
    stamp = time.time()
    try:
        info = BILI.room_info(room_id, lookup_anchor=False)
    except (requests.RequestException, TypeError, ValueError, OSError):
        info = {}
    with _stats_room_lock:
        previous = _stats_room_cache.get(room_id)
        if previous is None or stamp >= previous[0]:
            _stats_room_cache[room_id] = (stamp, info)
            if len(_stats_room_cache) > 64:
                oldest = min(_stats_room_cache, key=lambda rid: _stats_room_cache[rid][0])
                _stats_room_cache.pop(oldest, None)
    return info


def _refresh_stats_rooms(room_ids):
    """同一时间仅后台更新一批房间，轮询路由立即返回已有的缓存。"""
    global _stats_refreshing
    if not room_ids:
        return
    with _stats_room_lock:
        if _stats_refreshing:
            return
        _stats_refreshing = True

    def refresh():
        global _stats_refreshing
        try:
            for room_id in room_ids:
                if _cached_stats_room(room_id) is None:
                    _query_stats_room(room_id)
        finally:
            with _stats_room_lock:
                _stats_refreshing = False

    try:
        threading.Thread(target=refresh, daemon=True).start()
    except RuntimeError:
        with _stats_room_lock:
            _stats_refreshing = False


def _today_stats():
    """今日（本机零点起）各直播间由工具成功发送的条数。"""
    today = _today_str()
    with _cfg_lock:
        counts = dict(_daily_counts(today))
        current = _room_id(CFG.get("room_id"))
        anchor = CFG.get("anchor") or ""
        history = CFG.get("room_history") or []
    task = AUTOFILL.status()
    names = {}
    if isinstance(history, list):
        for entry in history:
            if isinstance(entry, dict) and (rid := _room_id(entry.get("room_id"))):
                names.setdefault(rid, entry.get("anchor") or "")
    ordered = {}
    if current:
        ordered[current] = anchor or names.get(current, "")
    if task["running"]:
        rid = task["room_id"]
        ordered.setdefault(rid, task.get("anchor") or names.get(rid, ""))
    for rid, name in names.items():
        ordered.setdefault(rid, name)
    for key in counts:
        if (rid := _room_id(key)):
            ordered.setdefault(rid, names.get(rid, ""))

    items, stale = [], []
    for rid, name in list(ordered.items())[:12]:
        info = _cached_stats_room(rid)
        if info is None:
            stale.append(rid)
            info = {}
        live = info.get("live")
        live = live if live in _LIVE_LABELS else None
        items.append({
            "room_id": rid,
            "anchor": info.get("anchor") or name,
            "room_title": info.get("title", ""),
            "count": _count_for(counts, rid),
            "live": live,
            "live_text": _LIVE_LABELS.get(live, "状态未知"),
        })
    _refresh_stats_rooms(stale)
    return {"date": today, "limit": AUTO_SEND_LIMIT, "items": items, "autofill": task}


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
        with _session_lock:
            _commit_config(cookie=cookie_str, uname="", uid=0, clear_login=not cookie_str)
            self.s.cookies.clear()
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
        with _session_lock:
            return self._qr_poll(key)

    def _qr_poll(self, key: str) -> dict:
        # requests 会直接把响应的 Set-Cookie 写进当前会话，校验失败时要能回滚。
        previous_cookies = self.s.cookies.copy()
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
        cookie_str = from_session if _sessdata_from_cookie(from_session) else from_url
        log(f"[登录] 扫码通过：会话Cookie {len(from_session)} 字，url 取到 {len(from_url)} 字")

        if not _sessdata_from_cookie(cookie_str):
            self.s.cookies = previous_cookies
            result["ok"] = False
            result["message"] = "扫码成功，但没能取到登录凭据，请刷新二维码重试"
            return result

        for part in cookie_str.split(";"):
            if "=" in part:
                key, value = part.split("=", 1)
                self.s.cookies.set(key.strip(), value.strip(), domain=".bilibili.com")
        info = self.nav()
        if not info:
            # 凭据拿不到有效登录态，明确报错而不是假装成功
            self.s.cookies = previous_cookies
            result["ok"] = False
            result["message"] = "取到的登录凭据无效，请刷新二维码重试"
            log("[登录] 凭据校验失败")
            return result

        account = dict(cookie=cookie_str, uname=info.get("uname", ""), uid=info.get("mid", 0))
        try:
            _commit_config(**account)
        except Exception:
            self.s.cookies = previous_cookies
            raise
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

    def room_info(self, room_id: int, *, lookup_anchor=True) -> dict:
        out = {"room_id": room_id, "title": "", "anchor": "", "live": None,
               "online": 0, "area": ""}
        try:
            get = self.s.get if lookup_anchor else requests.get
            r = get("https://api.live.bilibili.com/room/v1/Room/get_info",
                    params={"room_id": room_id}, timeout=10,
                    headers={"User-Agent": UA, "Referer": "https://live.bilibili.com/"})
            d = r.json()
            if d.get("code") == 0:
                data = d["data"]
                out["title"] = data.get("title", "")
                live = data.get("live_status")
                out["live"] = live if type(live) is int and live in _LIVE_LABELS else None
                out["online"] = data.get("online", 0)
                out["area"] = data.get("area_name", "")
                out["short_id"] = data.get("short_id", 0)
        except Exception:
            pass
        if not lookup_anchor:
            return out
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

    # ---- 视频下载 ----
    def video_info(self, bvid: str) -> dict:
        r = self.s.get("https://api.bilibili.com/x/web-interface/view",
                       params={"bvid": bvid}, timeout=(8, 12))
        r.raise_for_status()
        payload = r.json()
        data = payload.get("data") if isinstance(payload, dict) and payload.get("code") == 0 else None
        if not isinstance(data, dict):
            raise _VideoFailure("B 站未返回视频信息，请检查视频是否公开或账号是否有权限")
        pages = data.get("pages")
        if isinstance(pages, list) and len(pages) > 1:
            raise _VideoFailure("这个视频有多个分 P，当前仅支持下载单 P 视频")
        first_page = pages[0] if isinstance(pages, list) and pages else None
        cid = data.get("cid") or (first_page.get("cid") if isinstance(first_page, dict) else 0)
        if not isinstance(cid, int) or isinstance(cid, bool) or cid <= 0:
            raise _VideoFailure("B 站未返回视频编号，请检查视频是否可播放")
        return {"cid": cid, "title": data.get("title") or bvid}

    def video_playurl(self, bvid: str, cid: int, qn: int = 64) -> dict:
        r = self.s.get("https://api.bilibili.com/x/player/playurl",
                       params={"bvid": bvid, "cid": cid, "qn": qn,
                               "fnval": 1, "fourk": 0},
                       timeout=(8, 12),
                       headers={"Referer": f"https://www.bilibili.com/video/{bvid}/",
                                "User-Agent": UA})
        r.raise_for_status()
        payload = r.json()
        data = payload.get("data") if isinstance(payload, dict) and payload.get("code") == 0 else None
        segments = data.get("durl") if isinstance(data, dict) else None
        if not isinstance(segments, list) or not segments:
            raise _VideoFailure("B 站未提供可下载的单文件，请确认账号有播放权限")
        if len(segments) > 1:
            raise _VideoFailure("B 站返回了分段视频，当前仅支持下载单文件视频")
        segment = segments[0]
        if not isinstance(segment, dict) or not segment.get("url"):
            raise _VideoFailure("B 站未返回可用的视频下载地址")
        return segment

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


_refreshing_rooms = set()


def _live_snapshot(room_id):
    """状态轮询只读本地缓存，慢网络不会卡住网页和悬浮窗。"""
    if not room_id:
        return {}
    with _room_cache_lock:
        match = _room_cache["key"] == room_id
        known = _room_cache["data"] if match else None
        if (known is not None and time.time() - _room_cache["ts"] < 30) or room_id in _refreshing_rooms:
            return known or {}
        _refreshing_rooms.add(room_id)

    def update():
        try:
            data = BILI.room_info(room_id)
            with _room_cache_lock:
                if room_id == CFG.get("room_id"):
                    _room_cache.update(key=room_id, ts=time.time(), data=data)
        finally:
            with _room_cache_lock:
                _refreshing_rooms.discard(room_id)

    threading.Thread(target=update, daemon=True).start()
    return known or {}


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
    expected = _send_target()
    data = BILI.get_emoticons(room_id)
    with _cfg_lock, _emo_lock:
        if expected != _send_target():
            return []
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
            if APP_NAME in (getattr(w, "Name", "") or ""):
                continue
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
        "未找到直播间。请在另一个 Edge 窗口打开直播间，或直接粘贴房间号。"
    )


# ---------------------------------------------------------------- 轮播

class _RoomTask:
    """同一任务的旧线程退出前禁止重启，停止信号只对本次运行有效。"""
    def start(self, *args, expected=None, **kwargs):
        with _cfg_lock:
            if self.thread and self.thread.is_alive():
                if self.stop_event.is_set():
                    raise ValueError("上一次任务正在停止，请稍候再启动")
                raise ValueError("任务运行中，请先停止再启动")
            target = _send_target()
            if expected is not None and expected != target:
                raise ValueError("房间或账号已经变更，请确认后重试")
            if not target[0]:
                raise ValueError("还没有识别直播间")
            self._configure(*args, **kwargs)
            self.target = target
            self.stop_event = threading.Event()
            self.thread = threading.Thread(target=self._worker, daemon=True)
            self.running = True
            try:
                self.thread.start()
            except Exception:
                self.stop()
                raise

    def stop(self):
        with _cfg_lock:
            self.stop_event.set()
            self.running = False

    def _worker(self):
        try:
            self._run()
        finally:
            self.stop()


class Loop(_RoomTask):
    def __init__(self):
        self.thread = None
        self.running = False
        self.interval = 15.0
        self.items = []
        self.cursor = 0
        self.count = 0
        self.last_msg = ""
        self.stop_event = threading.Event()

    def _configure(self, interval: float, items: list):
        self.interval = max(LOOP_MIN_INTERVAL, float(interval))
        self.items = [x for x in items if x.strip()]
        self.cursor = 0
        self.count = 0

    def _run(self):
        while not self.stop_event.is_set():
            if not self.items:
                self.running = False
                return
            text = self.items[self.cursor % len(self.items)]
            self.cursor += 1
            try:
                res = send_with_cooldown(text, from_loop=True, expected=self.target,
                                         stopped=self.stop_event)
                if self.stop_event.is_set() or res.get("cancelled"):
                    return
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


class Repeat(_RoomTask):
    """悬浮窗用的单条重复发送。和主面板轮播各自独立，互不干扰。"""

    def __init__(self):
        self.thread = None
        self.running = False
        self.text = ""
        self.emoticon = ""
        self.interval = 10.0
        self.count = 0
        self.stop_event = threading.Event()

    def _configure(self, text: str, interval: float, emoticon: str = "", emo_name: str = ""):
        self.text = text
        self.emoticon = emoticon
        self.emo_name = emo_name or ""
        self.interval = max(LOOP_MIN_INTERVAL, float(interval))
        self.count = 0

    def _run(self):
        while not self.stop_event.is_set():
            if not self.text and not self.emoticon:
                self.running = False
                return
            try:
                res = send_with_cooldown(self.text, from_loop=True,
                                         emoticon=self.emoticon, emo_content=self.emo_name,
                                         expected=self.target, stopped=self.stop_event)
                if self.stop_event.is_set() or res.get("cancelled"):
                    return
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


AUTOFILL_TEXT = "（-v-）"   # 自动补满固定发送的颜文字


class AutoFill:
    """使用同一发送队列补齐指定直播间今日条数，失败或停止后不继续发。"""

    def __init__(self):
        self.running = False
        self.room_id = 0
        self.anchor = ""
        self.sent = 0
        self.interval = 10.0
        self.limit = AUTO_SEND_LIMIT
        self.thread = None
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.phase = "idle"
        self.message = ""

    def start(self, room_id, interval=10.0):
        if room_id <= 0:
            raise ValueError("请输入有效的直播间号")
        if not math.isfinite(interval) or interval > threading.TIMEOUT_MAX:
            raise ValueError("发送间隔无效")
        with _cfg_lock, self.lock:
            if self.thread and self.thread.is_alive():
                raise ValueError("补满任务正在停止，请稍候" if self.stop_event.is_set()
                                 else "已有补满任务正在运行")
            if not CFG.get("cookie"):
                raise ValueError("请先登录 B 站")
            today = _today_str()
            if _count_for(_daily_counts(today), room_id) >= self.limit:
                raise ValueError(f"该直播间今天已达到 {self.limit} 条补满上限")
            state = _cached_stats_room(room_id) or {}
            live = state.get("live")
            if live is None:
                raise ValueError("直播间状态未知，请刷新今日弹幕后重试")
            if live != 0:
                raise ValueError("直播或轮播中不能补满")
            self.room_id = room_id
            self.anchor = state.get("anchor") or ""
            self.interval = max(10.0, interval)
            self.sent = 0
            self.stop_event = threading.Event()
            self.running, self.phase, self.message = True, "running", "正在确认直播间状态"
            self.thread = threading.Thread(
                target=self._run,
                args=(room_id, self.interval, self.stop_event, _send_target(), today),
                daemon=True,
            )
            try:
                self.thread.start()
            except RuntimeError:
                self.running, self.phase, self.message = False, "error", "补满任务无法启动"
                raise

    def stop(self, message="已停止补满"):
        with self.lock:
            if self.running:
                self.stop_event.set()
                self.phase, self.message = "stopping", message

    def status(self):
        with self.lock:
            state = {
                "running": self.running,
                "status": self.phase,
                "message": self.message,
                "room_id": self.room_id,
                "anchor": self.anchor,
                "sent": self.sent,
                "interval": self.interval,
                "limit": self.limit,
            }
        state["today"] = _today_count(state["room_id"]) if state["room_id"] else 0
        return state

    def _run(self, room_id, interval, stopped, target, day):
        phase, message = "stopped", "已停止补满"
        try:
            while not stopped.is_set():
                if _today_str() != day:
                    phase, message = "stopped", "已过零点，本次补满结束"
                    break
                if _today_count(room_id) >= self.limit:
                    phase, message = "done", f"该直播间今日已达到 {self.limit} 条"
                    break
                info = _query_stats_room(room_id)
                if stopped.is_set():
                    break
                live = info.get("live")
                if live is None:
                    phase, message = "error", "无法确认直播间状态，已停止补满"
                    break
                if live != 0:
                    phase, message = "stopped", "直播间已开播或轮播，补满已停止"
                    break
                res = send_with_cooldown(AUTOFILL_TEXT, from_loop=True,
                                         expected=target, stopped=stopped, send_room_id=room_id,
                                         daily_limit=self.limit, daily_day=day)
                if not res.get("ok"):
                    message = res.get("message") or "发送失败，已停止补满"
                    phase = "done" if res.get("limit_reached") else (
                        "stopped" if res.get("cancelled") else "error")
                    break
                with self.lock:
                    self.sent += 1
                if not res.get("count_saved", True):
                    phase, message = "error", "弹幕已发送，但今日计数未能保存，已停止补满"
                    break
                if _today_count(room_id) >= self.limit:
                    phase, message = "done", f"该直播间今日已达到 {self.limit} 条"
                    break
                with self.lock:
                    if not stopped.is_set():
                        self.message = f"已发送 {self.sent} 条，等待下次发送"
                if stopped.wait(interval):
                    break
        except Exception:
            phase, message = "error", "补满失败，请检查网络和登录状态"
        finally:
            with self.lock:
                if self.phase == "stopping":
                    phase, message = "stopped", self.message
                self.running, self.phase, self.message = False, phase, message
            log(f"[补满] {message}")


AUTOFILL = AutoFill()


AUTO_FILL_HOUR = 15   # 每天下午 3 点自动全部补满


class AutoFillAll:
    """串行给「未开播且今日未满」的直播间逐个补满。"""

    def __init__(self):
        self.running = False
        self.phase = "idle"
        self.message = ""
        self.total = 0
        self.done = 0
        self.current_room = 0
        self.current_anchor = ""
        self.thread = None
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.queue = []

    def start(self, interval=10.0):
        with self.lock:
            if self.running:
                raise ValueError("全部补满正在运行，请先停止")
        # 定时触发时缓存可能还没热，先等状态查出来（最多 15 秒）
        deadline = time.time() + 15
        while True:
            stats = _today_stats()
            limit = int(stats.get("limit") or AUTO_SEND_LIMIT)
            items = stats.get("items") or []
            rooms = [it for it in items
                     if it.get("live") == 0 and int(it.get("count") or 0) < limit]
            if rooms or any(it.get("live") is not None for it in items) or time.time() >= deadline:
                break
            time.sleep(1.0)
        if not rooms:
            raise ValueError("没有需要补满的未开播直播间")
        with self.lock:
            if self.running:
                raise ValueError("全部补满正在运行，请先停止")
            self.queue = rooms
            self.total = len(rooms)
            self.done = 0
            self.current_room = 0
            self.current_anchor = ""
            self.stop_event = threading.Event()
            self.phase = "running"
            self.message = f"准备补满 {self.total} 个直播间"
            self.running = True
            self.thread = threading.Thread(target=self._run, args=(interval,), daemon=True)
            self.thread.start()

    def stop(self):
        with self.lock:
            if self.running:
                self.stop_event.set()
                self.phase = "stopping"
                self.message = "正在停止…"
        AUTOFILL.stop("已停止补满")

    def status(self):
        with self.lock:
            return {
                "running": self.running,
                "status": self.phase,
                "message": self.message,
                "total": self.total,
                "done": self.done,
                "room_id": self.current_room,
                "anchor": self.current_anchor,
            }

    def _run(self, interval):
        phase, message = "done", "全部补满完成"
        try:
            total = self.total
            for i, room in enumerate(self.queue):
                if self.stop_event.is_set():
                    phase, message = "stopped", f"已停止（完成 {self.done}/{total}）"
                    break
                rid = int(room.get("room_id") or 0)
                name = room.get("anchor") or str(rid)
                with self.lock:
                    self.current_room = rid
                    self.current_anchor = name
                    self.message = f"正在补满 {name}（{i + 1}/{total}）"
                try:
                    AUTOFILL.start(rid, interval)
                except ValueError as e:
                    log(f"[全部补满] 跳过 {name}：{e}")
                    with self.lock:
                        self.done = i + 1
                    continue
                while AUTOFILL.running and not self.stop_event.is_set():
                    time.sleep(0.4)
                if self.stop_event.is_set():
                    AUTOFILL.stop("已停止补满")
                    phase, message = "stopped", f"已停止（完成 {self.done}/{total}）"
                    break
                with self.lock:
                    self.done = i + 1
            else:
                phase, message = "done", f"全部补满完成（{self.done}/{total}）"
        except Exception as e:
            phase, message = "error", f"全部补满出错：{e}"
            log(f"[全部补满] 出错：{e}")
        finally:
            with self.lock:
                self.running = False
                self.phase = phase
                self.message = message
            log(f"[全部补满] {message}")


AUTOALL = AutoFillAll()


def _auto_fill_tick(now=None):
    """检查一次是否该自动补满（到点且当天没跑过就跑一次）。返回是否触发。"""
    now = now or time.localtime()
    today = time.strftime("%Y-%m-%d", now)
    sched = CFG.get("auto_fill_schedule") or {}
    if (now.tm_hour < AUTO_FILL_HOUR or sched.get("last_date") == today
            or AUTOALL.running or AUTOFILL.running):
        return False
    CFG["auto_fill_schedule"] = {"last_date": today}
    save_config(CFG)
    try:
        AUTOALL.start()
        log(f"[定时] 已到 {AUTO_FILL_HOUR}:00，自动全部补满已启动")
        return True
    except ValueError as e:
        log(f"[定时] 自动补满跳过：{e}")
        return False


def _auto_fill_scheduler():
    """后台线程：每 30 秒检查一次是否到 15:00。"""
    while True:
        try:
            _auto_fill_tick()
        except Exception:
            pass
        time.sleep(30)


def _parse_bvid(raw: str) -> str:
    match = re.search(r"(?<![0-9A-Za-z])BV[0-9A-Za-z]{10}(?![0-9A-Za-z])", raw or "")
    return match.group() if match else ""


class _VideoFailure(ValueError):
    """可以安全显示给用户的视频下载错误。"""


class _VideoStopped(Exception):
    pass


def _video_source_url(raw):
    """仅接受 B 站播放接口提供的 HTTPS 媒体地址。"""
    if not isinstance(raw, str):
        raise _VideoFailure("B 站未返回可用的视频下载地址")
    try:
        url = urlparse(raw)
        hostname = url.hostname
        port = url.port
    except ValueError:
        raise _VideoFailure("B 站返回的视频下载地址无效") from None
    roots = ("bilivideo.com", "bilivideo.cn", "bilivideo.net", "hdslb.com", "bilibili.com")
    if (url.scheme != "https" or not hostname or url.username is not None
            or url.password is not None or port not in (None, 443)
            or not any(hostname == root or hostname.endswith("." + root) for root in roots)):
        raise _VideoFailure("B 站返回了不支持的视频下载地址")
    return url.geturl()


def _video_size(raw):
    if isinstance(raw, int) and not isinstance(raw, bool):
        return max(0, raw)
    if isinstance(raw, str) and re.fullmatch(r"[0-9]{1,20}", raw):
        return int(raw)
    return 0


def _video_extension(header):
    """从视频字节判断扩展名，防止错误网页或 FLV 被保存为 MP4。"""
    if len(header) >= 9 and header[:4] == b"FLV\x01" and header[4] & 1:
        return ".flv"
    if len(header) >= 16 and header[4:8] == b"ftyp":
        brand = header[8:12]
        if brand in (b"isom", b"iso2", b"iso4", b"iso5", b"iso6", b"iso8",
                     b"avc1", b"mp41", b"mp42", b"M4V ", b"dash"):
            return ".mp4"
    raise _VideoFailure("下载内容不是受支持的 MP4 或 FLV 视频")


def _publish_video(temp_path, outdir, stem, extension):
    for i in range(1, 1001):
        suffix = "" if i == 1 else f" ({i})"
        target = os.path.join(outdir, stem + suffix + extension)
        try:
            # Windows 同目录 rename 不会覆盖。POSIX 上用 link 获得同样的语义。
            if os.name == "nt":
                os.rename(temp_path, target)
            else:
                os.link(temp_path, target)
            return target
        except FileExistsError:
            continue
    raise _VideoFailure("下载目录内同名文件过多，请整理后重试")


class VideoJob:
    """同一时间只保留一个任务，校验完成后再发布成品。"""

    def __init__(self):
        self.running = False
        self.thread = None
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.bvid = ""
        self.title = ""
        self.total = 0
        self.done = 0
        self.status = "idle"
        self.message = ""
        self.path = ""
        self.format = ""
        self._committed = False

    def start(self, raw):
        bvid = _parse_bvid(raw)
        if not bvid:
            raise ValueError("请粘贴含 BV 号的完整链接，或直接输入 12 位 BV 号")
        with self.lock:
            if self.running or (self.thread and self.thread.is_alive()):
                raise ValueError("上一任务尚未退出，请稍候")
            self.bvid = bvid
            self.title = ""
            self.total = 0
            self.done = 0
            self.status = "preparing"
            self.message = "正在读取视频信息"
            self.path = ""
            self.format = ""
            self._committed = False
            self.stop_event = threading.Event()
            self.running = True
            self.thread = threading.Thread(target=self._run, args=(bvid, self.stop_event), daemon=True)
            try:
                self.thread.start()
            except Exception:
                self.running = False
                self.status = "error"
                self.message = "无法启动下载任务"
                raise

    def stop(self):
        with self.lock:
            if self.running and not self._committed and not self.stop_event.is_set():
                self.stop_event.set()
                self.status = "stopping"
                self.message = "正在停止并清理临时文件"

    def shutdown(self):
        self.stop()
        with self.lock:
            thread = self.thread
        if thread and thread.is_alive():
            thread.join(timeout=15)

    def snapshot(self):
        with self.lock:
            return {
                "running": self.running,
                "bvid": self.bvid,
                "title": self.title,
                "total": self.total,
                "done": self.done,
                "status": self.status,
                "message": self.message,
                "path": self.path,
                "filename": os.path.basename(self.path),
                "format": self.format,
            }

    @staticmethod
    def _check_stop(stop):
        if stop.is_set():
            raise _VideoStopped()

    def _download(self, bvid, source, output, stop):
        from urllib.parse import urljoin

        headers = {
            "Referer": f"https://www.bilibili.com/video/{bvid}/",
            "User-Agent": UA,
            "Accept-Encoding": "identity",
        }
        url = _video_source_url(source.get("url"))
        for _ in range(4):
            self._check_stop(stop)
            with requests.get(url, headers=headers, stream=True, timeout=(8, 12),
                              allow_redirects=False) as reply:
                self._check_stop(stop)
                if reply.is_redirect:
                    url = _video_source_url(urljoin(url, reply.headers.get("Location", "")))
                    continue
                reply.raise_for_status()
                if reply.status_code != 200:
                    raise _VideoFailure("视频服务器未返回完整文件")
                length = _video_size(reply.headers.get("Content-Length"))
                advertised = _video_size(source.get("size"))
                total = length or advertised
                with self.lock:
                    self._check_stop(stop)
                    self.total = total
                    self.status = "running"
                    self.message = ""
                prefix = bytearray()
                count = 0
                for chunk in reply.iter_content(256 * 1024):
                    self._check_stop(stop)
                    if not chunk:
                        continue
                    if len(prefix) < 16:
                        prefix.extend(chunk[:16 - len(prefix)])
                        if len(prefix) == 16:
                            _video_extension(prefix)
                    count += len(chunk)
                    if total and count > total:
                        raise _VideoFailure("视频大小与服务器声明不符")
                    output.write(chunk)
                    with self.lock:
                        self.done = count
                self._check_stop(stop)
                if not count or (total and count != total):
                    raise _VideoFailure("视频传输不完整，请重试")
                return _video_extension(prefix)
        raise _VideoFailure("视频服务器重定向次数过多，请重试")

    def _run(self, bvid, stop):
        temp_path = ""
        target = ""
        extension = ""
        state, message = "error", "下载未完成"
        try:
            self._check_stop(stop)
            info = BILI.video_info(bvid)
            self._check_stop(stop)
            title = str(info.get("title") or bvid)
            with self.lock:
                self._check_stop(stop)
                self.title = title
                self.message = "正在获取下载地址"
            source = BILI.video_playurl(bvid, info["cid"])
            self._check_stop(stop)
            outdir = os.path.join(BASE_DIR, "下载结果")
            os.makedirs(outdir, exist_ok=True)
            safe = re.sub(r'[\x00-\x1F<>:"/\\|?*]', "_", title).strip(" .")[:80].rstrip(" .")
            stem = f"{bvid} - {safe}" if safe and safe != bvid else bvid
            # 使用同一目录的随机临时文件，取消或失败时只清理本任务。
            with tempfile.NamedTemporaryFile(mode="wb", prefix=".bili-", suffix=".part",
                                             dir=outdir, delete=False) as output:
                temp_path = output.name
                extension = self._download(bvid, source, output, stop)
                output.flush()
                os.fsync(output.fileno())
            with self.lock:
                self._check_stop(stop)
                target = _publish_video(temp_path, outdir, stem, extension)
                # 完成已经提交，晚到的停止请求不再将成品标记为取消。
                state, message = "done", "下载完成"
                self._committed = True
        except _VideoStopped:
            state, message = "stopped", "已停止下载"
        except _VideoFailure as exc:
            message = str(exc)
        except requests.RequestException:
            message = "连接 B 站失败或视频传输中断，请重试"
        except OSError:
            message = "无法写入下载目录，请检查可用空间或目录权限"
        except Exception as exc:
            log(f"[视频] 下载异常（{type(exc).__name__}）")
        finally:
            if temp_path:
                try:
                    os.remove(temp_path)
                except FileNotFoundError:
                    pass
                except OSError:
                    log("[视频] 未能清理本任务的临时文件")
            with self.lock:
                if stop.is_set() and state != "done":
                    state, message = "stopped", "已停止下载"
                self.status = state
                self.message = message
                self.path = target
                self.format = extension[1:].upper() if target else ""
                if target and not self.total:
                    self.total = self.done
                self.running = False
            log(f"[视频] {bvid} · {message}")


VIDEOJOB = VideoJob()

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


class DanmuListener(_RoomTask):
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
    def _configure(self, room_id, window, threshold, cooldown, texts, emoticon="", mode="echo"):
        if int(room_id) != _send_target()[0]:
            raise ValueError("直播间已切换，请重新开启监听")
        self.room_id = int(room_id)
        self.window = max(3.0, float(window))
        self.threshold = max(2, int(threshold))
        self.cooldown = max(10.0, float(cooldown))
        self.texts = [t.strip() for t in texts if str(t).strip()]
        self.emoticon = (emoticon or "").strip()
        self.mode = mode if mode in ("echo", "echo_emoticon", "text", "emoticon") else "echo"
        self._clear_events()

    def _clear_events(self):
        with self.lock:
            self._echoed.clear()
            self.recent.clear()
            self.recent_emos.clear()
            self.stream.clear()
            self.total = 0
            self.auto_count = 0
            self.last_auto = 0.0
            self.rate = 0

    def clear_room(self):
        self._clear_events()
        with self.lock:
            self.emoticons.clear()
            self.emoticon = ""
            self.room_id = 0

    def status(self):
        with self.lock:
            emos = sorted(self.emoticons.values(), key=lambda x: -x["count"])[:40]
            return {
                "running": self.running,
                "room_id": self.room_id,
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
        if self.stop_event.is_set():
            return
        token = info.get("token") or ""
        hosts = info.get("host_list") or []
        if not hosts:
            raise RuntimeError("没有可用的弹幕服务器")
        host = hosts[0]["host"]
        port = hosts[0]["wss_port"]
        ws = _WS(host, port)
        ws.connect()
        try:
            if self.stop_event.is_set():
                return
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
                        if self.stop_event.is_set():
                            return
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
            if self.stop_event.is_set():
                return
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
            if self.stop_event.is_set():
                return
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
            threading.Thread(target=self._auto_send, args=(self.stop_event, self.target, *payload),
                             daemon=True).start()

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

    def _auto_send(self, stopped, target, kind="fixed", content=""):
        # 从监听线程派生的请求也属于原任务，停止或重启后旧请求不得更新新任务。
        with self.lock:
            if stopped.is_set() or self.auto_count >= AUTO_SEND_LIMIT:
                return
            text, emoticon = "", ""
            if kind == "echo":
                text = content
            elif kind == "echo_emo":
                emoticon = content
            elif self.emoticon:
                emoticon = self.emoticon
            elif self.texts:
                text = random.choice(self.texts)
            else:
                log("[监听] 弹幕过热，但没有设置跟发内容")
                return
            name = (self._emo_name(emoticon) or emoticon) if emoticon else ""
        res = send_with_cooldown(text, from_loop=True, emoticon=emoticon, emo_content=name,
                                 expected=target, stopped=stopped)
        with _cfg_lock, self.lock:
            if stopped.is_set() or res.get("cancelled"):
                return
            self.auto_count += 1
            if self.auto_count >= AUTO_SEND_LIMIT:
                log(f"[监听] 已跟发 {self.auto_count} 条，达到上限 {AUTO_SEND_LIMIT}，自动停止监听")
                self.stop()


LISTENER = DanmuListener()


# ---------------------------------------------------------------- 发送（带冷却）

_send_lock = threading.Lock()
_last_send = [0.0]


def send_with_cooldown(text: str, from_loop: bool = False, emoticon: str = "",
                       emo_content: str = "", *, expected=None, stopped=None,
                       send_room_id=None, daily_limit=None, daily_day=None) -> dict:
    target = expected if expected is not None else _send_target()
    stopped = stopped if stopped is not None else threading.Event()
    cancelled = {"ok": False, "cancelled": True, "message": "任务已停止或房间、账号已变更，已取消发送"}
    if target != _send_target() or stopped.is_set():
        return cancelled
    room_id = target[0] if send_room_id is None else send_room_id
    if not room_id:
        return {"ok": False, "message": "还没有识别直播间"}
    text = (text or "").strip()
    if not emoticon:
        if not text:
            return {"ok": False, "message": "弹幕内容不能为空"}
        if len(text) > 20:
            return {"ok": False, "message": "B 站弹幕最多 20 个字"}

    with _send_lock:
        if target != _send_target() or stopped.is_set():
            return cancelled
        gap = time.monotonic() - _last_send[0]
        need = LOOP_MIN_INTERVAL if from_loop else MIN_INTERVAL
        if gap < need and stopped.wait(need - gap):
            return cancelled
        with _session_lock:
            if target != _send_target() or stopped.is_set():
                return cancelled
            if daily_limit is not None:
                if not CFG.get("cookie"):
                    return {"ok": False, "message": "登录已失效，已停止补满"}
                if _today_str() != daily_day:
                    return {**cancelled, "message": "已过零点，本次补满结束"}
                if _today_count(room_id) >= daily_limit:
                    return {"ok": False, "limit_reached": True,
                            "message": f"该直播间今日已达到 {daily_limit} 条"}
                live = (_cached_stats_room(room_id, max_age=30.0) or {}).get("live")
                if live is None:
                    return {"ok": False, "message": "直播间状态已过期，已停止补满"}
                if live != 0:
                    return {**cancelled, "message": "直播间已开播或轮播，补满已停止"}
            if stopped.is_set():
                return cancelled
            res = BILI.send_danmaku(room_id, text, emoticon, emo_content)
            _last_send[0] = time.monotonic()
            if res.get("ok"):
                saved = _record_send(room_id)
                if not saved:
                    log("[今日弹幕] 写入计数失败，已保留本次运行内的统计")
                if daily_limit is not None:
                    res = {**res, "count_saved": saved}
    shown = (emo_content or "表情") if emoticon else text
    log(f"[发送] {shown} → {res.get('message')}")
    return res


# ---------------------------------------------------------------- 日志

_logs = []
_log_lock = threading.Lock()
LOG_PATH = os.path.join(BASE_DIR, "运行日志.txt")


_console_output = None


def log(msg: str):
    line = f"{time.strftime('%m-%d %H:%M:%S')}  {msg}"
    with _log_lock:
        _logs.append(line)
        if len(_logs) > 300:
            del _logs[:100]
    try:
        if _console_output:
            _console_output(msg)
        else:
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


# ---------------------------------------------------------------- 表情包抓取


def _sessdata_from_cookie(cookie: str) -> str:
    """从登录 cookie 里抠出 SESSDATA，给抓图脚本用，省得再登录一次"""
    m = re.search(r"SESSDATA=([^;]+)", cookie or "")
    return m.group(1) if m else ""


def _gif_options(values):
    """保留未出现在表单中的已有参数，拒绝无效数值。"""
    if not isinstance(values, dict):
        raise ValueError("请检查抓取参数")
    opts = dict(DEFAULT_CONFIG["gif"])
    opts.update(CFG.get("gif") or {})
    opts.update({k: v for k, v in values.items() if k in DEFAULT_CONFIG["gif"]})
    opts["keyword"] = str(opts.get("keyword") or "").strip()
    for key, minimum in (("target", 1), ("pages", 1), ("batch", 0), ("min_like", 0),
                         ("interval", 0), ("gap", 0), ("rest", 0)):
        try:
            value = float(opts[key])
            if not math.isfinite(value) or value < minimum:
                raise ValueError
            if key in ("target", "pages", "batch", "min_like"):
                if not value.is_integer():
                    raise ValueError
                value = int(value)
            opts[key] = value
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"抓取参数 {key} 无效，请检查数值") from None
    return opts


def _make_output_dir(keyword):
    name = re.split(r"[,，]", keyword, maxsplit=1)[0]
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name)[:40].strip(". ") or "抓取"
    if re.match(r"^(?:CON|NUL|AUX|PRN|COM[1-9]|LPT[1-9])(?:\.|$)", name, re.I):
        name = "_" + name
    os.makedirs(GIF_OUT_ROOT, exist_ok=True)
    path = os.path.join(GIF_OUT_ROOT, name)
    try:
        os.mkdir(path)
        return path
    except FileExistsError:
        # 同名任务不能读取或覆盖旧任务的清单、动图及总览。
        return tempfile.mkdtemp(prefix=name + "_" + time.strftime("%Y%m%d_%H%M%S_"),
                                dir=GIF_OUT_ROOT)


def _inside_dir(root, filename):
    if not root or not filename:
        return False
    try:
        root = os.path.normcase(os.path.realpath(root))
        full = os.path.normcase(os.path.realpath(filename))
        return full != root and os.path.commonpath((root, full)) == root
    except (ValueError, OSError):
        return False


def _gif_preview_file(folder, rel):
    if not _inside_dir(GIF_OUT_ROOT, folder) or not isinstance(rel, str) or not rel:
        return None
    if os.path.isabs(rel) or ":" in rel or "\x00" in rel:
        return None
    path = os.path.realpath(os.path.join(folder, rel))
    if os.path.splitext(path)[1].lower() not in (".gif", ".png", ".jpg", ".jpeg"):
        return None
    return path if _inside_dir(folder, path) and os.path.isfile(path) else None


class GifJob:
    """把内置的 bili_gif.py 当子进程跑，实时读它的输出做进度条"""

    def __init__(self):
        self.lock = threading.Lock()
        self.proc = None
        self.lines = deque(maxlen=500)
        self.running = False
        self.outdir = ""
        self.keyword = ""
        self.cur = 0
        self.total = 0
        self.phase = "空闲"
        self.done_count = 0
        self.results = []
        self.started_at = 0.0
        self.finished_at = 0.0
        self.stop_requested = False
        self.error = ""

    # ---- 启动 ----
    def start(self, p: dict) -> dict:
        with self.lock:
            if self.running:
                return {"ok": False, "message": "已经在跑了，先等它结束"}
            try:
                opts = _gif_options(p)
            except ValueError as exc:
                return {"ok": False, "message": str(exc)}
            kw = opts["keyword"]
            if not kw or not kw.strip(",， "):
                return {"ok": False, "message": "请先填关键词（角色名 / 主题）"}
            script = os.path.join(GIF_DIR, "bili_gif.py")
            if not os.path.isfile(script):
                return {"ok": False, "message": "找不到 gif_fetch/bili_gif.py"}
            try:
                outdir = _make_output_dir(kw)
            except OSError as exc:
                return {"ok": False, "message": f"无法创建保存目录：{exc}"}
            cmd = [sys.executable, "-u", script]
            for key in ("target", "pages", "gap", "interval", "batch", "rest", "min_like"):
                cmd.extend(["--" + key.replace("_", "-"), str(opts[key])])
            cmd.extend(["--out", outdir, "--", kw])
            env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
            sess = _sessdata_from_cookie(CFG.get("cookie") or "")
            if sess:
                env["BILI_SESSDATA"] = sess
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            try:
                self.proc = subprocess.Popen(
                    cmd, cwd=GIF_DIR, stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                    errors="replace", env=env, creationflags=flags)
            except Exception as e:
                return {"ok": False, "message": f"启动失败：{e}"}

            self.lines.clear()
            self.results = []
            self.outdir = outdir
            self.keyword = kw
            self.cur, self.total = 0, opts["target"]
            self.done_count = 0
            self.phase = "启动中"
            self.error = ""
            self.started_at = time.monotonic()
            self.finished_at = 0.0
            self.stop_requested = False
            self.running = True
            threading.Thread(target=self._read, daemon=True).start()
            log(f"开始抓表情包：{kw}（目标 {self.total} 张）")
            return {"ok": True}

    def _read(self):
        proc = self.proc
        error = ""
        try:
            with proc.stdout:
                for line in proc.stdout:
                    line = line.rstrip()
                    if not line:
                        continue
                    with self.lock:
                        self.lines.append(line)
                        if self.stop_requested:
                            continue
                        if line.startswith("①"):
                            self.phase = "搜索视频"
                        elif line.startswith("②"):
                            self.phase = "翻评论"
                        elif line.startswith("③"):
                            self.phase = "下载中"
                        match = re.search(r"累计\s+(\d+)/(\d+)\s*$", line)
                        if match:
                            self.cur, self.total = map(int, match.groups())
        except Exception as exc:
            error = f"抓取输出读取失败：{exc}"
            if proc.poll() is None:
                proc.terminate()
        finally:
            code = proc.wait()
            self._finish(code, error)

    def _finish(self, code, error):
        # 直到清单完全解析后才允许启动下一批，避免新状态被上批线程回写。
        results = []
        manifest = os.path.join(self.outdir, "manifest.json")
        try:
            if os.path.isfile(manifest):
                with open(manifest, encoding="utf-8") as f:
                    data = json.load(f)
                for row in data:
                    if not isinstance(row, dict) or not _gif_preview_file(self.outdir, row.get("file")):
                        continue
                    results.append({
                        "file": row["file"], "like": row.get("like", 0),
                        "comment": str(row.get("comment") or "")[:60],
                        "bvid": row.get("bvid", ""), "title": row.get("video_title", ""),
                        "bytes": row.get("bytes", 0),
                    })
        except (OSError, ValueError, TypeError) as exc:
            error = f"抓取清单读取失败：{exc}"
        with self.lock:
            self.results = results
            self.done_count = len(results)
            if self.stop_requested:
                self.phase = "已停止"
            elif code != 0 or error:
                self.phase = "失败"
                self.error = error or f"抓取程序异常退出（{code}），请查看任务日志"
            else:
                self.phase = "完成"
            self.finished_at = time.monotonic()
            self.proc = None
            self.running = False
            summary = f"抓取{self.phase}：{self.done_count} 张，目录 {self.outdir}"
        log(summary)

    def stop(self):
        with self.lock:
            if not self.running or not self.proc or self.proc.poll() is not None:
                return {"ok": False, "message": "当前没有运行中的抓取任务"}
            if self.stop_requested:
                return {"ok": True}
            try:
                self.proc.terminate()
            except OSError as exc:
                return {"ok": False, "message": f"停止失败：{exc}"}
            self.stop_requested = True
            self.phase = "停止中"
            log("已请求停止抓取")
            return {"ok": True}

    def status(self) -> dict:
        with self.lock:
            end = self.finished_at or time.monotonic()
            return {
                "running": self.running, "phase": self.phase,
                "cur": self.cur, "total": self.total, "done": self.done_count,
                "keyword": self.keyword, "outdir": self.outdir,
                "elapsed": round(end - self.started_at, 1) if self.started_at else 0,
                "results": [] if self.running else self.results,
                "lines": list(self.lines)[-120:], "error": self.error,
            }


GIFJOB = GifJob()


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
            if path == "/favicon.ico":
                fp = os.path.join(WEB_DIR, "app.ico")
                if os.path.isfile(fp):
                    with open(fp, "rb") as f:
                        self._send(200, f.read(), "image/x-icon")
                    return
            if path == "/api/gif/defaults":
                self._json({"ok": True, "gif": CFG.get("gif", {})})
                return
            if path == "/api/gif/status":
                self._json({"ok": True, **GIFJOB.status()})
                return
            if path == "/api/gif/file":
                q = parse_qs(urlparse(self.path).query)
                fp = _gif_preview_file(GIFJOB.outdir, q.get("p", [""])[0])
                if fp:
                    ext = os.path.splitext(fp)[1].lower()
                    ctype = {".gif": "image/gif", ".png": "image/png",
                             ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}[ext]
                    with open(fp, "rb") as f:
                        self._send(200, f.read(), ctype)
                    return
                self._send(404, b"", "text/plain")
                return
            if path == "/api/gif/open":
                folder = GIFJOB.outdir
                if _inside_dir(GIF_OUT_ROOT, folder) and os.path.isdir(folder):
                    subprocess.Popen(["explorer", os.path.abspath(folder)])
                    self._json({"ok": True})
                else:
                    self._json({"ok": False, "message": "还没有抓取结果"})
                return
            if path == "/api/status":
                self._json(self.status_payload())
                return
            if path == "/api/stats/today":
                self._json({"ok": True, **_today_stats()})
                return
            if path == "/api/video/status":
                self._json({"ok": True, **VIDEOJOB.snapshot()})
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
            if path == "/api/appearance":
                choice = self._body().get("theme")
                if choice not in ("light", "dark"):
                    self._json({"ok": False, "message": "未知主题"})
                    return
                apply_theme = getattr(self.server, "set_theme", None)
                self._json({"ok": True, "console": bool(apply_theme and apply_theme(choice))})
                return
            if path in ("/api/danmaku/send", "/api/loop/start", "/api/repeat/start",
                        "/api/listen/start", "/api/listen/config"):
                target = _send_target()
                body = self._body()
                if "room_id" in body and (not target[0] or
                                          str(body["room_id"]).strip() != str(target[0])):
                    self._json({"ok": False, "message": "直播间已切换，请确认当前房间后重试"})
                    return
            if path == "/api/login/qr":
                with _session_lock:
                    d = BILI.qr_generate()
                self._json({"ok": True, "key": d["qrcode_key"], "url": d["url"],
                            "qr": make_qr_data_uri(d["url"])})
                return
            if path == "/api/login/poll":
                body = self._body()
                res = BILI.qr_poll(body.get("key", ""))
                if res.get("ok"):
                    log(f"登录成功：{res.get('uname') or ''}")
                self._json({"ok": True, **res})
                return
            if path == "/api/logout":
                BILI.set_cookie("")
                self._json({"ok": True})
                return
            if path == "/api/room/detect":
                url, short_id = detect_room_from_edge()
                real = BILI.room_init(short_id)
                info = room_info_cached(real, ttl=0)
                _set_room(real, short_id, info)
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
                _set_room(real, rid, info)
                log(f"手动设置直播间 {rid} → {real}")
                self._json({"ok": True, "short_id": rid, **info})
                return
            if path == "/api/room/history/clear":
                _commit_config(room_history=[])
                self._json({"ok": True})
                return
            if path == "/api/danmaku/send":
                res = send_with_cooldown(body.get("text", ""), expected=target,
                                         emoticon=(body.get("emoticon") or "").strip(),
                                         emo_content=(body.get("emo_content") or "").strip())
                self._json(res)
                return
            if path == "/api/presets":
                body = self._body()
                items = [str(x).strip() for x in (body.get("presets") or []) if str(x).strip()]
                _commit_config(presets=items)
                self._json({"ok": True, "presets": items})
                return
            if path == "/api/settings":
                body = self._body()
                with _cfg_lock:
                    changes = {}
                    for key in ("loop_interval", "auto_interval"):
                        if body.get(key) is not None:
                            value = float(body[key])
                            if not math.isfinite(value):
                                raise ValueError("间隔请填写有效数字")
                            changes[key] = max(5, value)
                    lc = body.get("listen_cfg")
                    if isinstance(lc, dict):
                        new_listen = dict(CFG["listen_cfg"])
                        for k in ("window", "threshold", "cooldown"):
                            if lc.get(k) is not None:
                                new_listen[k] = int(lc[k]) if k == "threshold" else float(lc[k])
                        changes["listen_cfg"] = new_listen
                    _commit_config(**changes)
                self._json({"ok": True})
                return
            if path == "/api/loop/start":
                items = [str(x).strip() for x in (body.get("items") or []) if str(x).strip()]
                if not items:
                    self._json({"ok": False, "message": "请至少选一条文案"})
                    return
                if not CFG.get("room_id"):
                    self._json({"ok": False, "message": "还没有识别直播间"})
                    return
                LOOP.start(float(body.get("interval", 15)), items, expected=target)
                log(f"轮播开始：{len(items)} 条，间隔 {LOOP.interval:.0f} 秒")
                self._json({"ok": True})
                return
            if path == "/api/loop/stop":
                LOOP.stop()
                log("轮播已停止")
                self._json({"ok": True})
                return
            if path == "/api/repeat/start":
                text = str(body.get("text", "")).strip()
                emoticon = str(body.get("emoticon", "")).strip()
                if not text and not emoticon:
                    self._json({"ok": False, "message": "内容不能为空"})
                    return
                if not CFG.get("room_id"):
                    self._json({"ok": False, "message": "还没有识别直播间"})
                    return
                emo_name = str(body.get("emo_name", "") or "").strip()
                REPEAT.start(text, float(body.get("interval", 10)), emoticon, emo_name, expected=target)
                shown = (emo_name or "表情") if emoticon else text
                log(f"自动发送开始：{shown}，间隔 {REPEAT.interval:.0f} 秒")
                self._json({"ok": True, "interval": REPEAT.interval})
                return
            if path == "/api/repeat/stop":
                REPEAT.stop()
                log("自动发送已停止")
                self._json({"ok": True})
                return
            if path == "/api/listen/start":
                if not CFG.get("room_id"):
                    self._json({"ok": False, "message": "还没有识别直播间"})
                    return
                texts = body.get("texts") or CFG.get("presets") or []
                w = float(body.get("window", 10) or 10)
                th = int(body.get("threshold", 15) or 15)
                cd = float(body.get("cooldown", 60) or 60)
                emo = str(body.get("emoticon", "") or "").strip()
                mode = str(body.get("mode", "echo") or "echo").strip()
                LISTENER.start(target[0], w, th, cd, texts, emo, mode, expected=target)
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
                    with open(os.path.join(WEB_DIR, "float_log.txt"), "w",
                              encoding="utf-8", errors="replace") as logf:
                        subprocess.Popen(
                            ["powershell", "-NoProfile", "-WindowStyle", "Hidden",
                             "-ExecutionPolicy", "Bypass", "-File", ps1],
                            stdout=logf, stderr=logf,
                            env=dict(os.environ, BILI_TOOLBOX_PORT=str(self.server.server_port)),
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                        )
                    log("悬浮窗已启动")
                    self._json({"ok": True})
                except Exception as e:
                    self._json({"ok": False, "message": f"启动失败：{e}"})
                return
            if path == "/api/listen/config":
                with _cfg_lock, LISTENER.lock:
                    if target != _send_target():
                        self._json({"ok": False, "message": "直播间或账号已变更，请重新确认"})
                        return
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
            if path == "/api/gif/defaults":
                body = self._body()
                with _cfg_lock:
                    options = _gif_options(body.get("gif"))
                    _commit_config(gif=options)
                log("表情包抓取的默认参数已保存")
                self._json({"ok": True, "gif": options})
                return
            if path == "/api/gif/start":
                self._json(GIFJOB.start(self._body()))
                return
            if path == "/api/gif/stop":
                self._json(GIFJOB.stop())
                return
            if path == "/api/listen/stop":
                LISTENER.stop()
                log("弹幕监听已停止")
                self._json({"ok": True})
                return
            if path == "/api/autofill/start":
                body = self._body()
                try:
                    AUTOFILL.start(_room_id(body.get("room_id")), float(body.get("interval", 10) or 10))
                except (TypeError, ValueError) as e:
                    self._json({"ok": False, "message": str(e)})
                    return
                self._json({"ok": True, **AUTOFILL.status()})
                return
            if path == "/api/autofill/all/start":
                body = self._body()
                try:
                    AUTOALL.start(float(body.get("interval", 10) or 10))
                except (TypeError, ValueError) as e:
                    self._json({"ok": False, "message": str(e)})
                    return
                self._json({"ok": True, **AUTOALL.status()})
                return
            if path == "/api/autofill/all/stop":
                AUTOALL.stop()
                self._json({"ok": True, **AUTOALL.status()})
                return
            if path == "/api/autofill/stop":
                AUTOFILL.stop()
                self._json({"ok": True, **AUTOFILL.status()})
                return
            if path == "/api/video/open":
                folder = os.path.join(BASE_DIR, "下载结果")
                os.makedirs(folder, exist_ok=True)
                subprocess.Popen(["explorer", os.path.abspath(folder)])
                self._json({"ok": True})
                return
            if path == "/api/video/start":
                body = self._body()
                raw = str(body.get("url") or "").strip()
                if not raw:
                    self._json({"ok": False, "message": "请输入视频链接或 BV 号"})
                    return
                try:
                    VIDEOJOB.start(raw)
                except ValueError as e:
                    self._json({"ok": False, "message": str(e)})
                    return
                self._json({"ok": True, **VIDEOJOB.snapshot()})
                return
            if path == "/api/video/stop":
                VIDEOJOB.stop()
                self._json({"ok": True, **VIDEOJOB.snapshot()})
                return
            self._send(404, b"not found", "text/plain")
        except (TypeError, ValueError) as e:
            self._json({"ok": False, "message": str(e)})
        except Exception as e:
            log(f"POST {path} 出错：{e}")
            self._json({"ok": False, "message": str(e)}, 500)

    # ---------- 状态 ----------
    def status_payload(self):
        info = _live_snapshot(int(CFG.get("room_id") or 0))
        return {
            "ok": True,
            "logged_in": bool(CFG.get("cookie")),
            "uname": CFG.get("uname", ""),
            "room_id": CFG.get("room_id", 0),
            "short_id": CFG.get("short_id", 0),
            "room_title": CFG.get("room_title", ""),
            "anchor": CFG.get("anchor", ""),
            "room_live": info.get("live"),
            "room_online": (info or {}).get("online", 0),
            "presets": CFG.get("presets", []),
            "loop_interval": CFG.get("loop_interval", 15),
            "auto_interval": CFG.get("auto_interval", 10),
            "listen_cfg": CFG.get("listen_cfg", {}),
            "loop_running": LOOP.running,
            "loop_count": LOOP.count,
            "repeat_running": REPEAT.running,
            "repeat_count": REPEAT.count,
            "limit": AUTO_SEND_LIMIT,
            "listen": LISTENER.status(),
            "autofill": AUTOFILL.status(),
            "autofill_all": AUTOALL.status(),
        }


def _port_file():
    key = hashlib.sha256(os.path.normcase(BASE_DIR).encode("utf-8")).hexdigest()[:16]
    return os.path.join(tempfile.gettempdir(), f"bili-toolbox-{key}.port")


def _remembered_port():
    try:
        with open(_port_file(), "r", encoding="ascii") as f:
            port = int(f.read(10))
        if 8765 <= port < 8785:
            return port
    except (ValueError, OSError):
        pass
    return 8765


def already_running(port: int) -> bool:
    # 仅检查工具箱自身的首页标识，无需查询房间、账号或使用代理。
    from http.client import HTTPConnection
    conn = HTTPConnection("127.0.0.1", port, timeout=.7)
    try:
        conn.request("GET", "/")
        response = conn.getresponse()
        return (response.status == 200 and
                response.getheader("Server", "").startswith("BiliDanmaku/") and
                APP_NAME.encode("utf-8") in response.read(2048))
    except Exception:
        return False
    finally:
        conn.close()


def _local_server():
    # 直接让 HTTPServer 绑定，避免探测空闲端口后到正式启动之间出现竞争。
    for port in range(8765, 8785):
        httpd = None
        try:
            httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler, bind_and_activate=False)
            httpd.allow_reuse_address = False
            if os.name == "nt":
                httpd.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            httpd.server_bind()
            httpd.server_activate()
            return httpd
        except OSError:
            if httpd is not None:
                httpd.server_close()
    raise RuntimeError("没有可用的本地端口（8765–8784）")


def main():
    import toolbox_console as console
    global _console_output
    browser = "--no-browser" not in sys.argv
    managed = browser and "--managed-console" in sys.argv
    window = console.configure(APP_NAME, os.path.join(WEB_DIR, "app.ico"), managed)
    _console_output = console.log_line
    for port in dict.fromkeys((_remembered_port(), 8765)):
        if already_running(port):
            url = f"http://127.0.0.1:{port}/"
            if browser:
                console.open_edge(url, None, APP_NAME)
            print("  " + APP_NAME + " 已在运行  " + url, flush=True)
            return

    httpd = _local_server()
    httpd.set_theme = console.set_theme
    httpd.daemon_threads = True
    port = httpd.server_port
    url = f"http://127.0.0.1:{port}/"
    try:
        with open(_port_file(), "w", encoding="ascii") as f:
            f.write(str(port))
    except OSError:
        pass
    try:
        console.banner(url, CFG.get("uname"), GIF_OUT_ROOT)
        threading.Thread(target=_auto_fill_scheduler, daemon=True).start()
        if browser:
            console.open_edge(url, window, APP_NAME)
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n   已退出。")
    finally:
        LOOP.stop()
        REPEAT.stop()
        AUTOALL.stop()
        AUTOFILL.stop()
        LISTENER.stop()
        GIFJOB.stop()
        VIDEOJOB.shutdown()
        httpd.server_close()
        try:
            if _remembered_port() == port:
                os.remove(_port_file())
        except OSError:
            pass


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        if "--managed-console" in sys.argv and sys.stdin.isatty():
            input("\n启动失败，按回车关闭…")
        sys.exit(1)

