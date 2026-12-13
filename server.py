#!/usr/bin/env python3
"""print-nest-mcp — 3D 打印自动排版 MCP 服务器（platenest 内核）。

让 AI agent 无需打开切片软件，直接完成「扫描模型库 → 按子文件夹自动排版 →
输出 Creality/Bambu 工程 3MF（排不下自动多板）→ 每板预览图」的流程。

工具列表：
  nest_library   扫描 root 下每个子文件夹的 STL（递归），一个子文件夹出一个
                 排版文件（文件名 = 子文件夹名，如 1.3mf / 83.3mf），一个板
                 排不下自动多开板；支持四周防翘边边距、零件间距、板面尺寸、
                 切片配置模板（从现有 Creality/Bambu 3MF 工程提取）；
                 每板输出预览 PNG；数量为 0 的构件跳过不排。
  nest_stls      把指定的一组 STL 排进单个 3MF（多板）。
  make_runner_plates  流道板件生成器：数量≥2 的相同小件 → 高达板件式整板
                  （矩形边框 + 水口连接 + 左下角编号舌板阴刻编号），再把板件
                  排进 3MF（多床自动扩展）；数量=1 的构件跳过并记录。
  inspect_stl    单个 STL 几何体检：水密 / 尺寸 / 三角面 / 体积 / 包围盒。

数量约定：文件名含 <编号>x<数量>.stl（如 1101x1.stl、911x4.stl）时数量取
文件名后缀，否则为 1；数量 < 1 的构件跳过（记录在汇总里，不打印）。
立放件（长轴=Z）自动放平到 Y 轴后再排（利于打印与排版利用率）。

依赖：mcp<2, platenest, trimesh, numpy, opencv-python-headless（venv 安装）。
"""

from __future__ import annotations

import glob
import json
import os
import re
import zipfile
from typing import Optional

import numpy as np
import trimesh
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("print-nest")

QTY_RE = re.compile(r"(\d+)\s*[xX]\s*(\d+)")
DEFAULT_BED = (400.0, 400.0)


# ---------------- 内部实现（不依赖 MCP 装饰器，便于直接测试） ----------------


def _qty_of(path: str) -> int:
    m = QTY_RE.search(os.path.basename(path))
    return int(m.group(2)) if m else 1


def _settings_from_3mf(path: Optional[str]):
    """从参考 3MF 工程提取 project_settings.config 与 Creality/Bambu 附加配置。"""
    if not path or not os.path.exists(path):
        return b"", {}
    try:
        z = zipfile.ZipFile(path)
    except Exception:
        return b"", {}
    names = z.namelist()
    ps = z.read("Metadata/project_settings.config") if "Metadata/project_settings.config" in names else b""
    owned = {"Metadata/project_settings.config", "Metadata/model_settings.config"}
    extra = {
        n: z.read(n)
        for n in names
        if n.startswith("Metadata/") and n.endswith((".config", ".xml"))
        and "platenest" not in n and n not in owned
    }
    return ps, extra


def _prep_mesh(path: str) -> trimesh.Trimesh:
    m = trimesh.load(path, force="mesh")
    if isinstance(m, trimesh.Scene):
        m = m.dump(concatenate=True)
    if int(np.argmax(m.extents)) == 2:  # 立着的放平: 长轴 Z -> Y
        m.apply_transform(trimesh.transformations.rotation_matrix(-np.pi / 2, [1, 0, 0]))
    m.apply_translation(-m.bounds[0])  # 包围盒角归零
    return m


