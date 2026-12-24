"""Evaluate common-reference DORIS geometry for interferograms on one radar grid."""

from __future__ import annotations

from dataclasses import dataclass
import errno
import hashlib
import json
import os
from pathlib import Path
import re
from stat import S_ISREG
import subprocess
import time
from tempfile import NamedTemporaryFile, TemporaryDirectory

import numpy as np

from teresa.coregistion.pair_workspace import _isolated_result, _NATIVE_STAGES
from teresa.processor.common_result import initialize_result, product_fields, record_stage
from teresa.processor.postprocess import data_output_path, parse_result_section


@dataclass(frozen=True)
class ReferenceComponents:
    flat: np.ndarray
    height_to_phase: np.ndarray
    topography: Path | None
    grid: tuple


@dataclass(frozen=True)
class FlatPhase:
    coefficients: np.ndarray
    height_to_phase: np.ndarray
    original_shape: tuple[int, int]

    def phase(self, window, looks=(1, 1)):
        """Evaluate the flat Earth phase in radians on the supplied radar window."""
        rows, cols = window.looked_shape(looks)
        line_looks, pixel_looks = looks
        line = window.first_line + (line_looks - 1) / 2 + np.arange(rows) * line_looks
        pixel = window.first_pixel + (pixel_looks - 1) / 2 + np.arange(cols) * pixel_looks
        original_rows, original_cols = self.original_shape
        # DORIS normalizes the original, uncropped 1-based axes to [-2, 2].
        line = 4 * (line - (original_rows + 1) / 2) / (original_rows - 1)
        pixel = 4 * (pixel - (original_cols + 1) / 2) / (original_cols - 1)
        return np.polynomial.polynomial.polygrid2d(line, pixel, self.coefficients)

    __call__ = phase

    def section_fields(self):
        """Serialize the two triangular polynomials DORIS reads from COMPREFPHA."""
        fields = {}
        for label, coefficients in (
            ("flat", self.coefficients),
            ("h2ph", self.height_to_phase),
        ):
            degree = coefficients.shape[0] - 1
            fields[f"Degree_{label}"] = degree
            model = "flatearth" if label == "flat" else label
            terms = []
            for total_degree in range(degree + 1):
                for pixel_power in range(total_degree + 1):
                    line_power = total_degree - pixel_power
                    coefficient = coefficients[line_power, pixel_power]
                    terms.append(f"{coefficient:.14e} {line_power} {pixel_power}")
            fields[f"Estimated_coefficients_{model}"] = "\n" + "\n".join(terms)
        return fields


def _grid(window, looks):
    return (
        window.first_line, window.last_line, window.first_pixel, window.last_pixel,
        *looks, *window.looked_shape(looks),
    )


def _parse_polynomial(content, model, degree_label):
    degree = re.search(rf"^{degree_label}:[ \t]*(\d+)", content, re.M)
    if degree is None:
        raise ValueError(f"DORIS did not report the {model} polynomial degree")
    size = int(degree[1]) + 1
    coeff = np.zeros((size, size), dtype=np.float64)
    key = f"Estimated_coefficients_{model}:"
    _, separator, tail = content.partition(key)
    if not separator:
        raise ValueError(f"DORIS did not report {model} coefficients")
    seen = set()
    count = size * (size + 1) // 2
    for line in tail.splitlines()[1:1 + count]:
        value, line_power, pixel_power = line.split()
        row, col = int(line_power), int(pixel_power)
        if min(row, col) < 0 or row + col >= size or (row, col) in seen:
            raise ValueError(f"Invalid DORIS {model} coefficient index {(row, col)}")
        seen.add((row, col))
        coeff[row, col] = float(value)
    if len(seen) != count or not np.isfinite(coeff).all():
        raise ValueError(f"Incomplete or invalid DORIS {model} polynomial")
    return coeff


