"""Select small-baseline pairs from the workspace's acquisition metadata."""
from __future__ import annotations

import csv
import math
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime
from itertools import combinations
from pathlib import Path
from statistics import fmean
from tempfile import TemporaryDirectory
from typing import Optional


_FLOAT = re.compile(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][-+]?\d+)?")


@dataclass(frozen=True)
class PairSelection:
    max_temporal_baseline_days: float = 60.0
    max_perp_baseline_m: float = 300.0
    dumpbaseline_azi: int = 15
    dumpbaseline_range: int = 10

    @classmethod
    def from_params(cls, params):
        section = params.get("pair_selection", {})
        if not isinstance(section, dict):
            raise ValueError("pair_selection must be a JSON object")
        defaults = cls()
        keys = (
            "max_temporal_baseline_days", "max_perp_baseline_m",
            "dumpbaseline_azi", "dumpbaseline_range",
        )
        unknown = section.keys() - set(keys)
        if unknown:
            raise ValueError("Unknown pair_selection settings: " + ", ".join(sorted(unknown)))

        values = {name: section.get(name, getattr(defaults, name)) for name in keys}
        for name in ("max_temporal_baseline_days", "max_perp_baseline_m"):
            value = values[name]
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise ValueError(f"pair_selection.{name} must be a finite nonnegative number")
        for name in ("dumpbaseline_azi", "dumpbaseline_range"):
            value = values[name]
            if type(value) is not int or value < 1:
                raise ValueError(f"pair_selection.{name} must be a positive integer")
        return cls(**values)


@dataclass(frozen=True)
class PairCandidate:
    name: str
    master_date: str
    slave_date: str
    temporal_days: int
    bperp_m: Optional[float]
    status: str
    reason: str


class BaselineError(RuntimeError):
    pass


def _compute_bperp(master_res: Path, slave_res: Path, executable: str, config: PairSelection) -> float:
    with TemporaryDirectory(prefix="teresa-baseline-") as directory:
        work = Path(directory)
        # DORIS may update its result files. Only pass private copies to this run.
        shutil.copyfile(master_res, work / "master.res")
        shutil.copyfile(slave_res, work / "slave.res")
        card = work / "baseline.dorisin"
        card.write_text(
            f"""SCREEN          info
MEMORY          100
OVERWRITE       ON
BATCH           ON
LISTINPUT       OFF
DUMPBASELINE    {config.dumpbaseline_azi} {config.dumpbaseline_range}
PROCESS         coarseorb
LOGFILE         baseline.log
M_RESFILE       master.res
S_RESFILE       slave.res
I_RESFILE       baseline_result.res
STOP
""",
            encoding="utf-8",
        )
        process = subprocess.run(
            [executable, card.name],
            cwd=work,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            check=False,
        )
    output = (process.stdout or "").splitlines()
    if process.returncode:
        tail = " | ".join(output[-10:])
        raise BaselineError(f"DORIS exited with code {process.returncode}: {tail}")

    bperps = []
    for line in output:
        if "bperp" in line.lower():
            matches = _FLOAT.findall(line)
            if matches:
                sample = float(matches[-1])
                if math.isfinite(sample):
                    bperps.append(sample)
    if not bperps:
        raise BaselineError("No finite Bperp samples in DORIS output")
    return fmean(bperps)


def select_pairs(
    meta_paths: dict[str, Path],
    reference_date: str,
    executable: str,
    config: PairSelection,
) -> list[PairCandidate]:
    """Evaluate chronological combinations in the orientation used to process them."""
    if reference_date not in meta_paths:
        raise ValueError(f"No acquisition metadata for stack reference {reference_date}")
    dates = {date: datetime.strptime(date, "%Y%m%d").date() for date in meta_paths}
    if os.path.dirname(executable):
        executable = str(Path(executable).absolute())

    candidates = []
    for first, second in combinations(sorted(dates), 2):
        name = f"{first}_{second}"
        master, slave = (second, first) if second == reference_date else (first, second)
        elapsed = (dates[second] - dates[first]).days
        if elapsed > config.max_temporal_baseline_days:
            reason = f"Temporal baseline exceeds {config.max_temporal_baseline_days:g} days"
            candidates.append(PairCandidate(name, master, slave, elapsed, None, "rejected", reason))
            continue

        try:
            bperp = _compute_bperp(meta_paths[master], meta_paths[slave], executable, config)
        except (BaselineError, OSError) as error:
            candidates.append(PairCandidate(name, master, slave, elapsed, None, "error", str(error)))
            continue

        if abs(bperp) > config.max_perp_baseline_m:
            reason = f"Absolute Bperp exceeds {config.max_perp_baseline_m:g} m"
            candidates.append(PairCandidate(name, master, slave, elapsed, bperp, "rejected", reason))
        else:
            candidates.append(PairCandidate(name, master, slave, elapsed, bperp, "selected", "Within both limits"))

    return candidates


def write_selection_csv(path: Path, candidates: list[PairCandidate]) -> None:
    """Publish the full selection report, including rejected and failed pairs."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".pair-selection-", dir=path.parent) as directory:
        pending = Path(directory) / path.name
        with pending.open("w", encoding="utf-8", newline="") as output:
            writer = csv.writer(output)
            writer.writerow(("name", "master_date", "slave_date", "temporal_days", "bperp_m", "status", "reason"))
            for pair in candidates:
                writer.writerow((
                    pair.name, pair.master_date, pair.slave_date, pair.temporal_days,
                    pair.bperp_m, pair.status, pair.reason,
                ))
        pending.replace(path)
