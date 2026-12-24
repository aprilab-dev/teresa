# 新增卫星数据适配

以 LT-1 为例，新卫星需要完成三处适配。

1. 在 `teresa/dump/` 编写影像和元数据转换函数，分别参考 [数据读取](teresa/dump/lt1_dump_data.py) 与 [DORIS 头文件转换](teresa/dump/lt1_dump_header2doris.py)。两个函数均接收源文件路径和工作目录。
2. 在 [dump_funcs_map.py](teresa/dump/dump_funcs_map.py) 用统一的卫星标识注册两个函数。
3. 在 [radar_type.py](teresa/slcStack/radar_type.py) 添加卫星类型、元数据文件名、影像文件名和日期提取规则。

提交前用同一景数据检查日期、行列数、轨道信息及影像与元数据的对应关系。PR 中写明支持的模式和验证范围。
