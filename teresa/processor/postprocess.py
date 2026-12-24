"""Post-DORIS processing utilities for unwrapped phase and map products."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
from pathlib import Path
from typing import Any, Dict, Iterable, Tuple

import numpy as np


def _enabled(section: Any, default: bool = False) -> bool:
    if not isinstance(section, dict):
        return default
    value = section.get("enabled", default)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def postprocess_enabled(params: Dict[str, Any]) -> bool:
    return _enabled(params.get("postprocess"), default=False)


def resolve_executable(command: str) -> str | None:
    """Resolve either an executable name on PATH or an explicit path."""
    command = os.path.expanduser(os.path.expandvars(str(command)))
    if os.path.dirname(command):
        path = os.path.abspath(command)
        return path if os.path.isfile(path) and os.access(path, os.X_OK) else None
    return shutil.which(command)


def validate_postprocess_config(
    params: Dict[str, Any], check_dependencies: bool = False
) -> None:
    """Validate the optional post-processing configuration."""
    from teresa.processor.large_look import settings

    large_look_enabled, _, _ = settings(params)
    if large_look_enabled and postprocess_enabled(params) and _enabled(params.get("unwrap"), True):
        if not _enabled(params.get("filtphase"), True):
            raise ValueError("large_look followed by unwrap requires filtphase.enabled=true")
    if not postprocess_enabled(params):
        return

    from teresa.processor.coherence_mask import validate_config
    validate_config(params)

    filt = params.get("filtphase", {})
    if _enabled(filt, True):
        alpha = float(filt.get("PF_ALPHA", 0.5))
        blocksize = int(filt.get("PF_BLOCKSIZE", 32))
        overlap = int(filt.get("PF_OVERLAP", 4))
        if not 0.0 <= alpha <= 1.0:
            raise ValueError("filtphase.PF_ALPHA must be between 0 and 1.")
        if blocksize < 16 or blocksize & (blocksize - 1):
            raise ValueError("filtphase.PF_BLOCKSIZE must be a power of two >= 16.")
        if overlap < 0 or 2 * overlap > blocksize:
            raise ValueError("filtphase.PF_OVERLAP must satisfy 0 <= 2*overlap <= blocksize.")

    unwrap = params.get("unwrap", {})
    unwrap_enabled = _enabled(unwrap, True)
    if unwrap_enabled:
        method = str(unwrap.get("UW_METHOD", "SNAPHU")).upper()
        if method != "SNAPHU":
            raise ValueError("Teresa post-processing currently supports UW_METHOD=SNAPHU.")
        if str(unwrap.get("UW_OUT_FORMAT", "REAL4")).upper() not in {"R4", "REAL4"}:
            raise ValueError("unwrap.UW_OUT_FORMAT must be REAL4 so LOS conversion can read it.")
        if check_dependencies:
            executable = str(unwrap.get("snaphu_path", "snaphu"))
            if resolve_executable(executable) is None:
                raise FileNotFoundError(
                    f"SNAPHU executable not found: {executable!r}. Install snaphu or set "
                    "unwrap.snaphu_path to an executable path."
                )

    if _enabled(params.get("los"), True) and not unwrap_enabled:
        raise ValueError("los.enabled requires unwrap.enabled=true.")

    geotiff = params.get("geotiff", {})
    if _enabled(geotiff, True):
        if not unwrap_enabled or not _enabled(params.get("los"), True):
            raise ValueError("geotiff.enabled requires unwrap.enabled=true and los.enabled=true.")
        resampling = str(geotiff.get("resampling", "bilinear")).lower()
        if resampling not in {"nearest", "bilinear", "cubic"}:
            raise ValueError("geotiff.resampling must be nearest, bilinear, or cubic.")
        if geotiff.get("pixel_size") is not None and float(geotiff["pixel_size"]) <= 0:
            raise ValueError("geotiff.pixel_size must be positive (degrees for EPSG:4326).")


def _read_text(path: Path) -> str:
    with path.open("r", encoding="utf-8", errors="ignore") as stream:
        return stream.read()


def parse_result_section(result_file: str | Path, step: str) -> Dict[str, str]:
    """Read the latest successful Doris result block for a processing step."""
    path = Path(result_file)
    content = _read_text(path)
    pattern = re.compile(
        rf"\*_Start_{re.escape(step)}:\s*(.*?)\*\s*End_{re.escape(step)}:_NORMAL",
        re.IGNORECASE | re.DOTALL,
    )
    matches = pattern.findall(content)
    if not matches:
        raise ValueError(f"Successful {step!r} section not found in {path}.")

    fields: Dict[str, str] = {}
    for line in matches[-1].splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip().replace(" ", "_")
        if key and not key.startswith("*"):
            fields[key] = value.strip()
    return fields


def _integer_field(fields: Dict[str, str], *names: str) -> int | None:
    for name in names:
        value = fields.get(name)
        if value is not None:
            match = re.search(r"[-+]?\d+", value)
            if match:
                return int(match.group(0))
    return None


def product_shape(fields: Dict[str, str]) -> Tuple[int, int]:
    """Return rows/columns for a Doris product section."""
    rows = _integer_field(fields, "Number_of_lines_(multilooked)", "Number_of_lines")
    cols = _integer_field(fields, "Number_of_pixels_(multilooked)", "Number_of_pixels")
    if rows is not None and cols is not None:
        return rows, cols

    first_line = _integer_field(fields, "First_line_(w.r.t._original_master)")
    last_line = _integer_field(fields, "Last_line_(w.r.t._original_master)")
    first_pixel = _integer_field(fields, "First_pixel_(w.r.t._original_master)")
    last_pixel = _integer_field(fields, "Last_pixel_(w.r.t._original_master)")
    alooks = _integer_field(fields, "Multilookfactor_azimuth_direction") or 1
    rlooks = _integer_field(fields, "Multilookfactor_range_direction") or 1
    if None in {first_line, last_line, first_pixel, last_pixel}:
        raise ValueError("Doris result section does not contain enough fields to determine shape.")
    rows = (last_line - first_line + 1) // alooks
    cols = (last_pixel - first_pixel + 1) // rlooks
    if rows <= 0 or cols <= 0:
        raise ValueError(f"Invalid Doris product shape: {(rows, cols)}")
    return rows, cols


def data_output_path(pair_dir: str | Path, fields: Dict[str, str]) -> Path:
    value = fields.get("Data_output_file")
    if not value:
        raise ValueError("Data_output_file is missing from Doris result section.")
    path = Path(value)
    return path if path.is_absolute() else Path(pair_dir) / path


def read_radar_wavelength(master_res: str | Path) -> float:
    """Read wavelength in metres from a Doris master result file."""
    content = _read_text(Path(master_res))
    match = re.search(
        r"Radar_wavelength(?:\s*\(m\))?\s*:\s*([0-9.eE+-]+)", content, re.IGNORECASE
    )
    if not match:
        raise ValueError(f"Radar wavelength was not found in {master_res}.")
    wavelength = float(match.group(1))
    if not math.isfinite(wavelength) or wavelength <= 0:
        raise ValueError(f"Invalid radar wavelength in {master_res}: {wavelength}")
    return wavelength


def _read_float32(path: Path, shape: Tuple[int, int]) -> np.ndarray:
    data = np.fromfile(path, dtype=np.float32)
    expected = shape[0] * shape[1]
    if data.size != expected:
        raise ValueError(f"File size mismatch for {path}: expected {expected} float32 values, got {data.size}.")
    return data.reshape(shape)


def _read_complex_real4(path: Path, shape: Tuple[int, int]) -> np.ndarray:
    data = np.fromfile(path, dtype=np.float32)
    expected = shape[0] * shape[1] * 2
    if data.size != expected:
        raise ValueError(f"File size mismatch for {path}: expected {expected} float32 values, got {data.size}.")
    pairs = data.reshape(shape[0], shape[1], 2)
    return pairs[..., 0] + 1j * pairs[..., 1]


def create_los_displacement(
    pair_dir: str | Path,
    master_res: str | Path,
    output_name: str = "los_displacement.raw",
    input_nodata: float = -999.0,
    output_nodata: float = -999.0,
) -> Path:
    """Convert real4 unwrapped phase to real4 LOS displacement in metres."""
    pair_dir = Path(pair_dir)
    fields = parse_result_section(pair_dir / "coreg.out", "unwrap")
    shape = product_shape(fields)
    phase_path = data_output_path(pair_dir, fields)
    phase = _read_float32(phase_path, shape)
    wavelength = read_radar_wavelength(master_res)

    valid = np.isfinite(phase) & (phase != np.float32(input_nodata))
    los = np.full(shape, np.float32(output_nodata), dtype=np.float32)
    los[valid] = (-wavelength / (4.0 * np.pi) * phase[valid]).astype(np.float32)

    output_path = pair_dir / output_name
    los.tofile(output_path)
    metadata = {
        "description": "Line-of-sight displacement computed from the configured Doris unwrapped-phase convention.",
        "source_unwrapped_phase": str(phase_path),
        "formula": "d_LOS = -wavelength/(4*pi) * phi_unwrapped",
        "radar_wavelength_m": wavelength,
        "shape": list(shape),
        "dtype": "float32",
        "units": "m",
        "nodata": output_nodata,
    }
    with output_path.with_suffix(output_path.suffix + ".json").open("w", encoding="utf-8") as stream:
        json.dump(metadata, stream, indent=2, ensure_ascii=False)
    return output_path


def _sample_gcps(lat: np.ndarray, lon: np.ndarray, step: int):
    from rasterio.control import GroundControlPoint

    rows = sorted(set(range(0, lat.shape[0], step)) | {lat.shape[0] - 1})
    cols = sorted(set(range(0, lat.shape[1], step)) | {lat.shape[1] - 1})
    gcps = []
    for row in rows:
        for col in cols:
            if np.isfinite(lat[row, col]) and np.isfinite(lon[row, col]):
                gcps.append(
                    GroundControlPoint(
                        row=float(row), col=float(col), x=float(lon[row, col]), y=float(lat[row, col])
                    )
                )
    if len(gcps) < 6:
        raise ValueError("Fewer than six valid latitude/longitude control points are available.")
    return gcps


def write_geocoded_geotiff(
    source: np.ndarray,
    lat: np.ndarray,
    lon: np.ndarray,
    output_path: str | Path,
    *,
    units: str,
    nodata: float = -9999.0,
    gcp_step: int = 32,
    pixel_size: float | None = None,
    resampling: str = "bilinear",
    tags: Dict[str, Any] | None = None,
    valid_mask: np.ndarray | None = None,
) -> Path:
    """Warp to EPSG:4326 using LUT GCPs. Complex inputs yield phase in radians."""
    import rasterio
    from rasterio.crs import CRS
    from rasterio.enums import Resampling
    from affine import Affine
    from rasterio.warp import reproject

    if source.shape != lat.shape or source.shape != lon.shape:
        raise ValueError(
            f"Radar raster/LUT shape mismatch: source={source.shape}, lat={lat.shape}, lon={lon.shape}."
        )
    gcp_step = max(1, int(gcp_step))
    gcps = _sample_gcps(lat, lon, gcp_step)
    crs = CRS.from_epsg(4326)
    valid = np.isfinite(lat) & np.isfinite(lon)
    west = float(np.nanmin(lon[valid]))
    east = float(np.nanmax(lon[valid]))
    south = float(np.nanmin(lat[valid]))
    north = float(np.nanmax(lat[valid]))
    if pixel_size is None:
        dx_values = np.abs(np.diff(lon, axis=1))
        dy_values = np.abs(np.diff(lat, axis=0))
        dx_values = dx_values[np.isfinite(dx_values) & (dx_values > 0)]
        dy_values = dy_values[np.isfinite(dy_values) & (dy_values > 0)]
        if dx_values.size == 0 or dy_values.size == 0:
            raise ValueError("Could not infer GeoTIFF pixel size from latitude/longitude LUTs.")
        pixel_width = float(np.median(dx_values))
        pixel_height = float(np.median(dy_values))
    else:
        pixel_width = pixel_height = float(pixel_size)
    width = max(1, int(math.ceil((east - west) / pixel_width)) + 1)
    height = max(1, int(math.ceil((north - south) / pixel_height)) + 1)
    transform = Affine(pixel_width, 0.0, west - pixel_width / 2.0,
                       0.0, -pixel_height, north + pixel_height / 2.0)
    if width <= 0 or height <= 0:
        raise ValueError(f"Invalid GeoTIFF output shape: {(height, width)}")

    resampling_method = {
        "nearest": Resampling.nearest,
        "bilinear": Resampling.bilinear,
        "cubic": Resampling.cubic,
    }[resampling.lower()]

    def warp_band(data, missing):
        result = np.full((height, width), missing, dtype=np.float32)
        reproject(
            source=data,
            destination=result,
            src_crs=crs,
            gcps=gcps,
            src_nodata=missing,
            dst_transform=transform,
            dst_crs=crs,
            dst_nodata=missing,
            resampling=resampling_method,
            SRC_METHOD="GCP_POLYNOMIAL",
        )
        return result

    if np.iscomplexobj(source):
        # Warp both components with identical support before taking the phase.
        # NaN keeps valid component values distinct from the output NoData code.
        usable = np.isfinite(source) & (source != 0)
        real = warp_band(np.where(usable, source.real, np.float32(np.nan)), np.nan)
        imag = warp_band(np.where(usable, source.imag, np.float32(np.nan)), np.nan)
        undefined = ~np.isfinite(real) | ~np.isfinite(imag) | ((real == 0) & (imag == 0))
        destination = np.arctan2(imag, real, out=imag)
        destination[undefined] = np.float32(nodata)
        del real, imag, undefined, usable
    else:
        source_data = np.asarray(source, dtype=np.float32)
        source_data = np.where(np.isfinite(source_data), source_data, np.float32(nodata))
        destination = warp_band(source_data, nodata)

    if valid_mask is not None:
        if valid_mask.shape != source.shape:
            raise ValueError("Validity mask/source shape mismatch")
        destination_mask = np.zeros((height, width), dtype=np.uint8)
        reproject(
            source=np.asarray(valid_mask, dtype=np.uint8), destination=destination_mask,
            src_crs=crs, gcps=gcps, dst_transform=transform, dst_crs=crs,
            dst_nodata=0, resampling=Resampling.nearest, SRC_METHOD="GCP_POLYNOMIAL",
        )
        destination[destination_mask == 0] = np.float32(nodata)

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        output_path,
        "w",
        driver="GTiff",
        height=height,
        width=width,
        count=1,
        dtype="float32",
        crs=crs,
        transform=transform,
        nodata=nodata,
        compress="deflate",
        predictor=3,
        tiled=width >= 256 and height >= 256,
    ) as dataset:
        dataset.write(destination, 1)
        dataset.set_band_description(1, units)
        dataset.update_tags(units=units, **{key: str(value) for key, value in (tags or {}).items()})
    return output_path


def export_pair_geotiffs(
    pair_dir: str | Path,
    workspace: str | Path,
    master_res: str | Path,
    config: Dict[str, Any],
    los_name: str = "los_displacement.raw",
) -> Tuple[Path, ...]:
    """Create phase/amplitude, unwrapped-phase and LOS GeoTIFF products."""
    pair_dir = Path(pair_dir)
    workspace = Path(workspace)
    result_file = pair_dir / "coreg.out"

    unwrap_fields = parse_result_section(result_file, "unwrap")
    shape = product_shape(unwrap_fields)
    lat = _read_float32(workspace / "lat.raw", shape)
    lon = _read_float32(workspace / "lon.raw", shape)
    unwrapped = _read_float32(data_output_path(pair_dir, unwrap_fields), shape)
    los = _read_float32(pair_dir / los_name, shape)
    phase_nodata = float(config.get("phase_nodata", -999.0))
    los_nodata = float(config.get("los_nodata", -999.0))
    unwrapped = np.where(unwrapped == phase_nodata, np.nan, unwrapped)
    los = np.where(los == los_nodata, np.nan, los)

    filt_fields = parse_result_section(result_file, "filtphase")
    filt_shape = product_shape(filt_fields)
    if filt_shape != shape:
        raise ValueError(f"Filtered and unwrapped product shapes differ: {filt_shape} vs {shape}.")
    filtered = _read_complex_real4(data_output_path(pair_dir, filt_fields), shape)
    filtered = np.where(np.abs(filtered) == 0.0, np.complex64(np.nan + 1j * np.nan), filtered)

    valid_mask = None
    if (pair_dir / "unwrap_mask.json").exists():
        mask_path = pair_dir / "unwrap_valid_mask.raw"
        if mask_path.stat().st_size != shape[0] * shape[1]:
            raise ValueError("Unwrap validity mask size does not match GeoTIFF grid")
        valid_mask = np.fromfile(mask_path, dtype=np.uint8).reshape(shape) != 0
        valid_mask &= np.isfinite(unwrapped) & np.isfinite(los)
        filtered = np.where(valid_mask, filtered, np.complex64(np.nan + 1j * np.nan))
        unwrapped = np.where(valid_mask, unwrapped, np.nan)
        los = np.where(valid_mask, los, np.nan)

    output_dir = pair_dir / str(config.get("output_dir", "geocoded"))
    options = {
        "nodata": float(config.get("nodata", -9999.0)),
        "gcp_step": int(config.get("gcp_step", 32)),
        "pixel_size": config.get("pixel_size"),
        "resampling": str(config.get("resampling", "bilinear")),
    }
    wavelength = read_radar_wavelength(master_res)
    common_tags = {"master_res": str(master_res), "radar_wavelength_m": wavelength}

    products = (
        (np.abs(filtered), "filtered_amplitude.tif", "amplitude"),
        (filtered, "filtered_phase.tif", "radian"),
        (unwrapped, "unwrapped_phase.tif", "radian"),
        (los, "los_displacement.tif", "metre"),
    )
    outputs = []
    for array, name, units in products:
        outputs.append(
            write_geocoded_geotiff(
                array,
                lat,
                lon,
                output_dir / name,
                units=units,
                tags=common_tags,
                valid_mask=valid_mask,
                **options,
            )
        )
    return tuple(outputs)
