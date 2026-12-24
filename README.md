<p align="center"><img width="180" src="logo.png" alt="TERESA"></p>

# TERESA

[English](README_en.md) · [版本对比](CHANGELOG.md) · [参数表](templates/doris_parms.md)

TERESA 由西北工业大学 APRILab 开发，用于 SAR 影像批量配准与差分干涉处理。以下以 Linux 下的 LT-1 数据为例。

## 处理流程

1. **配准**。导入 SLC，完成粗配准、精配准、模型拟合和重采样。已有完整配准栈可跳过此阶段。
2. **干涉**。按时空基线选对，生成干涉图和相干性图，去平、去高，校正低频背景，再进行滤波、解缠、LOS 转换和地理编码。

新版干涉模板默认开启两项独立校正。

- [LT-1 地形相位校正](TERESA_TERRAIN.md)利用 DEM 和 SAR 幅度匹配自动对齐地形。关闭后使用原有 DORIS 去高。
- [大视数低频误差校正](LARGE_LOOK.md)从去高图估计并扣除低频背景，保持原图尺寸。

## 安装与配置

另行准备 [DORIS](https://github.com/aprilab-dev/doris) 和 SNAPHU。在项目根目录执行以下命令。

```bash
conda env create -f environment.yml
conda activate teresa_env
mkdir -p configs/local
cp -n templates/doris_coregister.parms configs/local/coreg.parms
cp -n templates/doris_interferometry.parms configs/local/ifg.parms
```

编辑两份副本，填入实际路径。两份文件的 `work_dir` 和 `masterDate` 必须一致。配准卡填写 SLC 目录，干涉卡核对两处 DEM 配置和 SNAPHU 路径。

## 运行

先配准。已有配准栈时直接执行下一组命令。

```bash
python main.py configs/local/coreg.parms --validate
python main.py configs/local/coreg.parms
```

配准完成后校验并运行干涉处理。

```bash
python main.py configs/local/ifg.parms --validate
python main.py configs/local/ifg.parms
```

默认结果在 `<work_dir>/workspace/pairs/`。查看 `pair_selection.csv` 核对选对结果，打开 `visualization/index.html` 浏览各步骤。每对的 `slave/geocoded/` 存放 GeoTIFF。

[流程与续跑](WORKFLOW_SPLIT.md) · [后处理](templates/doris_postprocess.md) · [预览](teresa/visualization/README.md) · [贡献指南](how_to_contribute.md)

[APRILab](https://github.com/aprilab-dev) · yuxiao.qin@nwpu.edu.cn · [GPL v3](LICENSE) · [地形模块来源](teresa/processor/terrain/SOURCES.md)