def _read_polynomials(result):
    text = result.read_text(encoding="utf-8", errors="replace")
    blocks = re.findall(
        r"^\*_Start_comp_refphase:[ \t]*\r?\n(.*?)^\*[ \t]*End_comp_refphase:_NORMAL",
        text, re.M | re.S,
    )
    if not blocks:
        raise ValueError(f"DORIS did not compute the reference phase in {result}")
    content = blocks[-1]
    return (
        _parse_polynomial(content, "flatearth", "Degree_flat"),
        _parse_polynomial(content, "h2ph", "Degree_h2ph"),
    )


def _original_shape(result):
    text = result.read_text(encoding="utf-8", errors="replace")
    dimensions = []
    for axis in ("lines", "pixels"):
        match = re.search(rf"^\s*Number_of_{axis}_original:[ \t]*(\d+)", text, re.M)
        if not match or int(match[1]) < 2:
            raise ValueError(f"Missing or invalid original {axis} in {result}")
        dimensions.append(int(match[1]))
    return tuple(dimensions)


def combine_flat_phase(a, b, reference_res: Path) -> FlatPhase:
    """Return phase(R,B) - phase(R,A) for the A-times-conjugate-B convention."""
    if a is None and b is None:
        raise ValueError("An interferogram needs at least one date besides the grid reference")
    if a is not None and b is not None and a.grid != b.grid:
        raise ValueError("Reference components use different radar grids")

    def difference(component):
        left = getattr(a, component) if a is not None else np.zeros((1, 1))
        right = getattr(b, component) if b is not None else np.zeros((1, 1))
        size = max(left.shape[0], right.shape[0])
        delta = np.zeros((size, size), dtype=np.float64)
        delta[:right.shape[0], :right.shape[1]] = right
        delta[:left.shape[0], :left.shape[1]] -= left
        return delta

    return FlatPhase(
        difference("flat"), difference("height_to_phase"), _original_shape(reference_res),
    )


def _stage_metadata(source, destination):
    crop = parse_result_section(source, "crop")
    raster = data_output_path(source.parent, crop).resolve()
    if not raster.is_file():
        raise FileNotFoundError(f"Missing cropped DORIS SLC: {raster}")
    if any(character.isspace() for character in str(raster)):
        raise ValueError(f"DORIS cannot read a cropped SLC path with whitespace: {raster}")
    destination.write_text(
        _isolated_result(source, _NATIVE_STAGES, {"crop": str(raster)}),
        encoding="utf-8",
    )


def _geometry_cards(comprefpha, comprefdem, produce_heights):
    cards = {
        "SCREEN": "info",
        "MEMORY": 1000,
        "OVERWRITE": "ON",
        "BATCH": "ON",
        "LISTINPUT": "OFF",
        "LOGFILE": "doris.log",
        "M_RESFILE": "master.res",
        "S_RESFILE": "slave.res",
        "I_RESFILE": "coreg.out",
    }
    lines = [f"{key} {value}" for key, value in cards.items()]
    if comprefpha is not None:
        flat = {key.strip().upper(): value for key, value in comprefpha.items()}
        lines.extend(("PROCESS COMPREFPHA", "FE_METHOD PORBITS"))
        for key, default in (("FE_DEGREE", 5), ("FE_NPOINTS", 501)):
            lines.append(f"{key} {int(flat.get(key, default))}")
        if str(flat.get("FE_METHOD", "porbits")).strip().lower() != "porbits":
            raise ValueError("Common-grid flat Earth processing requires FE_METHOD PORBITS")
    if comprefdem is None:
        return "\n".join(lines + ["STOP"]) + "\n", None
    lines.extend(("PROCESS COMPREFDEM", "CRD_INCLUDE_FE OFF", "CRD_OUT_FILE phase.raw"))
    if produce_heights:
        lines.append("CRD_OUT_DEM_LP height.raw")
    dem = {key.strip().upper(): value for key, value in comprefdem.items()}
    for key in ("CRD_IN_DEM", "CRD_IN_FORMAT", "CRD_IN_SIZE", "CRD_IN_DELTA", "CRD_IN_UL", "CRD_IN_NODATA"):
        if key not in dem:
            raise ValueError(f"Missing mandatory DORIS DEM setting {key}")
        value = str(dem[key]).strip()
        if "\n" in value or "\r" in value:
            raise ValueError(f"Invalid DORIS DEM setting {key}")
        lines.append(f"{key} {value}")
    dem_source = Path(str(dem["CRD_IN_DEM"]).strip())
    if not dem_source.is_absolute() or not dem_source.is_file():
        raise ValueError(f"DEM must be an existing absolute path: {dem_source}")
    if any(character.isspace() for character in str(dem_source)):
        raise ValueError(f"DORIS cannot read a DEM path with whitespace: {dem_source}")
    lines.append("STOP")
    return "\n".join(lines) + "\n", dem_source


