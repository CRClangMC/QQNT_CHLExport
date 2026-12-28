#!/usr/bin/env python3
"""把导出的聊天 JSON（c2c / group，含旧库 legacy 导出）转成 TXT 阅读版。

支持 3 种阅读版格式（--style，可多选，逗号分隔，或 all）：
    simple    非常简约：一行一条（完整时间 + [收]/[发] + 内容）
    standard  标准：按日期分节 + 类型标签（默认）
    fancy     华丽：方框标题 + 日期+星期 + 图标 + 分类统计
输出文件名：<同名>.<style>.txt（如 1445356019.fancy.txt）

用法：
    python json_to_txt.py "某会话.json"
    python json_to_txt.py "某会话.json" --style fancy
    python json_to_txt.py "某会话.json" --style all
    python json_to_txt.py --dir "export_xxx\\c2c" -o 阅读版 --style simple,fancy
    python json_to_txt.py --dir "export_xxx\\group" --me 2663296098
"""
import argparse
import datetime
import json
import os
import sys
from collections import Counter

STYLES = ("simple", "standard", "fancy")
WEEK = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
ICONS = {
    "[文本]": "💬", "[图片]": "🖼️", "[语音]": "🎤", "[视频]": "🎬", "[文件]": "📄",
    "[提示]": "ℹ️", "[通话]": "📞", "[动态消息]": "📰", "[表情]": "😀", "[红包]": "🧧",
}


def is_group(msgs):
    return any(("sender" in m or "sender_qq" in m) for m in msgs if isinstance(m, dict))


def is_dead_media_url(text):
    """图片等条目在缓存未命中时只剩一条 http 链接（multimedia.nt.qq.com.cn/download?...），读不出内容，阅读版里丢掉。"""
    return text.strip().startswith(("http://", "https://"))


def pairs(contents):
    """contents -> [(kind, text), ...]"""
    if isinstance(contents, str):
        return [("", contents)]
    out = []
    for item in contents or []:
        if isinstance(item, str):
            out.append(("", item))
        elif isinstance(item, list):
            if len(item) >= 2 and item[0]:
                kind = str(item[0])
                value = "" if item[1] is None else str(item[1])
                if "文本" not in kind and is_dead_media_url(value):
                    value = ""
                out.append((kind, value))
            else:
                out.append(("", " ".join(str(x) for x in item if x is not None)))
    return out


def content_text(contents):
    return "\n".join((f"{k} {v}".strip() if k else v) for k, v in pairs(contents))


def fmt_hm(t):
    t = str(t or "")
    if " " in t:
        d, hm = t.split(" ", 1)
        return d, hm[:8]
    return "", t


def dir_of(m, me=None, group=False):
    d = m.get("direction") or ""
    if d not in ("收", "发") and me and group and m.get("sender_qq"):
        d = "发" if str(m.get("sender_qq")) == str(me) else "收"
    return d if d in ("收", "发") else ""


def sender_of(m):
    who = str(m.get("sender") or "")
    if m.get("sender_qq"):
        who += f"({m.get('sender_qq')})"
    return who


def render_simple(msgs, src, me, group):
    lines = [f"{os.path.splitext(os.path.basename(src))[0]}  ·  {len(msgs)} 条"]
    for m in msgs:
        if not isinstance(m, dict):
            continue
        t = str(m.get("time") or "")
        d = dir_of(m, me, group)
        parts = [t]
        if d:
            parts.append(f"[{d}]")
        if group:
            w = sender_of(m)
            if w:
                parts.append(w)
        body = []
        for k, v in pairs(m.get("contents")):
            if k in ("[文本]", ""):
                body.append(v)
            else:
                body.append(f"{k} {v}".strip())
        parts.append("\n".join(body))
        lines.append("  ".join(parts))
    return "\n".join(lines) + "\n"


def render_standard(msgs, src, me, group):
    lines = ["=" * 72,
             f"会话: {os.path.splitext(os.path.basename(src))[0]}",
             f"来源: {src}",
             f"条数: {len(msgs)}"]
    if msgs:
        lines.append(f"时间: {msgs[0].get('time', '?')} ~ {msgs[-1].get('time', '?')}")
    lines += ["=" * 72, ""]

    dirc = Counter()
    last_date = None
    for m in msgs:
        if not isinstance(m, dict):
            continue
        date, hm = fmt_hm(m.get("time", ""))
        if date != last_date:
            lines.append("")
            lines.append(f"──────── {date or '未知日期'} ────────")
            last_date = date
        d = dir_of(m, me, group)
        if d:
            dirc[d] += 1
        prefix = [hm] if hm else []
        if d:
            prefix.append(f"[{d}]")
        if group:
            w = sender_of(m)
            if w:
                prefix.append(w)
        text = content_text(m.get("contents"))
        body = "\n".join(f"{'':8}{ln}" if i else ln for i, ln in enumerate(text.split("\n")))
        lines.append(("  ".join(prefix) + "  " + body).rstrip())

    lines += ["", "-" * 72]
    has_dir = any(isinstance(m, dict) and "direction" in m for m in msgs)
    if dirc:
        lines.append(f"统计: 收 {dirc.get('收', 0)} 条 / 发 {dirc.get('发', 0)} 条")
    elif group:
        lines.append("统计: 群聊消息按 sender 显示（该 JSON 没有收/发方向）")
    elif has_dir:
        lines.append("统计: 方向字段全为「未知」（旧库 c2c 表没有收/发列）")
    else:
        lines.append("统计: 该 JSON 无 direction 字段")
    return "\n".join(lines) + "\n"


