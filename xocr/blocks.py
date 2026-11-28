"""把 OCR 行按版面聚成「评论块」，避免同屏多条评论的数字串味。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .ocr import Line

# 行尾的元信息：时间 / IP / "回复"，B 站评论区每条评论末尾都有
_META = re.compile(
    r"(刚刚|\d+\s*(秒|分钟|小时|天)前|昨天|前天|\d{1,2}\s*[-/月]\s*\d{1,2}\s*日?)"
    r".{0,12}回复\s*$"
)
_ONLY_META = re.compile(r"^(回复|查看对话|展开|收起|\d+条回复|共\d+条回复.*)$")


@dataclass
class Block:
    lines: list[Line] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join(l.text for l in self.lines)

    @property
    def plain(self) -> str:
        return " ".join(l.text for l in self.lines)

    @property
    def y0(self) -> float:
        return min(l.y0 for l in self.lines)

    @property
    def y1(self) -> float:
        return max(l.y1 for l in self.lines)


def _median(xs: list[float]) -> float:
    xs = sorted(xs)
    n = len(xs)
    if not n:
        return 1.0
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


def build_blocks(lines: list[Line], gap_factor: float = 1.55) -> list[Block]:
    if not lines:
        return []
    ordered = sorted(lines, key=lambda l: (l.cy, l.x0))
    h = _median([l.h for l in ordered])
    blocks: list[Block] = []
    cur = Block([ordered[0]])

    for prev, line in zip(ordered, ordered[1:]):
        gap = line.y0 - prev.y1
        new_block = gap > gap_factor * h
        # 上一行是评论元信息（时间+IP+回复）→ 这条评论结束
        if _META.search(prev.text) or _ONLY_META.match(prev.text.strip()):
            new_block = True
        # 元信息行本身跟在正文后面，单独成块会让上下文断开，这里不切
        if new_block:
            blocks.append(cur)
            cur = Block([line])
        else:
            cur.lines.append(line)
    blocks.append(cur)
    return [b for b in blocks if b.lines]
