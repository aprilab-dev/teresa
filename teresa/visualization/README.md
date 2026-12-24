# 干涉结果预览

浏览器打开 `<work_dir>/workspace/pairs/visualization/index.html`，选择日期对和处理步骤。可查看相干性、去平去高结果、低频背景、校正结果、滤波、解缠和地理编码产品。包裹相位以弧度显示，LOS 预览用毫米，源产品用米。

| 顶层 `visualization` 参数 | 默认值 | 说明 |
|---|---|---|
| `enabled` | `true` | 随处理步骤更新报告 |
| `max_side` | 1200 | 预览最长边，范围 128–2400 像元 |
| `byte_order` | `native` | RAW 字节序，可选 `little` 或 `big` |

在项目根目录使用已开启预览的参数文件，从已有结果补图。第二条命令中的日期对需替换为实际目录名。

```bash
python -m teresa.visualization.html_report --params configs/local/ifg.parms --all
python -m teresa.visualization.html_report --params configs/local/ifg.parms --pair YYYYMMDD_YYYYMMDD --stage large_look
```

可单独下载 HTML 离线查看。服务器上的 `manifest.json` 和 `assets/` 用于后续更新。
