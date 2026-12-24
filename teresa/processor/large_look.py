"""Remove a circular-median low-frequency phase on the original radar grid."""
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from scipy.ndimage import gaussian_filter
from scipy.interpolate import RegularGridInterpolator
from scipy.spatial import cKDTree

from teresa.processor.common_result import atomic_text
from teresa.processor.postprocess import data_output_path, parse_result_section, product_shape


DEFAULTS = {
    "min_valid_pixels": 32, "min_valid_fraction": 0.1,
    "min_window_concentration": 0.25, "blend_low": 0.20, "blend_high": 0.55,
    "fill_neighbors": 16,
}


def settings(params):
    cfg = params.get("large_look", {})
    if not isinstance(cfg, dict) or cfg.keys() - DEFAULTS.keys() - {
        "enabled", "looks", "stride", "coherence_threshold", "sinc_radius", "min_fill_agreement", "min_interp_modulus"
    }:
        raise ValueError("Invalid large_look configuration")
    enabled = cfg.get("enabled", False)
    if type(enabled) is not bool:
        raise ValueError("large_look.enabled must be boolean")
    looks = cfg.get("looks", [200, 200])
    stride = cfg.get("stride", [min(50, n) for n in looks] if isinstance(looks, list) and all(type(n) is int for n in looks) else [])
    for name, values in (("looks", looks), ("stride", stride)):
        if not isinstance(values, list) or len(values) != 2 or any(type(n) is not int or n < 1 for n in values):
            raise ValueError(f"large_look.{name} requires two positive integers")
    if any(s > w for s, w in zip(stride, looks)):
        raise ValueError("large_look.stride cannot exceed looks")
    options = {key: cfg.get(key, default) for key, default in DEFAULTS.items()}
    options.update(stride=stride, coherence_threshold=cfg.get("coherence_threshold", 0.3))
    for key in ("min_valid_pixels", "fill_neighbors"):
        if type(options[key]) is not int or options[key] < 1:
            raise ValueError(f"large_look.{key} requires a positive integer")
    for key in ("min_valid_fraction", "min_window_concentration", "blend_low", "blend_high", "coherence_threshold"):
        value = options[key]
        if key == "coherence_threshold" and value is None:
            continue
        if type(value) not in (int, float) or not 0 <= value <= 1:
            raise ValueError(f"large_look.{key} must be in [0, 1]")
    if options["blend_low"] >= options["blend_high"]:
        raise ValueError("large_look requires blend_low < blend_high")
    return enabled, looks, options


def circular_median(angles):
    """Minimize the sum of shortest arc distances over observed angles."""
    a = np.sort(angles.astype(np.float64))
    n = len(a)
    extended = np.r_[a, a + 2 * np.pi]
    prefix = np.r_[0., np.cumsum(extended)]
    i = np.arange(n)
    j = np.searchsorted(extended, a + np.pi, side="right")
    forward = prefix[j] - prefix[i] - (j - i) * a
    backward = (i + n - j) * (a + 2 * np.pi) - (prefix[i+n] - prefix[j])
    return a[np.argmin(forward + backward)]


def centers(length, stride):
    return np.unique(np.r_[np.arange(0, length, stride), length-1])


def local_frequency(control, ok, rows, cols):
    """Estimate azimuth/range phase gradients in radians per product pixel."""
    gradients = []
    for axis, grid in enumerate((rows, cols)):
        adjacent = ok & np.roll(ok, -1, axis=axis)
        edge = [slice(None), slice(None)]
        edge[axis] = -1
        adjacent[tuple(edge)] = False
        increment = np.angle(np.roll(control, -1, axis=axis) * control.conj())
        spacing = np.r_[np.diff(grid), 1]
        gradient = increment / (spacing[:, None] if axis == 0 else spacing[None, :])
        support = gaussian_filter(adjacent.astype(float), sigma=1)
        gradients.append(gaussian_filter(gradient * adjacent, sigma=1) / np.maximum(support, 1e-10))
    return gradients


