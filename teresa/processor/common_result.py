"""Create DORIS product records for rasters computed on the stack grid."""
from pathlib import Path
import re
from tempfile import NamedTemporaryFile


PROCESS_FLAGS = (
    "coarse_orbits", "coarse_correl", "fine_coreg", "timing_error",
    "dem_assist", "comp_coregpm", "interfero", "coherence", "comp_refphase",
    "subtr_refphase", "comp_refdem", "subtr_refdem", "filtphase", "unwrap",
    "est_orbits", "slant2h", "geocoding", "dinsar", "NOT_USED2",
)


def atomic_text(path, text):
    path = Path(path)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        pending = Path(stream.name)
        try:
            stream.write(text)
            stream.flush()
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)


def initialize_result(path):
    path = Path(path)
    if not path.exists():
        header = "\n".join(f"{step}:\t\t0" for step in PROCESS_FLAGS)
        atomic_text(path, f"Start_process_control\n{header}\nEnd_process_control\n")


def product_fields(window, looks, filename, format="complex_real4"):
    rows, cols = window.looked_shape(looks)
    return {
        "Data_output_file": str(filename),
        "Data_output_format": format,
        "First_line (w.r.t. original_master)": window.first_line,
        "Last_line (w.r.t. original_master)": window.last_line,
        "First_pixel (w.r.t. original_master)": window.first_pixel,
        "Last_pixel (w.r.t. original_master)": window.last_pixel,
        "Multilookfactor_azimuth_direction": looks[0],
        "Multilookfactor_range_direction": looks[1],
        "Number of lines (multilooked)": rows,
        "Number of pixels (multilooked)": cols,
    }


def record_stage(result, step, fields):
    result = Path(result)
    source = result.read_text(encoding="utf-8")
    control, footer, rest = source.partition("End_process_control\n")
    if not footer:
        raise ValueError(f"Missing DORIS process control in {result}")
    control, count = re.subn(rf"(?m)^({re.escape(step)}:[ \t]*)[01][ \t]*$", r"\g<1>1", control)
    if count != 1:
        raise ValueError(f"Missing or duplicated {step} flag in {result}")
    block = re.compile(
        rf"(?ms)^\*_Start_{re.escape(step)}:\s*.*?^\* End_{re.escape(step)}:[^\n]*\n?"
    )
    rest = block.sub("", rest)
    rows = []
    for name, value in fields.items():
        if isinstance(value, str) and "\n" in value:
            rows.append(f"{name}:\n{value.strip()}")
        else:
            rows.append(f"{name}:\t\t{value}")
    separator = "*" * 67
    section = "\n".join(
        (f"*_Start_{step}:", separator, *rows, separator, f"* End_{step}:_NORMAL", "")
    )
    atomic_text(result, control + footer + rest.rstrip() + "\n\n" + section)
