"""Shared-reference radar windows and tiled DORIS-compatible SLC products."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from operator import index
from pathlib import Path
import os
from tempfile import NamedTemporaryFile
from typing import Callable

import numpy as np
from scipy.ndimage import uniform_filter

from teresa.processor.postprocess import data_output_path, parse_result_section


@dataclass(frozen=True)
class RadarWindow:
    """Inclusive one-based line and pixel coordinates on the reference grid."""

    first_line: int
    last_line: int
    first_pixel: int
    last_pixel: int

    def __post_init__(self):
        if not (1 <= self.first_line <= self.last_line and 1 <= self.first_pixel <= self.last_pixel):
            raise ValueError(f"Invalid radar window: {self}")

    @property
    def shape(self):
        return self.last_line - self.first_line + 1, self.last_pixel - self.first_pixel + 1

    def intersection(self, other: RadarWindow) -> RadarWindow:
        return RadarWindow(
            max(self.first_line, other.first_line),
            min(self.last_line, other.last_line),
            max(self.first_pixel, other.first_pixel),
            min(self.last_pixel, other.last_pixel),
        )

    def contains(self, other: RadarWindow) -> bool:
        return (
            self.first_line <= other.first_line <= other.last_line <= self.last_line
            and self.first_pixel <= other.first_pixel <= other.last_pixel <= self.last_pixel
        )

    def looked_shape(self, looks: tuple[int, int]) -> tuple[int, int]:
        looks = _positive_pair(looks, "Looks")
        shape = tuple(size // step for size, step in zip(self.shape, looks))
        if not all(shape):
            raise ValueError(f"Radar window {self} is smaller than the look factors {looks}")
        return shape

    def slices(self, subset: RadarWindow) -> tuple[slice, slice]:
        if not self.contains(subset):
            raise ValueError(f"Radar subwindow {subset} is outside {self}")
        return (
            slice(subset.first_line - self.first_line, subset.last_line - self.first_line + 1),
            slice(subset.first_pixel - self.first_pixel, subset.last_pixel - self.first_pixel + 1),
        )


@dataclass(frozen=True)
class SLC:
    """A validated native-endian DORIS SLC on a known radar window."""

    path: Path
    window: RadarWindow
    data_format: str

    @contextmanager
    def open(self):
        shape = self.window.shape
        if self.data_format == "complex_short":
            samples = np.memmap(self.path, mode="r", dtype=np.int16, shape=shape + (2,))
        else:
            samples = np.memmap(self.path, mode="r", dtype=np.complex64, shape=shape)
        try:
            yield samples
        finally:
            del samples

    def read(self, samples: np.ndarray, window: RadarWindow) -> np.ndarray:
        tile = samples[self.window.slices(window)]
        if self.data_format == "complex_short":
            converted = np.empty(tile.shape[:2], dtype=np.complex64)
            converted.real = tile[..., 0]
            converted.imag = tile[..., 1]
            return converted
        return np.array(tile)


def read_slc(result_file: str | Path, step: str) -> SLC:
    """Load the geometry and validate the size of a crop or resample output."""
    if step not in {"crop", "resample"}:
        raise ValueError(f"Expected crop or resample section, got {step!r}")
    result_file = Path(result_file)
    fields = parse_result_section(result_file, step)
    coordinate_system = "original_image" if step == "crop" else "original_master"
    try:
        window = RadarWindow(*(int(fields[f"{edge}_(w.r.t._{coordinate_system})"]) for edge in (
            "First_line", "Last_line", "First_pixel", "Last_pixel",
        )))
    except (KeyError, ValueError) as error:
        raise ValueError(f"Invalid {step} coordinates in {result_file}: {error}") from error
    data_format = fields.get("Data_output_format", "").lower()
    bytes_per_pixel = {"complex_short": 4, "complex_real4": 8}.get(data_format)
    if bytes_per_pixel is None:
        raise ValueError(f"Unsupported SLC format {data_format!r} in {result_file}")
    path = data_output_path(result_file.parent, fields).resolve()
    expected_size = window.shape[0] * window.shape[1] * bytes_per_pixel
    if not path.is_file():
        raise FileNotFoundError(f"SLC not found: {path}")
    if path.stat().st_size != expected_size:
        raise ValueError(f"SLC file size does not match its {step} window: {path} (expected {expected_size} bytes)")
    return SLC(path, window, data_format)


@contextmanager
def atomic_binary_output(destination: str | Path):
    """Publish a complete raster while preserving any earlier file on failure."""
    destination = Path(destination)
    with NamedTemporaryFile(mode="wb", dir=destination.parent, prefix=f".{destination.name}.",
                            delete=False) as output:
        temporary = Path(output.name)
        try:
            yield output
            output.close()
            os.replace(temporary, destination)
        finally:
            output.close()
            temporary.unlink(missing_ok=True)


def _positive_pair(values, label):
    try:
        first, second = map(index, values)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{label} requires two positive integers: {values!r}") from error
    if min(first, second) <= 0:
        raise ValueError(f"{label} requires two positive integers: {values!r}")
    return first, second


def _output_tiles(window, looks, max_tile_rows):
    rows, cols = window.looked_shape(looks)
    alooks, rlooks = looks
    rows_per_tile = max(1, max_tile_rows // alooks)
    for start in range(0, rows, rows_per_tile):
        yield RadarWindow(
            window.first_line + start * alooks,
            window.first_line + min(start + rows_per_tile, rows) * alooks - 1,
            window.first_pixel,
            window.first_pixel + cols * rlooks - 1,
        )


def _multilook_tile(data, looks):
    alooks, rlooks = looks
    rows, cols = data.shape
    return data.reshape(rows // alooks, alooks, cols // rlooks, rlooks).mean(axis=(1, 3))


def write_interferogram(first: SLC, second: SLC, window: RadarWindow,
                        looks: tuple[int, int], destination: str | Path) -> Path:
    """Write native complex_real4 A·conj(B), averaged over full DORIS look cells."""
    looks = _positive_pair(looks, "Looks")
    _validate_output_window(first, second, window, looks)
    with first.open() as a, second.open() as b, atomic_binary_output(destination) as output:
        for tile in _output_tiles(window, looks, 96):
            raster = first.read(a, tile)
            raster *= np.conj(second.read(b, tile))
            _multilook_tile(raster, looks).tofile(output)
    return Path(destination)


def _validate_output_window(first, second, window, looks):
    if not (first.window.contains(window) and second.window.contains(window)):
        raise ValueError(f"Requested output window {window} exceeds the overlap of {first.path} and {second.path}")
    window.looked_shape(looks)


def _coherence_tile(a, b, estimation_window, phase):
    cross = a * np.conj(b)
    if phase is not None:
        phase = np.asarray(phase)
        if phase.shape != cross.shape or not np.isfinite(phase).all():
            raise ValueError("Flat-earth phase must be finite and match the requested coherence window")
        cross *= np.exp(-1j * phase)
    # DORIS centers even estimation windows with the larger half on the trailing side.
    origin = tuple(-(size % 2 == 0) for size in estimation_window)
    filtered_real = uniform_filter(cross.real, estimation_window, output=np.float64,
                                   mode="constant", origin=origin)
    filtered_imag = uniform_filter(cross.imag, estimation_window, output=np.float64,
                                   mode="constant", origin=origin)
    power_a = uniform_filter(a.real**2 + a.imag**2, estimation_window, output=np.float64,
                             mode="constant", origin=origin)
    power_b = uniform_filter(b.real**2 + b.imag**2, estimation_window, output=np.float64,
                             mode="constant", origin=origin)
    power_a *= power_b
    denom = np.sqrt(np.maximum(power_a, 0, out=power_a), out=power_a)
    return np.divide(np.hypot(filtered_real, filtered_imag), denom,
                     out=np.zeros_like(denom), where=denom > 0)


def write_coherence(first: SLC, second: SLC, window: RadarWindow, looks: tuple[int, int],
                    window_size: tuple[int, int], destination: str | Path,
                    flat_phase: Callable[[RadarWindow], np.ndarray] | None = None) -> Path:
    """Write native real4 coherence using the existing DORIS real estimator.

    The optional flat-phase callback returns radians in the requested unlooked
    window. Missing rows outside the overlap contribute zeros. Output columns
    without a full range-direction estimator window are zero, as in DORIS.
    """
    looks = _positive_pair(looks, "Looks")
    window_size = _positive_pair(window_size, "Coherence window")
    _validate_output_window(first, second, window, looks)
    lead_lines, trail_lines = (window_size[0] - 1) // 2, window_size[0] // 2
    lead_cols, trail_cols = (window_size[1] - 1) // 2, window_size[1] // 2
    with first.open() as a, second.open() as b, atomic_binary_output(destination) as output:
        for tile in _output_tiles(window, looks, 48):
            halo = RadarWindow(
                max(window.first_line, tile.first_line - lead_lines),
                min(window.last_line, tile.last_line + trail_lines),
                window.first_pixel,
                window.last_pixel,
            )
            phase = flat_phase(halo) if flat_phase is not None else None
            coherence = _coherence_tile(first.read(a, halo), second.read(b, halo), window_size, phase)
            if lead_cols:
                coherence[:, :lead_cols] = 0
            if trail_cols:
                coherence[:, -trail_cols:] = 0
            looked = _multilook_tile(coherence[halo.slices(tile)], looks)
            np.clip(looked, 0, 1, out=looked).astype(np.float32).tofile(output)
    return Path(destination)
