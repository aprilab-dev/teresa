# 来源说明

- 源码来源与版本：`teresa/processor/terrain/` 从组内王可补丁 `TERESA_Terrain` v2.0.0（原包 `terrain_match/__init__.py` 标注版本 `2.0.0`）的内部源码抽取，只纳入 TERESA 原生去地形所需的轨道、地形投影、幅度匹配与相位计算逻辑；不复制原补丁的独立运行时、入口脚本、第二套参数及预览或调试工具，也不为补丁源码另行声明开源许可。
- 格网出处与许可：`egm96.npy` 来自 NGA EGM96 15′ 起伏值，经 OSGeo PROJ-data 发布，属公共领域（public domain），见原补丁 `THIRD_PARTY.md`。源文件为 `us_nga_egm96_15.tif`（`https://cdn.proj.org/us_nga_egm96_15.tif`），源文件 SHA-256 为 `db493027562c9b004d7220fa881f5603adada4e1c5029b933fa7de4547b0e78d`。
- 格网摘要：原说明将格网起伏数组以米保存为 NPY，运行时读取并做双线性插值；`egm96.npy` 的 SHA-256 为 `077fd9ab9081a56444dedf0622656a557150b5f152f2e85b9ad1415954d26192`，与原包 `MANIFEST.sha256` 一致。
