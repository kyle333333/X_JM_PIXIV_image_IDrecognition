"""规则自测：不依赖 OCR，直接喂文本。

每个用例都要显式指定 mode（jm / x / pixiv），因为程序现在只跑单一类型。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from xocr.ocr import Line  # noqa: E402
from xocr.rules import extract  # noqa: E402


def mk(lines: list[str], h: float = 40.0, w: float = 900.0) -> list[Line]:
    out = []
    y = 100.0
    for t in lines:
        out.append(Line(text=t, score=0.95, box=[[10, y], [w, y], [w, y + h], [10, y + h]]))
        y += h * 1.35
    return out


def expect(name: str, lines: list[str], kind: str, value: str, mode: str) -> bool:
    r = extract(mk(lines), mode)
    got = {(c.kind, c.value) for c in r.cands}
    ok = (kind, value) in got
    print(("  OK  " if ok else "  FAIL") + f" [{mode}] {name}: 期望 {kind}={value}  实得 {sorted(got)}")
    return ok


def main() -> int:
    ok = True

    # 1) JM：拆散数字
    ok &= expect("拆散拼接", [
        "沉浮柠檬",
        "11点08分我用了29分钟阅读了这篇漫画的76页",
        "10月12日 吉林 回复",
    ], "concat", "11082976", "jm")

    # 2) JM：整行数字 / 前缀
    ok &= expect("独立数字", ["肾虚的天花板", "1202450", "3小时前 广西 回复"], "jm", "1202450", "jm")
    ok &= expect("jm前缀", ["jm452301 这个不错"], "jm", "452301", "jm")

    # 3) JM：噪声不该命中
    r = extract(mk(["10月12日 吉林 回复", "534", "LV6"]), "jm")
    bad = [(c.kind, c.value) for c in r.cands]
    print(("  OK  " if not bad else "  FAIL") + f" [jm] 噪声过滤: {bad}")
    ok &= not bad

    # 4) X
    ok &= expect("x的handle", ["原图作者x的SINON_00v"], "x_user", "SINON_00v", "x")
    ok &= expect("at handle", ["@abc_def 这个画师不错"], "x_user", "abc_def", "x")
    ok &= expect("x链接", ["x.com/foo_bar/status/123"], "x_user", "foo_bar", "x")

    # 5) pixiv：链接
    ok &= expect("pixiv作者", ["画师主页 pixiv.net/users/83501012"], "pixiv_artist", "83501012", "pixiv")
    ok &= expect("pixiv插画", ["pixiv.net/artworks/83501012"], "pixiv_art", "83501012", "pixiv")
    ok &= expect("pixiv短链", ["https://pixiv.re/12345678"], "pixiv_art", "12345678", "pixiv")
    ok &= expect("6位用户链接", ["https://www.pixiv.net/users/835010"], "pixiv_artist", "835010", "pixiv")

    # 6) pixiv：位数下限（画师 6 位、插画 8 位）
    r = extract(mk(["画师名：Neg_第0张_画师ID：1566023_插画ID：140885812"]), "pixiv")
    kinds = {(c.kind, c.value) for c in r.cands}
    good = ("pixiv_artist", "1566023") in kinds and ("pixiv_art", "140885812") in kinds
    print(("  OK  " if good else "  FAIL") + f" [pixiv] 7位画师ID应保留: {sorted(kinds)}")
    ok &= good

    r = extract(mk(["插画ID：1234567"]), "pixiv")
    kinds = {(c.kind, c.value) for c in r.cands}
    good = ("number", "1234567") in kinds
    print(("  OK  " if good else "  FAIL") + f" [pixiv] 7位插画ID应降级: {sorted(kinds)}")
    ok &= good

    r = extract(mk(["画师ID：12345"]), "pixiv")
    kinds = {(c.kind, c.value) for c in r.cands}
    good = ("number", "12345") in kinds
    print(("  OK  " if good else "  FAIL") + f" [pixiv] 5位画师ID应降级: {sorted(kinds)}")
    ok &= good

    # 7) 每种模式只产出本类
    r = extract(mk(["jm452301", "pixiv.net/users/83501012", "@abc_def"]), "jm")
    kinds = {c.kind for c in r.cands}
    good = kinds <= {"jm", "concat", "number"}
    print(("  OK  " if good else "  FAIL") + f" [jm] 只出 JM 类: {sorted(kinds)}")
    ok &= good

    r = extract(mk(["jm452301", "pixiv.net/users/83501012", "@abc_def"]), "x")
    kinds = {c.kind for c in r.cands}
    good = kinds <= {"x_user"}
    print(("  OK  " if good else "  FAIL") + f" [x] 只出 X 类: {sorted(kinds)}")
    ok &= good

    r = extract(mk(["jm452301", "pixiv.net/users/83501012", "@abc_def"]), "pixiv")
    kinds = {c.kind for c in r.cands}
    good = kinds <= {"pixiv_artist", "pixiv_art", "artist_name", "number"}
    print(("  OK  " if good else "  FAIL") + f" [pixiv] 只出 pixiv 类: {sorted(kinds)}")
    ok &= good

    # 8) 9 位大数字在 JM 模式归待定
    r = extract(mk(["150698998", "10月12日 吉林 回复"]), "jm")
    print(f"  info 9位数字: {[(c.kind, c.value, round(c.score, 2)) for c in r.cands]}")

    print("\n全部通过" if ok else "\n有失败项")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
