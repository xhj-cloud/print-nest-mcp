# -*- coding: utf-8 -*-
"""排版零件加标识字: 阴刻(engrave)/阳刻(emboss) 文件名编号到实体上。

    from nest_labels import add_label, label_text_of
    m2 = add_label(mesh, "324x2", mode="emboss")

原理: fontTools 取字形轮廓(Bezier 展平) -> 包含深度 even-odd 合成含孔多边形 ->
extrude_polygon 成文字实体 -> 贴到零件最大侧立面(避开贴板底面) -> manifold 布尔。
失败抛 LabelError, 调用方可回退无字版。
"""
import re
import numpy as np
import trimesh
from trimesh.creation import extrude_polygon
from shapely.geometry import Polygon, Point
from shapely.affinity import translate
from shapely.ops import unary_union
from fontTools.ttLib import TTFont
from fontTools.pens.basePen import BasePen

FONT_CANDIDATES = [   # (路径, ttc索引): 首选 Bold 字重, 笔画更粗才切得出来
    ("/System/Library/Fonts/Helvetica.ttc", 1),
    ("/System/Library/Fonts/Supplemental/Arial Bold.ttf", 0),
    ("/System/Library/Fonts/Helvetica.ttc", 0),
]
BOLD_BUFFER = 0.12   # 字形外扩加粗(mm/侧): 笔画 ~0.26->~0.5mm, 又不至于糊死字腔


class LabelError(Exception):
    pass


_font = None
_upm = None


def _load_font():
    global _font, _upm
    if _font is None:
        for p, idx in FONT_CANDIDATES:
            try:
                f = TTFont(p, fontNumber=idx)
                if f.getBestCmap():
                    _font, _upm = f, f["head"].unitsPerEm
                    return
            except Exception:
                continue
        raise LabelError("找不到可用 TTF 字体")


def label_text_of(filename: str) -> str:
    """文件名取编号: 324x2.stl -> '324x2'; 8326x1带螺栓孔.stl -> '8326x1'"""
    stem = filename.replace("\\", "/").rsplit("/", 1)[-1]
    stem = re.sub(r"\.(stl|skp|3mf)$", "", stem, flags=re.I)
    m = re.match(r"(\d+[xX]?\d*)", stem)
    return m.group(1) if m else stem[:8]


# ---------- 字形轮廓 ----------

def _bez2(p0, p1, p2, t):
    u = 1 - t
    return (u*u*p0[0] + 2*u*t*p1[0] + t*t*p2[0], u*u*p0[1] + 2*u*t*p1[1] + t*t*p2[1])


def _bez3(p0, p1, p2, p3, t):
    u = 1 - t
    return (u**3*p0[0] + 3*u*u*t*p1[0] + 3*u*t*t*p2[0] + t**3*p3[0],
            u**3*p0[1] + 3*u*u*t*p1[1] + 3*u*t*t*p2[1] + t**3*p3[1])


class _FlattenPen(BasePen):
    def __init__(self, glyphset, res=10):
        super().__init__(glyphset)
        self.res = res
        self.rings = []
        self._cur = None

    def _moveTo(self, pt):
        self._cur = [pt]

    def _lineTo(self, pt):
        self._cur.append(pt)

    def _curveToOne(self, b1, b2, b3):
        p0 = self._cur[-1]
        for i in range(1, self.res + 1):
            self._cur.append(_bez3(p0, b1, b2, b3, i / self.res))

    def _qCurveToOne(self, b1, b2):
        p0 = self._cur[-1]
        for i in range(1, self.res + 1):
            self._cur.append(_bez2(p0, b1, b2, i / self.res))

    def _closePath(self):
        if self._cur and self._cur[0] != self._cur[-1]:
            self._cur.append(self._cur[0])
        if self._cur and len(self._cur) > 2:
            self.rings.append(self._cur)
        self._cur = None

    _endPath = _closePath


def _char_polys(ch, h, b=0.0):
    """字符 -> (shapely 含孔多边形 or None, advance宽); b=外扩加粗量"""
    _load_font()
    gname = _font.getBestCmap().get(ord(ch))
    if gname is None:
        return None, h * 0.5
    gs = _font.getGlyphSet()
    pen = _FlattenPen(gs)
    gs[gname].draw(pen)
    s = h / _upm
    rings = [Polygon([(x*s, y*s) for (x, y) in r]) for r in pen.rings]
    rings = [r for r in rings if r.is_valid and r.area > 1e-9]
    if not rings:
        return None, h * 0.5
    # 包含深度: 偶=实体 奇=孔 (用环自身顶点测试, 避免 representative_point 落错区)
    depth = [sum(1 for j, o in enumerate(rings)
                 if j != i and o.contains(Point(r.exterior.coords[0])))
             for i, r in enumerate(rings)]
    solid = unary_union([r for r, d in zip(rings, depth) if d % 2 == 0])
    for r, d in zip(rings, depth):
        if d % 2 == 1:
            solid = solid.difference(r)
    if b:
        solid = solid.buffer(b, join_style=1)  # 圆角外扩: 笔画加粗且字腔不糊
    return solid, gs[gname].width * s


