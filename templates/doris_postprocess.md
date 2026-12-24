# 干涉后处理

在[干涉参数](doris_interferometry.parms)中开启 `postprocess.enabled`。默认流程先计算相干性并完成去平、[去高](../TERESA_TERRAIN.md)，再执行以下步骤。

| 步骤 | 主要参数 | 结果 |
|---|---|---|
| [大视数校正](../LARGE_LOOK.md) | `large_look.enabled` | 去除低频背景后的复干涉图 |
| Goldstein 滤波 | `PF_ALPHA` 0.5，`PF_BLOCKSIZE` 32，`PF_OVERLAP` 4 | `filtered_interferogram.raw` |
| [相位解缠](../COHERENCE_MASK.md) | `snaphu_path` 指向 SNAPHU，默认 DEFO 模式、MST 初始化 | `unwrapped_phase.raw`（rad） |
| LOS 转换 | `los.nodata` 默认 −999 | `los_displacement.raw`（m） |
| 地理编码 | `geotiff.pixel_size` 单位为度，`null` 时自动估算 | `geocoded/` 下的滤波幅度、滤波相位、解缠相位及 LOS 四幅 GeoTIFF |

默认产品目录为 `<work_dir>/workspace/pairs/<日期对>/slave/`。启用大视数和解缠时，同时开启滤波。
