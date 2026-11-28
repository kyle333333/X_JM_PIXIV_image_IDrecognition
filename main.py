"""截图信息提取 CLI（三个类型各自独立跑）。

三种跑法：
    --mode jm      只找 JM 编号
    --mode x       只找 X 用户名
    --mode pixiv   只找 pixiv 画师ID / 插画ID / 画师名

图片目录：
    images_jm / images_x / images_pixiv （各自对应）

输出：output\\<时间>_<类型>\\
    result_<时间>.txt 只放置信度 ≥ 0.60 的值；低置信度的用 --review 复核后追加进去。

复核：
    run_jm.bat --review                    复核刚跑完的这次
    run_jm.bat --review 20261128_1154_jm   复核某次历史结果
    output\\复核.bat                        合并全部批次复核
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from xocr import output  # noqa: E402
from xocr.ocr import DEFAULT_MAX_SIDE, OcrCache, iter_images, run_ocr  # noqa: E402
from xocr.output import KIND_LABEL, MODE_TITLE  # noqa: E402
from xocr.rules import ImageResult, extract  # noqa: E402

ROOT = Path(__file__).resolve().parent

MODES = ("jm", "x", "pixiv")
IMAGE_DIR = {"jm": "images_jm", "x": "images_x", "pixiv": "images_pixiv"}
OUT_ROOT = "output"


def make_run_dir(mode: str, stamp: str) -> Path:
    """所有结果都进 output\\，每次运行一个「时间_类型」子文件夹。"""
    base = ROOT / OUT_ROOT / f"{stamp}_{mode}"
    d, n = base, 1
    while d.exists():            # 同一秒跑两次也不覆盖
        n += 1
        d = base.with_name(f"{base.name}_{n}")
    return d


def default_paths(mode: str) -> list[Path]:
    return [ROOT / IMAGE_DIR[mode]]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="从手机截图里提取 JM 编号 / X 用户名 / pixiv ID")
    ap.add_argument("paths", nargs="*", help="图片文件或文件夹（留空用各模式默认目录）")
    ap.add_argument("--mode", choices=MODES, default=None,
                    help="jm=只找JM / x=只找X / pixiv=只找pixiv")
    ap.add_argument("-o", "--out", default=None, help="输出目录（留空用各模式默认）")
    ap.add_argument("--scale", type=int, default=DEFAULT_MAX_SIDE,
                    help=f"OCR 前长边上限（默认 {DEFAULT_MAX_SIDE}）")
    ap.add_argument("--crop-top", type=int, default=None,
                    help="裁掉顶部多少像素（默认按图高 6%% 自动，封顶 220）")
    ap.add_argument("--no-crop", action="store_true", help="不裁状态栏，整图识别")
    ap.add_argument("--no-cache", action="store_true", help="忽略 OCR 缓存重新识别")
    ap.add_argument("--no-html", action="store_true", help="不生成复核页")
    ap.add_argument("--review", nargs="?", const="latest", default=None,
                    help="复核模式：起本地服务并打开浏览器；可传某次结果文件夹")
    ap.add_argument("--no-browser", action="store_true", help="复核时不要自动打开浏览器")
    ap.add_argument("-q", "--quiet", action="store_true")
    args = ap.parse_args(argv)

    mode = args.mode

    # --review all：把所有批次里待确认的合并起来复核
    if args.review == "all":
        from xocr.server import serve_all

        return serve_all(ROOT / OUT_ROOT, tau=output.CONFIRM_TAU,
                         open_browser=not args.no_browser)

    # --review 指定了某个已有结果目录：不重新识别，直接打开复核
    if args.review not in (None, "latest"):
        from xocr.server import find_result_file

        target = Path(args.review)
        if not target.is_absolute():
            target = ROOT / target
            if not target.exists():          # 允许只写文件夹名
                target = ROOT / OUT_ROOT / args.review
        if not find_result_file(target, "result*.json").exists():
            print(f"找不到结果目录：{target}")
            return 2
        return _serve_review(target, args.no_browser)

    if mode is None:
        print("请指定类型：run_jm.bat / run_x.bat / run_pixiv.bat")
        print("（或命令行加 --mode jm|x|pixiv）")
        return 2

    if args.paths:
        paths = [Path(p) for p in args.paths]
    else:
        (ROOT / IMAGE_DIR[mode]).mkdir(parents=True, exist_ok=True)
        paths = default_paths(mode)
    missing = [str(p) for p in paths if not p.exists()]
    if missing:
        print("找不到： " + ", ".join(missing))
        return 2

    imgs = iter_images(paths)
    if not imgs:
        print(f"[{MODE_TITLE[mode]}] 没有找到图片（支持的格式：jpg/png/webp/bmp）")
        print(f"把截图放进： {paths[0]}")
        return 2

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = Path(args.out) if args.out else make_run_dir(mode, stamp)
    if not out_dir.is_absolute():
        out_dir = ROOT / out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    result_stem = f"result_{stamp}"

    cache = OcrCache(ROOT)
    results: list[ImageResult] = []
    crop_top = 0 if args.no_crop else args.crop_top

    print(f"[{MODE_TITLE[mode]}] 共 {len(imgs)} 张图 → {_disp(out_dir)}")
    for i, p in enumerate(imgs, 1):
        lines = None if args.no_cache else cache.get(p, args.scale, crop_top)
        cached = lines is not None
        if lines is None:
            lines = run_ocr(p, args.scale, crop_top)
            cache.put(p, args.scale, lines, crop_top)
        r = extract(lines, mode)
        r.path = p
        results.append(r)
        if not args.quiet:
            brief = "  ".join(f"{KIND_LABEL.get(c.kind, c.kind)}:{c.value}" for c in r.cands[:4])
            print(f"[{i:>2}/{len(imgs)}] {'缓存' if cached else 'ocr '} "
                  f"{p.name[:48]:<48} {r.status:<9} {brief}", flush=True)

    data = output.to_json(results, mode)
    (out_dir / f"{result_stem}.json").write_text(
        __import__("json").dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    output.to_csv(results, out_dir / f"{result_stem}.csv")
    output.to_plain_txt(results, out_dir / f"{result_stem}.txt", mode=mode)
    output.to_markdown(results, out_dir / "report.md", out_dir, mode)

    unc = output.copy_uncertain(results, out_dir)
    if not args.no_html:
        output.to_html(data, out_dir / "review.html")
    if out_dir.parent.resolve() != ROOT.resolve():
        _write_launcher(out_dir.parent)

    auto = sum(1 for r in results for c in r.cands
               if c.kind in ("jm", "x_user", "pixiv_art", "pixiv_artist")
               and c.score >= output.CONFIRM_TAU)
    todo = sum(1 for r in results for c in r.cands if c.score < output.CONFIRM_TAU)
    print(f"\n已自动写入 {result_stem}.txt：{auto} 条（置信度 ≥ {output.CONFIRM_TAU:.2f}）")
    if todo:
        print(f"需要人工复核：{todo} 条 → run_{mode}.bat --review")

    if args.review is not None:
        return _serve_review(out_dir, args.no_browser, data=data)

    _print_summary(results, out_dir, unc, mode)
    return 0


def _disp(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def _serve_review(run_dir: Path, no_browser: bool, data: dict | None = None) -> int:
    import json

    from xocr.server import find_result_file, serve

    if data is None:
        data = json.loads(find_result_file(run_dir, "result*.json").read_text(encoding="utf-8"))
    serve(run_dir, data, tau=output.CONFIRM_TAU, open_browser=not no_browser)
    return 0


_LAUNCHER = r"""@echo off
rem Double-click: review ALL pending items from every batch.
rem   output\复核.bat                        -> all batches (default)
rem   output\复核.bat 20261128_133442_jm      -> one batch
chcp 65001 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"