# ---------- 文字实体 ----------

def text_solid(text, h, depth, b=0.0):
    """整串文字实体: 水平/垂直居中, 沿 +Z 挤出 depth; b=字形加粗量"""
    polys, x = [], 0.0
    for ch in text:
        p, adv = _char_polys(ch, h, b)
        if p is not None and not p.is_empty:
            polys.append(translate(p, x, 0))   # 逐字排布
        x += adv + h * 0.10 + 2 * b
    if not polys:
        raise LabelError(f"文字 '{text}' 无可提取轮廓")
    merged = unary_union(polys)
    minx, miny, maxx, maxy = merged.bounds     # 按实际包围盒居中
    merged = translate(merged, -(minx + maxx) / 2, -(miny + maxy) / 2)
    geoms = merged.geoms if merged.geom_type == "MultiPolygon" else [merged]
    solids = []
    for g in geoms:
        g = g.buffer(0)  # 修自交
        if g.is_empty or g.area < 1e-9:
            continue
        parts = list(g.geoms) if g.geom_type == "MultiPolygon" else [g]
        for p in parts:
            if p.area > 1e-9:
                solids.append(extrude_polygon(p, height=depth))
    if not solids:
        raise LabelError("文字挤出为空")
    return trimesh.util.concatenate(solids)


# ---------- 选面 ----------

def _best_face(mesh):
    """最大侧立面簇, 法向偏好 上>侧>下(底面最后)"""
    n, a = mesh.face_normals, mesh.area_faces
    groups = {}
    for fi in range(len(n)):
        groups.setdefault((tuple(np.round(n[fi], 2)),
                           round(float(np.dot(n[fi], mesh.triangles_center[fi])), 2)), []).append(fi)
    cand = []
    for (key, off), fis in groups.items():
        nv = np.array(key)
        if abs(nv[1]) > 0.5:      # 长轴端面, 太小且不利读字
            continue
        cand.append([sum(a[fi] for fi in fis), nv, off])
    if not cand:
        raise LabelError("找不到可贴字的侧面")
    cand.sort(key=lambda c: -c[0])
    big = [c for c in cand if c[0] >= 0.35 * cand[0][0]]

    def score(c):
        return 2 if c[1][2] > 0.7 else (1 if abs(c[1][0]) > 0.7 else 0)
    big.sort(key=lambda c: (-score(c), -c[0]))
    return big[0]


# ---------- 主入口 ----------

def add_label(mesh, text, mode="emboss", depth=None, min_h=1.6):
    """mode: emboss=阳刻(凸) / engrave=阴刻(凹); 返回新水密网格"""
    if mode not in ("emboss", "engrave"):
        raise LabelError(f"mode 须为 emboss/engrave, 得到 {mode!r}")
    depth = depth if depth is not None else (0.4 if mode == "emboss" else 0.3)
    m = mesh.copy()
    m.merge_vertices()
    area, nv, off = _best_face(m)
    fc = m.face_normals @ nv
    off_f = np.einsum("ij,ij->i", m.face_normals, m.triangles_center)
    tris = m.triangles[(np.abs(fc - 1.0) < 0.05) & (np.abs(off_f - off) < 0.05)]
    pts = tris.reshape(-1, 3)
    u = np.array([0.0, 1.0, 0.0])
    v = np.cross(nv, u)
    pu, pv = pts @ u, pts @ v
    du, dv = pu.max() - pu.min(), pv.max() - pv.min()
    h0 = min(0.7 * dv, 0.92 * du / (0.62 * max(len(text), 1)))
    b = BOLD_BUFFER if h0 >= 1.8 else 0.06       # 细高字少加粗, 防糊死字腔
    h = min(0.7 * dv - 2 * b, 0.92 * du / (0.62 * max(len(text), 1) + 0.15))
    if h < min_h:
        raise LabelError(f"面太小: 字高 {h:.1f}mm < {min_h}mm")
    w = nv if mode == "emboss" else -nv          # 挤出方向
    cu, cv = (pu.min() + pu.max()) / 2, (pv.min() + pv.max()) / 2
    center = u * cu + v * cv + nv * off
    R = np.eye(4)
    R[:3, 0], R[:3, 1], R[:3, 2] = u, v, w
    t = center - w * 0.2                          # 底面内嵌0.2
    M = np.eye(4)
    M[:3, :3] = R[:3, :3]
    M[:3, 3] = t
    op = trimesh.boolean.union if mode == "emboss" else trimesh.boolean.difference
    # 加粗量回退重试: 粗笔画布尔失败时逐级减细, 保证至少刻上字
    for bb in (b, 0.06, 0.0):
        txt = text_solid(text, h, depth + 0.2, bb)
        txt.apply_transform(M)
        if not (m.is_watertight and txt.is_watertight):
            continue
        try:
            out = op([m, txt], engine="manifold")
        except ValueError:
            out = op([m, txt], engine="manifold", check_volume=False)
        out.merge_vertices()
        if out.is_watertight:
            return out
    raise LabelError("布尔后不水密")