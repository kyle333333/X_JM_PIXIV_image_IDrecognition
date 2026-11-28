"""抽取规则：JM 编号 / X 用户名 / Pixiv（画师ID、插画ID、画师名）。

设计原则：
  * 规则只管"候选 + 置信度 + 依据"，不替用户拍板；
  * 拿不准的一律进 uncertain，由复核页人工确认；
  * 同屏多条评论按「评论块」划分上下文，避免数字串味。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .blocks import Block, build_blocks
from .normalize import clean_number, is_digits_line, looks_numeric, normalize
from .ocr import Line

# ---------------------------------------------------------------- 关键词表

JM_KW = [
    "jm", "jmcomic", "18comic", "18comic.vip", "禁漫", "禁漫天堂", "黒肉", "黑肉",
    "英雄", "车牌", "车牌号", "编号", "本子号", "资源号", "漫画号", "jm号",
]
# 弱关键词：只用来触发"拆散数字"的拼接候选，不单独提升置信度
JM_KW_WEAK = ["漫画", "本子", "资源", "看看", "搜一下", "这部", "这篇", "画风"]

# ---------------------------------------------------------------- 模式
# 三个独立程序各自只产出自己那类候选；人工已经按类型分好文件夹，
# 所以本类型的置信度整体抬一点，减少"待确认"的来回。
MODE_KINDS = {
    "jm": {"jm", "concat", "number"},
    "x": {"x_user"},
    "pixiv": {"pixiv_art", "pixiv_artist", "artist_name", "number"},
}
MODE_BOOST = {"jm": 0.12, "pixiv": 0.10, "x": 0.05}

# pixiv ID 位数下限：画师（用户）ID 6 位起，插画 ID 8 位起
ARTIST_MIN = 6
ART_MIN = 8
X_KW = [
    "推特", "twitter", "x.com", "推上", "x上", "电报", "t.me", "作者x", "原图作者",
    "pixiv作者", "画师x",
]
PIXIV_KW = ["pixiv", "pixiv.net", "p站", "pixiv id", "pid", "插画", "画师", "绘师",
            "原画", "画作", "作品id", "artist"]

# ---------------------------------------------------------------- 模式

URL_PIXIV = re.compile(
    r"(?:https?://)?(?:www\.|m\.)?(?:pixiv\.net|pixiv\.re|pixiv\.me|pixiv\.com)/"
    r"(?P<rest>[A-Za-z0-9_\-./?=&%]+)",
    re.I,
)
URL_X = re.compile(
    r"(?:https?://)?(?:www\.|mobile\.|m\.)?(?:x\.com|twitter\.com|vxtwitter\.com|nitter\.net)/"
    r"(?P<u>[A-Za-z0-9_]{1,15})(?=[/?#\s]|$)",
    re.I,
)
X_RESERVED = {"i", "home", "search", "intent", "share", "hashtag", "explore", "settings",
              "login", "signup", "tos", "privacy", "notifications", "messages", "compose"}

HANDLE = re.compile(r"(?<![\w@./])@([A-Za-z0-9_]{1,15})(?![\w.])")

# "原图作者x的SINON_00v" / "推特：abc_def" / "画师x的NAME"
X_TEXT = re.compile(
    r"(?:推特|twitter|t\.me|电报|作者|画师|绘师)\s*[:：]?\s*"
    r"(?:[xX]\s*的|@|的)?\s*"
    r"([A-Za-z][A-Za-z0-9_]{2,14})"
)
X_NOT_NAME = {
    "the", "and", "for", "you", "com", "http", "https", "www", "jpg", "png", "html",
    "pixiv", "twitter", "jmcomic", "comic", "id", "pid", "user", "users", "artworks",
    "artwork", "member", "illust", "bilibili", "tieba", "weibo", "qq", "wx",
}
_NAME_STOP = {"pid", "插画", "画师", "作者", "id", "user", "users", "artwork", "artworks",
              "画师名", "绘师", "作品"}

NUM = re.compile(r"\d+")

DATE_RE = re.compile(r"(\d{4}\s*[-/.年]\s*\d{1,2}\s*[-/.月]\s*\d{1,2})")
TIME_RE = re.compile(r"\b\d{1,2}:\d{2}\b")
# 其它平台的号码（抖音号、QQ、微信、手机号…），不是我们要的
NOISE_ID = re.compile(r"(抖音号|快手|QQ号|qq号|微信号|vx|wx|v信|手机号|电话|身份证|uid|UID|acfun|A站)")
NOISE_CJK = re.compile(
    r"(回复|点赞|赞同|粉丝|关注|收藏|播放|观看|评论|页|话|章|楼|楼中楼|条回复|小时前|分钟前|天前|月|日|年|赞|LV\d*|级)"
)

ARTIST_NAME = [
    re.compile(r"(?:画师|绘师|画师名|画手|作者|原作者|太太|老师|老師)\s*[:：]\s*([^\s，,。!！?？、:：;；]{1,20})"),
    re.compile(r"(?:pixiv|p站|P站)\s*(?:作者|画师|id)?\s*[:：]\s*([^\s，,。!！?？、:：;；]{1,20})"),
]

# 「画师ID：xxx 插画ID：yyy」这类显式标注（在去掉空白的整段文本上匹配）
LABELS = [
    ("pixiv_artist", 0.96, "标注为画师ID", re.compile(r"画\s*师\s*ID[^\d]{0,6}(\d{5,12})", re.I)),
    ("pixiv_artist", 0.96, "标注为作者ID", re.compile(r"(?:作\s*者|画\s*家)\s*ID[^\d]{0,6}(\d{5,12})", re.I)),
    ("pixiv_art", 0.96, "标注为插画ID",
     re.compile(r"(?:插\s*画|作\s*品|illust)\s*ID[^\d]{0,6}(\d{5,12})", re.I)),
    ("pixiv_art", 0.92, "标注为 pid", re.compile(r"(?<![a-z])pid[^\d]{0,4}(\d{5,12})", re.I)),
    ("pixiv_artist", 0.88, "标注为作者/用户ID",
     re.compile(r"(?:author|user)\s*id[^\d]{0,4}(\d{6,12})", re.I)),
    ("jm", 0.92, "标注为 jm 号", re.compile(r"jm\s*号?[^\d]{0,4}(\d{5,7})", re.I)),
    ("jm", 0.90, "标注为编号", re.compile(r"(?:禁漫|漫画|资源|车牌)?\s*编号[^\d]{0,4}(\d{5,7})")),
]

# pixiv 链接的容错版：允许 pixiv?.net、artworksα/ 这类 OCR 噪声
URL_PIXIV_FUZZY = re.compile(
    r"pixiv\W{0,3}\.net/(?:(?:en|zh|ja|zh-tw)/)?"
    r"(?P<kind>artworks?|users?|i|member_illust|member)[^\d]{0,8}(?P<id>\d{5,12})",
    re.I,
)
URL_ARTWORD = re.compile(r"artworks?[^\d]{0,8}(\d{5,12})", re.I)
URL_USERWORD = re.compile(r"users?[^\d]{0,8}(\d{5,12})", re.I)

# 「画师名：xxx」这类（同样在去空白文本上找，名字后面常跟「_第0张_」）
ARTIST_NAME_FLAT = [
    re.compile(r"画师名\s*[:：]\s*([^_\s，,。;；]{1,20})"),
    re.compile(r"作者名字\s*[:：]\s*([^\s，,。;；作者ID作品]{1,20})"),
    re.compile(r"(?:蓝P|P站|pixiv)\s*搜(?:用户|画师|作者)?\s*[:：]?\s*"
               r"([A-Za-z0-9_\-]{2,20}?)(?=\d+\s*(?:小时|分钟|天)|小时|分钟|回复|查看|$)", re.I),
]

# 只在"拼接数字"前剔除的界面噪声（日期、时间、"x小时前"、条数、等级）
UI_NUM_RE = re.compile(
    r"(\d{4}\s*[-/.年]\s*\d{1,2}\s*[-/.月]\s*\d{1,2}\s*日?"
    r"|\d{1,2}\s*月\s*\d{1,2}\s*日"
    r"|\b\d{1,2}:\d{2}\b"
    r"|\d+\s*(?:秒|分钟|小时|天)\s*前"
    r"|\d+\s*条回复"
    r"|LV\s*\d+"
    r"|\d+\s*赞)"
)

HYPHEN_SEP = re.compile(r"[\s\-_·]")


# ---------------------------------------------------------------- 数据结构

@dataclass
class Cand:
    kind: str          # jm / x_user / pixiv_art / pixiv_artist / artist_name / concat / number
    value: str
    score: float
    reason: str
    evidence: str
    line_idx: int = -1
    block_idx: int = -1
    ocr: float = 1.0   # 该行 OCR 置信度

    def to_dict(self) -> dict:
        return {
            "kind": self.kind, "value": self.value, "score": round(self.score, 3),
            "reason": self.reason, "evidence": self.evidence,
            "line_idx": self.line_idx, "ocr": round(self.ocr, 3),
        }


@dataclass
class ImageResult:
    path: Path
    lines: list[Line]
    blocks: list[Block]
    cands: list[Cand] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    mode: str = "jm"

    # --- 分类视图 ---
    def by_kind(self, kind: str) -> list[Cand]:
        return sorted([c for c in self.cands if c.kind == kind], key=lambda c: -c.score)

    @property
    def jm(self) -> list[Cand]:
        return self.by_kind("jm")

    @property
    def x_users(self) -> list[Cand]:
        return self.by_kind("x_user")

    @property
    def pixiv_art(self) -> list[Cand]:
        return self.by_kind("pixiv_art")

    @property
    def pixiv_artist(self) -> list[Cand]:
        return self.by_kind("pixiv_artist")

    @property
    def artist_names(self) -> list[Cand]:
        return sorted([c for c in self.cands if c.kind in ("artist_name",)], key=lambda c: -c.score)

    @property
    def concat(self) -> list[Cand]:
        return self.by_kind("concat")

    @property
    def ambiguous(self) -> list[Cand]:
        return self.by_kind("number")

    @property
    def text(self) -> str:
        return "\n".join(l.text for l in self.lines)

    @property
    def has_text(self) -> bool:
        return any(len(l.text.strip()) >= 2 for l in self.lines)

    @property
    def uncertain(self) -> bool:
        if not self.has_text:
            return False
        if self.concat or self.ambiguous:
            return True
        main = [c for c in self.cands if c.kind in ("jm", "x_user", "pixiv_art", "pixiv_artist")]
        if not main:
            return False
        if any(c.score < 0.55 for c in main):
            return True
        if any(c.ocr < 0.80 for c in main):
            return True
        return False

    @property
    def status(self) -> str:
        if not self.has_text:
            return "no_text"
        if self.uncertain:
            return "uncertain"
        if not self.cands:
            return "no_hit"
        return "ok"


# ---------------------------------------------------------------- 工具

def _has(text: str, kws: list[str]) -> str | None:
    low = text.lower()
    for k in kws:
        if k in low:
            return k
    return None


def _digits_in(s: str) -> list[str]:
    return NUM.findall(s)


def _clip(s: str, n: int = 90) -> str:
    s = s.replace("\n", " ")
    return s if len(s) <= n else s[: n - 1] + "…"


def _flat(s: str) -> str:
    """去掉所有空白，用于跨行/带噪声的标签与链接匹配。"""
    return re.sub(r"\s+", "", s)


_META_LINE = re.compile(
    r"(刚刚|\d+\s*(秒|分钟|小时|天)前|昨天|前天|\d{1,2}\s*[-/月]\s*\d{1,2}\s*日?)"
    r".{0,12}回复\s*$"
)

# 纯界面元素，不参与"拆散数字"的拼接
UI_LINE = re.compile(
    r"^(UP主.*|点我.*|查看对话|展开|收起|共?\d+条回复.*|\d+条回复.*|热评|热门评论|按热度|按时间|"
    r"简介|评论详情|评论\s*\d+|点我发弹幕|弹|置顶|关注|\+关注)$"
)


def _add_concat(res: "ImageResult", lines: list[Line], bi: int, value: str,
                runs: list[str], evidence: str, ocr: float, delta: float) -> None:
    n = len(value)
    if n < 5:
        return
    expr = "+".join(runs)
    if n <= 7:
        score, why = 0.55, f"疑似把编号拆成数字藏进句子（{expr} 顺序拼接）"
    else:
        score, why = 0.30, f"拼接后 {n} 位（{expr}），按规则归 pixiv/待定"
    anchor = next((l for l in lines if l.text in evidence or evidence in l.text), lines[0])
    res.cands.append(Cand(
        kind="concat", value=value, score=max(0.0, score + delta), reason=why,
        evidence=evidence, line_idx=lines.index(anchor) if anchor in lines else -1,
        block_idx=bi, ocr=ocr,
    ))


# ---------------------------------------------------------------- 主流程

def extract(lines: list[Line], mode: str = "jm") -> ImageResult:
    lines = [Line(text=normalize(l.text), score=l.score, box=l.box) for l in lines]
    lines = [l for l in lines if l.text]
    res = ImageResult(path=Path(""), lines=lines, blocks=[], mode=mode)
    blocks = build_blocks(lines)
    res.blocks = blocks

    img_text = "\n".join(l.text for l in lines)
    img_jm = _has(img_text, JM_KW)
    img_x = _has(img_text, X_KW)
    img_pixiv = _has(img_text, PIXIV_KW)

    line_to_block = {}
    for bi, b in enumerate(blocks):
        for l in b.lines:
            line_to_block[id(l)] = bi

    def add(kind: str, value: str, score: float, reason: str, line: Line, bi: int):
        anchor = line
        if value not in (line.text or ""):
            for cand_line in (blocks[bi].lines if 0 <= bi < len(blocks) else []):
                if value in cand_line.text:
                    anchor = cand_line
                    break
        res.cands.append(Cand(
            kind=kind, value=value, score=max(0.0, min(0.99, score)),
            reason=reason, evidence=anchor.text,
            line_idx=lines.index(anchor) if anchor in lines else -1,
            block_idx=bi, ocr=anchor.score,
        ))

    # ---------- 1) URL / 显式标签（在去掉空白的整段文本上找，能抗 OCR 断行与噪声） ----------
    def add_pixiv(kind: str, val: str, sc: float, why: str, line: Line, bi: int) -> None:
        """pixiv 画师ID 下限 6 位、插画ID 下限 8 位；不够就降级成待定。"""
        need = ARTIST_MIN if kind == "pixiv_artist" else ART_MIN
        if len(val) < need:
            name = "画师ID" if kind == "pixiv_artist" else "插画ID"
            add("number", val, 0.45,
                f"{why}但只有 {len(val)} 位（pixiv {name}应 {need} 位以上），疑似 OCR 漏位或实为 JM 号",
                line, bi)
        else:
            add(kind, val, sc, why, line, bi)

    for bi, b in enumerate(blocks):
        flat = b.plain
        for kind, sc, why, rx in LABELS:
            for m in rx.finditer(flat):
                if kind.startswith("pixiv"):
                    add_pixiv(kind, m.group(1), sc, why, b.lines[0], bi)
                else:
                    add(kind, m.group(1), sc, why, b.lines[0], bi)
        for m in URL_PIXIV_FUZZY.finditer(flat):
            kind = "pixiv_art" if m.group("kind").lower().startswith(("art", "i")) else "pixiv_artist"
            add_pixiv(kind, m.group("id"), 0.96, "pixiv 链接（OCR 有噪声已容错）", b.lines[0], bi)
        if not URL_PIXIV_FUZZY.search(flat):
            for m in URL_ARTWORD.finditer(flat):
                add_pixiv("pixiv_art", m.group(1), 0.88, "出现 artworks 路径", b.lines[0], bi)
            for m in URL_USERWORD.finditer(flat):
                add_pixiv("pixiv_artist", m.group(1), 0.88, "出现 users 路径", b.lines[0], bi)
        for m in URL_PIXIV.finditer(b.plain):
            rest = m.group("rest")
            kind, pid = _parse_pixiv(rest)
            if not pid:
                continue
            anchor = b.lines[0]
            if kind == "artwork":
                add_pixiv("pixiv_art", pid, 0.97, "pixiv 插画链接", anchor, bi)
            else:
                add_pixiv("pixiv_artist", pid, 0.97, "pixiv 画师主页链接", anchor, bi)
        for m in URL_X.finditer(flat):
            u = m.group("u")
            if u.lower() in X_RESERVED:
                continue
            add("x_user", u, 0.95, "x.com/twitter 链接", b.lines[0], bi)

    # ---------- 2) @handle ----------
    for i, l in enumerate(lines):
        bi = line_to_block.get(id(l), -1)
        b = blocks[bi] if 0 <= bi < len(blocks) else None
        for m in HANDLE.finditer(l.text):
            u = m.group(1)
            if len(u) < 3 or not re.search(r"[A-Za-z]", u):
                continue
            sc, why = 0.82, "@ 开头用户名"
            if u.isdigit():
                sc, why = 0.45, "@ 后是纯数字，可能是误识别"
            if _looks_like_domain(l.text, m.start()):
                continue
            if X_KW and _has(b.plain if b else "", X_KW):
                sc = min(0.95, sc + 0.05)
                why += "（同段提到平台）"
            add("x_user", u, sc, why, l, bi)

    # ---------- 3) 无 @ 的 X 用户名 ----------
    for i, l in enumerate(lines):
        bi = line_to_block.get(id(l), -1)
        b = blocks[bi] if 0 <= bi < len(blocks) else None
        btxt = b.plain if b else ""
        for m in X_TEXT.finditer(l.text):
            name = m.group(1)
            if name.lower() in X_NOT_NAME or name.lower() in X_RESERVED:
                continue
            if re.fullmatch(r"\d+", name):
                continue
            add("x_user", name, 0.68, "平台关键词 + 用户名（无 @）", l, bi)

    # ---------- 4) 纯数字：JM / pixiv ----------
    for i, l in enumerate(lines):
        bi = line_to_block.get(id(l), -1)
        b = blocks[bi] if 0 <= bi < len(blocks) else None
        btxt = b.plain if b else l.text
        standalone = is_digits_line(l.text)
        tiny_badge = _is_ui_badge(l, lines)
        block_kw = _has(btxt, JM_KW)
        for m in NUM.finditer(l.text):
            raw = m.group()
            if _inside_url(l.text, m.start()):
                continue
            if _adjacent_symbol(l.text, m.start(), m.end()):
                continue
            n = clean_number(raw)
            if not n:
                continue
            left = l.text[m.start() - 1] if m.start() > 0 else ""
            right = l.text[m.end()] if m.end() < len(l.text) else ""
            kw_pre = _kw_prefix(l.text[: m.start()])
            # 紧挨着 年/月/日 的数字是日期碎片，不是编号
            if (right and right in "年月日") or (left and left in "年月日"):
                continue
            # 数字被夹在字母中间（Sunl12133）→ 昵称，不是编号
            glued_word = (not kw_pre) and (
                (left.isascii() and left.isalpha()) or (right.isascii() and right.isalpha()))
            L = len(n)
            if tiny_badge and standalone and not block_kw:
                continue  # 'CD.' 充电徽章小字，直接跳过
            if n.startswith("0") and 5 <= L <= 7 and not kw_pre:
                continue  # 前导 0 的 5-7 位多半是 'CD.' 充电编号，不是 JM 号
            if glued_word:
                continue
            if NOISE_ID.search(l.text):
                continue  # 抖音号/QQ号/手机号 之类
            if 5 <= L <= 7:
                if mode == "pixiv":
                    # 人工归到 pixiv 的图：6-7 位当画师（用户）ID 候选，5 位不管
                    if L >= ARTIST_MIN:
                        add("pixiv_artist", n, 0.42,
                            "人工归入 pixiv，按 6-7 位数字当画师ID候选", l, bi)
                else:
                    sc, why = _score_jm(n, l.text, btxt, bool(img_jm), standalone, tiny_badge, kw_pre)
                    add("jm", n, sc, why, l, bi)
            elif L >= 8:
                glued_name = _glued_to_name(l.text, m.end())
                if glued_name:
                    continue
                if mode == "pixiv":
                    # 人工归到 pixiv 的图：8 位以上数字直接当插画 ID 候选
                    add("pixiv_art", n, 0.62, "人工归入 pixiv，按 8 位以上数字判定", l, bi)
                elif mode == "jm":
                    add("number", n, 0.30, "8 位以上，JM 场景下更像其它号码", l, bi)
                elif not block_kw and not _has(btxt, PIXIV_KW):
                    add("number", n, 0.35, "8位以上但无 pixiv/JM 线索，归属待定", l, bi)
                else:
                    sc, why = _score_pixiv(n, l.text, btxt, bool(img_pixiv), bool(img_jm))
                    add("pixiv_art", n, sc, why, l, bi)

    # ---------- 5) 拆散的数字（关键词块里没有连续 5-7 位） ----------
    for bi, b in enumerate(blocks):
        btxt = b.plain
        if not (_has(btxt, JM_KW) or _has(btxt, JM_KW_WEAK)):
            continue
        all_runs = NUM.findall(btxt)
        if any(5 <= len(r) <= 7 for r in all_runs):
            continue

        rows: list[tuple[Line, list[str]]] = []
        for l in b.lines:
            if _META_LINE.search(l.text) or UI_LINE.match(l.text.strip()):
                continue
            clean = UI_NUM_RE.sub(" ", l.text)
            rs = [r for r in NUM.findall(clean) if len(r) <= 4]
            if rs:
                rows.append((l, rs))
        if not rows:
            continue
        all_runs = [r for _, rs in rows for r in rs]
        # 至少 3 段数字、或 2 段但合计 ≥6 位，才像"拆散藏号"
        if len(all_runs) < 3 and (len(all_runs) < 2 or sum(len(r) for r in all_runs) < 6):
            continue

        ocr_min = min(x.score for x in b.lines)
        # 单行 + 相邻行窗口（例如把一句话拆成两行时也能拼回完整编号）
        seen: set[str] = set()
        n = len(rows)
        for i in range(n):
            for j in range(i + 1, min(i + 5, n) + 1):
                rs = [r for _, rr in rows[i:j] for r in rr]
                if len(rs) < 2 and len(rs[0]) < 5:
                    continue
                value = "".join(rs)
                if value in seen:
                    continue
                seen.add(value)
                ev = _clip(" ".join(rows[k][0].text for k in range(i, j)))
                _add_concat(res, lines, bi, value, rs, ev, ocr_min if j - i > 1 else rows[i][0].score,
                            -0.05 if j - i > 1 else 0.0)

    # ---------- 6) 画师名 ----------
    for bi, b in enumerate(blocks):
        flat = b.plain
        for rx in ARTIST_NAME_FLAT:
            for m in rx.finditer(flat):
                name = m.group(1).strip(" .-—_")
                if name and name.lower() not in _NAME_STOP and not name.isdigit():
                    add("artist_name", name, 0.85, "画师名标注", b.lines[0], bi)

    for i, l in enumerate(lines):
        bi = line_to_block.get(id(l), -1)
        for rx in ARTIST_NAME:
            for m in rx.finditer(l.text):
                name = m.group(1).strip(" .-—_")
                if not name or name.lower() in X_NOT_NAME or len(name) < 2:
                    continue
                if _has(name, ["回复", "点赞", "作者", "画师"]):
                    continue
                if name.startswith("@"):
                    handle = name[1:]
                    if len(handle) >= 3 and re.search(r"[A-Za-z]", handle):
                        add("x_user", handle, 0.90, "作者:@用户名", l, bi)
                    continue
                add("artist_name", name, 0.6, "上下文出现画师/作者", l, bi)

    res.cands = _postprocess(res.cands, mode)
    res.cands = _dedupe(res.cands)

    # 按模式只留本类型的结果，并把置信度整体抬一点（人工已经分好类了）
    boost = MODE_BOOST.get(mode, 0.0)
    if boost:
        for c in res.cands:
            if (mode == "jm" and c.kind == "jm") or \
               (mode == "pixiv" and c.kind.startswith("pixiv")) or \
               (mode == "x" and c.kind == "x_user"):
                c.score = min(0.99, c.score + boost)
    keep = MODE_KINDS[mode]
    res.cands = [c for c in res.cands if c.kind in keep]
    return res


def _postprocess(cands: list[Cand], mode: str = "jm") -> list[Cand]:
    """收尾修饰：丢掉明显是 OCR 多认/少认的孪生号码，并解决 画师ID/插画ID 打架。"""
    jm_vals = {c.value for c in cands if c.kind == "jm"}
    # 同一个数字既被标成画师ID又被标成插画ID → 以标注更明确的那条为准
    art = {c.value: c.score for c in cands if c.kind == "pixiv_art"}
    artist = {c.value: c.score for c in cands if c.kind == "pixiv_artist"}
    conflict = {v for v in art if v in artist}
    pixiv_vals = set(art) | set(artist)
    number_vals = {c.value for c in cands if c.kind == "number"}

    out: list[Cand] = []
    for c in cands:
        if c.kind in ("pixiv_art", "pixiv_artist") and c.value in conflict:
            keep_art = art[c.value] >= artist[c.value]
            if (c.kind == "pixiv_art") != keep_art:
                continue
        # 已被「画师ID/插画ID」标注的数字，不要再算成 JM
        if c.kind == "jm" and c.value in pixiv_vals:
            continue
        # 位数不达标的 pixiv 标注候选已降级为"待定"，别再同时当 JM
        if c.kind == "jm" and c.value in number_vals:
            continue
        # '612187°' 被认成 '6121870'：7 位且去掉末位 0 后正好有同名候选 → 丢掉
        if c.kind == "jm" and len(c.value) == 7 and c.value.endswith("0") and c.value[:-1] in jm_vals:
            continue
        # 分数太低的 5-7 位数字多半是噪声，降级到"待定"而不是当 JM
        if c.kind == "jm" and c.score < 0.30:
            c.kind = "number"
            c.reason = "5-7位数字但上下文噪声多，" + c.reason
        out.append(c)
    return out


def _parse_pixiv(rest: str) -> tuple[str | None, str | None]:
    r = rest.strip("/")
    r = re.sub(r"^(?:en|zh|ja|ko|zh-tw)/", "", r)
    m = re.search(r"(?:artworks?|artwork|i)/(\d+)", r, re.I)
    if m:
        return "artwork", m.group(1)
    m = re.search(r"users?/(\d+)", r, re.I)
    if m:
        return "artist", m.group(1)
    m = re.search(r"illust_id=(\d+)", r, re.I)
    if m:
        return "artwork", m.group(1)
    m = re.search(r"member\.php\?(?:.*&)?id=(\d+)", r, re.I)
    if m:
        return "artist", m.group(1)
    m = re.fullmatch(r"(\d{6,})", r)
    if m:
        return "artwork", m.group(1)   # pixiv.re/12345678
    return None, None


def _looks_like_domain(text: str, at: int) -> bool:
    tail = text[at: at + 40].lower()
    return any(tail.split("@")[-1].endswith(d) for d in (".com", ".cn", ".net", ".org", ".jp"))


def _inside_url(text: str, pos: int) -> bool:
    left = text[max(0, pos - 60):pos].lower()
    if "/" not in left:
        return False
    return bool(re.search(r"(pixiv|twitter|x)\.(net|com|re|me)/[^\s]*$", left))


def _adjacent_symbol(text: str, s: int, e: int) -> bool:
    """#123 / @123 / 1234567890123 这种带符号的号码不像 JM。"""
    if s > 0 and text[s - 1] in "#":
        return True
    if e < len(text) and text[e] in "%":
        return True
    return False


