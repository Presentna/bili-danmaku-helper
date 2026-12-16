# -*- coding: utf-8 -*-
"""
B 站评论区 GIF 抓取器
--------------------------------------------------
按关键词（主题/人物/游戏名）搜视频 -> 翻热评 -> 抽评论区里用户发的 GIF
-> 按 MD5 去重 -> 下载 -> 生成 manifest + 缩略图总览

用法示例:
  python bili_gif.py "樊薰儿,梵醺儿" --target 100
  python bili_gif.py --bvid BV1xxx,BV1yyy --target 50
  python bili_gif.py "猫meme" --target 30 --pages 2 --dry

关键防风控参数（实测）:
  同视频内间隔 3 秒、换视频间隔 12 秒、每 15 次请求歇 60 秒
"""
import argparse, csv, hashlib, json, os, re, sys, time
import urllib.parse, urllib.request
import tempfile

import bili
from bili import comments_main, get_wbi_keys, _get_json

UA = bili.HDR["User-Agent"]
MEME_HINT = ("表情包", "表情", "动图", "gif", "梗图", "弔图", "图楼", "自取",
             "meme", "截图", "壁纸", "头像", "素材", "手书", "二创")


class FetchError(RuntimeError):
    """整个阶段都失败，不能把异常当作没有匹配结果。"""


# ---------------------------------------------------------------- 搜索
def search_videos(kw, pages=2, order="totalrank"):
    out, seen = [], set()
    valid_pages = 0
    for pg in range(1, pages + 1):
        u = ("https://api.bilibili.com/x/web-interface/search/type?"
             + urllib.parse.urlencode({"search_type": "video", "keyword": kw,
                                       "page": pg, "order": order}))
        try:
            d = _get_json(u)
        except Exception as exc:
            print("   ! 搜索第 %d 页失败（%s）" % (pg, type(exc).__name__))
            continue
        if d.get("code") != 0 or not isinstance(d.get("data"), dict):
            print("   ! 搜索第 %d 页失败（返回码 %s）" % (pg, d.get("code")))
            continue
        valid_pages += 1
        for it in d["data"].get("result") or []:
            if it.get("type") != "video":
                continue
            bv = it.get("bvid")
            if not bv or bv in seen:
                continue
            seen.add(bv)
            out.append({
                "aid": it.get("aid"), "bvid": bv,
                "title": re.sub(r"<[^>]+>", "", it.get("title", "")).strip(),
                "author": it.get("author"),
                "play": it.get("play") or 0,
                "reply": it.get("review") or 0,
                "pubdate": it.get("pubdate"),
            })
    if not valid_pages:
        raise FetchError("搜索请求全部失败")
    return out


def videos_by_bvid(bvids):
    out = []
    for bv in bvids:
        try:
            d = _get_json("https://api.bilibili.com/x/web-interface/view?bvid=" + bv)
        except Exception:
            print("   ! 取不到 %s" % bv)
            continue
        if d.get("code") != 0:
            print("   ! 取不到 %s (%s)" % (bv, d.get("message")))
            continue
        dt = d["data"]
        out.append({"aid": dt["aid"], "bvid": bv, "title": dt["title"],
                    "author": dt["owner"]["name"], "play": dt["stat"]["view"],
                    "reply": dt["stat"]["reply"], "pubdate": dt["pubdate"]})
    if bvids and not out:
        raise FetchError("无法读取指定的视频")
    return out


def rank_videos(vids, min_reply=15):
    """优先表情包/动图类，其次评论多的"""
    def key(v):
        t = (v["title"] or "").lower()
        return (1 if any(k in t for k in MEME_HINT) else 0,
                v["reply"] or 0, v["play"] or 0)
    return sorted([v for v in vids if (v["reply"] or 0) >= min_reply],
                  key=key, reverse=True)


