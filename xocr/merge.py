"""把复核确认的值合并进 result.txt —— 只追加，不覆盖、不删除、不重排。"""

from __future__ import annotations

from pathlib import Path

HEADERS = {
    "jm": "jm:",
    "x_user": "x:",
    "pixiv_artist": "pixiv画师：",
    "pixiv_art": "pixiv插画：",
    "manual": "手动：",
}
ORDER = ["jm", "x_user", "pixiv_artist", "pixiv_art", "manual"]


def _header_positions(lines: list[str]) -> dict[str, int]:
    pos: dict[str, int] = {}
    for i, raw in enumerate(lines):
        s = raw.strip()
        for kind, h in HEADERS.items():
            if s == h and kind not in pos:
                pos[kind] = i
    return pos


def read_values(path: Path) -> dict[str, list[str]]:
    """读出 result.txt 里已有的值（按段）。"""
    out: dict[str, list[str]] = {k: [] for k in ORDER}
    if not path.exists():
        return out
    lines = path.read_text(encoding="utf-8").split("\n")
    pos = _header_positions(lines)
    ordered = sorted(pos.items(), key=lambda kv: kv[1])
    for i, (kind, start) in enumerate(ordered):
        end = ordered[i + 1][1] if i + 1 < len(ordered) else len(lines)
        for raw in lines[start + 1:end]:
            v = raw.strip()
            if v:
                out[kind].append(v)
    return out


def merge_into_txt(path: Path, adds: dict[str, list[str]]) -> dict[str, dict[str, list[str]]]:
    """把 adds 里的值并入 result.txt。

    - 已存在的值跳过，不会重复
    - 已有内容原样保留（包括你手工加的行、顺序、空行）
    - 缺的段补在文件末尾
    """
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()

    added: dict[str, list[str]] = {}
    skipped: dict[str, list[str]] = {}

    # 从下往上改，避免前面的插入把后面的下标顶掉
    pos = _header_positions(lines)
    pending = [k for k in ORDER if adds.get(k)]
    pending.sort(key=lambda k: pos.get(k, 10 ** 9), reverse=True)

    for kind in pending:
        values = [str(v).strip() for v in adds[kind] if str(v).strip()]
        if not values:
            continue
        head = HEADERS[kind]
        if kind in pos:
            start = pos[kind] + 1
            end = start
            while end < len(lines) and lines[end].strip() not in HEADERS.values():
                end += 1
            content_end = end
            while content_end > start and not lines[content_end - 1].strip():
                content_end -= 1
            existing = {ln.strip() for ln in lines[start:content_end]}
            new = []
            for v in values:
                if v in existing or v in new:
                    skipped.setdefault(kind, []).append(v)
                else:
                    new.append(v)
            if new:
                # 段尾留一个空行再接下个段头
                if end < len(lines) and end == content_end:
                    lines[content_end:content_end] = new + [""]
                else:
                    lines[content_end:content_end] = new
                added[kind] = new
        else:
            if lines and lines[-1].strip():
                lines.append("")
            lines.append(head)
            lines.extend(values)
            added[kind] = values

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"added": added, "skipped": skipped}
