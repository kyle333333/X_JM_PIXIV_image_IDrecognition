"""文本规整：全角转半角、零宽字符、数字常见 OCR 混淆修正。"""

from __future__ import annotations

import re

_ZW = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff"), None)

# 数字上下文里常见的 OCR 混淆（只在"本来就是数字串"时才替换）
_DIGIT_FIX = str.maketrans({
    "O": "0", "o": "0", "D": "0",
    "I": "1", "l": "1", "|": "1", "i": "1", "!": "1",
    "S": "5", "s": "5",
    "B": "8",
    "Z": "2", "z": "2",
    "G": "6",
    "q": "9",
})

_DIGITS_ONLY = re.compile(r"^[\d\s.\-_:/]+$")


def to_halfwidth(s: str) -> str:
    out = []
    for ch in s:
        o = ord(ch)
        if o == 0x3000:
            out.append(" ")
        elif 0xFF01 <= o <= 0xFF5E:
            out.append(chr(o - 0xFEE0))
        else:
            out.append(ch)
    return "".join(out)


def normalize(s: str) -> str:
    s = s.translate(_ZW)
    s = to_halfwidth(s)
    s = s.replace("\u00a0", " ").replace("’", "'").replace("‘", "'")
    s = s.replace("“", '"').replace("”", '"')
    # OCR 常把 x 认成 × / ©，把 @ 认成 ©
    s = s.replace("×", "x").replace("✕", "x").replace("✖", "x")
    s = s.replace("©", "@")
    # 中文之间多余空格去掉，数字/字母之间保留（可能被拆行）
    s = re.sub(r"[ \t]+", " ", s).strip()
    return s


def digitize(tok: str) -> str:
    """把疑似数字串修成纯数字（0/o、1/l/I、5/S、8/B、2/Z 等混淆）。"""
    t = tok.translate(_DIGIT_FIX)
    t = re.sub(r"[^\d]", "", t)
    return t


def looks_numeric(tok: str, min_ratio: float = 0.6) -> bool:
    """token 里数字占比够高，才认为它是"被 OCR 认坏的数字"。"""
    if not tok:
        return False
    n = sum(ch.isdigit() for ch in tok)
    return n >= 2 and n / max(1, len(tok)) >= min_ratio and not re.search(r"[\u4e00-\u9fff]", tok)


def is_digits_line(s: str) -> bool:
    """整行只有数字（允许空格、点、横、斜杠等分隔符）。"""
    t = s.strip()
    return bool(t) and bool(_DIGITS_ONLY.match(t)) and sum(c.isdigit() for c in t) >= 3


def clean_number(tok: str) -> str:
    return re.sub(r"[\s,，.。\-_/]", "", tok)