def _is_ui_badge(line: Line, lines: list[Line]) -> bool:
    """B 站右上的 'CD.' 充电徽章小字（如 001387），不是编号。"""
    if not line.text.strip().replace(".", "").isdigit():
        return False
    hs = sorted(l.h for l in lines)
    med = hs[len(hs) // 2] if hs else 1
    return line.h < 0.62 * med


def _score_jm(n: str, line_text: str, block_text: str, img_has_kw: bool,
              standalone: bool, tiny: bool, kw_pre: bool = False) -> tuple[float, str]:
    sc, why = 0.42, "5-7位数字"
    if standalone:
        sc += 0.20
        why = "整行只有数字"
    if kw_pre:
        sc += 0.22
        why += "，前面紧跟 jm/号 等前缀"
    elif _has(line_text, JM_KW):
        sc += 0.26
        why += "，同句有JM关键词"
    elif _has(block_text, JM_KW):
        sc += 0.12
        why += "，同段有JM关键词"
    elif img_has_kw:
        sc += 0.04
        why += "，整图有JM关键词"
    if len(n) >= 6:
        sc += 0.04
    if line_text.startswith("置顶"):
        sc += 0.10
        why += "，置顶评论正文"
    body = _strip_quote_prefix(line_text)
    if NOISE_CJK.search(body) and not standalone and not kw_pre:
        sc -= 0.20
        why += "，同行含日期/次数等噪声"
    if n.startswith("0") and not kw_pre:
        sc -= 0.22
        why += "，前导0（JM编号一般不会）"
    if tiny:
        sc -= 0.25
        why += "，字号偏小疑似界面徽章"
    if line_text.strip() in (n, "#" + n):
        sc += 0.05
    return sc, why


def _score_pixiv(n: str, line_text: str, block_text: str,
                 img_pixiv: bool, img_jm: bool, glued_name: bool = False) -> tuple[float, str]:
    sc, why = 0.45, "8位以上数字"
    if _has(block_text, PIXIV_KW):
        sc += 0.22
        why += "，同段提到 pixiv/画师"
    elif img_pixiv:
        sc += 0.08
        why += "，整图提到 pixiv"
    if len(n) == 8:
        sc += 0.05
    if DATE_RE.search(line_text):
        sc -= 0.30
        why += "，疑似日期"
    if len(n) >= 10:
        sc -= 0.15
        why += "，位数过长"
    if glued_name:
        sc -= 0.20
        why += "，紧跟昵称/中文，疑似其它平台ID"
    if img_jm and not img_pixiv:
        sc -= 0.05
    return sc, why


def _kw_prefix(pre: str) -> bool:
    p = pre.strip().lower()
    return bool(re.search(r"(jm|禁漫|18comic|车号|编号|号|no\.?)[\s:：=\-]*$", p))


_QUOTE_PREFIX = re.compile(r"^回复\s*[^:：]{1,20}[:：]\s*")


def _strip_quote_prefix(text: str) -> str:
    """'回复某某:1234567' 开头的 1234567 是真编号，不该被"回复"两字判成噪声。"""
    return _QUOTE_PREFIX.sub("", text.strip())


def _glued_to_name(text: str, end: int) -> bool:
    """数字后面紧跟 '·' / '-' / 中文，说明它是昵称的一部分（如 2558245898·地上的月形）。"""
    rest = text[end:]
    if not rest:
        return False
    ch = rest[0]
    if "\u4e00" <= ch <= "\u9fff":
        return True
    if ch in "·-—_":
        nxt = rest[1:2]
        return bool(nxt) and "\u4e00" <= nxt <= "\u9fff"
    return False


def _dedupe(cands: list[Cand]) -> list[Cand]:
    best: dict[tuple[str, str], Cand] = {}
    for c in cands:
        k = (c.kind, c.value.lower())
        if k not in best or c.score > best[k].score:
            best[k] = c
    return sorted(best.values(), key=lambda c: (c.kind, -c.score))

