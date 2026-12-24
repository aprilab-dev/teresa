# 解缠前相干性筛选

滤波后，程序根据同网格的相干性图生成掩膜，交给 SNAPHU 解缠。仅保留相干性达标、数值有限且复数幅度非零的像元。原始滤波图和相干性图保持不变。

| 干涉参数 | 模板值 | 作用 |
|---|---|---|
| `unwrap.enabled` | `true` | 执行解缠 |
| `unwrap.coherence_mask.enabled` | `true` | 设为 `false` 仅关闭解缠筛选 |
| `unwrap.coherence_mask.threshold` | 0.3 | 最低相干性，范围 0–1，等于阈值时保留 |
| `los.input_nodata` | −999 | 解缠产品中的无效值 |

`unwrap_valid_mask.raw` 中 1 表示保留，0 表示剔除。`unwrap_mask.json` 记录保留比例。解缠结果为 `unwrapped_phase.raw`，单位为弧度。

[大视数校正](LARGE_LOOK.md)使用独立的 `large_look.coherence_threshold`，仅用于背景估计。
