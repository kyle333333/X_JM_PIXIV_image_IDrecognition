"""本地复核服务：浏览器里点「保存」，直接写回各批次的 result_<时间>.txt。

只在 127.0.0.1 上监听，跑完关掉窗口即止。
"""

from __future__ import annotations

import json
import mimetypes
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .merge import merge_into_txt

CONFIRMED_NAME = "confirmed.json"
DISMISSED_NAME = "dismissed.json"
ALL_KINDS = [["jm", "JM"], ["x_user", "X"], ["pixiv_artist", "pixiv画师"],
             ["pixiv_art", "pixiv插画"], ["manual", "手动"]]
CAND_KEYS = ("jm", "x_user", "pixiv_artist", "pixiv_art", "artist_name", "concat", "ambiguous")


# ---------------------------------------------------------------- 运行批次

def find_result_file(run_dir: Path, pattern: str) -> Path:
    """result_20261128_131546.txt 这种带日期的文件名，取最新一个。"""
    hits = sorted(run_dir.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)
    return hits[0] if hits else run_dir / pattern.replace("*", "")


def load_confirmed(run_dir: Path) -> list[dict]:
    p = run_dir / CONFIRMED_NAME
    if not p.exists():
        return []
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return []


def save_confirmed(run_dir: Path, items: list[dict]) -> None:
    (run_dir / CONFIRMED_NAME).write_text(
        json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")


def load_dismissed(run_dir: Path) -> list[dict]:
    p = run_dir / DISMISSED_NAME
    if not p.exists():
        return []
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return []


def save_dismissed(run_dir: Path, items: list[dict]) -> None:
    (run_dir / DISMISSED_NAME).write_text(
        json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")


def collect_runs(output_root: Path) -> list[dict]:
    """output\\ 下所有批次，按文件夹名倒序（最新在前），只收有 result*.json 的。"""
    runs: list[dict] = []
    if not output_root.is_dir():
        return runs
    for d in sorted((p for p in output_root.iterdir() if p.is_dir()),
                    key=lambda p: p.name, reverse=True):
        rj = find_result_file(d, "result*.json")
        if rj.exists():
            try:
                runs.append({"dir": d, "name": d.name,
                             "data": json.loads(rj.read_text(encoding="utf-8"))})
            except Exception:
                continue
    return runs


# ---------------------------------------------------------------- 聚合视图

def _all_cands(im: dict) -> list[dict]:
    out = []
    for keyname in ("jm", "x_user", "pixiv_artist", "pixiv_art", "artist_name"):
        out.extend(im.get(keyname) or [])
    out.extend(im.get("concat") or [])
    out.extend(im.get("ambiguous") or [])
    return out


def _filter_image(im: dict, dismissed: set[tuple]) -> dict:
    """把被删掉的候选从这张图里去掉。"""
    out = dict(im)
    for k in CAND_KEYS:
        arr = im.get(k) or []
        if arr:
            out[k] = [c for c in arr if (im.get("file"), c.get("value")) not in dismissed]
    return out


def build_state(runs: list[dict], tau: float, aggregate: bool) -> dict:
    if not aggregate:
        run = runs[0]
        dis = {(d.get("file"), d.get("value")) for d in load_dismissed(run["dir"])}
        data = dict(run["data"])
        data["images"] = [_filter_image(im, dis) for im in run["data"].get("images", [])]
        return {
            "writable": True,
            "tau": tau,
            "aggregate": False,
            "runs": [run["name"]],
            "data": data,
            "confirmed": [{**c, "run": run["name"]} for c in load_confirmed(run["dir"])],
        }

    images: list[dict] = []
    confirmed: list[dict] = []
    for run in runs:
        confirmed.extend({**c, "run": run["name"]} for c in load_confirmed(run["dir"]))
        dis = {(d.get("file"), d.get("value")) for d in load_dismissed(run["dir"])}
        for im in run["data"].get("images", []):
            kept = _filter_image(im, dis)
            if any((c.get("score") or 0) < tau for c in _all_cands(kept)):
                images.append({**kept, "run": run["name"]})

    return {
        "writable": True,
        "tau": tau,
        "aggregate": True,
        "runs": [r["name"] for r in runs],
        "data": {
            "meta": {
                "mode": "aggregate",
                "aggregate": True,
                "title": "全部待复核",
                "kinds": ALL_KINDS,
                "images": len(images),
                "status": {"ok": 0, "uncertain": len(images), "no_hit": 0, "no_text": 0},
            },
            "images": images,
        },
        "confirmed": confirmed,
    }


# ---------------------------------------------------------------- HTTP

class _Handler(BaseHTTPRequestHandler):
    runs: list[dict]
    tau: float
    aggregate: bool

    def log_message(self, fmt, *args):
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _state(self) -> dict:
        return build_state(self.runs, self.tau, self.aggregate)

    def _toggle_dismissed(self, items: list[dict], remove: bool = False) -> dict:
        by_run: dict[str, list[dict]] = {}
        for it in items:
            f, v = it.get("file"), str(it.get("value") or "").strip()
            if not f or not v:
                continue
            run_name = it.get("run") or (self.runs[0]["name"] if self.runs else "")
            by_run.setdefault(run_name, []).append({"file": f, "value": v})

        for run_name, group in by_run.items():
            run = next((r for r in self.runs if r["name"] == run_name), None)
            if run is None:
                continue
            cur = load_dismissed(run["dir"])
            targets = {(g["file"], g["value"]) for g in group}
            if remove:
                cur = [d for d in cur if (d.get("file"), d.get("value")) not in targets]
            else:
                seen = {(d.get("file"), d.get("value")) for d in cur}
                for k in targets - seen:
                    cur.append({"file": k[0], "value": k[1]})
            save_dismissed(run["dir"], cur)

        total = sum(len(load_dismissed(r["dir"])) for r in self.runs)
        return {"ok": True, "dismissed_total": total}

    def do_GET(self):  # noqa: N802
        path = self.path.split("?")[0]

        if path in ("/", "/index.html", "/review.html"):
            from .output import CHECK_TAU, TEMPLATE_PATH

            tpl = TEMPLATE_PATH.read_text(encoding="utf-8")
            stub = {"meta": {"title": "复核", "kinds": ALL_KINDS, "images": 0,
                             "status": {}}, "images": []}
            html = (tpl.replace("__DATA__", json.dumps(stub, ensure_ascii=False))
                       .replace("__TAU__", str(self.tau))
                       .replace("__CHECK__", str(CHECK_TAU)))
            return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")

        if path == "/api/state":
            return self._json(self._state())

        if path == "/img":
            q = self.path.partition("?")[2]
            idx = None
            for part in q.split("&"):
                if part.startswith("i="):
                    idx = part[2:]
            try:
                item = self._state()["data"]["images"][int(idx)]
            except (TypeError, ValueError, IndexError, KeyError):
                return self._send(404, b"no such image", "text/plain; charset=utf-8")
            p = Path(item.get("path", ""))
            if not p.exists():
                return self._send(404, b"image gone", "text/plain; charset=utf-8")
            ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
            return self._send(200, p.read_bytes(), ctype)

        return self._send(404, b"not found", "text/plain; charset=utf-8")

    def do_POST(self):  # noqa: N802
        route = self.path.split("?")[0]
        if route not in ("/api/apply", "/api/dismiss", "/api/restore"):
            return self._send(404, b"not found", "text/plain; charset=utf-8")

        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
        except Exception:
            return self._json({"ok": False, "error": "bad json"}, 400)

        items = body.get("items") or []
        if route in ("/api/dismiss", "/api/restore"):
            return self._json(self._toggle_dismissed(items, remove=(route == "/api/restore")))

        by_run: dict[str, list[dict]] = {}
        for it in items:
            value = str(it.get("value") or "").strip()
            kind = it.get("kind")
            if not value or not kind:
                continue
            run_name = it.get("run") or (self.runs[0]["name"] if self.runs else "")
            by_run.setdefault(run_name, []).append({**it, "value": value})

        added_total, skipped_total = 0, 0
        added_all: dict[str, list[str]] = {}
        for run_name, group in by_run.items():
            run = next((r for r in self.runs if r["name"] == run_name), None)
            if run is None:
                continue
            adds: dict[str, list[str]] = {}
            for it in group:
                adds.setdefault(it["kind"], []).append(it["value"])

            res = merge_into_txt(find_result_file(run["dir"], "result*.txt"), adds)
            added_total += sum(len(v) for v in res["added"].values())
            skipped_total += sum(len(v) for v in res["skipped"].values())
            for k, vs in res["added"].items():
                added_all.setdefault(k, []).extend(vs)

            done = load_confirmed(run["dir"])
            seen = {(d.get("file"), d.get("kind"), d.get("value")) for d in done}
            for it in group:
                k = (it.get("file"), it.get("kind"), it.get("value"))
                if k not in seen:
                    done.append({"file": k[0], "kind": k[1], "value": k[2]})
                    seen.add(k)
            save_confirmed(run["dir"], done)

        return self._json({
            "ok": True,
            "added": added_all,
            "total": added_total,
            "skipped_total": skipped_total,
            "confirmed": build_state(self.runs, self.tau, self.aggregate)["confirmed"],
        })


def serve(run_dir: Path, data: dict, tau: float = 0.6, open_browser: bool = True,
          port: int = 0) -> None:
    """单批次复核。"""
    serve_runs([{"dir": run_dir, "name": run_dir.name, "data": data}],
               tau=tau, aggregate=False, open_browser=open_browser, port=port)


def serve_all(output_root: Path, tau: float = 0.6, open_browser: bool = True,
              port: int = 0) -> int:
    """所有批次合并复核。"""
    runs = collect_runs(output_root)
    if not runs:
        print("\noutput 里还没有可复核的结果")
        return 2
    serve_runs(runs, tau=tau, aggregate=True, open_browser=open_browser, port=port)
    return 0


def serve_runs(runs: list[dict], tau: float = 0.6, aggregate: bool = False,
               open_browser: bool = True, port: int = 0) -> None:
    handler = type("Handler", (_Handler,),
                   {"runs": runs, "tau": tau, "aggregate": aggregate})
    httpd = ThreadingHTTPServer(("127.0.0.1", port), handler)
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"

    if aggregate:
        print(f"\n复核服务已启动（合并 {len(runs)} 个批次）：", url)
    else:
        print(f"\n复核服务已启动（{runs[0]['name']}）：", url)
    print("  · 勾选后点「保存」，按批次分别追加进各自的 result_<时间>.txt")
    print("  · 只追加，不覆盖、不删除")
    print("  · 关掉这个窗口（或按 Ctrl+C）就结束")

    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止复核服务。")
    finally:
        httpd.server_close()