def _confirm_dem_result(folder, window, looks, produce_heights):
    desired = product_fields(window, looks, "phase.raw", "real4")
    fields = parse_result_section(folder / "coreg.out", "comp_refdem")
    if fields.get("Include_flatearth", "").lower() != "no":
        raise ValueError("Expected DORIS to compute topography without flat Earth phase")
    # The DORIS parser normalizes spaces in result keys to underscores.
    for key, value in desired.items():
        actual = fields.get(key.replace(" ", "_"), "")
        if str(value).split() != actual.split():
            raise ValueError(f"Unexpected {key} on DORIS common-grid DEM output: {actual}")
    filename = "height.raw" if produce_heights else "phase.raw"
    product = folder / filename
    rows, cols = window.looked_shape(looks)
    info = product.stat()
    if not S_ISREG(info.st_mode) or info.st_size != rows * cols * 4:
        raise ValueError(f"DORIS common-grid DEM output has unexpected shape: {product}")
    return product


def _run_geometry(workdir, executable, reference_res, secondary_res, window, looks,
                  comprefpha, comprefdem, produce_heights):
    card, dem_source = _geometry_cards(comprefpha, comprefdem, produce_heights)
    if not all(path.is_absolute() for path in (executable, reference_res, secondary_res)):
        raise ValueError("DORIS and its geometry inputs must use absolute paths")
    executable = executable.resolve(strict=True)
    identity = [2, card, _grid(window, looks)]
    for binary in (executable, dem_source):
        if binary is not None:
            stat = binary.stat()
            identity.append([str(binary), stat.st_size, stat.st_mtime_ns])
    for record in (reference_res, secondary_res):
        identity.append(str(record.resolve()))
        identity.append(hashlib.sha256(record.read_bytes()).hexdigest())
    key = hashlib.sha256(json.dumps(identity).encode("utf-8")).hexdigest()[:24]
    workdir.mkdir(parents=True, exist_ok=True)
    destination = workdir / key
    transient = (errno.ENOENT, errno.ESTALE)

    def load_cache(*, allow_miss=False):
        for attempt in range(32):
            try:
                if attempt:
                    names = os.listdir(workdir)
                    allow_miss = allow_miss and key not in names
                    try:
                        os.listdir(destination)
                        allow_miss = False
                    except OSError as exc:
                        if exc.errno not in transient:
                            raise
                        if allow_miss and exc.errno == errno.ENOENT:
                            return None
                raw = _confirm_dem_result(destination, window, looks, produce_heights) if comprefdem is not None else None
                coeffs = _read_polynomials(destination / "coreg.out") if comprefpha is not None else None
                return raw, coeffs
            except OSError as exc:
                if exc.errno not in transient or attempt == 31:
                    raise
                if attempt:
                    time.sleep(2)

    hit = load_cache(allow_miss=True)
    if hit is not None:
        return hit

    with TemporaryDirectory(prefix=f".{key}.", dir=workdir) as temp:
        scratch = Path(temp) / "run"
        scratch.mkdir()
        _stage_metadata(reference_res, scratch / "master.res")
        _stage_metadata(secondary_res, scratch / "slave.res")
        result = scratch / "coreg.out"
        initialize_result(result)
        record_stage(result, "interfero", product_fields(window, looks, "geometry-only.raw"))
        (scratch / "geometry.dorisin").write_text(card, encoding="utf-8")
        log = scratch / "geometry.log"
        with log.open("wb") as stream:
            process = subprocess.run(
                [str(executable), "geometry.dorisin"], cwd=scratch, stdin=subprocess.DEVNULL,
                stdout=stream, stderr=subprocess.STDOUT, check=False,
            )
        if process.returncode:
            tail = log.read_text(encoding="utf-8", errors="replace").splitlines()[-20:]
            raise RuntimeError(f"DORIS common-grid geometry exited {process.returncode}\n" + "\n".join(tail))
        product = _confirm_dem_result(scratch, window, looks, produce_heights) if comprefdem is not None else None
        if comprefpha is not None:
            _read_polynomials(result)
        # DORIS also writes full-resolution and intermediate rasters. Keep only
        # the successful result metadata and the requested multilooked product.
        outputs = Path(temp) / "outputs"
        outputs.mkdir()
        result.rename(outputs / result.name)
        if product is not None:
            product.rename(outputs / product.name)
        try:
            outputs.rename(destination)
        except OSError as exc:
            if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                raise
    return load_cache()