def _pack(items, bed, margin, spacing, max_height, label_mode="", label_depth=0.0):
    from platenest import Options, Part, Zone, pack

    parts, meshes, rejected, label_warn = [], [], [], []
    for path, qty in items:
        if qty < 1:
            rejected.append((os.path.basename(path), f"数量为{qty}, 跳过"))
            continue
        try:
            m = _prep_mesh(path)
        except Exception as e:  # noqa: BLE001
            rejected.append((os.path.basename(path), f"加载失败: {e}"))
            continue
        if label_mode:
            try:
                from nest_labels import add_label, label_text_of, LabelError
                m = add_label(m, label_text_of(path), mode=label_mode,
                              depth=label_depth or None)
            except Exception as e:  # noqa: BLE001
                label_warn.append((os.path.basename(path), f"{type(e).__name__}: {e}"))
        meshes.append(m)
        parts.append(Part(m.vertices, m.faces, quantity=int(qty),
                          name=os.path.splitext(os.path.basename(path))[0]))
    allowed = []
    if margin > 0:
        allowed = [[(margin, margin), (bed[0] - margin, margin),
                    (bed[0] - margin, bed[1] - margin), (margin, bed[1] - margin)]]
    zone = Zone(width=bed[0], depth=bed[1], allowed=allowed, max_height=max_height)
    opts = Options(spacing=spacing, rotations=(0.0, 90.0, 180.0, 270.0), centre=True)
    result = pack(parts, zone, opts)
    # 上报 packer 自己的拒绝(超尺寸/超高/空网格)，避免静默丢件
    for rej in getattr(result, "rejected", ()) or ():
        name = parts[rej.part].name if 0 <= rej.part < len(parts) else f"part{rej.part}"
        rejected.append((name, rej.reason))
    return result, parts, meshes, zone, opts, rejected, label_warn


def _write_3mf(result, parts, bed, out_path, title, settings, extra, application):
    from platenest.bambu3mf import Instance, MeshObject, write_project

    objs = [MeshObject(p.name, p.vertices, p.triangles) for p in parts]
    insts = [Instance(p.part, p.plate, p.x, p.y, p.angle) for p in result.placements]
    data = write_project(objs, insts, bed_size=bed, project_settings=settings or b"{}",
                         title=title, application=application or "print-nest-mcp",
                         extra_files=extra)
    d = os.path.dirname(os.path.abspath(out_path))
    if d:
        os.makedirs(d, exist_ok=True)
    with open(out_path, "wb") as f:
        f.write(data)
    return len(insts)


def _previews(result, parts, zone, opts, bed, out_dir, name):
    import cv2
    from platenest.preview import render_plate

    os.makedirs(out_dir, exist_ok=True)
    paths = []
    for plate in range(result.plate_count):
        img = render_plate(result, parts, zone, opts, plate, scale=2)
        p = os.path.join(out_dir, f"{name}_板{plate + 1}.png")
        cv2.imwrite(p, img)
        paths.append(p)
    return paths


def _occ_ratio(result, parts, bed):
    """粗略占用率: 各放置件投影包围盒面积和 / (板数*板面积)。"""
    if not result.plate_count:
        return 0.0
    occ = 0.0
    for pl in result.placements:
        v = parts[pl.part].vertices[:, :2]
        a = np.radians(pl.angle)
        r = np.array([[np.cos(a), -np.sin(a)], [np.sin(a), np.cos(a)]])
        v = v @ r.T
        occ += max(0.0, v[:, 0].max() - v[:, 0].min()) * max(0.0, v[:, 1].max() - v[:, 1].min())
    return occ / (result.plate_count * bed[0] * bed[1]) * 100


