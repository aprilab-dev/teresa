# DORIS 主要参数

[配准模板](doris_coregister.parms)和[干涉模板](doris_interferometry.parms)均使用 JSON。前四项是路径和日期，其余为各步骤的参数组。

| 字段或参数组 | 说明 |
|---|---|
| `doris_path` | DORIS 可执行文件的绝对路径，环境变量 `STACK_BUILDER_DORIS` 优先 |
| `stack_parameters.work_dir` | 工作目录，填 `workspace` 的上一级 |
| `stack_parameters.masterDate` | 参考景日期，格式 `"YYYYMMDD"` |
| `stack_parameters.data_dirs` | 配准用的原始 SLC 目录 |
| `coarsecorr` | 粗相关方法 `CC_METHOD`，窗口数 `CC_NWIN`，窗口大小 `CC_WINSIZE`，初始偏移 `CC_INITOFF` |
| `fine` | 精配准窗口数 `FC_NWIN`，窗口大小 `FC_WINSIZE`，过采样倍数 `FC_OSFACTOR` |
| `coregpm` | 模型阶数 `CPM_DEGREE`，相关阈值 `CPM_THRESHOLD`，权重 `CPM_WEIGHT` |
| `resample` | 重采样方法 `RS_METHOD`，输出文件 `RS_OUT_FILE` 和格式 `RS_OUT_FORMAT` |
| `pair_grid` | `common` 复用公共网格，`pair` 采用逐对网格 |
| `pair_selection` | 时间间隔上限 `max_temporal_baseline_days`（60 天），平均垂直基线绝对值上限 `max_perp_baseline_m`（300 米） |
| `interfero / subtrrefpha` | `INT_MULTILOOK` 与 `SRP_MULTILOOK` 分别设置干涉和去平多视，默认 1×1 和 8×8 |
| `coherence` | `COH_WINSIZE` 为 5×5，`COH_MULTILOOK` 为 8×8，输出应与去高图同网格 |
| `comprefdem / dem` | 核对 `CRD_IN_DEM` 路径、格式、尺寸、间隔、左上角坐标及缺测值 |
| `teresa_terrain` | `enabled` 开启 LT-1 幅度匹配去高，关闭时使用 DORIS |
| `large_look` | `looks` 200×200，`stride` 50×50，`coherence_threshold` 0.3，仅用于估计背景 |
| `filtphase` | Goldstein 滤波强度 `PF_ALPHA`，块大小 `PF_BLOCKSIZE`，重叠宽度 `PF_OVERLAP` |
| `unwrap` | `snaphu_path` 指定程序，`coherence_mask.threshold` 为解缠相干性下限，默认 0.3 |
| `los / geotiff` | `los.output_file` 为 LOS 位移文件（米），`geotiff.output_dir` 为地理编码目录 |

旧版 `doris.parms` 需在命令中指定 `--stage coregister` 或 `--stage interferometry`。

[地形校正](../TERESA_TERRAIN.md) · [大视数](../LARGE_LOOK.md) · [解缠掩膜](../COHERENCE_MASK.md)