def reconstruct(rows, cols, median, shape, options):
    ok = np.isfinite(median)
    if not ok.any():
        raise ValueError("No reliable background controls")
    control = np.where(ok, np.exp(1j * median), 0j)
    interp = RegularGridInterpolator((rows, cols), control)
    anchors = np.column_stack((rows[np.nonzero(ok)[0]], cols[np.nonzero(ok)[1]]))
    tree = cKDTree(anchors)
    gy, gx = (g[ok] for g in local_frequency(control, ok, rows, cols))
    phase = control[ok]
    neighbors = list(range(1, min(options["fill_neighbors"], len(phase)) + 1))
    low, high = options["blend_low"], options["blend_high"]
    bg = np.empty(shape, np.float32)
    filled = blended = cancellations = 0
    for first in range(0, shape[0], 64):
        yy, xx = np.mgrid[first:min(first+64, shape[0]), :shape[1]]
        direct = interp((yy, xx))
        strength = np.abs(direct)
        indices = np.flatnonzero(strength < high)
        for offset in range(0, len(indices), 4096):
            idx = indices[offset:offset+4096]
            points = np.column_stack((yy.flat[idx], xx.flat[idx]))
            distance, k = tree.query(points, k=neighbors)
            weights = 1 / np.maximum(distance, 0.5)**2
            weights /= weights.sum(axis=1)[:, None]
            dy, dx = (points[:, None, :] - anchors[k]).transpose(2, 0, 1)
            planes = phase[k] * np.exp(1j * (gy[k]*dy + gx[k]*dx))
            predicted = (weights * planes).sum(axis=1)
            magnitude = strength.flat[idx]
            t = np.clip((magnitude-low)/(high-low), 0, 1)
            t = t*t*(3-2*t)
            mixed = (1-t)*predicted + t*direct.flat[idx]/np.maximum(magnitude, 1e-12)
            weak = abs(mixed) < 1e-12
            mixed[weak] = planes[weak, 0]
            direct.flat[idx] = mixed
            cancellations += int(weak.sum())
            filled += int((magnitude <= low).sum())
            blended += int((magnitude > low).sum())
        bg[first:first+len(yy)] = np.angle(direct)
    return bg, dict(extrapolated_pixels=filled, blended_pixels=blended,
                    cancellation_fallback_pixels=cancellations)


