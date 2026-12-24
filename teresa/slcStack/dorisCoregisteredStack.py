"""Read-only inventory of the DORIS acquisitions in an existing workspace."""
from datetime import datetime
from pathlib import Path
import re

from teresa.coregistion.pair_selection import PairSelection
from teresa.processor.postprocess import data_output_path, parse_result_section


def _require_file(path):
    if not path.is_file() or path.stat().st_size == 0:
        raise FileNotFoundError("Missing or empty DORIS product: " + str(path))


def _check_date(date):
    if not re.fullmatch(r"\d{8}", date):
        raise ValueError("Expected a YYYYMMDD acquisition date: " + date)
    datetime.strptime(date, "%Y%m%d")


def resampled_product(directory):
    result = directory / "slave.res"
    _require_file(result)
    content = result.read_text(encoding="utf-8", errors="replace")
    if not re.search(r"^\s*resample:\s*1\b", content, re.M):
        raise ValueError(f"Resampling is incomplete in {directory}")
    image = data_output_path(directory, parse_result_section(result, "resample"))
    _require_file(image)
    return image


class dorisCoregisteredStack:
    def __init__(self, params, log=True):
        self.params = params
        self.pair_selection = PairSelection.from_params(params)
        stack = params["stack_parameters"]
        self.work_dir = str(Path(stack["work_dir"]).resolve())
        self.workspace = (Path(self.work_dir) / "workspace").resolve()
        self.master_date = str(stack["masterDate"])
        self.log = log
        _check_date(self.master_date)
        marker = self.workspace / "dorisstack"
        if marker.exists() and marker.read_text().strip() != self.master_date:
            raise ValueError("masterDate differs from workspace/dorisstack; use the coregistration master")

        selected = stack.get("slave_dates")
        if selected is None:
            dates = sorted(
                p.name for p in self.workspace.iterdir()
                if p.is_dir() and re.fullmatch(r"\d{8}", p.name) and p.name != self.master_date
            )
        else:
            if not isinstance(selected, list) or not selected:
                raise ValueError("slave_dates must be a nonempty list of YYYYMMDD strings")
            dates = sorted(set(str(date) for date in selected))
            if self.master_date in dates:
                raise ValueError("slave_dates must not include masterDate")
        if not dates:
            raise ValueError("No acquisition dates found; prepare the workspace with coregistration first")

        self.dates = [self.master_date] + dates
        self.meta_path_map = {self.master_date: self.workspace / "master" / "master.res"}
        self.data_path_map = {self.master_date: self.workspace / "master" / "image_crop.raw"}
        for date in dates:
            _check_date(date)
            self.meta_path_map[date] = self.workspace / date / "slave.res"
            self.data_path_map[date] = self.workspace / date / "image.raw"
        for path in (*self.meta_path_map.values(), *self.data_path_map.values()):
            _require_file(path)
        self.radar_type = "DORIS acquisition stack"

    def require_resampled_image(self, date):
        directory = self.workspace / date
        _require_file(directory / "coreg.out")
        try:
            return resampled_product(directory)
        except (FileNotFoundError, ValueError) as exc:
            raise ValueError(f"Cannot reuse the coregistration for {date}: {exc}") from exc
