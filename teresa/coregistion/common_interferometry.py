"""Form interferograms from phase-preserving SLCs on the stack reference grid."""
from hashlib import sha256
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory

from teresa.coregistion.common_grid import read_slc, write_coherence, write_interferogram
from teresa.coregistion.pair_workspace import _directory, _isolated_result, _link_input, _stage_text, _NATIVE_STAGES
from teresa.processor.common_reference import (
    combine_flat_phase,
    compute_dem_heights,
    compute_reference_components,
    write_topography_difference,
)
from teresa.processor.common_result import initialize_result, product_fields, record_stage
from teresa.processor.postprocess import (
    _enabled,
    data_output_path,
    parse_result_section,
    postprocess_enabled,
    product_shape,
    read_radar_wavelength,
)
from teresa.utils.TeresaLog import global_log


def options(params, section):
    return {name.strip().upper(): value for name, value in params.get(section, {}).items()}


def positive_pair(value):
    first, second = (int(part) for part in str(value).split())
    if min(first, second) <= 0:
        raise ValueError(f"Expected two positive integers, got {value!r}")
    return first, second


def identity(path):
    path = Path(path).resolve()
    info = path.stat()
    return str(path), info.st_size, info.st_mtime_ns


def digest(value):
    return sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def raster_is_complete(path, shape, sample_bytes):
    return path.is_file() and path.stat().st_size == math.prod(shape) * sample_bytes


