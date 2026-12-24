# print-nest-mcp

3D 打印自动排版 MCP 服务器（platenest 内核），接入 DeepSeek Harness（dsh）。

## 工具

| 工具 | 作用 |
|---|---|
| `nest_library` | 扫描 root 下每个子文件夹的 STL（递归），**一个子文件夹出一个以文件夹名命名的 3MF 排版文件**（如 `1.3mf`、`83.3mf`）；一个板排不下自动多开板；输出每板预览 PNG 与 `nest_summary.json` |
| `nest_stls` | 把指定的一组 STL 排进单个 3MF（多板） |
| `make_runner_plates` | **流道板件生成器（高达板件式）**：数量 ≥2 的相同小件做成整板——矩形边框 + 水口连接 + 左下角舌板阴刻构件编号；板件再排进 3MF（多床自动扩展）并输出预览；数量 =1 的构件跳过并记录 |
| `repair_stl` | **STL 非水密自动修复**：级联清理/补洞/修绕序/Snap 合并（可选体素重网格兜底），默认输出修复副本不动原件，逐件报告修复前后诊断 |
| `inspect_stl` | 单个 STL 体检：水密 / 尺寸 / 三角面 / 体积 / 包围盒 |

标识刻字（`nest_library` / `nest_stls` 的 `label_mode` 参数）：`""` 不加 / `"emboss"` 阳刻凸字 / `"engrave"` 阴刻凹字；
字内容自动取文件名编号（如 `324x2.stl` → `324x2`），刻在零件最大侧立面（避开贴板底面），字高按面宽自动缩放；
`label_depth` 指定深度 mm（0 = 默认阳刻 0.4 / 阴刻 0.3）。面太小刻不下的零件自动跳过并在返回值提示。
依赖：`fontTools` + `manifold3d`（已装入 .venv）。

流道板件（`make_runner_plates`）：一块板 = 边框环（`frame_w` 宽 × `frame_h` 高）+ N 份相同零件
（间隙 `gap`）+ 水口（`gate_w` × `gate_h` 截面，行内互连、行两端连框，形成到边框的力路径）
+ 左下角凸出舌板，舌板顶面阴刻构件编号（`num_depth`，默认 0.4mm）。件数超出单板容纳
（`bed_limit`）自动分板，每板刻同一编号。源件绕序不一致/不水密时自动 `process(validate)` 修复。
参数均可覆盖；返回板数 / 利用率 / 清单 JSON / 预览 PNG 路径。

STL 修复（`repair_stl`）：级联修复非水密网格——L1 轻量清理（合并顶点/去重复面/去退化面/
补洞/修绕序法向，覆盖绝大多数 CAD 导出缺陷）→ L2 按 `snap_tol`（默认 0.01mm）栅格合并顶点
闭合浮点微缝隙 → L3 可选体素重网格（`remesh=True`，`voxel_pitch`，几何有损仅兜底，需
**scikit-image**，唯一可选依赖）。默认输出修复副本到 `out_dir`（保持相对结构）不动原件，
`in_place=True` 原地覆盖并留 `.bak`；健康件与修不好的件不写盘；体积变化超过
`volume_warn_pct`（默认 5%，仅对水密原件比较）在报告告警。逐件返回修复前后
水密/绕序/边界边/非流形边/退化面诊断 + 修复步骤 + `repair_report.json`。

> 路线建议：本工具 L1/L2 是**几何无损**的清理/补洞/修绕序，适合 CAD 导出件的日常修补；
> L3 体素重网格是几何有损的兜底。最理想的是**源头解决**——在 SketchUp 里用
> Solid Inspector 把组件实体化后再导出 STL，得到又轻又干净的水密网格，无需任何后处理。

## 关键参数

- `bed_size`：板面尺寸，默认 `[400, 400]`（Creality Ender-5 Max）
- `margin`：四周防翘边边距，默认 10mm
- `spacing`：零件间距，默认 5mm
- `skip_folders`：跳过的子文件夹（如问题文件夹 `["6"]`）
- `settings_3mf`：参考 Creality/Bambu 3MF 工程路径——提取其 `project_settings.config`
  与 `creality.config`/`slice_info.config` 写入输出，使排版文件带同一套切片参数
- 数量约定：文件名 `<编号>x<数量>.stl` 取后缀为根数；**数量 0 的构件跳过不排**；
  立放件（长轴=Z）自动放平；packer 拒绝的超尺寸件如实上报（不静默丢弃）

## DSH 插件安装（推荐）

clone 本仓后一键安装（自动把本机绝对路径填进补丁层并装进 profile）：

```sh
./dsh/install.sh            # 默认装到 web profile; 或 ./dsh/install.sh desktop
```

安装的是 `dsh-print-nest` bundle：一个 cordis 补丁层，经 `@deepseek-ai/dsh-mcp-client`
以 stdio 拉起本仓 `.venv` 里的 `server.py`（模板见 `dsh/cordis.patch.yml.template`，
生成的 `dsh/cordis.patch.yml` 已 gitignore）。装完**重启 dsh / 新开会话**工具生效。
卸载：`dsh plugin --profile web remove dsh-print-nest`。

## 注册到 DSH（手动示例）

在 `~/.dsh/profiles/<profile>/cordis.patch.yml` 追加条目（路径换成本机绝对路径）：

```yaml
- insert:
    id: mcp-print-nest
    name: '@deepseek-ai/dsh-mcp-client'
    config:
      serverName: print-nest
      transport: stdio
      command: /path/to/print-nest-mcp/.venv/bin/python
      args: ['/path/to/print-nest-mcp/server.py']
      cwd: /path/to/print-nest-mcp
      toolCallTimeoutMs: 600000
```

**重启 dsh / 新开会话后工具生效。**

## 调用实例

```python
nest_library(
    root="/path/to/模型库/铁塔总文件",      # 每个子文件夹一节, 各出一个 3MF
    bed_size=[400, 400], margin=10, spacing=5,
    skip_folders=[],                        # 跳过有问题的文件夹, 如 ["6"]
    settings_3mf="/path/to/参考打印工程.3mf",  # 继承其切片配置
    output_dir="/path/to/排版输出",
    label_mode="engrave",                   # 阴刻文件名编号; "emboss" 阳刻; "" 不加
)
```

## 依赖与许可

本项目代码以 **AGPL-3.0** 发布（见 LICENSE）；第三方依赖保留各自许可：
platenest（AGPL-3.0，排版内核）、trimesh（MIT）、manifold3d（Apache-2.0）、
fontTools（MIT 风格）、shapely（BSD-3）、mapbox_earcut（MIT）、
opencv-python-headless（Apache-2.0）、numpy/scipy/networkx（BSD）、openpyxl（MIT）。
运行环境：Python ≥3.10，`mcp<2`。