def compute_reference_components(workdir: Path, executable: Path, reference_res: Path,
                                 secondary_res: Path, window, looks, comprefpha,
                                 comprefdem) -> ReferenceComponents:
    """Run DORIS COMPREFPHA and optional COMPREFDEM for R -> D, with products on R."""
    phase, (flat, height_to_phase) = _run_geometry(
        workdir, executable, reference_res, secondary_res, window, looks,
        comprefpha, comprefdem, produce_heights=False,
    )
    return ReferenceComponents(flat, height_to_phase, phase, _grid(window, looks))


def compute_dem_heights(workdir: Path, executable: Path, reference_res: Path,
                        secondary_res: Path, window, looks, dem) -> Path:
    """Use the separate geocoding DEM settings to generate elevations on R."""
    height, _ = _run_geometry(
        workdir, executable, reference_res, secondary_res, window, looks,
        None, dem, produce_heights=True,
    )
    return height


def write_topography_difference(destination: Path, window, looks, a, b, nodata=None) -> Path:
    """Write topo(R,B) - topo(R,A), treating the reference endpoint as zero."""
    if a is None and b is None:
        raise ValueError("An interferogram needs at least one date besides the grid reference")
    grid = _grid(window, looks)
    rows, cols = window.looked_shape(looks)

    def open_raster(component):
        if component is None:
            return None
        if component.grid != grid:
            raise ValueError("Reference topography is on a different radar grid")
        if component.topography.stat().st_size != rows * cols * 4:
            raise ValueError(f"Unexpected topography size: {component.topography}")
        return np.memmap(component.topography, dtype=np.float32, mode="r", shape=(rows, cols))

    left = open_raster(a)
    right = open_raster(b)
    with NamedTemporaryFile(prefix=f".{destination.name}.", dir=destination.parent, delete=False) as stream:
        pending = Path(stream.name)
        try:
            for start in range(0, rows, 256):
                block = slice(start, start + 256)
                before = np.asarray(left[block], dtype=np.float64) if left is not None else 0.0
                after = np.asarray(right[block], dtype=np.float64) if right is not None else 0.0
                valid = np.isfinite(before) & np.isfinite(after)
                if nodata is not None:
                    if left is not None:
                        valid &= before != np.float32(nodata)
                    if right is not None:
                        valid &= after != np.float32(nodata)
                np.where(valid, after - before, np.nan).astype(np.float32).tofile(stream)
        except Exception:
            stream.close()
            pending.unlink(missing_ok=True)
            raise
    try:
        os.replace(pending, destination)
    finally:
        pending.unlink(missing_ok=True)
    return destination
