# -*- coding: utf-8 -*-
"""STL 非水密自动修复: 诊断 + 级联修复(轻量清理 -> Snap合并 -> 可选体素重网格)

级联策略(逐步升级, 每步后复检):
  L1 轻量清理: merge_vertices -> 去重复面 -> 去退化面 -> fill_holes -> fix_normals
      覆盖绝大多数 CAD 导出缺陷: 顶点重复/微缝隙/绕序不一致/小洞/坏三角形
  L2 Snap 合并: 按 snap_tol(默认0.01mm) 栅格化顶点坐标再合并, 闭合浮点舍入微缝隙
  L3 体素重网格(可选, 默认关): voxelized+fill+marching_cubes, 强行水密但几何有损
      (圆角化/细节丢失), 仅对严重破损网格兜底; 调用方用体积变化护栏告警

不改动几何的修复优先; 所有步骤记录进 steps 列表随报告返回。
"""
import math

import numpy as np
import trimesh


def diagnose(m):
    """网格体检指标 dict"""
    es = m.edges_sorted
    _, counts = np.unique(es, axis=0, return_counts=True)
    degen = int((~m.nondegenerate_faces()).sum()) if len(m.faces) else 0
    return dict(
        watertight=bool(m.is_watertight),
        winding_consistent=bool(m.is_winding_consistent),
        euler=int(m.euler_number),
        n_verts=int(len(m.vertices)),
        n_faces=int(len(m.faces)),
        boundary_edges=int((counts == 1).sum()),
        nonmanifold_edges=int((counts > 2).sum()),
        degenerate_faces=degen,
        volume_mm3=float(abs(m.volume)),
    )


def _clean(m, steps):
    before = (len(m.vertices), len(m.faces))
    m.merge_vertices()
    m.update_faces(m.unique_faces())
    m.update_faces(m.nondegenerate_faces())
    m.fill_holes()
    m.fix_normals()
    m.merge_vertices()
    after = (len(m.vertices), len(m.faces))
    steps.append(f"L1清理(v{before[0]}->{after[0]}, f{before[1]}->{after[1]})")


def _ok(d):
    return d["watertight"] and d["winding_consistent"]


def repair_mesh(m, snap_tol=0.01, remesh=False, voxel_pitch=0.4):
    """返回 (修复后网格, steps, diag_before, diag_after); 不保证一定修好"""
    m = m.copy()
    if isinstance(m, trimesh.Scene):
        m = m.dump(concatenate=True)
    steps = []
    d0 = diagnose(m)
    if _ok(d0):
        steps.append("原本即健康, 无需修复")
        return m, steps, d0, d0
    _clean(m, steps)
    d = diagnose(m)
    if _ok(d):
        return m, steps, d0, d
    if snap_tol and snap_tol > 0:
        digits = max(0, int(round(-math.log10(snap_tol))))
        m.merge_vertices(digits_vertex=digits)
        _clean(m, steps)
        steps.append(f"L2 snap合并({snap_tol}mm)")
        d = diagnose(m)
        if _ok(d):
            return m, steps, d0, d
    if remesh:
        # 粗精度回退重试: 细 pitch 体素化/重网格失败(内存/ skimage)时逐级 x2 兜底
        rm, used_pitch = None, None
        for pi in (voxel_pitch, voxel_pitch * 2, voxel_pitch * 4):
            try:
                vox = m.voxelized(pitch=pi).fill()
                cand = vox.marching_cubes
            except Exception:
                cand = None
            if cand is not None and len(getattr(cand, "faces", [])):
                # marching_cubes 返回体素索引空间(1单位=pitch mm), 必须变换回世界坐标
                cand.apply_transform(vox.transform)
                rm, used_pitch = cand, pi
                break
        if rm is not None:
            rm.process(validate=True)
            rm.fill_holes()
            rm.fix_normals()
            steps.append(f"L3体素重网格(pitch={used_pitch}mm, 几何有损)")
            return rm, steps, d0, diagnose(rm)
        steps.append("L3体素重网格失败")
    return m, steps, d0, diagnose(m)


def load_mesh(path):
    m = trimesh.load(path, force="mesh")
    if isinstance(m, trimesh.Scene):
        m = m.dump(concatenate=True)
    return m