# ---------------------------------------------------------------- 抓图
def crawl(videos, target=100, pages=3, min_like=0, gap=12.0,
          up_filter=None, verbose=True, batch=0, rest=200.0):
    """翻评论收 GIF，凑够 target 条唯一链接就停"""
    if up_filter:
        videos = [v for v in videos if up_filter in (v["author"] or "")]
    if not videos:
        return [], 0
    try:
        mk = get_wbi_keys()
    except Exception as exc:
        raise FetchError("无法初始化评论请求，请检查网络后重试") from exc
    recs, seen_url = [], set()
    used_videos = 0
    valid_pages = 0

    for vi, v in enumerate(videos, 1):
        if len(recs) >= target:
            break
        off, pg, vg, total, backoff = "", 0, 0, 0, 0
        while pg < pages and len(recs) < target:
            try:
                rs, off, end, tot, mk, raw = comments_main(v["aid"], off, 3, mk)
            except Exception as e:
                if verbose:
                    print("    ! %s 请求失败（%s）" % (v["bvid"], type(e).__name__))
                break
            if raw.get("code") != 0:
                if verbose:
                    print("    ! %s 评论请求失败（返回码 %s）" % (v["bvid"], raw.get("code")))
                break
            if pg == 0:
                total = tot
            # 风控降级：大评论区却只回 3 条且 is_end
            if pg == 0 and len(rs) <= 3 and end and total > 50:
                backoff += 1
                if backoff <= 2:
                    if verbose:
                        print("    [限流] 休息 90s 后重试 %s" % v["bvid"], flush=True)
                    time.sleep(90)
                    continue
                if verbose:
                    print("    [限流] 跳过 %s" % v["bvid"])
                break
            valid_pages += 1
            if not rs:
                break
            pg += 1
            for r in rs:
                for rr in [r] + list(r.get("replies") or []):
                    if (rr.get("like") or 0) < min_like:
                        continue
                    for p in (rr["content"].get("pictures") or []):
                        src = p.get("img_src", "")
                        if not src.lower().split("?")[0].endswith(".gif"):
                            continue
                        if src in seen_url:
                            continue
                        seen_url.add(src)
                        recs.append({
                            "url": src, "video_title": v["title"],
                            "bvid": v["bvid"], "video_author": v["author"],
                            "commenter": (rr.get("member") or {}).get("uname", ""),
                            "like": rr.get("like", 0),
                            "ctime": rr.get("ctime", 0),
                            "comment": rr["content"].get("message", "")[:200],
                        })
                        vg += 1
                        if len(recs) >= target:
                            break
                    if len(recs) >= target:
                        break
                if len(recs) >= target:
                    break
            if end or not off or pg >= pages or len(recs) >= target:
                break
            time.sleep(3)
        used_videos += 1
        if verbose:
            print("  [%2d/%2d] %-30s 评论%6d 翻%2d页 +%2d 张 | 累计 %d/%d"
                  % (vi, len(videos), (v["title"] or "")[:28], total, pg, vg,
                     len(recs), target), flush=True)
        if len(recs) >= target or vi == len(videos):
            break
        # 分批长休：连续请求密度太高会被降级
        if batch and used_videos % batch == 0:
            if verbose:
                print("    [分批休息] 已扫 %d 个视频，休息 %ds"
                      % (used_videos, int(rest)), flush=True)
            time.sleep(rest)
        time.sleep(gap)      # 换视频必须歇久，这是防风控的关键
    if used_videos and not valid_pages:
        raise FetchError("所有视频的评论均读取失败，请查看上方日志")
    return recs, used_videos


# ---------------------------------------------------------------- 下载
def _write_manifest(outdir, saved):
    """每次替换完整清单，手动停止后仍能展示已写入的图片。"""
    tmp = None
    try:
        with tempfile.NamedTemporaryFile("w", dir=outdir, encoding="utf-8", delete=False) as f:
            tmp = f.name
            json.dump(saved, f, ensure_ascii=False, indent=2)
        os.replace(tmp, os.path.join(outdir, "manifest.json"))
    finally:
        if tmp and os.path.isfile(tmp):
            os.unlink(tmp)


