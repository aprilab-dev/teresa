"""Read the configured SRTM R4 DEM and prepare a projected raster window."""

import hashlib
import math
from pathlib import Path

import numpy as np
from scipy.ndimage import map_coordinates

from .orbit import xyz_llh


EGM96_PATH = Path(__file__).resolve().parent / "egm96.npy"
GEOID_SHA = "077fd9ab9081a56444dedf0622656a557150b5f152f2e85b9ad1415954d26192"
ORTHOMETRIC_NAME = "srtm1_egm96_orthometric.dem"
ELLIPSOID_NAME = "srtm1_wgs84_ellipsoid.dem"
VALID_MIN_M = -1000.0
VALID_MAX_M = 9500.0
EDGE_GEOID_TOL_M = 1.0


def _options(settings):
    data_format = str(settings["CRD_IN_FORMAT"]).strip().lower()
    if data_format not in ("r4", "real4"):
        raise ValueError("仅支持 CRD_IN_FORMAT=R4 的一角秒 SRTM DEM。")
    rows, cols = map(int, str(settings["CRD_IN_SIZE"]).split())
    dy, dx = map(float, str(settings["CRD_IN_DELTA"]).split())
    north, west = map(float, str(settings["CRD_IN_UL"]).split())
    nodata = float(settings["CRD_IN_NODATA"])
    path = Path(str(settings["CRD_IN_DEM"]).strip())
    name = path.name.lower()
    if name not in (ORTHOMETRIC_NAME, ELLIPSOID_NAME):
        raise ValueError("仅支持标准 srtm1_egm96_orthometric.dem 或 srtm1_wgs84_ellipsoid.dem。")
    if not path.is_file():
        raise FileNotFoundError(f"找不到 DEM 文件：{path}")
    if path.stat().st_size != rows * cols * 4:
        raise ValueError("DEM 文件长度与 CRD_IN_SIZE/CRD_IN_FORMAT 不一致。")
    return path, rows, cols, dy, dx, north, west, nodata, name == ORTHOMETRIC_NAME


def _load_egm96():
    if not EGM96_PATH.is_file():
        raise FileNotFoundError(f"找不到 EGM96 格网文件：{EGM96_PATH}")
    if hashlib.sha256(EGM96_PATH.read_bytes()).hexdigest() != GEOID_SHA:
        raise ValueError("地形模块的 EGM96 文件校验失败，请检查打包资源。")
    grid = np.load(EGM96_PATH, allow_pickle=False)
    return np.column_stack([grid, grid[:, 0]])


def _geoid_offsets(grid, lat, lon):
    gy = (90.0 - np.asarray(lat)) * 4.0
    gx = (np.asarray(lon) + 180.0) * 4.0
    return map_coordinates(grid, np.broadcast_arrays(gy, gx), order=1, mode="nearest", prefilter=False)


def _apply_egm96(data, grid, north, west, dy, dx):
    gy = (90.0 - (north - np.arange(len(data)) * dy)) * 4.0
    gx = (west + np.arange(data.shape[1]) * dx + 180.0) * 4.0
    for start in range(0, len(data), 100):
        data[start : start + 100] += map_coordinates(
            grid, np.broadcast_arrays(gy[start : start + 100, None], gx[None]),
            order=1, mode="nearest", prefilter=False,
        )


def _drop_dem_create_edges(
    data, grid, row0, col0, rows, cols, north, west, dy, dx, orthometric
):
    drop_row = drop_col = False
    if row0 + data.shape[0] == rows:
        edge = data[-1]
        if orthometric:
            drop_row = bool(np.all(edge == 0.0))
        else:
            expected = _geoid_offsets(
                grid, north - (rows - 1) * dy,
                west + (col0 + np.arange(data.shape[1])) * dx,
            )
            drop_row = bool(np.max(np.abs(edge - expected)) <= EDGE_GEOID_TOL_M)
    if col0 + data.shape[1] == cols:
        edge = data[:, -1]
        if orthometric:
            drop_col = bool(np.all(edge == 0.0))
        else:
            expected = _geoid_offsets(
                grid, north - (row0 + np.arange(data.shape[0])) * dy,
                west + (cols - 1) * dx,
            )
            drop_col = bool(np.max(np.abs(edge - expected)) <= EDGE_GEOID_TOL_M)
    if drop_row:
        data = data[:-1]
    if drop_col:
        data = data[:, :-1]
    return data


def footprint(scene, match_looks, height_center, height_scale):
    height_cells = math.ceil(scene.rows / match_looks)
    width_cells = math.ceil(scene.cols / match_looks)
    extension = int(height_scale / (match_looks * scene.dr) + 30)
    y, x = np.meshgrid(
        np.linspace(-16, height_cells + 16, 21), np.linspace(-extension, width_cells + extension, 25),
        indexing="ij",
    )
    lat, lon, _, _ = xyz_llh(
        scene.ground(
            (y + 0.5) * match_looks + 0.5, (x + 0.5) * match_looks + 0.5, height_center
        )
    )
    return np.array([lat.min(), lat.max(), lon.min(), lon.max()])


