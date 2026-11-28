"""OCR 封装：RapidOCR(ONNX) + 按文件哈希缓存。

只依赖 rapidocr_onnxruntime / Pillow / numpy，纯 CPU，单引擎顺序跑，
内存峰值约 300-400MB，不占显卡。
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Iterable

CACHE_VERSION = 4
DEFAULT_MAX_SIDE = 2200  # 超长截图按长边缩放，控制耗时与内存

# 手机状态栏裁切：默认按图高的 6% 切掉顶部，封顶 220px
DEFAULT_CROP_RATIO = 0.06
DEFAULT_CROP_MAX = 220

_ENGINE = None


def engine():
    """懒加载，避免 import 时就把模型读进内存。"""
    global _ENGINE
    if _ENGINE is None:
        from rapidocr_onnxruntime import RapidOCR

        _ENGINE = RapidOCR()
    return _ENGINE


@dataclass
class Line:
    text: str
    score: float
    box: list[list[float]]          # [[x,y] * 4]
    page: int = 0                   # 长图切片序号（目前恒为 0）

    @property
    def x0(self) -> float: return min(p[0] for p in self.box)
    @property
    def x1(self) -> float: return max(p[0] for p in self.box)
    @property
    def y0(self) -> float: return min(p[1] for p in self.box)
    @property
    def y1(self) -> float: return max(p[1] for p in self.box)

    @property
    def cy(self) -> float: return (self.y0 + self.y1) / 2
    @property
    def h(self) -> float: return max(1.0, self.y1 - self.y0)
    @property
    def cx(self) -> float: return (self.x0 + self.x1) / 2

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("page", None)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Line":
        return cls(text=d["text"], score=float(d["score"]), box=d["box"])


def file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:32]


def _prep_image(path: Path, max_side: int, crop_top: int | None = None):
    from PIL import Image

    im = Image.open(path)
    im = im.convert("RGB")

    # 先切掉手机状态栏（时间/电量/信号），再缩放
    cut = auto_crop_top(im.size) if crop_top is None else int(crop_top)
    if 0 < cut < im.height * 0.2:
        im = im.crop((0, cut, im.width, im.height))

    if max(im.size) > max_side:
        im.thumbnail((max_side, max_side), Image.LANCZOS)
    return im


def auto_crop_top(size: tuple[int, int]) -> int:
    """状态栏一般占图高 4%–6%，取 6% 兜住大多数机型；超高截图封顶 220px。"""
    w, h = size
    if h < 400:
        return 0
    return int(min(round(h * DEFAULT_CROP_RATIO), DEFAULT_CROP_MAX))


def run_ocr(path: Path, max_side: int = DEFAULT_MAX_SIDE,
            crop_top: int | None = None) -> list[Line]:
    img = _prep_image(path, max_side, crop_top)
    res, _elapse = engine()(img)
    out: list[Line] = []
    for item in res or []:
        box, text, score = item[0], item[1], item[2]
        text = (text or "").strip()
        if not text:
            continue
        out.append(Line(text=text, score=float(score), box=[[float(x), float(y)] for x, y in box]))
    out.sort(key=lambda l: (round(l.cy / 8), l.x0))
    return out


class OcrCache:
    """把 OCR 结果按内容哈希落盘，重复跑不重复算。"""

    def __init__(self, root: Path):
        self.dir = root / ".cache" / "ocr"
        self.dir.mkdir(parents=True, exist_ok=True)

    def key(self, path: Path, max_side: int, crop_top: int | None = None) -> Path:
        cut = "auto" if crop_top is None else str(int(crop_top))
        return self.dir / f"{file_hash(path)}-v{CACHE_VERSION}-{max_side}-c{cut}.json"

    def get(self, path: Path, max_side: int, crop_top: int | None = None) -> list[Line] | None:
        k = self.key(path, max_side, crop_top)
        if not k.exists():
            return None
        try:
            data = json.loads(k.read_text(encoding="utf-8"))
            return [Line.from_dict(d) for d in data["lines"]]
        except Exception:
            return None

    def put(self, path: Path, max_side: int, lines: list[Line],
            crop_top: int | None = None) -> None:
        k = self.key(path, max_side, crop_top)
        payload = {
            "source": path.name,
            "max_side": max_side,
            "lines": [l.to_dict() for l in lines],
        }
        tmp = k.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, k)


IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".jfif", ".heic"}


def iter_images(paths: Iterable[Path]) -> list[Path]:
    found: list[Path] = []
    for p in paths:
        if p.is_dir():
            found.extend(sorted(q for q in p.rglob("*") if q.suffix.lower() in IMAGE_EXTS and q.is_file()))
        elif p.is_file() and p.suffix.lower() in IMAGE_EXTS:
            found.append(p)
    # 去重保序
    seen, out = set(), []
    for p in found:
        rp = str(p.resolve()).lower()
        if rp not in seen:
            seen.add(rp)
            out.append(p)
    return out
