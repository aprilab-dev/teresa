# 配准与干涉处理

## 1. 配准

用 `doris_coregister.parms` 导入 SLC，依次执行轨道初配准、粗相关、精配准、模型拟合和重采样。每个图幅使用独立工作目录。

## 2. 干涉

用 `doris_interferometry.parms` 读取已配准影像。两份参数的 `work_dir` 和 `masterDate` 应一致。复用旧工作区时，检查参考景、各日期的结果文件和重采样影像，确认软链接有效。

| 参数 | 作用 |
|---|---|
| `pair_grid` | `common` 复用公共参考网格。选 `pair` 时使用各对主景网格，部分组合需要重新配准 |
| `pair_selection.max_temporal_baseline_days` | 时间间隔上限，默认 60 天 |
| `pair_selection.max_perp_baseline_m` | 平均垂直基线绝对值上限，默认 300 米 |
| `common_grid_dir` | 公共网格下可选的试验目录名，例如 `trial_01`，结果写入 `workspace/trial_01/pairs/` |

`pair_selection.csv` 记录入选结果、原因和实际主辅顺序。中断后确认旧任务已退出，再用原参数续跑。改变处理参数时建议另设结果目录。

[运行命令](README.md) · [参数表](templates/doris_parms.md)
