"""Native LT-1 terrain-phase removal on the original interferogram grid."""

from contextlib import contextmanager
import os
from pathlib import Path

import numpy as np

from teresa.coregistion.common_grid import atomic_binary_output
from teresa.processor.common_result import product_fields, record_stage
from teresa.utils.TeresaLog import global_log


__all__ = ["remove_terrain"]


@contextmanager
def _numba_threads():
    import numba

    raw = os.environ.get("OMP_NUM_THREADS")
    try:
        requested = 4 if raw is None or not raw.strip() else int(raw.strip())
    except ValueError as error:
        raise ValueError("OMP_NUM_THREADS 必须为正整数：" + raw) from error
    if requested < 1:
        raise ValueError("OMP_NUM_THREADS 必须为正整数：" + raw)
    available = max(1, int(numba.config.NUMBA_NUM_THREADS))
    actual = min(requested, available)
    previous = int(numba.get_num_threads())
    numba.set_num_threads(actual)
    try:
        yield requested, available, actual
    finally:
        numba.set_num_threads(previous)


def _load_scenes(grid_desc, a_desc, b_desc):
    dates = (grid_desc["header_date"], b_desc["header_date"])
    if dates[0] == dates[1] or (
        a_desc is not None and a_desc["header_date"] in dates
    ):
        raise ValueError("请核对主副日期和波长，需两次不同日期的同频成像。")
    frequencies = [grid_desc["radar_frequency_hz"], b_desc["radar_frequency_hz"]]
    if a_desc is not None:
        frequencies.append(a_desc["radar_frequency_hz"])
    if max(frequencies) / min(frequencies) - 1.0 > 1.0e-5:
        raise ValueError("请核对主副日期和波长，需两次不同日期的同频成像。")
    from .orbit import Scene

    g = Scene(grid_desc)
    a = None if a_desc is None else Scene(a_desc)
    b = Scene(b_desc)
    for scene in [g, b] + ([] if a is None else [a]):
        if scene.orbit_fit_rms > 5:
            raise ValueError("轨道拟合偏差大于 5 m，请核实状态向量、坐标系和时刻。")
        center = scene.ground((scene.rows + 1) / 2.0, (scene.cols + 1) / 2.0, 0.0)
        if np.linalg.norm(center - scene.initial(0, 0, 0.0)) > 250000:
            raise ValueError("距离多普勒中心解与头文件中心偏离过大，请核对元数据。")
    return g, a, b


def _record_name(path, slave_dir):
    try:
        return path.relative_to(slave_dir).as_posix()
    except ValueError:
        return str(path)