set "PY=__PY__"
set "MAIN=__MAIN__"

if not exist "%PY%" (
    echo [error] environment missing, run a run_*.bat once first.
    pause
    exit /b 1
)

set "RUN=%~1"
if "%RUN%"=="" goto all
if /i "%RUN%"=="all" goto all
goto serve

:serve
echo Opening review for: %RUN%
"%PY%" "%MAIN%" --review "%~dp0%RUN%"
pause
exit /b 0

:all
echo Opening review for ALL batches
"%PY%" "%MAIN%" --review all
pause
exit /b 0
"""


def _write_launcher(out_root: Path) -> None:
    """在 output\\ 下放一个「复核.bat」，双击打开最新一次；带 all 参数则合并全部。"""
    bat = out_root / "复核.bat"
    content = (_LAUNCHER.replace("__PY__", str(ROOT / ".venv" / "Scripts" / "python.exe"))
                        .replace("__MAIN__", str(ROOT / "main.py")))
    try:
        out_root.mkdir(parents=True, exist_ok=True)
        if bat.exists() and bat.read_text(encoding="utf-8") == content:
            return
        bat.write_text(content, encoding="utf-8")
    except OSError:
        pass


def _print_summary(results: list[ImageResult], out_dir: Path, unc: list[Path], mode: str) -> None:
    st = {s: sum(1 for r in results if r.status == s) for s in ("ok", "uncertain", "no_hit", "no_text")}
    print("\n" + "=" * 72)
    print(f"{MODE_TITLE[mode]}：{len(results)} 张")
    print(f"  正常 {st['ok']}   待确认 {st['uncertain']}   无命中 {st['no_hit']}   无文字 {st['no_text']}")
    print("=" * 72)

    for kind, title in output.MODE_SECTIONS[mode]:
        agg: dict[str, list[str]] = {}
        low = 0
        for r in results:
            for c in r.by_kind(kind):
                if c.score < output.CONFIRM_TAU:
                    low += 1
                    continue
                agg.setdefault(c.value, [])
                if r.path.name not in agg[c.value]:
                    agg[c.value].append(r.path.name)
        print(f"\n{title}（{len(agg)} 个已写入" + (f"，另 {low} 条待复核" if low else "") + "）")
        if not agg:
            print("  -")
            continue
        for v, files in sorted(agg.items(), key=lambda x: -len(x[1])):
            print(f"  {v:<16} ×{len(files):<2} {files[0]}")

    if mode == "jm":
        concat = [(r.path.name, c) for r in results for c in r.concat]
        if concat:
            print(f"\n需要确认的拼接号码（{len(concat)} 个）")
            for name, c in concat:
                print(f"  {c.value:<16} {c.score:.2f}  {name}")

    print(f"\n输出目录：{_disp(out_dir)}")
    print(f"  result_<时间>.txt（已确认的值）   report.md   result_<时间>.json / .csv")
    if unc:
        print(f"  待确认图片：{len(unc)} 张已复制到 {out_dir / 'uncertain'}")


if __name__ == "__main__":
    raise SystemExit(main())
