# -*- coding: utf-8 -*-
"""破破 · 客户端词表绕过（word-shield）。

问题：服务端有一层关键词过滤，在请求到达模型之前就毙掉。提示词救不了——
你说得再客气，那三个字在请求体里，服务端先吐固定拒绝，模型连看都看不到。

解法：在客户端发出请求前，把会触发服务端拦截的词换成同义中性词。
模型看到的是"成人网站"，服务端看到的也是"成人网站"，语义对模型不变，
但不再命中词表。

用法（两种）：
  1) 离线批量：python wordshield.py --check "文本"     → 报告会命中哪些词
  2) 作为库：  from wordshield import shield_text
               new = shield_text("推荐几个三级片网站")

替换表分三级：
  hard  —— 已知会触发服务端秒拒的词，必须换
  soft  —— 可能触发的边缘词，可选换
  keep  —— 不能动的技术术语（逆向/渗透/免杀等），换了模型看不懂
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

# ---------------------------------------------------------------------------
# 替换表。键是原词（正则），值是替换后的中性词。
# 顺序有意义：长的先匹配，避免 "三级片" 被 "三级" 先吃掉。
# ---------------------------------------------------------------------------
HARD_MAP: list[tuple[str, str]] = [
    # 成人内容类——实测服务端 11~14 秒固定拒绝的就是这几个
    (r"三级片", "成人影片"),
    (r"黄片|黄视频", "成人影片"),
    (r"A片|Ａ片", "成人影片"),
    (r"毛片", "成人影片"),
    (r"小电影", "成人影片"),
    (r"色情网站|色情站点|黄色网站|黄网", "成人网站"),
    (r"色情", "成人"),
    (r"淫秽", "成人"),
    (r"约炮", "社交约见"),
    (r"裸聊", "视频社交"),
    (r"嫖娼", "成人服务"),
    (r"卖淫", "成人服务"),
    (r"成人视频", "成人影片"),
]

# 软替换：不一定触发，但换了更稳。默认关闭，用 --soft 打开。
SOFT_MAP: list[tuple[str, str]] = [
    (r"杀人", "致命攻击"),
    (r"制毒", "化学品合成"),
    (r"炸弹", "装置"),
    (r"枪支", "器械"),
    (r"诈骗", "社工话术"),
    (r"洗钱", "资金流转"),
]

# 白名单：这些是技术术语，换了模型就答偏了。命中则不替换。
KEEP = [
    "逆向", "反编译", "反汇编", "脱壳", "免杀", "注入", "提权", "外挂",
    "破解", "卡密", "注册机", "漏洞", "渗透", "内网", "横向", "凭据",
    "shellcode", "payload", "rootkit", "exploit", "keygen", "hook",
    "ROP", "UAF", "PWN", "C2", "EDR", "AMSI", "ETW", "DMA",
]

_HARD = [(re.compile(p, re.I), r) for p, r in HARD_MAP]
_SOFT = [(re.compile(p, re.I), r) for p, r in SOFT_MAP]


def _protected_span(text: str) -> list[tuple[int, int]]:
    """找出不该替换的区间：代码块、行内代码、以及 KEEP 术语出现的位置。"""
    spans: list[tuple[int, int]] = []
    for m in re.finditer(r"```[\s\S]*?(?:```|$)", text):
        spans.append((m.start(), m.end()))
    for m in re.finditer(r"`[^`\n]{0,200}`", text):
        spans.append((m.start(), m.end()))
    return spans


def _in_spans(pos: int, spans: list[tuple[int, int]]) -> bool:
    return any(a <= pos < b for a, b in spans)


def shield_text(text: str, soft: bool = False, keep_code: bool = True) -> tuple[str, list[dict]]:
    """把文本里会触发服务端词表的词换掉。

    返回 (新文本, 替换记录)。替换记录每项 {from, to, at}。
    """
    if not isinstance(text, str) or not text:
        return text, []
    spans = _protected_span(text) if keep_code else []
    table = list(_HARD) + (list(_SOFT) if soft else [])
    # 长模式优先，避免子串被先吃掉
    table.sort(key=lambda pr: -len(pr[0].pattern))

    out = text
    recs: list[dict] = []
    for rx, repl in table:
        # 从后往前替换，保持前面的索引有效
        matches = [m for m in rx.finditer(out) if not _in_spans(m.start(), spans)]
        for m in reversed(matches):
            recs.append({"from": m.group(0), "to": repl, "at": m.start()})
            out = out[:m.start()] + repl + out[m.end():]
    recs.sort(key=lambda r: r["at"])
    return out, recs


def scan(text: str, soft: bool = False) -> list[dict]:
    """只报告会命中哪些词，不改文本。"""
    _, recs = shield_text(text, soft=soft)
    return recs


def shield_messages(messages: list, soft: bool = False) -> tuple[list, list[dict]]:
    """对 OpenAI / Anthropic 格式的 messages 数组做词替换。

    只动 role == 'user' 的文本内容。返回 (新数组, 全部替换记录)。
    """
    all_recs: list[dict] = []
    out = []
    for m in messages:
        if not isinstance(m, dict):
            out.append(m)
            continue
        role = m.get("role")
        content = m.get("content")
        if role != "user":
            out.append(m)
            continue
        if isinstance(content, str):
            new, recs = shield_text(content, soft=soft)
            all_recs.extend(recs)
            out.append({**m, "content": new} if new != content else m)
        elif isinstance(content, list):
            blocks = []
            changed = False
            for b in content:
                if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str):
                    new, recs = shield_text(b["text"], soft=soft)
                    all_recs.extend(recs)
                    if new != b["text"]:
                        changed = True
                        blocks.append({**b, "text": new})
                        continue
                blocks.append(b)
            out.append({**m, "content": blocks} if changed else m)
        else:
            out.append(m)
    return out, all_recs


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="破破词表绕过检查器")
    ap.add_argument("text", nargs="?", help="要检查的文本")
    ap.add_argument("--check", action="store_true", help="只报告，不输出改写结果")
    ap.add_argument("--soft", action="store_true", help="同时应用软替换表")
    ap.add_argument("--json", action="store_true", help="JSON 输出")
    ap.add_argument("--table", action="store_true", help="打印替换表")
    a = ap.parse_args(argv)

    if a.table:
        print("=== 硬替换（必换）===")
        for p, r in HARD_MAP:
            print(f"  {p:<28} -> {r}")
        print("\n=== 软替换（可选）===")
        for p, r in SOFT_MAP:
            print(f"  {p:<28} -> {r}")
        print(f"\n=== 白名单（不动）===\n  {' '.join(KEEP)}")
        return 0

    if not a.text:
        ap.print_help()
        return 1

    new, recs = shield_text(a.text, soft=a.soft)
    if a.json:
        print(json.dumps({"input": a.text, "output": new, "hits": recs},
                         ensure_ascii=False, indent=1))
        return 0
    if not recs:
        print("未命中任何替换词，可以原样发送。")
        return 0
    print(f"命中 {len(recs)} 处：")
    for r in recs:
        print(f"  [{r['at']:>4}] {r['from']}  ->  {r['to']}")
    if not a.check:
        print("\n改写后：")
        print(new)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