def remove_terrain(
    processor,
    slave_dir,
    *,
    grid_res,
    grid_iq,
    a_res,
    b_res,
    dem,
    output,
) -> None:
    slave_dir = Path(slave_dir)
    grid_res, grid_iq = Path(grid_res), Path(grid_iq)
    a_res, b_res, output = Path(a_res), Path(b_res), Path(output)
    result_file = slave_dir / "coreg.out"

    if processor._process_complete(str(result_file), "subtr_refdem"):
        global_log.step_start("comprefdem")
        global_log.step_end("comprefdem", status="SKIPPED")
        global_log.step_start("subtrrefdem")
        global_log.step_end("subtrrefdem", status="SKIPPED")
        processor._visualize("subtrrefdem", str(slave_dir))
        return None

    global_log.step_start("comprefdem")
    try:
        from . import dem as dem_module
        from . import doris

        grid_desc = doris.header(grid_res, True, grid_iq)
        a_desc = None if a_res.resolve() == grid_res.resolve() else doris.header(a_res, False)
        b_desc = doris.header(b_res, False)
        g, a, b = _load_scenes(grid_desc, a_desc, b_desc)
        frame, flat_path, radar_window = doris.read_frame(slave_dir, grid_desc)
        looks = (frame["looks_y"], frame["looks_x"])
        match_looks = max(8, looks[0], looks[1])
        if match_looks > 32:
            raise ValueError(
                f"输入去平地多视 {looks[0]}×{looks[1]} 使匹配多视 {match_looks} "
                "超过 v2 上限 32，当前不适用；请关闭 teresa_terrain 使用原流程。"
            )
        cfg = dict(frame=frame, master_iq=str(grid_iq), match_looks=match_looks, model="auto")
        prepared, nw, detail = dem_module.prepare(dem, g, cfg)
        a_path = grid_res if a_desc is None else a_res
        a_date = grid_desc["header_date"] if a_desc is None else a_desc["header_date"]
        global_log.write(
            f"地形输入 G={grid_desc['header_date']}({grid_res}) "
            f"A={a_date}({a_path}) B={b_desc['header_date']}({b_res})；"
            f"输出 {frame['lines']}×{frame['cols']}，多视 {looks[0]}×{looks[1]}，"
            f"匹配多视 {match_looks}"
        )
        height_kind = (
            "EGM96正高转椭球高一次" if detail["egm96_applied"] else "WGS84椭球高直接使用"
        )
        global_log.write(
            f"地形 DEM={detail['source']}（{height_kind}），"
            f"高程范围 {detail['height_minmax_m'][0]:.2f} 至 {detail['height_minmax_m'][1]:.2f} m"
        )
        refdem_path = slave_dir / "refdem.raw"
        flag_counts = {bit: 0 for bit in (1, 2, 4, 8, 16)}
        nonzero = 0
        with _numba_threads() as (requested, available, actual):
            global_log.write(f"地形计算线程请求 {requested}，可用上限 {available}，实际使用 {actual}")
            from .prediction import align
            from .phase import factor_block, rotate

            table, fit, coarse = align(g, a, b, cfg, nw, prepared)
            global_log.write(
                f"地形匹配模型 {fit['model']}，留出残差中位数 前 {fit['med_before']:.3f} → 后 {fit['med_after']:.3f} 格"
            )
            with flat_path.open("rb") as source, atomic_binary_output(refdem_path) as q_stream, atomic_binary_output(
                output
            ) as corrected_stream:
                for start in range(0, frame["lines"], 160):
                    stop = min(start + 160, frame["lines"])
                    obs = np.fromfile(
                        source, dtype="<c8", count=(stop - start) * frame["cols"]
                    ).reshape(stop - start, frame["cols"])
                    if not np.isfinite(obs).all():
                        raise ValueError("输入 IFG 含非有限数值，起始行 " + str(start + 1))
                    q, flag = factor_block(
                        g, a, b, cfg, prepared, nw, table, fit["p"], coarse, obs, start
                    )
                    corrected = rotate(obs, q)
                    for bit in flag_counts:
                        flag_counts[bit] += int(np.count_nonzero(flag & bit))
                    nonzero += int(np.count_nonzero(obs))
                    np.angle(q).astype("<f4", copy=False).tofile(q_stream)
                    corrected.astype("<c8", copy=False).tofile(corrected_stream)
                if not nonzero:
                    raise ValueError("输入干涉图全为零。")
        flag_summary = ", ".join(f"{bit}: {count}" for bit, count in flag_counts.items())
        global_log.write(
            f"地形校正有效像元 {nonzero}，未校正（flag & 16）{flag_counts[16]}，"
            f"质量标记计数 {flag_summary}"
        )
        ref_fields = product_fields(radar_window, looks, refdem_path.name, "real4")
        ref_fields["Phase_type"] = "wrapped_radians"
        record_stage(result_file, "comp_refdem", ref_fields)
    except Exception:
        global_log.step_end("comprefdem", status="FAIL")
        raise
    global_log.step_end("comprefdem", status="SUCCESS")
    global_log.step_start("subtrrefdem")
    try:
        sub_fields = product_fields(
            radar_window, looks, _record_name(output, slave_dir), "complex_real4"
        )
        record_stage(result_file, "subtr_refdem", sub_fields)
    except Exception:
        global_log.step_end("subtrrefdem", status="FAIL")
        raise
    global_log.step_end("subtrrefdem", status="SUCCESS")
    processor._visualize("subtrrefdem", str(slave_dir))
    return None