def download(recs, outdir, target=100, delay=0.4):
    gifdir = os.path.join(outdir, "gifs")
    os.makedirs(gifdir, exist_ok=True)
    seen_md5, saved = set(), []
    failed = 0
    for r in recs:
        if len(saved) >= target:
            break
        try:
            req = urllib.request.Request(r["url"], headers={
                "User-Agent": UA, "Referer": "https://www.bilibili.com/"})
            with urllib.request.urlopen(req, timeout=40) as resp:
                data = resp.read()
        except Exception:
            failed += 1
            continue
        if len(data) < 2048 or data[:3] != b"GIF":
            failed += 1
            continue
        md5 = hashlib.md5(data).hexdigest()
        if md5 in seen_md5:
            continue
        seen_md5.add(md5)
        name = "%03d_%s_赞%d.gif" % (len(saved) + 1, r["bvid"], r["like"])
        with open(os.path.join(gifdir, name), "wb") as f:
            f.write(data)
        r2 = dict(r)
        r2.update({"file": "gifs/" + name, "bytes": len(data), "md5": md5})
        saved.append(r2)
        _write_manifest(outdir, saved)
        time.sleep(delay)
    if failed and not saved:
        raise FetchError("全部 %d 个链接下载失败或未返回有效的 GIF" % failed)
    if failed:
        print("   ! %d 个链接下载失败或内容无效，已保留其他图片" % failed)
    return saved


