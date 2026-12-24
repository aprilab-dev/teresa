"""Select and process DORIS interferograms in independent pair directories."""
import os
from pathlib import Path
import shutil

from teresa.coregistion.dorisCoregistion import dorisCoregistion
from teresa.coregistion.pair_selection import select_pairs, write_selection_csv
from teresa.coregistion.pair_workspace import (
    _directory, pair_layout_lock, pair_output_directory, prepare_pair_inputs, prepare_pair_output,
)
from teresa.processor.postprocess import _enabled, resolve_executable
from teresa.slcStack.dorisCoregisteredStack import resampled_product
from teresa.utils.TeresaLog import global_log


COREG_STEPS = ("coarseorb", "coarsecorr", "fine", "coregpm", "resample")
INTERFEROMETRY_STEPS = (
    "interfero", "coherence", "comprefpha", "subtrrefpha", "comprefdem",
    "subtrrefdem", "filtphase", "unwrap",
)
CARD_LAYOUT = {"PROCESS", "M_RESFILE", "S_RESFILE", "I_RESFILE", "LOGFILE", "STOP"}
CARD_OUTPUTS = {
    "RS_OUT_FILE", "INT_OUT_CINT", "COH_OUT_COH", "SRP_OUT_CINT",
    "SRP_OUT_REFPHA", "CRD_OUT_DEM", "CRD_OUT_DEM_LP", "CRD_OUT_FILE",
    "CRD_OUT_DEMI", "SRD_OUT_CINT", "PF_OUT_FILE", "UW_OUT_FILE", "UW_SNAPHU_LOG",
}


def _local_output(pair_root, directory, value):
    path = (directory / str(value)).resolve()
    if not path.is_relative_to(pair_root) or path == pair_root:
        raise ValueError(f"Output path must stay inside {pair_root}: {value}")


def _read_card(path):
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        body = line.split("//", 1)[0].strip()
        if not body:
            continue
        tokens = body.split(None, 1)
        key = tokens[0].upper()
        if key == "STOP":
            break
        if len(tokens) == 2 and (key.startswith("CRD_IN_") or key == "SRD_OUT_CINT"):
            values[key] = tokens[1].strip()
    return values


