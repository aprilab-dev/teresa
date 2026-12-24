# LT-1 地形相位校正

去平后，程序利用 DEM、轨道和 SAR 幅度信息对齐地形，计算并扣除地形相位。结果写入 `cint.minrefdem.raw`，供[大视数校正](LARGE_LOOK.md)或滤波使用。

## 方法选择

在[干涉参数](templates/doris_interferometry.parms)中设置 `teresa_terrain.enabled`。

| 设置 | 去高方法 |
|---|---|
| `true`（模板默认） | 使用新增的 LT-1 幅度匹配方法，自动估计地形偏移 |
| `false` | 使用原有 DORIS 去高方法，可通过 `subtrrefdem.SRD_OFFSET` 指定偏移，默认 `0 0` |

两种方式都会去高。新增方法适用于 LT-1 同频、单基地、条带式重复轨数据。

## DEM 参数

在 `comprefdem` 和 `dem` 两处核对以下字段。

| 字段 | 说明 |
|---|---|
| `CRD_IN_DEM` | DEM 文件绝对路径 |
| `CRD_IN_FORMAT`、`CRD_IN_SIZE` | 数据格式、行数和列数 |
| `CRD_IN_DELTA`、`CRD_IN_UL` | 纬度和经度间隔、左上角纬度和经度，单位为度 |
| `CRD_IN_NODATA` | 缺测值，模板为 −32768 |

新增方法要求一角秒 R4 SRTM。正高文件使用 `srtm1_egm96_orthometric.dem`，程序自动进行高程改正。椭球高文件使用 `srtm1_wgs84_ellipsoid.dem`。文件名应与实际高程基准一致。

[模块及格网来源](teresa/processor/terrain/SOURCES.md)