# ---------------------------------------------------------------- 总览
def make_sheet(outdir, saved, cols=8, cell=170):
    try:
        from PIL import Image, ImageDraw
    except Exception:
        return None
    files = [os.path.join(outdir, r["file"]) for r in saved]
    files = [f for f in files if os.path.exists(f)]
    if not files:
        return None
    rows = (len(files) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * cell, rows * (cell + 16)), (248, 248, 248))
    d = ImageDraw.Draw(sheet)
    for i, f in enumerate(files):
        try:
            im = Image.open(f).convert("RGB")
        except Exception:
            continue
        im.thumbnail((cell - 8, cell - 8))
        x = (i % cols) * cell + (cell - im.width) // 2
        y = (i // cols) * (cell + 16) + (cell - im.height) // 2
        sheet.paste(im, (x, y))
        d.text(((i % cols) * cell + 5, (i // cols) * (cell + 16) + cell - 2),
               os.path.basename(f)[:16], fill=(70, 70, 70))
    p = os.path.join(outdir, "缩略图总览.png")
    sheet.save(p)
    return p


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="B 站评论区 GIF 抓取器")
    ap.add_argument("keyword", nargs="?", default="", help="关键词，逗号分隔多个")
    ap.add_argument("--target", type=int, default=100, help="目标张数（默认100）")
    ap.add_argument("--pages", type=int, default=3, help="每个视频翻几页热评")
    ap.add_argument("--max-videos", type=int, default=30, help="最多扫多少个视频")
    ap.add_argument("--search-pages", type=int, default=2)
    ap.add_argument("--order", default="totalrank")
    ap.add_argument("--bvid", default=None, help="直接指定视频，逗号分隔")
    ap.add_argument("--up", default=None, help="只取该 UP 主名下视频")
    ap.add_argument("--min-like", type=int, default=0, help="评论点赞下限")
    ap.add_argument("--out", default=None)
    ap.add_argument("--interval", type=float, default=3.0, help="同视频请求间隔秒")
    ap.add_argument("--gap", type=float, default=12.0, help="换视频间隔秒")
    ap.add_argument("--sessdata", default=None)
    ap.add_argument("--sessdata-file", default=None)
    ap.add_argument("--batch", type=int, default=0, help="每扫 N 个视频长休一次（0=关闭）")
    ap.add_argument("--rest", type=float, default=200.0, help="长休秒数")
    ap.add_argument("--dry", action="store_true", help="只统计不下载")
    a = ap.parse_args()

    sess = a.sessdata
    if not sess:
        # 优先级：--sessdata > --sessdata-file > 环境变量 > 脚本同目录 sessdata.txt
        cand = a.sessdata_file or os.environ.get("BILI_SESSDATA_FILE") or \
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "sessdata.txt")
        if os.environ.get("BILI_SESSDATA"):
            sess = os.environ["BILI_SESSDATA"].strip()
        elif os.path.exists(cand):
            sess = open(cand, encoding="utf-8").read().strip()
    if sess:
        bili.set_sessdata(sess)
    bili.set_interval(a.interval)

    t0 = time.time()
    kws = [k.strip() for k in re.split(r"[,，]", a.keyword) if k.strip()]
    allv = []
    if a.bvid:
        allv = videos_by_bvid([x.strip() for x in a.bvid.split(",") if x.strip()])
        print("① 指定视频 %d 个" % len(allv))
    else:
        if not kws:
            ap.error("需要关键词或 --bvid")
        seen = set()
        searched = 0
        for kw in kws:
            print("① 搜索「%s」..." % kw)
            try:
                videos = search_videos(kw, a.search_pages, a.order)
            except FetchError as exc:
                print("   ! %s，跳过当前关键词" % exc)
                continue
            searched += 1
            for v in videos:
                if v["bvid"] not in seen:
                    seen.add(v["bvid"])
                    allv.append(v)
        if not searched:
            raise FetchError("所有关键词搜索失败，请检查网络或稍后重试")
        print("   合计 %d 个视频" % len(allv))

    vids = rank_videos(allv)[:a.max_videos]
    print("   筛选后取前 %d 个（按「表情包类优先 + 评论数」排序）" % len(vids))
    if not vids:
        print("   没有可用视频，换个关键词")
        return

    outdir = a.out or os.path.join("输出", re.sub(r'[\\/:*?"<>|]', "_", kws[0] if kws else "抓取"))
    print("\n② 翻热评找 GIF（目标 %d 张）" % a.target)
    recs, used = crawl(vids, a.target, a.pages, a.min_like, a.gap, a.up,
                       batch=a.batch, rest=a.rest)

    print("\n   共 %d 条唯一 GIF 链接（扫了 %d 个视频）" % (len(recs), used))
    if not recs:
        print("   没找到，试试换关键词、调大 --pages 或降低 --min-like")
        return
    if a.dry:
        for r in recs[:15]:
            print("   ", r["url"], "| 赞", r["like"], "|", r["video_title"][:18])
        return

    print("\n③ 下载去重（目标 %d 张）" % a.target)
    saved = download(recs, outdir, a.target)

    os.makedirs(outdir, exist_ok=True)
    _write_manifest(outdir, saved)
    with open(os.path.join(outdir, "manifest.csv"), "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["file", "bytes", "like", "commenter",
                                          "comment", "video_title", "bvid",
                                          "video_author", "url", "md5"])
        w.writeheader()
        for r in saved:
            w.writerow({k: r.get(k, "") for k in w.fieldnames})

    sheet = make_sheet(outdir, saved)
    mb = sum(r["bytes"] for r in saved) / 1048576
    print("\n完成：%d 张（%.1f MB），耗时 %.1f 分钟" %
          (len(saved), mb, (time.time() - t0) / 60))
    print("目录：%s" % os.path.abspath(outdir))
    if sheet:
        print("总览：%s" % os.path.basename(sheet))
    print("点赞最高 5 张：")
    for r in sorted(saved, key=lambda x: -x["like"])[:5]:
        print("   %-30s 赞%-5d %s" % (r["file"], r["like"],
                                      r["comment"][:24].replace("\n", " ")))


if __name__ == "__main__":
    try:
        main()
    except FetchError as exc:
        sys.exit("抓取失败：" + str(exc))
