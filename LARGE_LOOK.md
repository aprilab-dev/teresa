# 大视数低频误差校正

`large_look` 在去高之后、滤波之前运行。程序筛选相干性达标的像元，在滑动窗口内估计背景相位，再从未掩膜的去高干涉图中扣除低频背景。输出保持原图尺寸。

## 参数

编辑[干涉参数](templates/doris_interferometry.parms)中的 `large_look`。

| 参数 | 模板值 | 作用 |
|---|---|---|
| `enabled` | `true` | 关闭后直接滤波去高结果 |
| `looks` | `[200, 200]` | 方位向、距离向的窗口大小，单位为去高图像元 |
| `stride` | `[50, 50]` | 两个方向的滑动步长，不超过对应窗口边长 |
| `coherence_threshold` | 0.3 | 参与背景估计的最低相干性 |
| `min_valid_pixels` | 32 | 每个窗口至少需要的有效像元数 |
| `min_valid_fraction` | 0.1 | 有效像元比例下限。两个条件同时满足，完整窗口至少 4000 个有效像元 |
| `min_window_concentration` | 0.25 | 窗口内相位集中度下限 |
| `fill_neighbors` | 16 | 估计缺失背景时最多参考的有效邻点数 |
| `blend_low`、`blend_high` | 0.2、0.55 | 控制背景估计的过渡范围，下限须小于上限 |

## 结果

- `large_look_low_frequency.raw` 保存低频背景。
- `large_look_corrected.raw` 保存校正后的复干涉图，供滤波使用。

大范围形变也可能被部分扣除。建议在相同干涉对上对比开启和关闭校正时的 LOS 位移。