def nest_library_impl(root, bed_size=DEFAULT_BED, margin=10.0, spacing=5.0,
                      skip_folders=(), output_dir="", settings_3mf="",
                      max_height=400.0, application="Creality_Print V7.3.3.6461 Release",
                      label_mode="", label_depth=0.0):
    bed = (float(bed_size[0]), float(bed_size[1]))
    settings, extra = _settings_from_3mf(settings_3mf)
    out_root = output_dir or os.path.join(root, "nest_output")
    summary = []
    for folder in sorted(os.listdir(root), key=lambda x: (len(x), x)):
        fdir = os.path.join(root, folder)
        if not os.path.isdir(fdir) or folder.startswith(".") or folder in skip_folders:
            continue
        stls = sorted(glob.glob(os.path.join(fdir, "**", "*.stl"), recursive=True))
        if not stls:
            continue
        items = [(p, _qty_of(p)) for p in stls]
        result, parts, meshes, zone, opts, rejected, label_warn = _pack(
            items, bed, margin, spacing, max_height, label_mode, label_depth)
        if not parts:
            summary.append(dict(folder=folder, files=len(stls), qty=0, plates=0,
                                out3mf=None, rejected=rejected, note="无可用件"))
            continue
        out3mf = os.path.join(out_root, f"{folder}.3mf")
        n_inst = _write_3mf(result, parts, bed, out3mf, f"{folder}号排版", settings, extra, application)
        prev = _previews(result, parts, zone, opts, bed, os.path.join(out_root, "预览"), folder)
        summary.append(dict(folder=folder, files=len(parts), qty=sum(p.quantity for p in parts),
                            plates=result.plate_count, instances=n_inst,
                            util=round(_occ_ratio(result, parts, bed), 1),
                            out3mf=out3mf, previews=prev, rejected=rejected,
                            label_warn=label_warn,
                            warnings=result.warnings if hasattr(result, "warnings") else []))
    jp = os.path.join(out_root, "nest_summary.json")
    os.makedirs(out_root, exist_ok=True)
    with open(jp, "w") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1, default=str)
    lines = []
    for s in summary:
        if s.get("plates"):
            lines.append(f"  {s['folder']}: {s['files']}文件/{s['qty']}根 -> {s['plates']}板 "
                         f"利用率{s['util']}% -> {s['out3mf']}"
                         + (f" [拒绝: {s['rejected']}]" if s["rejected"] else ""))
        else:
            lines.append(f"  {s['folder']}: {s.get('note', '跳过/无件')}")
    return "\n".join(lines) + f"\n汇总: {jp}"


def nest_stls_impl(files, bed_size=DEFAULT_BED, margin=10.0, spacing=5.0, out_3mf="nest.3mf",
                   settings_3mf="", max_height=400.0, preview_dir="",
                   application="Creality_Print V7.3.3.6461 Release",
                   label_mode="", label_depth=0.0):
    bed = (float(bed_size[0]), float(bed_size[1]))
    settings, extra = _settings_from_3mf(settings_3mf)
    items = [(p, _qty_of(p)) for p in files]
    result, parts, meshes, zone, opts, rejected, label_warn = _pack(
        items, bed, margin, spacing, max_height, label_mode, label_depth)
    if not parts:
        return f"无可排件: {rejected}"
    n_inst = _write_3mf(result, parts, bed, out_3mf, "批量排版", settings, extra, application)
    prev = _previews(result, parts, zone, opts, bed, preview_dir or os.path.dirname(out_3mf) or ".",
                     os.path.splitext(os.path.basename(out_3mf))[0]) if preview_dir else []
    return (f"{len(parts)}文件/{sum(p.quantity for p in parts)}根 -> {result.plate_count}板, "
            f"{n_inst}实例, 利用率{_occ_ratio(result, parts, bed):.1f}% -> {out_3mf}"
            + (f" [拒绝: {rejected}]" if rejected else "")
            + (f" [标识失败: {label_warn}]" if label_warn else ""))


def inspect_stl_impl(path):
    m = trimesh.load(path, force="mesh")
    if isinstance(m, trimesh.Scene):
        m = m.dump(concatenate=True)
    ext = m.extents
    return (f"{os.path.basename(path)}: tris={len(m.faces)} 水密={m.is_watertight} "
            f"尺寸={ext[0]:.1f}x{ext[1]:.1f}x{ext[2]:.1f}mm 体积={m.volume / 1000:.1f}cm3 "
            f"包围盒={np.round(m.bounds, 1).tolist()}")