def correct(z, field, residual, looks, options, coh, stats):
    shape = z.shape
    valid = np.isfinite(z) & (z != 0)
    use = valid if coh is None else valid & (coh >= options["coherence_threshold"]) & (coh <= 1)
    phase = np.angle(z)
    rows, cols = centers(shape[0], options["stride"][0]), centers(shape[1], options["stride"][1])
    size = (len(rows), len(cols))
    median = np.full(size, np.nan)
    for i, y in enumerate(rows):
        for j, x in enumerate(cols):
            win = np.s_[max(0,y-looks[0]//2):y+(looks[0]+1)//2, max(0,x-looks[1]//2):x+(looks[1]+1)//2]
            a = phase[win][use[win]]
            if len(a) < max(options["min_valid_pixels"], options["min_valid_fraction"] * use[win].size):
                continue
            concentration = abs(np.mean(np.exp(1j*a)))
            if concentration >= options["min_window_concentration"]:
                median[i,j] = circular_median(a)

    bg, diagnostics = reconstruct(rows, cols, median, shape, options)
    field[:] = np.exp(1j*bg)
    residual[:] = np.asarray(z) * np.exp(-1j*bg)
    check = valid & np.isfinite(bg)
    if not check.any() or np.any(valid & ~np.isfinite(residual)):
        raise ValueError("No supported background estimates")
    stats.update(valid_input_pixels=int(use.sum()), observed_blocks=int(np.isfinite(median).sum()),
                 total_controls=int(median.size), **diagnostics)
    return 0


def file_identity(path):
    stat = path.stat()
    return [str(path), stat.st_size, stat.st_mtime_ns]


def prepare(pair, params, downstream_exists):
    enabled, looks, options = settings(params)
    record = pair / "large_look.json"
    previous = json.loads(record.read_text()) if record.is_file() else {}
    if not enabled:
        if previous and downstream_exists:
            raise ValueError("Existing downstream results use large_look; use a fresh pair output directory")
        return None, True
    fields = parse_result_section(pair / "coreg.out", "subtr_refdem")
    if fields["Data_output_format"].lower() != "complex_real4":
        raise ValueError("large_look requires complex_real4 from subtr_refdem")
    source = data_output_path(pair, fields).resolve()
    shape = product_shape(fields)
    if min(shape) <= 0 or source.stat().st_size != shape[0] * shape[1] * 8:
        raise ValueError(f"Invalid large_look source size: {source}")
    paths = [pair / name for name in ("large_look_low_frequency.raw", "large_look_corrected.raw")]
    if any(path.is_symlink() or path.resolve() == source for path in [record, *paths]):
        raise ValueError("large_look output paths must be separate local files")
    threshold = options["coherence_threshold"]
    coherence = None
    signature = dict(version=5, algorithm="circular_median_local_frequency_blend", source=file_identity(source),
                     looks=looks, **options)
    if threshold is not None:
        coherence_fields = parse_result_section(pair / "coreg.out", "coherence")
        grid_keys = (
            "First_line_(w.r.t._original_master)", "Last_line_(w.r.t._original_master)",
            "First_pixel_(w.r.t._original_master)", "Last_pixel_(w.r.t._original_master)",
            "Multilookfactor_azimuth_direction", "Multilookfactor_range_direction",
        )
        if product_shape(coherence_fields) != shape or any(
            key not in fields or key not in coherence_fields or int(fields[key]) != int(coherence_fields[key])
            for key in grid_keys
        ):
            raise ValueError("large_look requires coherence on the same grid as subtr_refdem")
        coherence_path = data_output_path(pair, coherence_fields).resolve()
        if coherence_fields["Data_output_format"].lower() != "real4" or coherence_path.stat().st_size != shape[0]*shape[1]*4:
            raise ValueError("Invalid large_look coherence format or size")
        if coherence_path in [path.resolve() for path in paths]:
            raise ValueError("large_look output must not overwrite coherence")
        coherence = np.memmap(coherence_path, dtype=np.float32, mode="r", shape=shape)
        signature.update(coherence=file_identity(coherence_path), coherence_threshold=threshold)
    if previous.get("signature") == signature and all(path.is_file() for path in paths):
        if previous.get("products") == [file_identity(path) for path in paths]:
            return paths[1], True
    if downstream_exists:
        raise ValueError("Existing filter/unwrap/LOS/GeoTIFF results do not match large_look; use a fresh pair output directory")
    raster = np.memmap(source, dtype=np.complex64, mode="r", shape=shape)
    with TemporaryDirectory(prefix=".large-look-", dir=pair) as staging:
        pending = [Path(staging) / path.name for path in paths]
        field, output = (np.memmap(path, dtype=np.complex64, mode="w+", shape=shape) for path in pending)
        stats = {}
        uncorrected = correct(raster, field, output, looks, options, coherence, stats)
        field.flush()
        output.flush()
        del field, output
        for temp, path in zip(pending, paths):
            temp.replace(path)
    atomic_text(record, json.dumps(dict(
        signature=signature, shape=shape, products=[file_identity(path) for path in paths],
        uncorrected_valid_pixels=uncorrected, **stats,
    ), indent=2) + "\n")
    return paths[1], False


def _replace_source(contents, filename):
    sections = list(re.finditer(r"(?is)\*_Start_subtr_refdem:.*?\*\s*End_subtr_refdem:_NORMAL", contents))
    match = sections[-1]
    block, count = re.subn(r"(?m)^(\s*Data_output_file:[ \t]*)[^\n]+", lambda m: m[1] + filename, match[0])
    if count != 1:
        raise ValueError("Expected one Data_output_file in subtr_refdem result")
    return contents[:match.start()] + block + contents[match.end():]


def filter_corrected(processor, corrected):
    """Run DORIS with a private results file, publishing its filter state on success."""
    result = Path("coreg.out")
    original = result.read_text(encoding="utf-8", errors="surrogateescape")
    filename = parse_result_section(result, "subtr_refdem")["Data_output_file"]
    with TemporaryDirectory(prefix=".large-look-filter-", dir=".") as staging:
        pending = Path(staging) / "coreg.out"
        pending.write_text(_replace_source(original, corrected.name), encoding="utf-8", errors="surrogateescape")
        card = Path(staging) / "filtphase.dorisin"
        text = Path("../dorisin/filtphase.dorisin").read_text(encoding="utf-8")
        if re.search(r"(?im)^\s*PF_IN_FILE\s+", text):
            raise ValueError("PF_IN_FILE conflicts with the large_look filter input")
        text, count = re.subn(r"(?im)^I_RESFILE[ \t]+[^\n]+", lambda _: f"I_RESFILE {pending}", text)
        if count != 1:
            raise ValueError("Expected one I_RESFILE in the filter card")
        text = re.sub(r"(?im)^OVERWRITE(?:[ \t]+[^\n]*)?$", "OVERWRITE ON", text)
        card.write_text(text, encoding="utf-8")
        status = processor._doris(str(card))
        if status != 0 or not processor._process_complete(pending, "filtphase"):
            return 1
        fields = parse_result_section(pending, "filtphase")
        shape = product_shape(fields)
        upstream = product_shape(parse_result_section(result, "subtr_refdem"))
        output = data_output_path(Path.cwd(), fields)
        if shape != upstream or not output.is_file() or output.stat().st_size != shape[0] * shape[1] * 8:
            raise RuntimeError("DORIS did not produce a complete large_look filtered raster")
        atomic_text(result, _replace_source(pending.read_text(encoding="utf-8"), filename))
    return 0