class CommonGridInterferometry:
    def __init__(self, workflow, pairs_dir, executable, selected):
        self.workflow = workflow
        self.doris = workflow.doris
        self.stack = workflow.slc_stack
        self.params = workflow.params
        self.reference = self.stack.master_date
        self.reference_res = self.stack.meta_path_map[self.reference]
        self.executable = Path(executable)
        self.cache = (
            pairs_dir / ".reference_geometry" if pairs_dir.parent == self.stack.workspace
            else pairs_dir.parent / "reference_geometry"
        )
        self.interfero = options(self.params, "interfero")
        self.coherence = options(self.params, "coherence")
        self.flat = options(self.params, "comprefpha")
        self.terrain = self.dem_options("comprefdem")
        self.dem = self.dem_options("dem")
        self.initial_looks = positive_pair(self.interfero.get("INT_MULTILOOK", "1 1"))
        extra = positive_pair(options(self.params, "subtrrefpha").get("SRP_MULTILOOK", "4 4"))
        self.output_looks = tuple(a*b for a, b in zip(self.initial_looks, extra))
        self.coherence_looks = positive_pair(self.coherence.get("COH_MULTILOOK", "4 4"))
        self.coherence_window = positive_pair(self.coherence.get("COH_WINSIZE", "5 5"))
        self.coherence_method = str(self.coherence.get("COH_METHOD", "REFPHASE_ONLY")).strip().upper()
        if _enabled(self.params.get("coherence"), True) and self.coherence_method != "REFPHASE_ONLY":
            raise ValueError("Common-grid coherence supports COH_METHOD=REFPHASE_ONLY")
        if str(self.flat.get("FE_METHOD", "porbits")).strip().lower() != "porbits":
            raise ValueError("Common-grid flat-earth correction requires comprefpha.FE_METHOD=porbits")
        if str(options(self.params, "subtrrefpha").get("SRP_METHOD", "polynomial")).strip().lower() != "polynomial":
            raise ValueError("Common-grid flat-earth correction requires subtrrefpha.SRP_METHOD=polynomial")
        if str(self.terrain.get("CRD_INCLUDE_FE", "OFF")).strip().upper() not in {"OFF", "NO", "0"}:
            raise ValueError("Common-grid terrain correction requires comprefdem.CRD_INCLUDE_FE=OFF")
        if postprocess_enabled(self.params) and _enabled(self.params.get("unwrap"), True):
            mode = str(options(self.params, "unwrap").get("UW_SNAPHU_MODE", "DEFO")).strip().upper()
            if mode not in {"DEFO", "SMOOTH"}:
                raise ValueError("Common-grid unwrapping supports UW_SNAPHU_MODE=DEFO or SMOOTH")
            if self.coherence_looks != self.output_looks and _enabled(self.params.get("coherence"), True):
                raise ValueError("COH_MULTILOOK must equal the combined INT_MULTILOOK and SRP_MULTILOOK")
        dates = {date for pair in selected for date in (pair.master_date, pair.slave_date)}
        self.slcs = {self.reference: read_slc(self.reference_res, "crop")}
        reference_wavelength = read_radar_wavelength(self.reference_res)
        for date in sorted(dates - {self.reference}):
            self.stack.require_resampled_image(date)
            metadata = self.stack.meta_path_map[date]
            if not math.isclose(read_radar_wavelength(metadata), reference_wavelength, rel_tol=1e-6):
                raise ValueError(f"Acquisition {date} has a different radar wavelength from {self.reference}")
            self.slcs[date] = read_slc(metadata, "resample")
        self.windows = {}
        for pair in selected:
            first, second = self.slcs[pair.master_date], self.slcs[pair.slave_date]
            overlap = first.window.intersection(second.window).intersection(self.slcs[self.reference].window)
            overlap.looked_shape(self.output_looks)
            self.windows[pair.name] = overlap
        self.dem_identity = {
            "terrain": identity(self.terrain["CRD_IN_DEM"]),
            "geocode": identity(self.dem["CRD_IN_DEM"]),
        }
        self.geometry_inputs = {
            "executable": identity(self.executable),
            "reference": identity(self.reference_res),
            "flat": self.flat,
            "terrain": self.terrain,
            "dem": self.dem_identity,
        }

    def dem_options(self, section):
        values = options(self.params, section)
        for name in ("CRD_IN_DEM", "CRD_IN_SIZE", "CRD_IN_FORMAT", "CRD_IN_DELTA", "CRD_IN_UL"):
            if name not in values:
                raise ValueError(f"Common grid requires {section}.{name}")
        name = Path(str(values["CRD_IN_DEM"]).strip()).expanduser()
        if not name.is_absolute():
            name = Path(self.stack.work_dir) / name
        path = name.resolve()
        shape = positive_pair(values["CRD_IN_SIZE"])
        data_format = str(values["CRD_IN_FORMAT"]).strip().upper()
        sample_bytes = {"R4": 4, "I2": 2, "I2_BIGENDIAN": 2, "R8": 8}.get(data_format)
        if sample_bytes is None:
            raise ValueError(f"Unsupported {section}.CRD_IN_FORMAT: {data_format}")
        if not raster_is_complete(path, shape, sample_bytes):
            raise ValueError(
                f"{section}.CRD_IN_SIZE/FORMAT declares {math.prod(shape) * sample_bytes} bytes, "
                f"which does not match the DEM {path}"
            )
        values["CRD_IN_DEM"] = str(path)
        return values

    def prepare(self, pair, root):
        for folder in (root, root / "master", root / "slave"):
            _directory(folder)
        slave = root / "slave"
        master = root / "master"
        a, b = pair.master_date, pair.slave_date
        a_res, b_res = self.stack.meta_path_map[a], self.stack.meta_path_map[b]
        first, second = self.slcs[a], self.slcs[b]
        from teresa.processor.large_look import settings

        signature_params = dict(self.workflow.params)
        if not settings(signature_params)[0]:
            signature_params.pop("large_look", None)
        if not _enabled(signature_params.get("teresa_terrain"), False):
            signature_params.pop("teresa_terrain", None)
        manifest = {
            "master_date": a,
            "slave_date": b,
            "reference_date": self.reference,
            "geometry": "common_grid",
            "reused_coregistration": True,
            "rasters": {"first": str(first.path), "second": str(second.path)},
            "signature": digest((
                1, identity(a_res), identity(b_res), identity(first.path), identity(second.path),
                self.geometry_inputs, signature_params,
            )),
        }
        marker = root / ".pair-inputs.json"
        saved = json.dumps(manifest, indent=2, sort_keys=True) + "\n"
        if marker.exists() and marker.read_text(encoding="utf-8") != saved:
            raise ValueError(f"Common-grid inputs or parameters changed for {root}; choose a new common_grid_dir")
        _link_input(master / "image_crop.raw", self.slcs[self.reference].path)
        _link_input(slave / "image.raw", read_slc(b_res, "crop").path)
        _link_input(slave / "stack_resampled.raw", second.path)
        _stage_text(
            master / "master.res",
            _isolated_result(self.reference_res, _NATIVE_STAGES, {"crop": "../master/image_crop.raw"}),
        )
        _stage_text(
            slave / "slave.res",
            _isolated_result(b_res, _NATIVE_STAGES | {"resample"}, {
                "crop": "image.raw", "resample": "stack_resampled.raw",
            }),
        )
        initialize_result(slave / "coreg.out")
        _stage_text(marker, saved)

    def component(self, date, window):
        if date == self.reference:
            return None
        secondary = self.stack.meta_path_map[date]
        key = digest((identity(secondary), vars(window), self.output_looks, self.geometry_inputs))[:24]
        _directory(self.cache)
        path = self.cache / f"{date}-{key}"
        _directory(path)
        terrain = None if _enabled(self.params.get("teresa_terrain"), False) else self.terrain
        return compute_reference_components(
            path, self.executable, self.reference_res, secondary, window,
            self.output_looks, self.flat, terrain,
        )

    def output(self, slave, name):
        path = slave / str(name)
        if path.resolve().parent != slave or path.is_symlink():
            raise ValueError(f"Common-grid output must be a regular file directly inside {slave}: {name}")
        return path

    def record_product(self, slave, label, step, window, looks, target, sample_bytes, write, method=None):
        result = slave / "coreg.out"
        global_log.step_start(label)
        try:
            shape = window.looked_shape(looks)
            if self.doris._process_complete(str(result), step):
                fields = parse_result_section(result, step)
                if data_output_path(slave, fields) != target or product_shape(fields) != shape \
                        or not raster_is_complete(target, shape, sample_bytes):
                    raise ValueError(f"Incomplete or inconsistent existing common-grid product: {target}")
                status = "SKIPPED"
            else:
                write()
                if not raster_is_complete(target, shape, sample_bytes):
                    raise ValueError(f"Wrong size for common-grid product {target}")
                fmt = "complex_real4" if sample_bytes == 8 else "real4"
                fields = product_fields(window, looks, target.name, fmt)
                if method:
                    fields = {"Method": method, **fields}
                record_stage(result, step, fields)
                status = "SUCCESS"
        except Exception:
            global_log.step_end(label, status="FAIL")
            raise
        global_log.step_end(label, status=status)
        if label != "comprefdem":
            self.doris._visualize(label, str(slave))

    def geocode(self, root, window, secondary_res):
        from teresa.utils.geocode._geocode import run_geocode_forward

        global_log.step_start("geocode")
        shape = window.looked_shape(self.output_looks)
        lat, lon = root / "lat.raw", root / "lon.raw"
        try:
            if all(raster_is_complete(path, shape, 4) for path in (lat, lon)):
                status = "SKIPPED"
            else:
                dem_key = digest((vars(window), self.output_looks, self.geometry_inputs, self.dem))[:24]
                dem_cache = self.cache / f"height-{dem_key}"
                _directory(dem_cache)
                dem_radar = compute_dem_heights(
                    dem_cache, self.executable, self.reference_res, secondary_res, window,
                    self.output_looks, self.dem,
                )
                with TemporaryDirectory(prefix=".geocode-", dir=root) as temp:
                    tmp = Path(temp)
                    run_geocode_forward(
                        str(dem_radar), str(self.reference_res),
                        alooks=self.output_looks[0], rlooks=self.output_looks[1],
                        output_lat=str(tmp / lat.name), output_lon=str(tmp / lon.name),
                        log_file=str(root / "run_lut_generation.log"),
                        radar_window=(window.first_line, window.last_line, window.first_pixel, window.last_pixel),
                    )
                    for path in (lat, lon):
                        pending = tmp / path.name
                        if not raster_is_complete(pending, shape, 4):
                            raise ValueError(f"Wrong size for common-grid lookup table {pending}")
                        pending.replace(path)
                status = "SUCCESS"
        except Exception:
            global_log.step_end("geocode", status="FAIL")
            raise
        global_log.step_end("geocode", status=status)
        self.doris._visualize("geocode", str(root / "slave"))

    def process(self, pair, root):
        self.prepare(pair, root)
        self.workflow.prepare_input_cards(root, needs_coregistration=False, common_grid=True)
        slave = root / "slave"
        result = slave / "coreg.out"
        a, b = pair.master_date, pair.slave_date
        first, second = self.slcs[a], self.slcs[b]
        window = self.windows[pair.name]
        target = self.output(slave, self.interfero.get("INT_OUT_CINT", "interfero.raw"))
        self.record_product(
            slave, "interfero", "interfero", window, self.initial_looks, target, 8,
            lambda: write_interferogram(first, second, window, self.initial_looks, target),
        )

        global_log.step_start("comprefpha")
        try:
            endpoint_a, endpoint_b = self.component(a, window), self.component(b, window)
            phase = combine_flat_phase(endpoint_a, endpoint_b, self.reference_res)
            if self.doris._process_complete(str(result), "comp_refphase"):
                status = "SKIPPED"
            else:
                record_stage(result, "comp_refphase", phase.section_fields())
                status = "SUCCESS"
        except Exception:
            global_log.step_end("comprefpha", status="FAIL")
            raise
        global_log.step_end("comprefpha", status=status)

        if postprocess_enabled(self.params) and _enabled(self.params.get("coherence"), True):
            target = self.output(slave, self.coherence.get("COH_OUT_COH", "coherence.raw"))
            self.record_product(
                slave, "coherence", "coherence", window, self.coherence_looks, target, 4,
                lambda: write_coherence(
                    first, second, window, self.coherence_looks, self.coherence_window,
                    target, flat_phase=phase.phase,
                ),
                method=self.coherence_method,
            )
        self.doris.subtrrefpha(str(slave))
        if _enabled(self.params.get("teresa_terrain"), False):
            from teresa.processor.terrain import remove_terrain

            srd_out = str(
                options(self.params, "subtrrefdem").get("SRD_OUT_CINT") or ""
            ).strip() or "cint.minrefdem.raw"
            remove_terrain(
                self.doris,
                slave.resolve(),
                grid_res=Path(self.reference_res).resolve(),
                grid_iq=Path(self.slcs[self.reference].path).resolve(),
                a_res=Path(self.stack.meta_path_map[a]).resolve(),
                b_res=Path(self.stack.meta_path_map[b]).resolve(),
                dem=dict(self.terrain),
                output=self.output(slave, srd_out).resolve(),
            )
        else:
            target = self.output(slave, "refdem.raw")
            self.record_product(
                slave, "comprefdem", "comp_refdem", window, self.output_looks, target, 4,
                lambda: write_topography_difference(
                    target, window, self.output_looks, endpoint_a, endpoint_b,
                    float(self.terrain.get("CRD_IN_NODATA", -32768)),
                ),
            )
            self.doris.subtrrefdem(str(slave))
        corrected = self.doris.large_look(str(slave))
        self.doris.filtphase(str(slave), corrected=corrected)
        self.doris.unwrap(str(slave))
        physical_master = str(self.stack.meta_path_map[a])
        self.doris.los(str(slave), physical_master)
        self.geocode(root, window, self.stack.meta_path_map[b])
        self.doris.geotiff(str(slave), str(root), physical_master)
