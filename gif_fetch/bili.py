# -*- coding: utf-8 -*-
"""B 站 wbi 签名 + 新版评论接口（reply/wbi/main）"""
import json, time, hashlib, urllib.parse, urllib.request, functools

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
HDR = {
    "User-Agent": UA,
    "Referer": "https://www.bilibili.com/",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Origin": "https://www.bilibili.com",
}

MIXIN_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49,
    33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16, 24, 55, 40,
    61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11,
    36, 20, 34, 44, 52,
]


_COOKIE = {"v": ""}
_MIN_INTERVAL = {"v": 3.0}   # 全局最小请求间隔（秒）
_LAST = {"t": 0.0}
_COOLDOWN = {"n": 0, "every": 15, "sec": 60.0, "on": True}


def set_interval(sec):
    _MIN_INTERVAL["v"] = max(0.0, float(sec))


def set_cooldown(every=15, sec=60.0, on=True):
    """每 every 次请求后强制休息 sec 秒"""
    _COOLDOWN.update({"every": int(every), "sec": float(sec), "on": bool(on)})


def _throttle():
    """全局限速：任意两次请求间隔 >= _MIN_INTERVAL；每 N 次强制冷却"""
    dt = time.time() - _LAST["t"]
    need = _MIN_INTERVAL["v"] - dt
    if need > 0:
        time.sleep(need)
    if _COOLDOWN["on"]:
        _COOLDOWN["n"] += 1
        if _COOLDOWN["n"] % _COOLDOWN["every"] == 0:
            print("    [冷却] 已发 %d 次请求，休息 %ds"
                  % (_COOLDOWN["n"], int(_COOLDOWN["sec"])), flush=True)
            time.sleep(_COOLDOWN["sec"])
    _LAST["t"] = time.time()


def set_sessdata(sess):
    """设置登录态：SESSDATA 值（浏览器 cookie 里那一串）"""
    if not sess:
        return
    _COOKIE["v"] = "SESSDATA=" + sess.strip()


def init_cookie(force=False):
    """取 buvid3/buvid4 指纹，规避 412 风控"""
    if _COOKIE["v"] and not force:
        return _COOKIE["v"]
    try:
        d = _get_json_raw("https://api.bilibili.com/x/frontend/finger/spi")
        b3 = (d.get("data") or {}).get("b_3", "")
        b4 = (d.get("data") or {}).get("b_4", "")
        _COOKIE["v"] = "buvid3=%s; buvid4=%s" % (b3, b4)
    except Exception:
        _COOKIE["v"] = ""
    return _COOKIE["v"]


def _get_json_raw(url, headers=None):
    h = dict(headers or HDR)
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8"))


def _get_json(url, headers=None, retry=4):
    """默认不带 cookie（带 buvid 会被降级到只回 3 条）；仅在 412 时补指纹重试"""
    h = dict(headers or HDR)
    if _COOKIE["v"]:
        h["Cookie"] = _COOKIE["v"]
    last = None
    for i in range(retry):
        try:
            _throttle()
            req = urllib.request.Request(url, headers=h)
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (412, 429):
                time.sleep(2.0 * (i + 1))
                if i >= 1:
                    init_cookie(force=True)
                    if _COOKIE["v"]:
                        h["Cookie"] = _COOKIE["v"]
                continue
            time.sleep(1.0 * (i + 1))
        except Exception as e:
            last = e
            time.sleep(1.0 * (i + 1))
    raise last


def get_wbi_keys():
    d = _get_json("https://api.bilibili.com/x/web-interface/nav")
    wbi = d["data"]["wbi_img"]
    img = wbi["img_url"].rsplit("/", 1)[-1].split(".")[0]
    sub = wbi["sub_url"].rsplit("/", 1)[-1].split(".")[0]
    raw = img + sub
    return "".join(raw[i] for i in MIXIN_TAB)[:32]


def sign(params, mixin_key):
    params = dict(params)
    params["wts"] = int(time.time())
    items = sorted(params.items())
    query = urllib.parse.urlencode(
        [(k, str(v)) for k, v in items if v is not None and str(v) != ""]
    )
    params["w_rid"] = hashlib.md5((query + mixin_key).encode()).hexdigest()
    return params


def signed_get(base, params, mixin_key=None):
    mk = mixin_key or get_wbi_keys()
    p = sign(params, mk)
    url = base + "?" + urllib.parse.urlencode(p)
    return _get_json(url), mk


def comments_main(aid, offset="", mode=3, mixin_key=None):
    """新版评论：返回 (replies列表, next_offset, is_end, total)"""
    base = "https://api.bilibili.com/x/v2/reply/wbi/main"
    params = {
        "oid": aid,
        "type": 1,
        "mode": mode,
        "pagination_str": json.dumps({"offset": offset}, separators=(",", ":")),
        "plat": 1,
        "web_location": 1315875,
    }
    d, mk = signed_get(base, params, mixin_key)
    if d.get("code") != 0:
        return [], "", True, 0, mk, d
    data = d["data"]
    rs = data.get("replies") or []
    cur = data.get("cursor") or {}
    nxt = ""
    ps = cur.get("pagination_reply") or {}
    nxt = ps.get("next_offset", "")
    is_end = cur.get("is_end", True)
    total = cur.get("all_count", 0)
    return rs, nxt, is_end, total, mk, d


if __name__ == "__main__":
    import sys
    aid = sys.argv[1] if len(sys.argv) > 1 else "117727217981512"
    rs, nxt, is_end, total, mk, raw = comments_main(aid)
    print("mixin:", mk, "| total:", total, "| 本页:", len(rs), "| is_end:", is_end)
    print("next_offset:", nxt[:60])
    pic_n = 0
    for r in rs:
        pic = r["content"].get("pictures") or []
        if pic:
            pic_n += 1
            print("  有图:", [p.get("img_src") for p in pic])
    print("本页带图评论:", pic_n)
    if rs:
        print("content字段:", list(rs[0]["content"].keys()))
