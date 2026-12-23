# -*- coding: utf-8 -*-
"""repair_stl 测试: 合成缺陷网格(散顶点/破洞/绕序反/复合/烂汤) + 真实塔库件"""
import os, shutil
import numpy as np, trimesh
from server import repair_stl_impl

IN = "测试修复输入"
shutil.rmtree(IN, ignore_errors=True)
shutil.rmtree(IN + "_out", ignore_errors=True)
shutil.rmtree(IN + "_out_remesh", ignore_errors=True)
os.makedirs(IN, exist_ok=True)

# 1 散顶点立方体(顶点未合并 -> 边界边)
b = trimesh.creation.box(extents=(10, 10, 10)); b.unmerge_vertices()
b.export(f"{IN}/split_cube.stl")
# 2 破洞立方体(删一个面=2三角)
b = trimesh.creation.box(extents=(10, 10, 10))
mask = np.ones(len(b.faces), bool)
cen = b.triangles_center
mask[(cen[:, 2] > 4.9)] = False          # 顶面挖掉
b.update_faces(mask)
b.export(f"{IN}/hole_cube.stl")
# 3 绕序反立方体(顶面两三角翻转 -> watertight 但 winding 不一致, 同 1123x8)
b = trimesh.creation.box(extents=(10, 10, 10))
f = b.faces.copy()
top = b.triangles_center[:, 2] > 4.9
f[top] = f[top][:, ::-1]
b = trimesh.Trimesh(b.vertices, f, process=False)
b.export(f"{IN}/flip_cube.stl")
# 4 复合: 破洞 + 侧面绕序反
b = trimesh.creation.box(extents=(10, 10, 10))
mask = np.ones(len(b.faces), bool); mask[b.triangles_center[:, 2] > 4.9] = False
b.update_faces(mask)
f = b.faces.copy()
side = np.abs(b.triangles_center[:, 0]) > 4.9
f[side] = f[side][:, ::-1]
b = trimesh.Trimesh(b.vertices, f, process=False)
b.export(f"{IN}/hole_flip_cube.stl")
# 5 烂汤: 随机三角面片, 无拓扑
rng = np.random.default_rng(7)
v = rng.uniform(-5, 5, (60, 3)); t = rng.integers(0, 60, (40, 3))
trimesh.Trimesh(v, t, process=False).export(f"{IN}/soup.stl")
# 5b 近实体带非流形鳍片(鳍片复用立方体一条棱 -> 该边3个面共用; 清理修不好, 验 L3)
b = trimesh.creation.box(extents=(10, 10, 10))
fv = np.vstack([b.vertices, [[0, 0, 15]]])
ft = np.vstack([b.faces, [[0, 1, len(b.vertices)]]])
trimesh.Trimesh(fv, ft, process=False).export(f"{IN}/fin_cube.stl")
# 6 真实件: 1123x8(绕序问题) + 301x2(应健康)
for src, dst in [("/Users/xianghaojing/projects/tower-nest/converted/11/项浩景skp/1123x8.stl", "1123x8.stl"),
                 ("/Users/xianghaojing/projects/tower-nest/converted/1/朱一豪skp/109X4.stl", "109X4.stl")]:
    shutil.copy2(src, f"{IN}/{dst}")

print("== 默认参数(副本模式) ==")
print(repair_stl_impl(target=IN, out_dir=f"{IN}_out"))
print("\n== remesh=True 兜底 ==")
print(repair_stl_impl(files=[f"{IN}/soup.stl", f"{IN}/fin_cube.stl"],
                      out_dir=f"{IN}_out_remesh", remesh=True))
print("\n== 输出文件复检 ==")
for p in sorted(glob_out := [os.path.join(r, f) for r, _, fs in os.walk(f"{IN}_out") for f in fs if f.endswith(".stl")]):
    m = trimesh.load(p, force="mesh")
    print(f"  {os.path.basename(p)}: 水密={m.is_watertight} 绕序={m.is_winding_consistent} 体积={m.volume:.1f}")