def make_runner_plates_impl(files, out_3mf="plates.3mf", bed_size=DEFAULT_BED, margin=10.0,
                            spacing=5.0, max_height=400.0, settings_3mf="", qty_overrides=None,
                            frame_w=4.0, frame_h=2.0, pad=3.0, gap=4.0, gate_w=1.5, gate_h=1.5,
                            num_depth=0.4, bed_limit=375.0, preview_dir="",
                            application="Creality_Print V7.3.3.6461 Release"):
    from platenest import Options, Part, Zone, pack
    from plate_gen import build_kind_plates, kind_id_of

    bed = (float(bed_size[0]), float(bed_size[1]))
    settings, extra = _settings_from_3mf(settings_3mf)
    qo = dict(qty_overrides or {})
    pparams = dict(frame_w=frame_w, frame_h=frame_h, pad=pad, gap=gap, gate_w=gate_w,
                   gate_h=gate_h, num_depth=num_depth, bed_limit=bed_limit)
    parts, skipped, failed, manifest = [], [], [], []
    for path in files:
        base = os.path.basename(path)
        if not os.path.exists(path):
            failed.append((base, "文件缺失")); continue
        qty = int(qo.get(kind_id_of(path), _qty_of(path)))
        if qty < 2:
            skipped.append((base, qty)); continue
        try:
            m = _prep_mesh(path)
            r = build_kind_plates(m, qty, kind_id_of(path), pparams)
        except Exception as e:  # noqa: BLE001
            failed.append((base, f"{type(e).__name__}: {e}")); continue
        for mm, meta, n in zip(r["meshes"], r["metas"], r["n_each"]):
            name = f"{meta['text']}_板{meta['count']}件"
            parts.append(Part(mm.vertices, mm.faces, quantity=int(n), name=name))
            manifest.append(dict(member=kind_id_of(path), file=base, qty=qty,
                                 每板件数=meta["count"], 板数=n,
                                 板尺寸=[round(float(x), 1) for x in mm.extents],
                                 水密=bool(mm.is_watertight)))
    if not parts:
        return f"无可做板件的构件(数量≥2): 跳过{skipped} 失败{failed}"
    allowed = []
    if margin > 0:
        allowed = [[(margin, margin), (bed[0] - margin, margin),
                    (bed[0] - margin, bed[1] - margin), (margin, bed[1] - margin)]]
    zone = Zone(width=bed[0], depth=bed[1], allowed=allowed, max_height=max_height)
    opts = Options(spacing=spacing, rotations=(0.0, 90.0, 180.0, 270.0), centre=True)
    result = pack(parts, zone, opts)
    for rej in getattr(result, "rejected", ()) or ():
        name = parts[rej.part].name if 0 <= rej.part < len(parts) else f"part{rej.part}"
        failed.append((name, rej.reason))
    n_inst = _write_3mf(result, parts, bed, out_3mf, "流道板件排版", settings, extra, application)
    prev = _previews(result, parts, zone, opts, bed,
                     preview_dir or os.path.join(os.path.dirname(os.path.abspath(out_3mf)), "预览"),
                     os.path.splitext(os.path.basename(out_3mf))[0])
    jp = os.path.join(os.path.dirname(os.path.abspath(out_3mf)) or ".", "plates_manifest.json")
    with open(jp, "w") as f:
        json.dump(dict(plates=manifest, skipped_qty1=skipped, failed=failed), f,
                  ensure_ascii=False, indent=1)
    n_kind = len({m["member"] for m in manifest})
    n_root = sum(m["qty"] for m in manifest)
    return (f"板件{n_kind}种/{n_root}根 -> {result.plate_count}床, {n_inst}板实例, "
            f"利用率{_occ_ratio(result, parts, bed):.1f}% -> {out_3mf}\n"
            f"跳过(数量=1): {skipped}\n失败: {failed}\n清单: {jp}\n预览: {prev}")


# ---------------- MCP 工具注册 ----------------


