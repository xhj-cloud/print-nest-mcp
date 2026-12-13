# -*- coding: utf-8 -*-
"""流道板件生成器: 相同小件 -> 高达板件式整板

一块板 = 矩形边框(环) + N 份相同零件 + 水口连接 + 左下角编号舌板(tab)。
零件保持平放姿态(长轴=Y, 底面在 z=0); 边框/水口/tab 同贴打印床。
编号阴刻在 tab 顶面(默认 0.4mm, 与现行标识标准一致)。

网格布局: 每行零件横向并排(沿X), 行沿Y堆叠; 每行最左/最右零件用水口
连到边框, 行内相邻零件互连 —— 形成"梯级"连接树, 每个零件都有到边框
的力路径。数量超出一板可容纳时自动分板(每板刻同一编号)。
"""
import math
import re
import numpy as np
import trimesh
from trimesh.creation import box, extrude_polygon
from shapely.geometry import Polygon
from shapely.ops import unary_union

from nest_labels import text_solid, LabelError, BOLD_BUFFER

DEFAULTS = dict(
    frame_w=4.0,      # 板框宽度 mm
    frame_h=2.0,      # 板框高度 mm
    pad=3.0,          # 网格与框内壁间隙 mm
    gap=4.0,          # 零件之间间隙 mm
    gate_w=1.5,       # 水口宽度 mm
    gate_h=1.5,       # 水口高度 mm
    gate_bite=0.5,    # 水口嵌入框/零件的深度 mm
    tab_text_h=2.6,   # 编号字高 mm
    num_depth=0.4,    # 编号阴刻深度 mm
    bed_limit=375.0,  # 单板最大边长 mm (400床-2x10边距-余量)
)

GATE_OVERLAP = 0.5  # 水口两端各嵌入 0.5mm, 保证布尔并集有实体重叠


def kind_id_of(name):
    """'301x2.stl' / '324x2' -> '301'"""
    m = re.match(r"\s*(\d+)", str(name))
    return m.group(1) if m else str(name)


def _tab_size(text, p):
    th = p["tab_text_h"]
    tab_h = th + 4.0
    tab_w = max(12.0, 0.62 * th * len(text) + 6.0)
    return tab_w, tab_h


def _grid_for(count, w, h, p):
    """给定板内件数 count, 找能放进 bed_limit 的 (cols, rows); 不行返回 None"""
    rim = p["frame_w"] + p["pad"]
    lim = p["bed_limit"]
    start = math.ceil(math.sqrt(count))
    order = list(range(start, count + 1)) + list(range(1, start))
    for cols in order:
        rows = math.ceil(count / cols)
        W = cols * w + (cols - 1) * p["gap"] + 2 * rim
        H = rows * h + (rows - 1) * p["gap"] + 2 * rim
        if W <= lim and H <= lim:
            return cols, rows, W, H
    return None


def plan(qty, w, h, p):
    """规划: 每板件数 c / 板数 n / 各板件数分布 / 网格形状"""
    if qty < 2:
        raise ValueError(f"数量 {qty} < 2, 不做板件")
    for c in range(qty, 0, -1):
        g = _grid_for(c, w, h, p)
        if g:
            cols, rows, W, H = g
            n = math.ceil(qty / c)
            base, rem = divmod(qty, n)
            counts = [base + 1 if i < rem else base for i in range(n)]
            return dict(per_plate=c, n_plates=n, counts=counts, cols=cols, rows=rows)
    raise LabelError(f"单件 {w:.0f}x{h:.0f}mm 超出板件上限 {p['bed_limit']}mm")


def split_copies(qty, c):
    n = math.ceil(qty / c)
    base, rem = divmod(qty, n)
    return [base + 1 if i < rem else base for i in range(n)]


def _rect(x0, y0, x1, y1):
    return Polygon([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])