def _grid_indices(bounds, north, west, dy, dx, rows, cols):
    south, north_edge, west_edge, east = bounds
    top_f = (north - north_edge) / dy
    left_f = (west_edge - west) / dx
    bottom_f = (north - south) / dy
    right_f = (east - west) / dx
    if top_f < -1.0e-6 or left_f < -1.0e-6 or bottom_f > rows - 1 + 1.0e-6 or right_f > cols - 1 + 1.0e-6:
        raise ValueError("DEM 覆盖范围不足，投影范围超出 CRD_IN_UL/CRD_IN_SIZE 格网。")
    top = min(rows - 1, max(0, int(math.floor(top_f))))
    left = min(cols - 1, max(0, int(math.floor(left_f))))
    bottom = max(0, min(rows - 1, int(math.ceil(bottom_f))))
    right = max(0, min(cols - 1, int(math.ceil(right_f))))
    return top, left, bottom, right


def prepare(settings, scene, cfg):
    path, rows, cols, dy, dx, north, west, nodata, orthometric = _options(settings)
    match_looks = cfg["match_looks"]
    geoid = _load_egm96() if orthometric else None
    raster = np.memmap(path, dtype="<f4", mode="r", shape=(rows, cols))
    try:
        guess = footprint(scene, match_looks, 0.0, 400.0)
        height_center, height_scale = 0.0, 400.0
        for _ in range(6):
            top, left, bottom, right = _grid_indices(
                guess, north, west, dy, dx, rows, cols
            )
            row0, col0 = max(0, top - 8), max(0, left - 8)
            row1, col1 = min(rows, bottom + 9), min(cols, right + 9)
            data = np.array(raster[row0:row1, col0:col1], dtype=np.float32, copy=True)
            if row0 + data.shape[0] == rows or col0 + data.shape[1] == cols:
                if geoid is None:
                    geoid = _load_egm96()
                data = _drop_dem_create_edges(
                    data, geoid, row0, col0, rows, cols, north, west, dy, dx, orthometric
                )
            effective_rows = row0 + data.shape[0]
            effective_cols = col0 + data.shape[1]
            if bottom >= effective_rows or right >= effective_cols:
                raise ValueError("DEM 有效覆盖范围不足：投影范围触及缺测或空白的末行末列。")
            invalid = ~np.isfinite(data) | (data == np.float32(nodata)) | (data < VALID_MIN_M) | (data > VALID_MAX_M)
            data[invalid] = np.nan
            if orthometric:
                _apply_egm96(data, geoid, north - row0 * dy, west + col0 * dx, dy, dx)
            sample = data[
                max(0, top - 2) - row0 : min(effective_rows, bottom + 3) - row0,
                max(0, left - 2) - col0 : min(effective_cols, right + 3) - col0,
            ]
            missing = int(np.count_nonzero(~np.isfinite(sample)))
            if missing:
                raise ValueError(
                    f"影像投影范围内存在 {missing} 个 DEM 缺测或无效高程，无法计算。"
                    "不会以 0 m 填洞。"
                )
            low, high = float(sample.min()), float(sample.max())
            height_center = round((low + high) * 0.5, -1)
            height_scale = max(
                300.0,
                float(math.ceil(max(abs(high - height_center), abs(height_center - low)) / 100.0) * 100.0 + 150.0),
            )
            updated = footprint(scene, match_looks, height_center, height_scale)
            updated_bounds = _grid_indices(updated, north, west, dy, dx, rows, cols)
            if updated_bounds == (top, left, bottom, right) and np.max(np.abs(guess - updated)) < 1.0e-6:
                break
            guess = updated
        else:
            raise ValueError("DEM 外延范围不收敛，请检查轨道和 DEM。")
        missing = int(np.count_nonzero(~np.isfinite(data)))
        if missing:
            raise ValueError(f"DEM 插值余量内存在 {missing} 个缺测或无效高程，无法安全插值。")
        out = np.ascontiguousarray(data, dtype=np.float32)
    finally:
        del raster
    cfg.update(height_center=height_center, height_scale=height_scale)
    nw = [float(north - row0 * dy), float(west + col0 * dx), float(dy), float(dx)]
    detail = dict(
        source=str(path), height_kind="EGM96_orthometric" if orthometric else "WGS84_ellipsoid",
        egm96_applied=orthometric, height_minmax_m=[low, high], projection_footprint=guess.tolist(),
        nw_and_spacing=nw, grid_shape=list(out.shape),
        crop_rows=[int(row0), int(row0 + out.shape[0])], crop_cols=[int(col0), int(col0 + out.shape[1])],
    )
    return out, nw, detail
