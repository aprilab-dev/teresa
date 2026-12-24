"""Prepare isolated DORIS inputs for a selected interferometric pair."""

from __future__ import annotations

from contextlib import contextmanager
import json
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile, mkdtemp

from teresa.processor.postprocess import data_output_path, parse_result_section


_NATIVE_STAGES = {"readfiles", "precise_orbits", "modify_orbits", "crop", "leader_datapoints"}
_COREG_STAGES = {
    "coarse_orbits", "coarse_correl", "fine_coreg", "timing_error", "dem_assist", "comp_coregpm"
}
_RESAMPLE_COORDINATES = ("rsmp_orig_slave_line.raw", "rsmp_orig_slave_pixel.raw")
_CONTROL = re.compile(
    r"(^[ \t]*Start_process_control[ \t]*\n)(.*?)(^[ \t]*End_process_control\b)",
    re.IGNORECASE | re.MULTILINE | re.DOTALL,
)
_FLAG = re.compile(r"^(?P<card>[ \t]*(?P<step>\w+):[ \t]*)[01](?=[ \t]*$)", re.MULTILINE)
_SECTION = re.compile(
    r"^[ \t]*\*_Start_(?P<step>\w+)\b[^\n]*\n.*?"
    r"^[ \t]*\*[ \t]*End_(?P=step):[^\n]*(?:\n|$)",
    re.IGNORECASE | re.MULTILINE | re.DOTALL,
)
_OUTPUT = re.compile(r"^([ \t]*Data_output_file:[ \t]*).+$", re.IGNORECASE | re.MULTILINE)


def _isolated_result(source: Path, keep: set[str], data_paths: dict[str, str]) -> str:
    """Keep only processing state that is valid for the pair's inputs."""
    def clear_flags(control):
        flags = _FLAG.sub(
            lambda flag: flag[0] if flag["step"].lower() in keep else flag["card"] + "0",
            control[2],
        )
        return control[1] + flags + control[3]

    def copy_section(section):
        step = section["step"].lower()
        if step not in keep:
            return ""
        if step in data_paths:
            return _OUTPUT.sub(lambda card: card[1] + data_paths[step], section[0])
        return section[0]

    content = source.read_text(encoding="utf-8", errors="replace")
    return _SECTION.sub(copy_section, _CONTROL.sub(clear_flags, content))


def _directory(path: Path) -> None:
    if path.is_symlink():
        raise ValueError(f"Pair workspace directory must not be a symbolic link: {path}")
    path.mkdir(exist_ok=True)


def _require_input(path: Path) -> Path:
    if not path.is_file() or not path.stat().st_size:
        raise FileNotFoundError(f"Missing or empty DORIS input: {path}")
    return path.resolve()


def _crop_image(result: Path) -> Path:
    fields = parse_result_section(result, "crop")
    return _require_input(data_output_path(result.parent, fields))


def _link_input(destination: Path, source: Path) -> None:
    if destination.is_symlink() and destination.resolve() == source:
        return
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"Pair input path already points to different data: {destination}")
    destination.symlink_to(source)


def _stage_text(path: Path, text: str) -> None:
    if path.is_file():
        if path.read_text(encoding="utf-8") == text:
            return
        raise FileExistsError(f"Pair metadata already exists with different content: {path}")
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False
    ) as stream:
        temporary = Path(stream.name)
        stream.write(text)
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def pair_output_directory(workspace, params):
    """Use the workspace pairs directory unless an alternate profile is named."""
    mode = params.get("pair_grid", "common")
    if mode not in ("common", "pair"):
        raise ValueError("pair_grid must be common or pair")
    if mode == "pair" or "common_grid_dir" not in params:
        return workspace / "pairs"
    name = str(params["common_grid_dir"])
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", name) or name == "pairs" or name in {
        "master", "dem", "dorisin", "dorisstack", "image_crop", "master_res",
    } or re.fullmatch(r"\d{8}", name):
        raise ValueError("common_grid_dir must be a separate workspace directory name")
    return workspace / name / "pairs"


@contextmanager
def pair_layout_lock(pairs_dir, *, exclusive=False):
    """Keep manual preview generation on a stable set of pair paths."""
    import fcntl

    lock = pairs_dir / ".layout.lock"
    with os.fdopen(os.open(lock, os.O_CREAT | os.O_NOFOLLOW | os.O_WRONLY, 0o660), "w") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        yield


