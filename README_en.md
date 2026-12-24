<p align="center"><img width="180" src="logo.png" alt="TERESA"></p>

# TERESA

[中文](README.md) · [Changes (Chinese)](CHANGELOG.md) · [Parameters](templates/doris_parms_en.md)

TERESA is developed by APRILab at Northwestern Polytechnical University for SAR stack coregistration and differential interferometry. This guide uses LT-1 data on Linux.

## Workflow

1. **Coregistration** imports SLCs, estimates offsets, fits a registration model and resamples the stack. Skip this stage for an existing registered stack.
2. **Interferometry** selects pairs by baseline, computes interferograms and coherence, removes flat-earth and terrain phase, corrects background, filters, unwraps, converts phase to LOS displacement and geocodes the products.

Two independent corrections are enabled in the new template.

- [LT-1 terrain correction](TERESA_TERRAIN.md) aligns the DEM using SAR amplitude. Turn it off to use conventional DORIS terrain correction.
- [Large-look correction](LARGE_LOOK.md) removes residual low-frequency phase after terrain correction and preserves the image dimensions.

## Setup

Install [DORIS](https://github.com/aprilab-dev/doris) and SNAPHU separately. From the project root run the following commands.

```bash
conda env create -f environment.yml
conda activate teresa_env
mkdir -p configs/local
cp -n templates/doris_coregister.parms configs/local/coreg.parms
cp -n templates/doris_interferometry.parms configs/local/ifg.parms
```

Edit both copies. Use the same `work_dir` and `masterDate`. Set the executable paths, the SLC directory for coregistration and both DEM sections for interferometry.

## Run

Run coregistration first unless the stack is already registered.

```bash
python main.py configs/local/coreg.parms --validate
python main.py configs/local/coreg.parms
```

Validate and run interferometry once the stack is ready.

```bash
python main.py configs/local/ifg.parms --validate
python main.py configs/local/ifg.parms
```

Under `<work_dir>/workspace/pairs/`, check `pair_selection.csv` for selected pairs and open `visualization/index.html` for previews. Each pair stores GeoTIFFs in `slave/geocoded/`.

[Workflow](WORKFLOW_SPLIT.md) · [Postprocessing](templates/doris_postprocess.md) · [Previews](teresa/visualization/README.md) · [Contributing](how_to_contribute.md) (Chinese)

[APRILab](https://github.com/aprilab-dev) · yuxiao.qin@nwpu.edu.cn · [GPL v3](LICENSE) · [Terrain sources](teresa/processor/terrain/SOURCES.md)
