"""输出：JSON / CSV / Markdown 报告 / 单文件复核页 / 待确认图集。"""

from __future__ import annotations

import csv
import html
import json
import shutil
from datetime import datetime
from pathlib import Path

from .rules import Cand, ImageResult

KIND_LABEL = {
    "jm": "JM编号",
    "x_user": "X用户名",
    "pixiv_art": "pixiv插画ID",
    "pixiv_artist": "pixiv画师ID",
    "artist_name": "画师名",
    "concat": "拼接数字",
    "number": "归属待定号码",
}

# 复核页只显示低于这个分数的条目；result.txt 也只自动写入 >= 这个分的
CONFIRM_TAU = 0.60
# 复核页里，这个分数以上的才默认打勾（低于它的留着，要的话自己勾）
CHECK_TAU = 0.50

# 每个程序只看自己那一类
MODE_SECTIONS = {
    "jm": [("jm", "JM 编号")],
    "x": [("x_user", "X（推特）用户名")],
    "pixiv": [("pixiv_artist", "pixiv 画师 ID"), ("pixiv_art", "pixiv 插画 ID"),
              ("artist_name", "画师名")],
}

MODE_TITLE = {
    "jm": "JM 编号提取",
    "x": "X（推特）用户名提取",
    "pixiv": "pixiv 画师/插画 ID 提取",
}

# 复核页里每行可选的类型
MODE_KIND_OPTIONS = {
    "jm": [["jm", "JM"], ["manual", "手动"]],
    "x": [["x_user", "X"], ["manual", "手动"]],
    "pixiv": [["pixiv_artist", "pixiv画师"], ["pixiv_art", "pixiv插画"], ["manual", "手动"]],
}


# ------------------------------------------------------------------ 汇总

def _rows(results: list[ImageResult], kind: str) -> list[tuple[str, Cand]]:
    out = []
    for r in results:
        for c in r.by_kind(kind):
            out.append((r.path.name, c))
    out.sort(key=lambda x: (-x[1].score, x[0]))
    return out


def to_json(results: list[ImageResult], mode: str = "jm") -> dict:
    def pack(c: Cand) -> dict:
        d = c.to_dict()
        d["label"] = KIND_LABEL.get(c.kind, c.kind)
        return d

    images = []
    for r in results:
        images.append({
            "file": r.path.name,
            "path": str(r.path),
            "status": r.status,
            "uncertain": r.uncertain,
            "jm": [pack(c) for c in r.jm],
            "x_user": [pack(c) for c in r.x_users],
            "pixiv_art": [pack(c) for c in r.pixiv_art],
            "pixiv_artist": [pack(c) for c in r.pixiv_artist],
            "artist_name": [pack(c) for c in r.artist_names],
            "concat": [pack(c) for c in r.concat],
            "ambiguous": [pack(c) for c in r.ambiguous],
            "text": r.text,
        })

    summary = {}
    for kind in ("jm", "x_user", "pixiv_art", "pixiv_artist", "artist_name"):
        agg: dict[str, dict] = {}
        for name, c in _rows(results, kind):
            e = agg.setdefault(c.value, {"value": c.value, "kind": kind, "files": [], "best": 0.0})
            if name not in e["files"]:
                e["files"].append(name)
            e["best"] = max(e["best"], round(c.score, 3))
        summary[kind] = sorted(agg.values(), key=lambda e: (-e["best"], e["value"]))

    return {
        "meta": {
            "generated": datetime.now().isoformat(timespec="seconds"),
            "mode": mode,
            "title": MODE_TITLE[mode],
            "kinds": MODE_KIND_OPTIONS[mode],
            "images": len(results),
            "status": {s: sum(1 for r in results if r.status == s)
                       for s in ("ok", "uncertain", "no_hit", "no_text")},
        },
        "summary": summary,
        "images": images,
    }


def to_csv(results: list[ImageResult], path: Path) -> None:
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["图片", "类型", "值", "置信度", "依据", "原文", "图片状态"])
        for r in results:
            for c in r.cands:
                w.writerow([r.path.name, KIND_LABEL.get(c.kind, c.kind), c.value,
                            f"{c.score:.2f}", c.reason, c.evidence.replace("\n", " "), r.status])


# 纯值导出：只要值，一行一个，不带任何解释
MODE_PLAIN = {
    "jm": [("jm:", "jm")],
    "x": [("x:", "x_user")],
    "pixiv": [("pixiv画师：", "pixiv_artist"), ("pixiv插画：", "pixiv_art")],
}


