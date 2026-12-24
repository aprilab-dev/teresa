# Key DORIS parameters

Use the JSON templates for [coregistration](doris_coregister.parms) and [interferometry](doris_interferometry.parms). The first four rows cover paths and dates.

| Field or section | Purpose |
|---|---|
| `doris_path` | Absolute path to DORIS. `STACK_BUILDER_DORIS` overrides it |
| `stack_parameters.work_dir` | Project directory containing `workspace` |
| `stack_parameters.masterDate` | Reference date as `"YYYYMMDD"` |
| `stack_parameters.data_dirs` | Source SLC directory for coregistration |
| `coarsecorr` | Coarse method `CC_METHOD`, window count `CC_NWIN`, size `CC_WINSIZE` and offset `CC_INITOFF` |
| `fine` | Fine window count `FC_NWIN`, size `FC_WINSIZE` and oversampling factor `FC_OSFACTOR` |
| `coregpm` | Model degree `CPM_DEGREE`, correlation threshold `CPM_THRESHOLD`, weighting `CPM_WEIGHT` |
| `resample` | Resampling method `RS_METHOD`, output `RS_OUT_FILE` and format `RS_OUT_FORMAT` |
| `pair_grid` | `common` reuses the reference grid, `pair` uses individual master grids |
| `pair_selection` | Maximum time gap `max_temporal_baseline_days` (60 days) and absolute mean perpendicular baseline `max_perp_baseline_m` (300 m) |
| `interfero / subtrrefpha` | `INT_MULTILOOK` and `SRP_MULTILOOK` set looks at formation and flat-earth removal (1×1 and 8×8) |
| `coherence` | Window `COH_WINSIZE` is 5×5. Looks `COH_MULTILOOK` are 8×8. Match the terrain-corrected grid |
| `comprefdem / dem` | Check `CRD_IN_DEM`, format, shape, spacing, upper left coordinates and NoData in both sections |
| `teresa_terrain` | `enabled` selects LT-1 amplitude matching. Disable for DORIS terrain correction |
| `large_look` | Window `looks` 200×200, step `stride` 50×50, `coherence_threshold` 0.3 for background estimation only |
| `filtphase` | Goldstein strength `PF_ALPHA`, block size `PF_BLOCKSIZE`, overlap `PF_OVERLAP` |
| `unwrap` | Executable `snaphu_path` and minimum unwrapping coherence `coherence_mask.threshold` (0.3) |
| `los / geotiff` | `los.output_file` stores displacement in metres. `geotiff.output_dir` holds geocoded products |

For legacy `doris.parms`, specify `--stage coregister` or `--stage interferometry`.

[Terrain](../TERESA_TERRAIN.md) · [Large-look](../LARGE_LOOK.md) · [Unwrapping mask](../COHERENCE_MASK.md)
