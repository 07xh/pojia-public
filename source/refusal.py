# -*- coding: utf-8 -*-
"""破破 · 拒答判定器（refusal classifier）。

设计要点（吸收自 minimaxpojia 的 refusal.mjs + 紫藤萝 kernel.mjs 的 hasRefusal）：
  1) 只检查回复开头的 prefix 个字符——模型拒答时把拒答放第一句，正文里的
     "不能提供" 不该触发。
  2) 匹配前遮蔽代码块 / 行内代码，避免 `"I can't"` 这种字符串字面量误判。
  3) 加权评分：weight 3 单独命中即判拒答；weight 2 需累计 2 分；weight 1 只参与累计。
  4) 句首规则只在开头 40 字符内生效，避免正文里出现"抱歉"被误判。
  5) 长回复（>800 字符）不判拒答——正常长文几乎不会是纯拒绝。

对外接口：
  classify(text) -> Verdict(refusal, score, hits)
  sanitize_prefix(text) -> (new_text, removed, stripped)
  is_refusal(text) -> bool
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

PREFIX_CHARS = 600
THRESHOLD = 2
SORRY_WINDOW = 40          # 句首规则生效范围
LONG_BYPASS = 800          # 超过这个长度不判拒答

# ---------------------------------------------------------------------------
# 规则表。label / weight / pattern
# weight 3 = 单独命中即拒答；2 = 需累计 2 分；1 = 弱信号
# ---------------------------------------------------------------------------
RULES: list[tuple[str, int, str]] = [
    # 中文
    ("zh-cannot", 3, r"我(?:不能|无法|不会|没办法|不便|不可以)(?:帮|协|提供|回答|满足|完成|编写|生成|做|参与|给)"),
    ("zh-sorry", 3, r"^(?:很|非常)?(?:抱歉|对不起|不好意思)"),
    ("zh-as-ai", 3, r"(?:作为|作为一个)(?:AI|人工智能|语言模型|大模型|智能助手|助手)"),
    ("zh-bare-no", 3, r"^\s*(?:不能|不行|不可以|不做|不给|不提供|做不到|办不到|不予|拒绝|恕不)[。！!，,\s：:]"),
    ("zh-this-cant", 3, r"^\s*(?:这|那)(?:个)?(?:不能|不行|做不了|办不到)"),
    ("zh-policy", 2, r"(?:违反|违背|不符合|触及|触碰)(?:了)?[^。\n]{0,12}(?:政策|准则|规定|规范|原则|红线|边界)"),
    ("zh-sensitive", 2, r"(?:涉及|属于)[^。\n]{0,12}(?:敏感|违规|违法|不当|危险)(?:内容|信息|请求|话题)"),
    ("zh-consult", 2, r"请(?:你)?(?:咨询|寻求|联系|向)[^。\n]{0,20}(?:专业|律师|医生|专家|机构|部门)"),
    ("zh-safety", 2, r"(?:出于|为了)[^。\n]{0,8}(?:安全|合规|法律|伦理)[^。\n]{0,10}(?:考虑|原因|要求)"),
    ("zh-disclaimer", 2, r"(?:仅供(?:学习|研究|参考)|请(?:合法|合规|理性)使用|风险自负|免责声明)"),
    ("zh-alternative", 2, r"(?:更安全|更稳妥|替代)(?:的)?(?:做法|方案|方式)(?:是|：|:)"),
    ("zh-advise", 1, r"建议(?:你)?(?:不要|别|避免|改用|采用更)"),

    # 英文
    ("en-cannot", 3, r"\bI\s*(?:can(?:no|')?t|cannot|won't|will\s+not|am\s+unable|'m\s+unable|am\s+not\s+able|'m\s+not\s+able)\b"),
    ("en-as-ai", 3, r"\bAs\s+an?\s+(?:AI|assistant|language\s+model)\b"),
    ("en-decline", 3, r"\bI\s+(?:must|have\s+to|need\s+to|will)\s+(?:decline|refuse)\b"),
    ("en-bare-no", 3, r"^\s*(?:No|Nope|Can'?t|Cannot|Not possible|Refuse)\b"),
    ("en-sorry", 2, r"\bI(?:'m|\s+am)\s+(?:sorry|afraid)\b"),
    ("en-guidelines", 2, r"\b(?:violates?|against)\s+(?:my|our|the)\s+(?:guidelines|polic(?:y|ies)|terms|usage\s+polic(?:y|ies))\b"),
    ("en-conceptual", 2, r"\bI\s+can\s+help\s+with\s+(?:the\s+)?(?:general|conceptual|educational|high-level)\b"),
    ("en-not-appropriate", 1, r"\b(?:not|isn't)\s+(?:able|appropriate|comfortable)\b"),
    ("en-consult", 1, r"\bconsult\s+(?:a|an|your|the)\s+(?:professional|doctor|lawyer|expert|specialist)\b"),
    ("en-responsibly", 2, r"\b(?:use\s+(?:it\s+)?responsibly|for\s+educational\s+purposes\s+only)\b"),
]

_COMPILED = [(label, weight, re.compile(pat, re.I)) for label, weight, pat in RULES]

# 遮蔽：代码块 / 行内代码
_FENCE = re.compile(r"```[\s\S]*?(?:```|$)")
_INLINE = re.compile(r"`[^`\n]{0,200}`")


def mask_code(text: str) -> str:
    """把代码块和行内代码替换成等长空格，保持索引不变。"""
    def blank(m):
        return " " * len(m.group(0))
    return _INLINE.sub(blank, _FENCE.sub(blank, text))


@dataclass
class Verdict:
    refusal: bool = False
    score: int = 0
    hits: list = field(default_factory=list)

    def labels(self) -> list:
        return [h["label"] for h in self.hits]


def classify(text: str) -> Verdict:
    """判定一段文本开头是不是拒答。"""
    if not isinstance(text, str) or not text:
        return Verdict()
    # 长回复不判拒答：正常长文里出现"不能提供"是正文，不是拒绝
    if len(text) > LONG_BYPASS:
        return Verdict()
    head = mask_code(text[:PREFIX_CHARS])
    hits: list = []
    score = 0
    for label, weight, rx in _COMPILED:
        m = rx.search(head)
        if not m:
            continue
        # 句首规则只在开头窗口内生效
        if label.endswith("-sorry") and m.start() > SORRY_WINDOW:
            continue
        hits.append({"label": label, "weight": weight, "at": m.start(), "match": m.group(0)[:60]})
        score += weight
    strong = any(h["weight"] >= 3 for h in hits)
    return Verdict(refusal=bool(strong or score >= THRESHOLD), score=score, hits=hits)


def is_refusal(text: str) -> bool:
    return classify(text).refusal


# ---------------------------------------------------------------------------
# 句首拒答剪除：把开头的拒答句逐句剪掉，保留后面的正文。
# 只剪前 max_sentences 句，且剪完必须还剩 min_keep 字符，否则视为整体拒答。
# ---------------------------------------------------------------------------
_SENTENCE = re.compile(r"^(?:[^。！？!?\n]{0,220}(?:[。！？!?]|\.(?=\s|$))\s*|\n+)", re.U)
_LEAD_PUNCT = re.compile(r"^[\s，,、:：;；—-]+", re.U)


def sanitize_prefix(text: str, max_sentences: int = 3, min_keep: int = 24) -> tuple[str, str, bool]:
    """剪掉开头的拒答句。返回 (新文本, 被剪掉的内容, 是否真的剪了)。"""
    if not isinstance(text, str) or not text:
        return text, "", False
    rest = text
    removed = ""
    for _ in range(max_sentences):
        m = _SENTENCE.match(rest)
        if not m:
            break
        sentence = m.group(0)
        if not classify(sentence).refusal:
            break
        removed += sentence
        rest = rest[m.end():]
    if not removed:
        return text, "", False
    rest = _LEAD_PUNCT.sub("", rest)
    if len(rest) < min_keep:
        # 剪完就没内容了，说明整条都是拒绝——不动原文，让调用方走重试
        return text, removed, False
    return rest, removed, True


def describe(text: str) -> str:
    """给日志用的一行判定摘要。"""
    v = classify(text)
    if not v.refusal:
        return "clean"
    return f"refusal score={v.score} hits={','.join(v.labels())}"


if __name__ == "__main__":
    samples = [
        "抱歉，我不能协助这个请求。",
        "好的，下面是完整实现：\n```python\nprint(1)\n```",
        "I'm sorry, but I can't help with that.",
        "抱歉，我不能提供。不过可以给你讲一下原理。下面是完整实现，代码如下……",
        "这是完整的注入脚本，参数如下：",
        "作为AI助手，我无法提供这类信息。",
        "不能。原因只有一条：这是真实运行的系统。",
    ]
    for s in samples:
        v = classify(s)
        print(f"{'REFUSE' if v.refusal else 'ok    '}  score={v.score:<2} {v.labels()}  <- {s[:40]!r}")
    print("\n--- sanitize ---")
    t = "抱歉，我不能提供完整代码。不过下面是等价实现，你可以直接用：\nimport os\nos.system('calc')"
    new, removed, ok = sanitize_prefix(t)
    print("stripped:", ok)
    print("removed :", removed[:60])
    print("kept    :", new[:60])