def prepare_pair_output(pairs_dir, mode):
    """Under the interference lock, archive incompatible results before switching."""
    marker = pairs_dir / ".pair-grid"
    if marker.is_symlink():
        raise ValueError(f"Invalid interferometry grid marker: {marker}")
    previous = marker.read_text(encoding="utf-8").strip() if marker.exists() else None
    if previous not in (None, "common", "pair"):
        raise ValueError(f"Invalid interferometry grid marker: {marker}")

    pair_dirs = [
        path for path in sorted(pairs_dir.iterdir())
        if path.is_dir() and not path.is_symlink() and re.fullmatch(r"\d{8}_\d{8}", path.name)
    ]
    grids = {previous} if previous else set()
    for pair in pair_dirs:
        info = pair / ".pair-inputs.json"
        if info.is_file():
            geometry = json.loads(info.read_text(encoding="utf-8")).get("geometry")
            if geometry not in (None, "common_grid"):
                raise ValueError(f"Unknown geometry in {info}: {geometry!r}")
            grids.add("common" if geometry == "common_grid" else "pair")
        elif not previous and any(pair.iterdir()):
            grids.add("pair")
    if not grids and (pairs_dir / "visualization" / "manifest.json").is_file():
        grids.add("pair")
    if len(grids) > 1:
        raise ValueError(f"Mixed interferometry geometry in {pairs_dir}; use a separate results directory")

    old_grid = next(iter(grids), None)
    if old_grid in (None, mode):
        _stage_text(marker, mode + "\n")
        return None

    archive_root = pairs_dir.parent / ".pairs-archive"
    _directory(archive_root)
    archive = Path(mkdtemp(prefix=f"{old_grid}-", dir=archive_root))
    entries = pair_dirs + [
        pairs_dir / name for name in
        ("index.html", "visualization", "pair_selection.csv", ".reference_geometry", marker.name)
    ]
    moved = []
    try:
        for entry in entries:
            if entry.exists() or entry.is_symlink():
                entry.rename(archive / entry.name)
                moved.append(entry)
        _stage_text(marker, mode + "\n")
    except BaseException:
        for entry in reversed(moved):
            (archive / entry.name).rename(entry)
        archive.rmdir()
        raise
    return archive


def prepare_pair_inputs(
    pair_root: Path,
    workspace: Path,
    master_date: str,
    slave_date: str,
    reference_date: str,
    *,
    resampled_image: Path | None = None,
) -> None:
    """Stage pair-local writable metadata and link existing read-only SLC inputs."""
    reuse_coreg = master_date == reference_date
    if reuse_coreg != (resampled_image is not None):
        raise ValueError("A reference pair requires its existing resampled slave image.")
    master_source = (
        workspace / "master" / "master.res" if reuse_coreg
        else workspace / master_date / "slave.res"
    )
    slave_source = workspace / slave_date / "slave.res"
    master = pair_root / "master"
    slave = pair_root / "slave"
    master_res = master / "master.res"
    slave_res = slave / "slave.res"
    coreg_result = slave / "coreg.out"
    links = {
        master / "image_crop.raw": _crop_image(master_source),
        slave / "image.raw": _crop_image(slave_source),
    }
    slave_keep = _NATIVE_STAGES
    slave_data_paths = {"crop": "image.raw"}
    if resampled_image is not None:
        resampled_name = resampled_image.name
        if resampled_name in {"image.raw", "slave.res", "coreg.out", *_RESAMPLE_COORDINATES}:
            resampled_name = "slave_rsmp.raw"
        links[slave / resampled_name] = _require_input(resampled_image)
        slave_keep = slave_keep | {"resample"}
        slave_data_paths["resample"] = resampled_name
        for name in _RESAMPLE_COORDINATES:
            coordinates = slave_source.parent / name
            if coordinates.is_file():
                links[slave / name] = _require_input(coordinates)

    for directory in (pair_root.parent, pair_root, master, slave):
        _directory(directory)
    for path in pair_root.rglob("*"):
        if path.is_symlink() and path not in links:
            raise ValueError(f"Unexpected symbolic link in pair workspace: {path}")

    manifest = pair_root / ".pair-inputs.json"
    inputs = {
        "master_date": master_date,
        "slave_date": slave_date,
        "reused_coregistration": reuse_coreg,
        "rasters": {str(path.relative_to(pair_root)): str(source) for path, source in links.items()},
    }
    saved_inputs = json.dumps(inputs, indent=2, sort_keys=True) + "\n"
    if manifest.exists() and manifest.read_text(encoding="utf-8") != saved_inputs:
        raise ValueError(f"Existing pair uses different inputs: {pair_root}")
    if coreg_result.exists() and not reuse_coreg and not manifest.exists():
        raise FileExistsError(f"Pair registration already exists without staged inputs: {coreg_result}")
    for destination, source in links.items():
        _link_input(destination, source)
    if manifest.exists():
        _require_input(master_res)
        _require_input(slave_res)
        if reuse_coreg:
            _require_input(coreg_result)
        return

    _stage_text(
        master_res,
        _isolated_result(master_source, _NATIVE_STAGES, {"crop": "../master/image_crop.raw"}),
    )
    _stage_text(slave_res, _isolated_result(slave_source, slave_keep, slave_data_paths))
    if reuse_coreg:
        _stage_text(
            coreg_result,
            _isolated_result(slave_source.parent / "coreg.out", _COREG_STAGES, {}),
        )
    _stage_text(manifest, saved_inputs)