class dorisInterferometry(dorisCoregistion):
    def prepare_input_cards(self, pair_root, needs_coregistration, common_grid=False):
        source = Path(__file__).resolve().parents[1] / "processor" / "dorisin"
        destination = pair_root / "dorisin"
        destination.mkdir(exist_ok=True)
        dem = pair_root / "dem"
        dem.mkdir(exist_ok=True)
        slave = pair_root / "slave"
        for directory in (destination, dem):
            if directory.is_symlink():
                raise ValueError(f"Pair directory must be local: {directory}")

        steps = INTERFEROMETRY_STEPS + ("dem",)
        if needs_coregistration:
            steps = COREG_STEPS + steps
        for step in steps:
            name = step + ".dorisin"
            template = source / name
            shared = self.slc_stack.workspace / "dorisin" / name
            base = shared if step in COREG_STEPS and shared.is_file() else template
            overrides = self.params.get(step, {})
            if not isinstance(overrides, dict):
                raise ValueError(f"{step} must be a mapping")
            overrides = {key.strip().upper(): value for key, value in overrides.items()}
            if overrides.keys() & CARD_LAYOUT:
                raise ValueError(f"{step} cannot override the pair's DORIS process or result-file layout")

            # Pair-local coregistration starts with the workspace's effective cards.
            # Keep the metadata and log destinations from the installed templates.
            layout = {}
            for line in template.read_text(encoding="utf-8").splitlines():
                tokens = line.split(None, 1)
                if tokens and tokens[0].upper() in CARD_LAYOUT:
                    layout[tokens[0].upper()] = line
            lines = []
            for line in base.read_text(encoding="utf-8").splitlines():
                tokens = line.split(None, 1)
                key = tokens[0].upper() if tokens else ""
                if key in layout:
                    line = layout[key]
                elif common_grid and key == "OVERWRITE":
                    line = "OVERWRITE ON"
                elif key in overrides:
                    line = f"{key}    {overrides[key]}"
                if key in CARD_OUTPUTS:
                    replacement = line.split("//", 1)[0].split(None, 1)
                    value = replacement[1].strip() if len(replacement) == 2 else ""
                    if value and (step, key, value) != ("dem", "CRD_OUT_FILE", "/dev/null"):
                        _local_output(pair_root, dem if step == "dem" else slave, value)
                lines.append(line)
            card = destination / name
            if card.is_symlink():
                raise ValueError(f"Pair card must be a local file: {card}")
            card.write_text("\n".join(lines) + "\n", encoding="utf-8")

        for section, key in (("los", "output_file"), ("geotiff", "output_dir")):
            value = self.params.get(section, {}).get(key)
            if value:
                _local_output(pair_root, slave, value)
        dem_result = dem / "slavedem.res"
        if dem_result.is_symlink():
            raise ValueError(f"DEM result file must be local: {dem_result}")
        if not dem_result.exists():
            shutil.copyfile(pair_root / "master" / "master.res", dem_result)

    def _remove_terrain(self, pair, pair_root, slave_dir):
        from teresa.processor.terrain import remove_terrain

        resolved_slave = slave_dir.resolve()
        dem = _read_card(pair_root / "dorisin" / "comprefdem.dorisin")
        if "CRD_IN_DEM" in dem:
            dem_path = Path(dem["CRD_IN_DEM"]).expanduser()
            if not dem_path.is_absolute():
                dem_path = resolved_slave / dem_path
            dem["CRD_IN_DEM"] = os.path.abspath(dem_path)
        subtrrefdem = _read_card(pair_root / "dorisin" / "subtrrefdem.dorisin")
        srd_out = subtrrefdem.get("SRD_OUT_CINT", "").strip() or "cint.minrefdem.raw"
        output = (resolved_slave / srd_out).absolute()
        a_res = Path(self.slc_stack.meta_path_map[pair.master_date]).resolve()
        b_res = Path(self.slc_stack.meta_path_map[pair.slave_date]).resolve()
        remove_terrain(
            self.doris,
            resolved_slave,
            grid_res=a_res,
            grid_iq=(pair_root / "master" / "image_crop.raw").resolve(),
            a_res=a_res,
            b_res=b_res,
            dem=dem,
            output=output,
        )

    def process_pair(self, pair, pair_root):
        reference_date = self.slc_stack.master_date
        needs_coregistration = pair.master_date != reference_date
        resampled_image = None if needs_coregistration else self.slc_stack.require_resampled_image(pair.slave_date)
        prepare_pair_inputs(
            pair_root, self.slc_stack.workspace, pair.master_date, pair.slave_date,
            reference_date, resampled_image=resampled_image,
        )
        self.prepare_input_cards(pair_root, needs_coregistration)
        slave_dir = pair_root / "slave"
        master_res = pair_root / "master" / "master.res"
        if needs_coregistration:
            for step in COREG_STEPS:
                getattr(self.doris, step)(str(slave_dir))
            resampled_product(slave_dir)
        terrain_enabled = _enabled(self.params.get("teresa_terrain"), False)
        for step in INTERFEROMETRY_STEPS:
            if terrain_enabled and step == "comprefdem":
                self._remove_terrain(pair, pair_root, slave_dir)
            elif terrain_enabled and step == "subtrrefdem":
                continue
            elif step == "filtphase":
                corrected = self.doris.large_look(str(slave_dir))
                self.doris.filtphase(str(slave_dir), corrected=corrected)
            else:
                getattr(self.doris, step)(str(slave_dir))
        self.doris.los(str(slave_dir), str(master_res))
        global_log.start_dem()
        self.doris.dem(str(pair_root / "dem"))
        global_log.end_dem()
        self.doris.geocode(str(pair_root))
        self.doris.geotiff(str(slave_dir), str(pair_root), str(master_res))

    def run(self):
        # DORIS processing and file locks are supported on the Linux host.
        import fcntl

        self.doris.validate_postprocess()
        executable = resolve_executable(os.getenv("STACK_BUILDER_DORIS", self.params["doris_path"]))
        if executable is None:
            raise FileNotFoundError("DORIS executable not found")
        pairs_dir = pair_output_directory(self.slc_stack.workspace, self.params)
        if pairs_dir.parent != self.slc_stack.workspace:
            _directory(pairs_dir.parent)
        _directory(pairs_dir)

        # Serialize interference writes within a workspace. Shared registration
        # keeps using its original directory and is independent of this lock.
        lock_path = pairs_dir / ".interferometry.lock"
        with os.fdopen(os.open(lock_path, os.O_CREAT | os.O_NOFOLLOW | os.O_WRONLY, 0o660), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self._run_locked(pairs_dir, executable)

    def _run_locked(self, pairs_dir, executable):
        candidates = select_pairs(
            self.slc_stack.meta_path_map, self.slc_stack.master_date,
            executable, self.slc_stack.pair_selection,
        )
        report = pairs_dir / "pair_selection.csv"
        selected = [candidate for candidate in candidates if candidate.status == "selected"]
        mode = self.params.get("pair_grid", "common")
        common = None
        if selected and mode == "common":
            from teresa.coregistion.common_interferometry import CommonGridInterferometry
            common = CommonGridInterferometry(self, pairs_dir, executable, selected)
        if selected:
            with pair_layout_lock(pairs_dir, exclusive=True):
                archived = prepare_pair_output(pairs_dir, mode)
            if archived is not None:
                global_log.write(f"Archived previous interferometry results: {archived}")
        write_selection_csv(report, candidates)
        errors = [candidate for candidate in candidates if candidate.status == "error"]
        for pair in errors:
            global_log.write(f"Baseline calculation failed for {pair.name}: {pair.reason}")
        global_log.write(f"Selected {len(selected)} of {len(candidates)} pairs. Selection: {report}")
        if not selected:
            if errors:
                raise RuntimeError(f"No pair selected and {len(errors)} baseline calculations failed. See {report}")
            return

        if common is not None:
            global_log.write(f"Using existing SLCs on the {common.reference} common grid. Results: {pairs_dir}")

        global_log.radar_type = self.slc_stack.radar_type
        global_log.start_global(task_count=len(selected))
        original_dir = Path.cwd()
        original_params = self.doris.params
        try:
            for pair in selected:
                pair_root = pairs_dir / pair.name
                self.doris.params = {
                    **self.params,
                    "doris_path": executable,
                    "stack_parameters": {
                        **self.params["stack_parameters"],
                        "work_dir": str(pair_root),
                        "masterDate": pair.master_date,
                    },
                }
                task = {
                    "processing_date": pair.name,
                    "meta_file": self.slc_stack.meta_path_map[pair.slave_date].name,
                    "data_file": self.slc_stack.data_path_map[pair.slave_date].name,
                    "master": pair.master_date,
                    "slave": pair.slave_date,
                }
                global_log.start_task(task)
                try:
                    if common is None:
                        self.process_pair(pair, pair_root)
                    else:
                        common.process(pair, pair_root)
                except Exception:
                    global_log.end_task(success=False)
                    raise
                global_log.end_task(success=True)
        finally:
            self.doris.params = original_params
            os.chdir(original_dir)