def build_plate(template, count, text, p=None, engrave=True):
    """生成一块流道板件.

    template: 已摆平(长轴=Y, 包围盒角在原点)的零件网格
    count:    本板件数 (2..qty)
    text:     角上编号文字 (如 '301')
    返回: (plate_mesh, meta)  plate 已包围盒角归零, 水密
    """
    p = {**DEFAULTS, **(p or {})}
    # 预处理: 绕序不一致/不水密的源件(如 1123x8)先修复, 否则 manifold 布尔拒算
    src = template.copy()
    if not (src.is_winding_consistent and src.is_watertight):
        src.process(validate=True)
        src.fill_holes()
        src.merge_vertices()
    ext = src.extents
    w, h, t = float(ext[0]), float(ext[1]), float(ext[2])
    g = _grid_for(count, w, h, p)
    if g is None:
        raise LabelError(f"{count} 件 {w:.0f}x{h:.0f} 放不下")
    cols, rows, W, H = g
    rim = p["frame_w"] + p["pad"]
    tab_w, tab_h = _tab_size(text, p)
    H_total = H + tab_h          # tab 向 -Y 凸出
    z_top = p["frame_h"]

    # ---- 1. 零件副本 ----
    copies = []
    pos = []                     # (x0, y0) 每份零件包围盒左下角
    for r in range(rows):
        for c in range(cols):
            if len(pos) >= count:
                break
            x0 = rim + c * (w + p["gap"])
            y0 = rim + r * (h + p["gap"])
            pos.append((x0, y0))
            m = src.copy()
            m.apply_translation([x0, y0, 0])
            copies.append(m)
    # 按行重组 pos (上面的顺序即行优先)
    rows_pos = [pos[i * cols:(i + 1) * cols] for i in range(rows)]
    rows_pos = [rp for rp in rows_pos if rp]

    # ---- 2. 边框环 + 编号 tab (一个挤出实体) ----
    ring = _rect(0, 0, W, H).difference(_rect(p["frame_w"], p["frame_w"],
                                              W - p["frame_w"], H - p["frame_w"]))
    # tab 与底边框重叠 1mm, 保证并集为干净单多边形
    tab = _rect(0, -tab_h, tab_w, 1.0)
    poly = unary_union([ring, tab])
    if poly.geom_type != "Polygon":
        polys = list(poly.geoms) if poly.geom_type == "MultiPolygon" else [poly]
        frame_solid = trimesh.util.concatenate([extrude_polygon(q, z_top) for q in polys])
    else:
        frame_solid = extrude_polygon(poly, z_top)

    # ---- 3. 水口 ----
    gates = []
    gw, gh, bite = p["gate_w"], p["gate_h"], GATE_OVERLAP
    for rp in rows_pos:
        ycen = rp[0][1] + h / 2
        xs = sorted(rp)
        for i in range(len(xs) - 1):                 # 行内相邻互连
            xa, xb = xs[i][0] + w, xs[i + 1][0]
            gates.append(_gate_box(xa - bite, xb + bite, ycen, gh, gw))
        x0, _ = xs[0]
        xl, _ = xs[-1]
        gates.append(_gate_box(p["frame_w"] - bite, x0 + bite, ycen, gh, gw))    # 左->框
        gates.append(_gate_box(xl + w - bite, W - p["frame_w"] + bite, ycen, gh, gw))  # 右->框
    gate_solids = gates

    # ---- 4. 并集 ----
    solids = [frame_solid] + copies + gate_solids
    plate = trimesh.boolean.union(solids, engine="manifold")

    # ---- 5. 编号阴刻在 tab 顶面 ----
    if engrave and text:
        try:
            txt = text_solid(text, p["tab_text_h"], p["num_depth"] + 0.2, BOLD_BUFFER)
            tx = tab_w / 2
            ty = -tab_h / 2
            tz = z_top - p["num_depth"]
            txt.apply_translation([tx, ty, tz])
            plate = trimesh.boolean.difference([plate, txt], engine="manifold")
        except ValueError:
            txt = text_solid(text, p["tab_text_h"], p["num_depth"] + 0.2, BOLD_BUFFER)
            txt.apply_translation([tab_w / 2, -tab_h / 2, z_top - p["num_depth"]])
            plate = trimesh.boolean.difference([plate, txt], engine="manifold",
                                               check_volume=False)
        except LabelError:
            pass  # 刻字失败不废板, 回退无字版

    plate.merge_vertices()
    if not plate.is_watertight:
        raise LabelError("板件布尔后不水密")
    plate.apply_translation(-plate.bounds[0])   # 包围盒角归零
    return plate, dict(W=W, H=H_total, count=count, text=text, cols=cols, rows=rows)


def _gate_box(x0, x1, ycen, gh, gw):
    """水口: x 向桥梁 (两端各含嵌入量), 截面 gw(y) x gh(z), 底面贴床"""
    L = x1 - x0
    b = box(extents=[L, gw, gh])
    b.apply_translation([(x0 + x1) / 2, ycen, gh / 2])
    return b


def build_kind_plates(template, qty, text, p=None):
    """整构件规划+逐板生成. 返回 (meshes, meta_list); 相同件数的板只生成一次."""
    p = {**DEFAULTS, **(p or {})}
    ext = template.extents
    w, h = float(ext[0]), float(ext[1])
    pl = plan(qty, w, h, p)
    counts = split_copies(qty, pl["per_plate"])
    meshes, metas = [], []
    cache = {}
    for k in counts:
        if k not in cache:
            cache[k] = build_plate(template, k, text, p)
        m, meta = cache[k]
        meshes.append(m)
        metas.append(meta)
    # 同一件数的多块板是同一网格 -> 返回去重网格 + 每网格数量
    uniq, uniq_meta, uniq_n = [], [], []
    seen = {}
    for m, meta in zip(meshes, metas):
        key = meta["count"]
        if key in seen:
            uniq_n[seen[key]] += 1
        else:
            seen[key] = len(uniq)
            uniq.append(m)
            uniq_meta.append(meta)
            uniq_n.append(1)
    return dict(plan=pl, meshes=uniq, metas=uniq_meta, n_each=uniq_n,
                total_qty=qty, text=text)