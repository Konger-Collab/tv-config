#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按速度、延迟、有效站点数给 FongMi 多仓自动排序，生成 config/multi-ranked.json。

用法：python rank_multi.py
依赖：Python 3.8+ 与 curl（Windows 10 1803+ 自带）
"""

import argparse
import concurrent.futures
import json
import os
import subprocess
import sys
import tempfile

UPSTREAM = "https://ghproxy.net/https://raw.githubusercontent.com/WLXDWSS/FongMi-Dict/main/config/multi.json"
UPSTREAM_CANDIDATES = [
    UPSTREAM,
    "https://gh-proxy.com/https://raw.githubusercontent.com/WLXDWSS/FongMi-Dict/main/config/multi.json",
    "https://fastly.jsdelivr.net/gh/WLXDWSS/FongMi-Dict@main/config/multi.json",
    "https://cdn.jsdelivr.net/gh/WLXDWSS/FongMi-Dict@main/config/multi.json",
    "https://raw.githubusercontent.com/WLXDWSS/FongMi-Dict/main/config/multi.json",
]
UA = "okhttp/3.12.13"


def fetch_json(url, timeout=25):
    fd, tmp = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    try:
        cmd = ["curl", "-sSL", "-m", str(timeout), "--compressed", "-A", UA, "-o", tmp, url]
        subprocess.run(cmd, capture_output=True, timeout=timeout + 5, check=True)
        with open(tmp, "r", encoding="utf-8", errors="ignore") as f:
            return json.load(f)
    except Exception as e:
        print("拉取上游配置失败：%s" % e, file=sys.stderr)
        return None
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def probe(item, timeout=20):
    url = item["url"]
    fd, tmp = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    try:
        cmd = [
            "curl", "-sSL", "-m", str(timeout), "--compressed", "-A", UA,
            "-o", tmp, "-w", "%{http_code} %{time_starttransfer} %{time_total} %{speed_download}", url,
        ]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 5)
        parts = p.stdout.strip().split()
        if len(parts) != 4:
            return None
        code, ttfb, total, speed = int(parts[0]), float(parts[1]), float(parts[2]), float(parts[3])
        size = os.path.getsize(tmp)
        sites = 0
        if code == 200 and size > 0:
            try:
                with open(tmp, "r", encoding="utf-8", errors="ignore") as f:
                    data = json.load(f)
                if isinstance(data, dict) and isinstance(data.get("sites"), list):
                    sites = len(data["sites"])
            except Exception:
                pass
        return {"name": item["name"], "url": url, "code": code, "ttfb": ttfb,
                "total": total, "speed": speed, "sites": sites, "bytes": size}
    except Exception:
        return None
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def rank(results):
    valid = [r for r in results if r and r["code"] == 200 and r["sites"] > 0]
    if not valid:
        return []
    max_speed = max(r["speed"] for r in valid) or 1.0
    min_ttfb = min(r["ttfb"] for r in valid)
    max_ttfb = max(r["ttfb"] for r in valid)
    max_sites = max(r["sites"] for r in valid) or 1
    for r in valid:
        s_speed = r["speed"] / max_speed * 100.0
        s_latency = 100.0 if max_ttfb <= min_ttfb else (max_ttfb - r["ttfb"]) / (max_ttfb - min_ttfb) * 100.0
        s_sites = r["sites"] / max_sites * 100.0
        r["score"] = round(0.5 * s_speed + 0.3 * s_latency + 0.2 * s_sites, 1)
    valid.sort(key=lambda x: (-x["score"], x["ttfb"]))
    return valid


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--upstream", default=UPSTREAM)
    ap.add_argument("--out-dir", default=".")
    ap.add_argument("--timeout", type=int, default=20)
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args()

    cfg = fetch_json(args.upstream)
    candidates = [args.upstream] if args.upstream != UPSTREAM else UPSTREAM_CANDIDATES
    for u in candidates:
        if isinstance(cfg, dict) and isinstance(cfg.get("urls"), list) and cfg["urls"]:
            break
        if u == args.upstream:
            continue
        print("切换上游镜像：%s" % u)
        cfg = fetch_json(u, timeout=12)
    if not isinstance(cfg, dict) or not isinstance(cfg.get("urls"), list) or not cfg["urls"]:
        print("上游 multi.json 无 urls 列表（所有镜像均不可用）", file=sys.stderr)
        sys.exit(1)

    items = cfg["urls"]
    print("待测线路：%d 条" % len(items))
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
        results = list(ex.map(lambda it: probe(it, args.timeout), items))

    ordered = rank(results)
    if not ordered:
        print("无可用线路，保留原配置不动", file=sys.stderr)
        sys.exit(2)

    out_cfg = os.path.join(args.out_dir, "config")
    out_doc = os.path.join(args.out_dir, "docs")
    os.makedirs(out_cfg, exist_ok=True)
    os.makedirs(out_doc, exist_ok=True)

    with open(os.path.join(out_cfg, "multi-ranked.json"), "w", encoding="utf-8") as f:
        json.dump({"urls": [{"name": r["name"], "url": r["url"]} for r in ordered]},
                  f, ensure_ascii=False, indent=2)

    lines = ["# 多仓测速排序报告", "",
             "评分权重：下载速率 50% + 首字节延迟 30% + 有效站点数 20%", "",
             "| 排名 | 仓名 | 得分 | 首字节延迟 | 速率 | 站点数 |",
             "|---|---|---|---|---|---|"]
    for i, r in enumerate(ordered, 1):
        lines.append("| %d | %s | %.1f | %.2fs | %.1f KB/s | %d |" % (
            i, r["name"], r["score"], r["ttfb"], r["speed"] / 1024, r["sites"]))
    with open(os.path.join(out_doc, "ranked-report.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    print("已生成 config/multi-ranked.json，可用 %d / %d 条" % (len(ordered), len(items)))
    for i, r in enumerate(ordered[:8], 1):
        print("  %2d. %-22s 得分 %5.1f  延迟 %.2fs  %.1f KB/s  %d 站点" % (
            i, r["name"], r["score"], r["ttfb"], r["speed"] / 1024, r["sites"]))


if __name__ == "__main__":
    main()