def plain_blocks(results: list[ImageResult], manual: list[str] | None = None,
                 mode: str = "jm", min_score: float = CONFIRM_TAU) -> list[list[str]]:
    """每类一段，段内一行一个值；段与段之间空一行。

    只收 >= min_score 的条目 —— 低置信度的等复核页确认后再写进来。
    """
    blocks: list[list[str]] = []
    for head, kind in MODE_PLAIN[mode]:
        seen: list[str] = []
        for r in results:
            for c in r.by_kind(kind):
                if c.score < min_score:
                    continue
                if c.value not in seen:
                    seen.append(c.value)
        blocks.append([head] + seen)
    blocks.append(["手动："] + [m.strip() for m in (manual or []) if m.strip()])
    return blocks


def to_plain_txt(results: list[ImageResult], path: Path, manual: list[str] | None = None,
                 mode: str = "jm") -> None:
    text = "\n\n".join("\n".join(b) for b in plain_blocks(results, manual, mode))
    path.write_text(text + "\n", encoding="utf-8")


def to_markdown(results: list[ImageResult], path: Path, out_dir: Path, mode: str = "jm") -> None:
    st = {s: sum(1 for r in results if r.status == s) for s in ("ok", "uncertain", "no_hit", "no_text")}
    L: list[str] = []
    L.append(f"# {MODE_TITLE[mode]}\n")
    L.append(f"生成时间：{datetime.now():%Y-%m-%d %H:%M}　|　共 {len(results)} 张图\n")
    L.append(f"- 正常：{st['ok']}　待确认：{st['uncertain']}　有字但无命中：{st['no_hit']}　无文字：{st['no_text']}\n")

    for kind, title in MODE_SECTIONS[mode]:
        rows = _rows(results, kind)
        L.append(f"\n## {title}（{len(rows)} 条）\n")
        if not rows:
            L.append("_无_\n")
            continue
        L.append("| 值 | 置信度 | 图片 | 依据 | 原文 |")
        L.append("|---|---|---|---|---|")
        for name, c in rows:
            L.append(f"| `{c.value}` | {c.score:.2f} | {name} | {c.reason} | {_md(c.evidence)} |")

    # 待确认
    amb = [(r.path.name, c) for r in results for c in (r.concat + r.ambiguous)]
    L.append(f"\n## 四、需要你确认的（{len(amb)} 条）\n")
    if not amb:
        L.append("_无_\n")
    for name, c in amb:
        L.append(f"- **{c.value}**（{KIND_LABEL.get(c.kind, c.kind)}，置信 {c.score:.2f}）— {name}\n"
                 f"  - 依据：{c.reason}\n  - 原文：{_md(c.evidence)}\n")

    # 无文字 / 无命中
    for status, title in (("no_text", "五、没有识别到文字的图片"), ("no_hit", "六、有文字但没命中目标的图片")):
        files = [r.path.name for r in results if r.status == status]
        L.append(f"\n## {title}（{len(files)}）\n")
        L.append("\n".join(f"- {f}" for f in files) if files else "_无_\n")

    path.write_text("\n".join(L), encoding="utf-8")


def _md(s: str) -> str:
    return s.replace("|", "\\|").replace("\n", " ")


# ------------------------------------------------------------------ 待确认素材

def copy_uncertain(results: list[ImageResult], out_dir: Path) -> list[Path]:
    d = out_dir / "uncertain"
    d.mkdir(parents=True, exist_ok=True)
    wanted = {r.path.name for r in results if r.status == "uncertain"}
    # 清掉上一次跑剩下的旧图，免得文件夹越堆越多
    for old in d.iterdir():
        if old.is_file() and old.name != "_清单.txt" and old.name not in wanted:
            try:
                old.unlink()
            except OSError:
                pass
    copied = []
    for r in results:
        if r.status != "uncertain":
            continue
        dst = d / r.path.name
        try:
            if not dst.exists() or dst.stat().st_mtime < r.path.stat().st_mtime:
                shutil.copy2(r.path, dst)
            copied.append(dst)
        except Exception as e:  # noqa: BLE001
            print(f"  ! 复制失败 {r.path.name}: {e}")
    (d / "_清单.txt").write_text(
        "以下图片需要你人工确认（程序拿不准）：\n\n" +
        "\n".join(f"{p.name}\n  候选: " + "; ".join(
            f"{KIND_LABEL.get(c.kind, c.kind)}={c.value}({c.score:.2f})" for c in r.cands
        ) for r, p in zip([r for r in results if r.status == "uncertain"], copied)),
        encoding="utf-8",
    )
    return copied


# ------------------------------------------------------------------ 复核页

TEMPLATE_PATH = Path(__file__).with_name("review_template.html")


def to_html(data: dict, path: Path, tau: float = CONFIRM_TAU,
            check_tau: float = CHECK_TAU) -> None:
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    tpl = TEMPLATE_PATH.read_text(encoding="utf-8")
    doc = (tpl.replace("__DATA__", payload)
              .replace("__TAU__", str(tau))
              .replace("__CHECK__", str(check_tau)))
    path.write_text(doc, encoding="utf-8")

