import os
import re
import glob
import subprocess
import shutil
from teresa.utils.TeresaLog import global_log
from teresa.utils.geocode._geocode import run_geocode_forward
from teresa.processor.postprocess import (
    create_los_displacement,
    export_pair_geotiffs,
    postprocess_enabled,
    resolve_executable,
    validate_postprocess_config,
)

# DorisExpert
class dorisProcessor():
    def __init__(self, params):
        self.params = params   

    @staticmethod
    def _enabled(section, default=False):
        if not isinstance(section, dict):
            return default
        value = section.get("enabled", default)
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
        return bool(value)

    def _visualize(self, step, path):
        """Optional previews must never interrupt the processing pipeline."""
        try:
            from teresa.visualization.html_report import update_report
            update_report(path, step, self.params)
        except Exception as exc:
            import warnings
            warnings.warn("TERESA visualization %s: %s" % (step, exc))

    def _doris(self, arg, extra_path=None):
        _DORIS = os.getenv('STACK_BUILDER_DORIS', self.params['doris_path'])
        env = os.environ.copy()
        if extra_path:
            env["PATH"] = extra_path + os.pathsep + env.get("PATH", "")
        with open("doris.log", 'a') as log_file:
            return subprocess.call([_DORIS, arg], stdout=log_file, stderr=log_file, env=env)

    @staticmethod
    def _process_complete(result_file, process_flag):
        if not os.path.exists(result_file):
            return False
        with open(result_file, encoding="utf-8", errors="ignore") as stream:
            match = re.search(rf"^\s*{re.escape(process_flag)}:\s*([01])", stream.read(), re.MULTILINE)
        return bool(match and match.group(1) == "1")

    def validate_postprocess(self):
        validate_postprocess_config(self.params, check_dependencies=True)

    def coarseorb(self, path):
        global_log.step_start("coarseorb")
        os.chdir(path)
        if os.path.exists('coreg.out'):
            with open('coreg.out') as coreg_out:
                if [line for line in coreg_out if 'coarse_orbits:' in line][0].split()[1] == '1':
                    global_log.step_end("coarseorb", status="SKIPPED")
                    return
        
        self._doris('../dorisin/coarseorb.dorisin')

        if os.path.exists('coreg.out'):
            with open('coreg.out') as coreg_out:
                if [line for line in coreg_out if 'coarse_orbits:' in line][0].split()[1] == '0':
                    global_log.step_end("coarseorb", status="FAIL")
                    raise ValueError(f"coarseorb error.")
        
        global_log.step_end("coarseorb", status="SUCCESS")

    def coarsecorr(self, path):
        global_log.step_start("coarsecorr")
        os.chdir(path)
        if os.path.exists('coreg.out'):
            with open('coreg.out') as coreg_out:
                if [line for line in coreg_out if 'coarse_correl:' in line][0].split()[1] == '1':
                    global_log.step_end("coarsecorr", status="SKIPPED")
                    return
        
        self._doris('../dorisin/coarsecorr.dorisin')
        
        if os.path.exists('coreg.out'):
            with open('coreg.out') as coreg_out:
                if [line for line in coreg_out if 'coarse_correl:' in line][0].split()[1] == '0':
                    global_log.step_end("coarsecorr", status="FAIL")
                    raise ValueError(f"coarsecorr error.")
        
        global_log.step_end("coarsecorr", status="SUCCESS")

    def fine(self, path):
        global_log.step_start("fine")
        os.chdir(path)
        if os.path.exists('coreg.out'):
            with open('coreg.out') as coreg_out:
                if [line for line in coreg_out if 'fine_coreg:' in line][0].split()[1] == '1':
                    global_log.step_end("fine", status="SKIPPED")
                    return

        self._doris('../dorisin/fine.dorisin')

        if os.path.exists('coreg.out'):
            with open('coreg.out') as coreg_out:
                if [line for line in coreg_out if 'fine_coreg:' in line][0].split()[1] == '0':
                    global_log.step_end("fine", status="FAIL")
                    raise ValueError(f"fine error.")
        
        global_log.step_end("fine", status="SUCCESS")

    def coregpm(self, path):
        global_log.step_start("coregpm")
        os.chdir(path)
        if os.path.exists('coreg.out'):
            with open('coreg.out') as coreg_out:
                if [line for line in coreg_out if 'comp_coregpm:' in line][0].split()[1] == '1':
                    global_log.step_end("coregpm", status="SKIPPED")
                    return
                
        self._doris('../dorisin/coregpm.dorisin')

        if os.path.exists('coreg.out'):
            with open('coreg.out') as coreg_out:
                if [line for line in coreg_out if 'comp_coregpm:' in line][0].split()[1] == '0':
                    global_log.step_end("coregpm", status="FAIL")
                    raise ValueError(f"coregpm error.")
        
        global_log.step_end("coregpm", status="SUCCESS")

    def resample(self, path):
        global_log.step_start("resample")
        os.chdir(path)
        if os.path.exists('slave.res'):
            with open('slave.res') as coreg_out:
                if [line for line in coreg_out if 'resample:' in line][0].split()[1] == '1':
                    global_log.step_end("resample", status="SKIPPED")
                    return

        self._doris('../dorisin/resample.dorisin')
        
        if os.path.exists('slave.res'):
            with open('slave.res') as coreg_out:
                if [line for line in coreg_out if 'resample:' in line][0].split()[1] == '0':
                    global_log.step_end("resample", status="FAIL")
                    raise ValueError(f"resample error.")
        
        global_log.step_end("resample", status="SUCCESS")

    def interfero(self, path):
        global_log.step_start("interfero")
        os.chdir(path)
        if os.path.exists('coreg.out'):
            with open('coreg.out') as coreg_out:
                if [line for line in coreg_out if 'interfero:' in line][0].split()[1] == '1':
                    global_log.step_end("interfero", status="SKIPPED")
                    self._visualize("interfero", path)
                    return

        self._doris('../dorisin/interfero.dorisin')

        if os.path.exists('coreg.out'):
            with open('coreg.out') as coreg_out:
                if [line for line in coreg_out if 'interfero:' in line][0].split()[1] == '0':
                    global_log.step_end("interfero", status="FAIL")
                    raise ValueError(f"interfero error.")
        
        global_log.step_end("interfero", status="SUCCESS")
        self._visualize("interfero", path)

    def coherence(self, path):
        if not postprocess_enabled(self.params) or not self._enabled(self.params.get("coherence"), True):
            return
        global_log.step_start("coherence")
        os.chdir(path)
        if self._process_complete("coreg.out", "coherence"):
            global_log.step_end("coherence", status="SKIPPED")
            self._visualize("coherence", path)
            return
        status = self._doris("../dorisin/coherence.dorisin")
        if status != 0 or not self._process_complete("coreg.out", "coherence"):
            global_log.step_end("coherence", status="FAIL")
            raise RuntimeError("DORIS coherence step failed; see doris.log.")
        global_log.step_end("coherence", status="SUCCESS")
        self._visualize("coherence", path)


    def comprefpha(self, path):
        global_log.step_start("comprefpha")
        os.chdir(path)
        if os.path.exists('coreg.out'):
            with open('coreg.out') as coreg_out:
                if [line for line in coreg_out if 'comp_refphase:' in line][0].split()[1] == '1':
                    global_log.step_end("comprefpha", status="SKIPPED")
                    return

        self._doris('../dorisin/comprefpha.dorisin')

        if os.path.exists('coreg.out'):
            with open('coreg.out') as coreg_out:
                if [line for line in coreg_out if 'comp_refphase:' in line][0].split()[1] == '0':
                    global_log.step_end("comprefpha", status="FAIL")
                    raise ValueError(f"comprefpha error.")
        
        global_log.step_end("comprefpha", status="SUCCESS")
        

    def subtrrefpha(self, path):
        global_log.step_start("subtrrefpha")
        os.chdir(path)
        if os.path.exists('coreg.out'):
            with open('coreg.out') as coreg_out:
                if [line for line in coreg_out if 'subtr_refphase:' in line][0].split()[1] == '1':
                    global_log.step_end("subtrrefpha", status="SKIPPED")
                    self._visualize("subtrrefpha", path)
                    return

        self._doris('../dorisin/subtrrefpha.dorisin')

        if os.path.exists('coreg.out'):
            with open('coreg.out') as coreg_out:
                if [line for line in coreg_out if 'subtr_refphase:' in line][0].split()[1] == '0':
                    global_log.step_end("subtrrefpha", status="FAIL")
                    raise ValueError(f"subtrrefpha error.")
        
        global_log.step_end("subtrrefpha", status="SUCCESS")
        self._visualize("subtrrefpha", path)

    def comprefdem(self, path):
        global_log.step_start("comprefdem")
        os.chdir(path)
        if os.path.exists('coreg.out'):
            with open('coreg.out') as coreg_out:
                if [line for line in coreg_out if 'comp_refdem:' in line][0].split()[1] == '1':
                    global_log.step_end("comprefdem", status="SKIPPED")
                    return

        self._doris('../dorisin/comprefdem.dorisin')

        if os.path.exists('coreg.out'):
            with open('coreg.out') as coreg_out:
                if [line for line in coreg_out if 'comp_refdem:' in line][0].split()[1] == '0':
                    global_log.step_end("comprefdem", status="FAIL")
                    raise ValueError(f"comprefdem error.")
        
        global_log.step_end("comprefdem", status="SUCCESS")

    def subtrrefdem(self, path):
        global_log.step_start("subtrrefdem")
        os.chdir(path)
        if os.path.exists('coreg.out'):
            with open('coreg.out') as coreg_out:
                if [line for line in coreg_out if 'subtr_refdem:' in line][0].split()[1] == '1':
                    global_log.step_end("subtrrefdem", status="SKIPPED")
                    self._visualize("subtrrefdem", path)
                    return

        self._doris('../dorisin/subtrrefdem.dorisin')

        if os.path.exists('coreg.out'):
            with open('coreg.out') as coreg_out:
                if [line for line in coreg_out if 'subtr_refdem:' in line][0].split()[1] == '0':
                    global_log.step_end("subtrrefdem", status="FAIL")
                    raise ValueError(f"subtrrefdem error.")
        
        global_log.step_end("subtrrefdem", status="SUCCESS")
        self._visualize("subtrrefdem", path)

    def large_look(self, path):
        from pathlib import Path
        from teresa.processor.large_look import prepare, settings

        pair = Path(path).resolve()
        enabled, _, _ = settings(self.params)
        if not enabled and not (pair / "large_look.json").exists():
            return None
        global_log.step_start("large_look")
        try:
            downstream = any(self._process_complete(pair / "coreg.out", step)
                             for step in ("filtphase", "unwrap"))
            downstream |= (pair / str(self.params.get("los", {}).get("output_file", "los_displacement.raw"))).is_file()
            downstream |= any((pair / str(self.params.get("geotiff", {}).get("output_dir", "geocoded"))).glob("*.tif"))
            corrected, cached = prepare(pair, self.params, downstream)
        except Exception:
            global_log.step_end("large_look", status="FAIL")
            raise
        global_log.step_end("large_look", status="SKIPPED" if cached else "SUCCESS")
        if corrected is not None:
            self._visualize("large_look", path)
        return corrected

    def filtphase(self, path, corrected=None):
        if not postprocess_enabled(self.params) or not self._enabled(self.params.get("filtphase"), True):
            return
        global_log.step_start("filtphase")
        os.chdir(path)
        if self._process_complete("coreg.out", "filtphase"):
            global_log.step_end("filtphase", status="SKIPPED")
            self._visualize("filtphase", path)
            return
        try:
            if corrected is None:
                status = self._doris("../dorisin/filtphase.dorisin")
            else:
                from teresa.processor.large_look import filter_corrected
                status = filter_corrected(self, corrected)
        except Exception:
            global_log.step_end("filtphase", status="FAIL")
            raise
        if status != 0 or not self._process_complete("coreg.out", "filtphase"):
            global_log.step_end("filtphase", status="FAIL")
            raise RuntimeError("DORIS Goldstein phase filtering failed; see doris.log.")
        global_log.step_end("filtphase", status="SUCCESS")
        self._visualize("filtphase", path)

    def _unwrap_output_valid(self, path):
        """Do not trust DORIS success flags without the SNAPHU product."""
        from teresa.processor.postprocess import parse_result_section, product_shape
        config = self.params.get("unwrap", {})
        output = os.path.join(path, str(config.get("UW_OUT_FILE", "unwrapped_phase.raw")))
        if not os.path.isfile(output) or os.path.getsize(output) == 0:
            return False
        if str(config.get("UW_OUT_FORMAT", "REAL4")).upper() == "REAL4":
            rows, cols = product_shape(parse_result_section(os.path.join(path, "coreg.out"), "filtphase"))
            return os.path.getsize(output) == rows * cols * 4
        return True

    def unwrap(self, path):
        if not postprocess_enabled(self.params) or not self._enabled(self.params.get("unwrap"), True):
            return
        global_log.step_start("unwrap")
        os.chdir(path)
        from teresa.processor.coherence_mask import is_enabled, run_masked_unwrap, invalidate_disabled_mask
        if is_enabled(self.params):
            try:
                executable = resolve_executable(str(self.params.get("unwrap", {}).get("snaphu_path", "snaphu")))
                if executable is None:
                    raise FileNotFoundError("SNAPHU executable not found")
                skipped = run_masked_unwrap(self, path, executable)
            except Exception:
                global_log.step_end("unwrap", status="FAIL")
                raise
            global_log.step_end("unwrap", status="SKIPPED" if skipped else "SUCCESS")
            self._visualize("unwrap", path)
            return
        invalidate_disabled_mask(path, self.params)
        if self._process_complete("coreg.out", "unwrap"):
            if not self._unwrap_output_valid(path):
                global_log.step_end("unwrap", status="FAIL")
                raise RuntimeError("DORIS marks unwrap complete but the output is missing or has the wrong size; reset the stale unwrap state before resuming.")
            global_log.step_end("unwrap", status="SKIPPED")
            self._visualize("unwrap", path)
            return

        executable = str(self.params.get("unwrap", {}).get("snaphu_path", "snaphu"))
        resolved = resolve_executable(executable)
        if resolved is None:
            global_log.step_end("unwrap", status="FAIL")
            raise FileNotFoundError(f"SNAPHU executable not found: {executable}")
        status = self._doris("../dorisin/unwrap.dorisin", extra_path=os.path.dirname(resolved))
        if status != 0 or not self._process_complete("coreg.out", "unwrap") or not self._unwrap_output_valid(path):
            global_log.step_end("unwrap", status="FAIL")
            raise RuntimeError("SNAPHU phase unwrapping failed; see doris.log and snaphu.log.")
        global_log.step_end("unwrap", status="SUCCESS")
        self._visualize("unwrap", path)

    def los(self, path, master_res):
        if not postprocess_enabled(self.params) or not self._enabled(self.params.get("los"), True):
            return None
        global_log.step_start("los")
        config = self.params.get("los", {})
        output_name = str(config.get("output_file", "los_displacement.raw"))
        output_path = os.path.join(path, output_name)
        if os.path.exists(output_path):
            global_log.step_end("los", status="SKIPPED")
            self._visualize("los", path)
            return output_path
        try:
            result = create_los_displacement(
                pair_dir=path,
                master_res=master_res,
                output_name=output_name,
                input_nodata=float(config.get("input_nodata", -999.0)),
                output_nodata=float(config.get("nodata", -999.0)),
            )
        except Exception:
            global_log.step_end("los", status="FAIL")
            raise
        global_log.step_end("los", status="SUCCESS")
        self._visualize("los", path)
        return str(result)

    
    def dem(self, path):
        global_log.step_start("dem")
        os.chdir(path)
        if os.path.exists('coreg.out'):
            with open('coreg.out') as coreg_out:
                if [line for line in coreg_out if 'dem_assist:' in line][0].split()[1] == '1':
                    global_log.step_end("dem", status="SKIPPED")
                    return

        self._doris('../dorisin/dem.dorisin')
        
        if os.path.exists('coreg.out'):
            with open('coreg.out') as coreg_out:
                if [line for line in coreg_out if 'dem_assist:' in line][0].split()[1] == '0':
                    global_log.step_end("dem", status="FAIL")
                    raise ValueError(f"dem error.")
        global_log.step_end("dem", status="SUCCESS")
    
    def geocode(self, path):
        global_log.step_start("geocode")
        if os.path.exists(os.path.join(path, "lat.raw")) and os.path.exists(os.path.join(path, "lon.raw")):
            global_log.step_end("geocode", status="SKIPPED")
            self._visualize("geocode", path)
            return
        preferred_dem = os.path.join(path, "dem", "dem_radar.raw")
        dem_radar_file = preferred_dem if os.path.exists(preferred_dem) else None
        if dem_radar_file is None:
            candidates = glob.glob(os.path.join(path, "**", "dem_radar.raw"), recursive=True)
            dem_radar_file = candidates[0] if candidates else None
        if dem_radar_file is None:
            global_log.step_end("geocode", status="FAIL")
            raise ValueError(f"dem_radar.raw not found for geocode.")
        
        # Read rlooks and alooks from coreg.out
        coreg_out_candidates: list = []
        coreg_out_candidates = glob.glob(os.path.join(path, "**", "coreg.out"), recursive=True)
        if len(coreg_out_candidates) == 0:
            raise FileNotFoundError(f"coreg.out not found in the workspace {path}.")
        coreg_out_candidates.sort(key=os.path.getmtime, reverse=True)  # Sort by modification time, newest first
        coreg_out = coreg_out_candidates[0]
        with open(coreg_out) as f_coreg_out:
            coreg_out_content = f_coreg_out.read()
            # Try to locate the _Start_comp_refdem block and read alooks and rlooks
            block_match = re.search(
                r'\*_Start_comp_refdem:.*?\* End_comp_refdem:_NORMAL',
                coreg_out_content, re.DOTALL
            )
            if block_match is None:
                raise ValueError("_Start_comp_refdem block not found in coreg.out")
            block = block_match.group(0)
            alooks_match = re.search(r'Multilookfactor_azimuth_direction:\s+(\d+)', block)
            rlooks_match = re.search(r'Multilookfactor_range_direction:\s+(\d+)', block)
            if alooks_match is None or rlooks_match is None:
                raise ValueError("Multilookfactor not found in _Start_comp_refdem block")
        
        # Run geocode_forward to generate lat/lon LUTs
        run_geocode_forward(dem_radar_filename=dem_radar_file,
                            resfile=os.path.join(path, "dem", "slavedem.res"),
                            rlooks=int(rlooks_match.group(1)),
                            alooks=int(alooks_match.group(1)),
                            output_lat=os.path.join(path, "lat.raw"),
                            output_lon=os.path.join(path, "lon.raw"),
                            log_file=os.path.join(path, "run_lut_generation.log"))
        if not os.path.exists(os.path.join(path, "lat.raw")) or not os.path.exists(os.path.join(path, "lon.raw")):
            global_log.step_end("geocode", status="FAIL")
            raise RuntimeError("Latitude/longitude LUT generation did not create lat.raw and lon.raw.")
        
        global_log.step_end("geocode", status="SUCCESS")
        self._visualize("geocode", path)

    def geotiff(self, pair_path, workspace, master_res):
        if not postprocess_enabled(self.params) or not self._enabled(self.params.get("geotiff"), True):
            return ()
        global_log.step_start("geotiff")
        config = dict(self.params.get("geotiff", {}))
        config.setdefault("phase_nodata", float(self.params.get("los", {}).get("input_nodata", -999.0)))
        config.setdefault("los_nodata", float(self.params.get("los", {}).get("nodata", -999.0)))
        los_name = str(self.params.get("los", {}).get("output_file", "los_displacement.raw"))
        output_dir = os.path.join(pair_path, str(config.get("output_dir", "geocoded")))
        expected = [
            os.path.join(output_dir, "filtered_amplitude.tif"),
            os.path.join(output_dir, "filtered_phase.tif"),
            os.path.join(output_dir, "unwrapped_phase.tif"),
            os.path.join(output_dir, "los_displacement.tif"),
        ]
        if all(os.path.exists(item) for item in expected):
            global_log.step_end("geotiff", status="SKIPPED")
            self._visualize("geotiff", pair_path)
            return tuple(expected)
        try:
            outputs = export_pair_geotiffs(
                pair_dir=pair_path,
                workspace=workspace,
                master_res=master_res,
                config=config,
                los_name=los_name,
            )
        except Exception:
            global_log.step_end("geotiff", status="FAIL")
            raise
        global_log.step_end("geotiff", status="SUCCESS")
        self._visualize("geotiff", pair_path)
        return tuple(str(path) for path in outputs)
