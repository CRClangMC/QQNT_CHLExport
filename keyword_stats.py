#!/usr/bin/env python3
"""统计某个字符/关键词在私聊 JSON（c2c）里出现了多少「收」、多少「发」，并计算占比。

用法:
    python keyword_stats.py 表情
    python keyword_stats.py "哈哈" --top 20
    python keyword_stats.py "表情" --dir "export_2663296098\\c2c"
    python keyword_stats.py --file "某会话.json" 表情        # 只统计单个 JSON

不传关键词时会提示输入。默认范围: 脚本所在目录下所有 export_*\\c2c\\*.json；导出目录不在项目目录内时用 --dir 指定。
把 JSON 拖到同目录的「统计关键词.bat」上也可以在单个文件里统计。
"""
import argparse
import glob
import json
import os
import sys
from collections import defaultdict


def message_text(msg):
    """把一条消息的 contents 里所有字符串拼成一段文本（含类型标签，如 [表情]）。"""
    parts = []
    contents = msg.get("contents")
    if isinstance(contents, str):
        return contents
    for item in contents or []:
        if isinstance(item, str):
            parts.append(item)
        elif isinstance(item, list):
            parts.extend(str(x) for x in item if x is not None)
    return "\n".join(parts)


def collect_json_files(script_dir, target_dir):
    if target_dir:
        return sorted(glob.glob(os.path.join(target_dir, "*.json")))
    files = []
    for export_dir in sorted(glob.glob(os.path.join(script_dir, "export_*"))):
        c2c_dir = os.path.join(export_dir, "c2c")
        files.extend(glob.glob(os.path.join(c2c_dir, "*.json")))
    if files:
        return sorted(files)
    return sorted(glob.glob(os.path.join(script_dir, "*.json")))


def pct(part, total):
    return f"{part / total * 100:.2f}%" if total else "0.00%"


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    parser = argparse.ArgumentParser(description="统计关键词在私聊 JSON 中的收/发条数与占比")
    parser.add_argument("keyword", nargs="?", help="要统计的字符或字符串；不填会提示输入")
    parser.add_argument("--dir", help="只统计这个目录下的 *.json（默认：所有 export_*\\c2c）")
    parser.add_argument("-f", "--file", help="只统计这一个 JSON 文件（可直接把文件拖到 bat 上）")
    parser.add_argument("--top", type=int, default=None,
                        help="按命中条数列出前 N 个会话（目录模式默认 15，单文件模式默认 0；0 不列）")
    parser.add_argument("-i", "--ignore-case", action="store_true", help="忽略大小写")
    args = parser.parse_args()
    if args.top is None:
        args.top = 0 if args.file else 15

    keyword = args.keyword if args.keyword is not None else input("请输入要统计的字符/关键词: ")
    if keyword == "":
        print("关键词不能为空")
        return 1
    needle = keyword.lower() if args.ignore_case else keyword

    script_dir = os.path.dirname(os.path.abspath(__file__))
    if args.file:
        if not os.path.isfile(args.file):
            print(f"文件不存在: {args.file}")
            return 1
        files = [args.file]
    else:
        files = collect_json_files(script_dir, args.dir)
    if not files:
        print(f"没找到私聊 JSON 文件（在 {args.dir or script_dir} 下）")
        return 1

    total_all = defaultdict(int)          # 全部消息条数：收/发/未知
    hit_msgs = defaultdict(int)           # 命中消息条数：收/发/未知
    occ = defaultdict(int)                # 命中出现次数：收/发/未知
    per_file = []
    bad = 0

    for path in files:
        try:
            with open(path, encoding="utf-8") as fh:
                msgs = json.load(fh)
        except Exception as e:  # noqa: BLE001
            bad += 1
            print(f"[跳过] {os.path.basename(path)}: {e}")
            continue
        if not isinstance(msgs, list):
            continue

        f_hit = defaultdict(int)
        for m in msgs:
            d = m.get("direction") or "未知"
            total_all[d] += 1
            text = message_text(m)
            c = (text.lower().count(needle) if args.ignore_case else text.count(needle))
            if c:
                hit_msgs[d] += 1
                occ[d] += c
                f_hit[d] += 1
        if f_hit:
            per_file.append((sum(f_hit.values()), sum(f_hit.values()), os.path.basename(path), dict(f_hit)))

    total_msgs = sum(total_all.values())
    hit_total = sum(hit_msgs.values())
    occ_total = sum(occ.values())

    print(f"搜索词: {keyword!r}")
    if args.file:
        print(f"文件: {os.path.basename(args.file)}（{total_msgs} 条消息）")
    else:
        print(f"范围: {len(files) - bad} 个私聊 JSON 文件（{total_msgs} 条消息）")
    print()
    if not hit_total:
        print("没有命中。")
        return 0
    print(f"命中消息: {hit_total} 条（共出现 {occ_total} 次）")
    for d in ("收", "发", "未知"):
        if total_all.get(d, 0) == 0 and hit_msgs.get(d, 0) == 0:
            continue
        h = hit_msgs.get(d, 0)
        print(f"  {d}: {h} 条  占比 {pct(h, hit_total)}   （出现 {occ.get(d, 0)} 次）")
    print()
    print("占各方向全部消息的比例:")
    for d in ("收", "发"):
        t = total_all.get(d, 0)
        if t:
            print(f"  {d}: {hit_msgs.get(d, 0)} / {t} = {pct(hit_msgs.get(d, 0), t)}")
    if args.top:
        print()
        print(f"命中条数 Top {args.top} 的会话:")
        for _, _, name, fh in sorted(per_file, reverse=True)[: args.top]:
            parts = "  ".join(f"{k} {fh.get(k, 0)}" for k in ("收", "发") if fh.get(k))
            print(f"  {name}: 共 {sum(fh.values())} 条  ({parts})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
