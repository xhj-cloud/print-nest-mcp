# print-nest-mcp

3D 打印自动排版 MCP 服务器（platenest 内核），接入 DeepSeek Harness（dsh）。

## 工具

| 工具 | 作用 |
|---|---|
| `nest_library` | 扫描 root 下每个子文件夹的 STL（递归），**一个子文件夹出一个以文件夹名命名的 3MF 排版文件**（如 `1.3mf`、`83.3mf`）；一个板排不下自动多开板；输出每板预览 PNG 与 `nest_summary.json` |
| `nest_stls` | 把指定的一组 STL 排进单个 3MF（多板） |
| `inspect_stl` | 单个 STL 体检：水密 / 尺寸 / 三角面 / 体积 / 包围盒 |

标识刻字（`nest_library` / `nest_stls` 的 `label_mode` 参数）：`""` 不加 / `"emboss"` 阳刻凸字 / `"engrave"` 阴刻凹字；
字内容自动取文件名编号（如 `324x2.stl` → `324x2`），刻在零件最大侧立面（避开贴板底面），字高按面宽自动缩放；
`label_depth` 指定深度 mm（0 = 默认阳刻 0.4 / 阴刻 0.3）。面太小刻不下的零件自动跳过并在返回值提示。
依赖：`fontTools` + `manifold3d`（已装入 .venv）。

## 关键参数

- `bed_size`：板面尺寸，默认 `[400, 400]`（Creality Ender-5 Max）
- `margin`：四周防翘边边距，默认 10mm
- `spacing`：零件间距，默认 5mm
- `skip_folders`：跳过的子文件夹（如问题文件夹 `["6"]`）
- `settings_3mf`：参考 Creality/Bambu 3MF 工程路径——提取其 `project_settings.config`
  与 `creality.config`/`slice_info.config` 写入输出，使排版文件带同一套切片参数
- 数量约定：文件名 `<编号>x<数量>.stl` 取后缀为根数；**数量 0 的构件跳过不排**；
  立放件（长轴=Z）自动放平；packer 拒绝的超尺寸件如实上报（不静默丢弃）

## 注册（已做）

`~/.dsh/profiles/web/cordis.patch.yml` 追加了 `mcp-print-nest` 条目
（`@deepseek-ai/dsh-mcp-client`，stdio，command = 本目录 `.venv/bin/python server.py`）。
**重启 dsh / 新开会话后工具生效。**

## 铁塔项目实例

```python
nest_library(
    root="/Users/xianghaojing/Desktop/500kV双回路直线塔Z1/铁塔总文件",
    bed_size=[400, 400], margin=10, spacing=5,
    skip_folders=["6"],
    settings_3mf=".../铁塔总文件/11/11号图纸打印12.5.3mf",
    output_dir=".../排版文件",
)
```

依赖：`mcp<2`、platenest、trimesh、numpy、opencv-python-headless、shapely、
mapbox_earcut、scipy、networkx、openpyxl（`.venv` 已装）。