def weekday(date):
    try:
        return WEEK[datetime.datetime.strptime(date, "%Y-%m-%d").weekday()]
    except Exception:
        return ""


def render_fancy(msgs, src, me, group):
    name = os.path.splitext(os.path.basename(src))[0]
    t0 = msgs[0].get("time", "?") if msgs else "?"
    t1 = msgs[-1].get("time", "?") if msgs else "?"
    bar = "═" * 60
    lines = [f"╔{bar}╗",
             f"   💬  {name}",
             f"   📅  {t0}  →  {t1}",
             f"   📊  共 {len(msgs)} 条消息",
             f"╚{bar}╝"]

    dirc = Counter()
    kinds = Counter()
    last_date = None
    for m in msgs:
        if not isinstance(m, dict):
            continue
        date, hm = fmt_hm(m.get("time", ""))
        if date != last_date:
            wd = weekday(date)
            lines.append("")
            lines.append(f"▬▬▬▬▬  {date}{'  ' + wd if wd else ''}  ▬▬▬▬▬")
            last_date = date
        d = dir_of(m, me, group)
        if d:
            dirc[d] += 1
        items = pairs(m.get("contents"))
        head = [hm] if hm else []
        if d:
            head.append("⬅️ 收" if d == "收" else "➡️ 发")
        if group:
            w = sender_of(m)
            if w:
                head.append(f"👤 {w}")
        base = "  ".join(head)
        if not items:
            lines.append(base.rstrip())
        for i, (k, v) in enumerate(items):
            kinds[k] += 1
            ic = ICONS.get(k, "📌")
            body = v.replace("\n", "\n" + " " * 20)
            if i == 0:
                lines.append((base + f"  {ic} {k}  {body}").rstrip())
            else:
                lines.append((" " * 12 + f"{ic} {k}  {body}").rstrip())
    lines += ["", "─" * 60]
    if kinds:
        lines.append("📊 类型统计: " + "  ·  ".join(f"{k or '文本'} × {n}" for k, n in kinds.most_common()))
    if dirc:
        lines.append(f"📊 方向统计: 收 × {dirc.get('收', 0)}  ·  发 × {dirc.get('发', 0)}")
    lines.append("─" * 60)
    return "\n".join(lines) + "\n"


RENDERERS = {"simple": render_simple, "standard": render_standard, "fancy": render_fancy}


def convert(json_path, out_dir=None, me=None, styles=("standard",)):
    with open(json_path, encoding="utf-8-sig") as fh:
        msgs = json.load(fh)
    if not isinstance(msgs, list):
        raise ValueError(f"{json_path} 不是消息数组")
    group = is_group(msgs)
    out_dir = out_dir or os.path.dirname(os.path.abspath(json_path))
    os.makedirs(out_dir, exist_ok=True)
    stem = os.path.splitext(os.path.basename(json_path))[0]
    outs = []
    for st in styles:
        txt = RENDERERS[st](msgs, json_path, me, group)
        p = os.path.join(out_dir, f"{stem}.{st}.txt")
        with open(p, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(txt)
        outs.append(p)
    return outs, len(msgs)


def main():
    ap = argparse.ArgumentParser(description="把聊天 JSON 转成 TXT 阅读版（simple / standard / fancy）")
    ap.add_argument("files", nargs="*", help="一个或多个 JSON 文件")
    ap.add_argument("--dir", dest="dirs", action="append", default=[], help="目录（批量转换该目录下全部 *.json）")
    ap.add_argument("-o", "--outdir", help="输出目录（默认与 json 同目录）")
    ap.add_argument("--me", help="自己的 QQ 号（群聊 JSON 无 direction 时，用 sender_qq 判 收/发）")
    ap.add_argument("--style", default="standard",
                    help="simple | standard | fancy | all | 逗号分隔多选（默认 standard）")
    args = ap.parse_args()

    styles = [s.strip().lower() for s in args.style.replace(" ", ",").split(",") if s.strip()]
    if "all" in styles:
        styles = list(STYLES)
    bad = [s for s in styles if s not in STYLES]
    if bad:
        print(f"未知 --style: {bad}（可选 {', '.join(STYLES)} 或 all）")
        return 1
    styles = list(dict.fromkeys(styles))

    targets = list(args.files)
    for d in args.dirs:
        targets += sorted(os.path.join(d, f) for f in os.listdir(d) if f.lower().endswith(".json"))
    if not targets:
        ap.print_help()
        return 1

    ok = 0
    for p in targets:
        try:
            outs, n = convert(p, args.outdir, args.me, styles)
            ok += 1
            for o in outs:
                print(f"[OK] {os.path.basename(p)} -> {o}  ({n} 条)")
        except Exception as e:  # noqa: BLE001
            print(f"[跳过] {os.path.basename(p)}: {e}")
    print(f"完成：{ok}/{len(targets)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