@mcp.tool()
def nest_library(root: str, bed_size: list[float] = [400.0, 400.0], margin: float = 10.0,
                 spacing: float = 5.0, skip_folders: list[str] = [], output_dir: str = "",
                 settings_3mf: str = "", max_height: float = 400.0,
                 application: str = "Creality_Print V7.3.3.6461 Release",
                 label_mode: str = "", label_depth: float = 0.0) -> str:
    """按子文件夹自动排版 3D 打印件：每个子文件夹出一个以文件夹名命名的 3MF 排版文件
    （一个板排不下自动多开板），并输出每板预览 PNG。数量从文件名 xN 后缀读取，
    数量为 0 的跳过。margin=四周防翘边边距(mm)，spacing=零件间距(mm)，
    settings_3mf=参考 Creality/Bambu 3MF 工程路径（提取其切片配置写入输出）。
    label_mode=标识刻字方式: ''(不加)/'emboss'(阳刻凸字)/'engrave'(阴刻凹字)，
    字内容=文件名编号(如 324x2)；label_depth=刻字深度mm(0=默认 阳刻0.4/阴刻0.3)。
    面太小的零件刻字自动跳过并在返回里提示。"""
    return nest_library_impl(root, bed_size, margin, spacing, skip_folders, output_dir,
                             settings_3mf, max_height, application, label_mode, label_depth)


@mcp.tool()
def nest_stls(files: list[str], bed_size: list[float] = [400.0, 400.0], margin: float = 10.0,
              spacing: float = 5.0, out_3mf: str = "nest.3mf", settings_3mf: str = "",
              max_height: float = 400.0, preview_dir: str = "",
              application: str = "Creality_Print V7.3.3.6461 Release",
              label_mode: str = "", label_depth: float = 0.0) -> str:
    """把指定的一组 STL 文件排进单个 3MF 工程文件（多板自动扩展），返回板数与利用率。
    label_mode=''/'emboss'(阳刻)/'engrave'(阴刻)：给零件加文件名编号标识字，
    label_depth=刻字深度mm(0=默认)。"""
    return nest_stls_impl(files, bed_size, margin, spacing, out_3mf, settings_3mf,
                          max_height, preview_dir, application, label_mode, label_depth)


@mcp.tool()
def inspect_stl(path: str) -> str:
    """检查单个 STL：三角面数、是否水密、尺寸、体积、包围盒。"""
    return inspect_stl_impl(path)


@mcp.tool()
def make_runner_plates(files: list[str], out_3mf: str = "plates.3mf",
                       bed_size: list[float] = [400.0, 400.0], margin: float = 10.0,
                       spacing: float = 5.0, max_height: float = 400.0, settings_3mf: str = "",
                       qty_overrides: dict = {}, frame_w: float = 4.0, frame_h: float = 2.0,
                       pad: float = 3.0, gap: float = 4.0, gate_w: float = 1.5, gate_h: float = 1.5,
                       num_depth: float = 0.4, bed_limit: float = 375.0, preview_dir: str = "",
                       application: str = "Creality_Print V7.3.3.6461 Release") -> str:
    """流道板件生成器（高达板件式）：把数量≥2 的相同小件做成整板——矩形边框 +
    水口连接 + 左下角舌板上阴刻构件编号（默认 0.4mm），再把板件排进 3MF（多床
    自动扩展）并输出每床预览 PNG。数量=1 的构件跳过并记录。
    files=STL 路径列表（数量默认从文件名 xN 后缀读取）；qty_overrides={构件号:数量}
    覆盖文件名数量；frame_w/frame_h=板框宽/高，pad=网格与框内壁间隙，gap=零件间隙，
    gate_w/gate_h=水口截面，num_depth=编号阴刻深度，bed_limit=单板最大边长。
    返回板数、利用率、清单与预览路径。"""
    return make_runner_plates_impl(files, out_3mf, bed_size, margin, spacing, max_height,
                                   settings_3mf, qty_overrides, frame_w, frame_h, pad, gap,
                                   gate_w, gate_h, num_depth, bed_limit, preview_dir,
                                   application)


if __name__ == "__main__":
    mcp.run()