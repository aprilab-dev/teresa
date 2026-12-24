"""Extract LT-1 interferometric metadata for the native terrain module."""

from datetime import datetime, timedelta
from pathlib import Path
import re

import numpy as np

from teresa.coregistion.common_grid import RadarWindow
from teresa.processor.postprocess import data_output_path, parse_result_section, product_shape


C = 299792458.0


def block(text, key, required=True):
    parts = re.findall(
        r"(?ims)^\s*\*+_Start_" + re.escape(key)
        + r"\b(.*?)^\s*\*+\s+End_" + re.escape(key) + r":\s*_?NORMAL\b",
        text,
    )
    if parts:
        return parts[-1]
    if required:
        raise ValueError(f"没有找到正常结束的 {key} 段，请检查 .res / coreg.out 和 TERESA 的处理进度。")
    return None


def field(section, name, required=True):
    match = re.search(
        r"(?im)^[ \t]*" + re.escape(name) + r"[ \t]*:[ \t]*([^\r\n]*)",
        section,
    )
    if match:
        return match.group(1).strip()
    if required:
        raise ValueError("处理记录缺少字段 " + name)
    return ""


def num(section, key):
    value = float(field(section, key).split()[0])
    if not np.isfinite(value):
        raise ValueError("几何字段非有限 " + key)
    return value


def positive_value(value, label="字段"):
    value = float(str(value).split()[0])
    if not np.isfinite(value) or int(value) != value or value < 1:
        raise ValueError("无效整数字段 " + label)
    return int(value)


def positive(section, key):
    return positive_value(field(section, key), key)


def time_utc(value):
    match = re.match(r"(\d{1,2})-([a-zA-Z]{3})-(\d{4})[T ]+([0-9:.]+)", value)
    if not match:
        return datetime.fromisoformat(value.rstrip("Z"))
    day, month, year, clock = match.groups()
    month_number = "jan feb mar apr may jun jul aug sep oct nov dec".split().index(
        month.lower()
    ) + 1
    return datetime.fromisoformat(f"{year}-{month_number:02d}-{int(day):02d}T{clock}")


def vectors(text, epoch, t0, t1):
    key = (
        "precise_orbits"
        if re.search(r"(?im)^precise_orbits:\s*1", text)
        else "leader_datapoints"
    )
    if re.search(r"(?im)^(?:modify_orbits|master_timing|oversample):\s*1", text):
        raise ValueError("检测到轨道改正、二次行时校正或过采样，不能套用原始采样关系。")
    rows = block(text, key)
    count_match = re.search(r"(?i)NUMBER_OF_DATAPOINTS:\s*(\d+)", rows)
    if not count_match:
        raise ValueError("缺少轨道点数量。")
    count = int(count_match.group(1))
    sequence = []
    for row in rows[count_match.end() :].splitlines():
        values = row.split()
        if not values:
            continue
        if len(values) < 4:
            raise ValueError("轨道记录不足四列")
        sequence.append([float(value.replace("D", "E")) for value in values[:4]])
        if len(sequence) == count:
            break
    if len(sequence) != count or count < 6:
        raise ValueError("轨道覆盖检查失败，至少需要六个位置点。")
    samples = np.array(sequence, dtype="f8")
    samples[:, 0] += 86400 * np.rint((0.5 * (t0 + t1) - samples[:, 0]) / 86400)
    radius = np.linalg.norm(samples[:, 1:], axis=1)
    step = np.diff(samples[:, 0])
    if not (np.isfinite(samples).all() and np.all((radius > 6.4e6) & (radius < 8.0e6)) and np.all(step > 0)):
        raise ValueError("请检查地固系轨道坐标单位（m）和时间顺序（UTC 秒）。")
    groups = np.split(samples, np.where(step > 2.2 * np.median(step))[0] + 1)
    covering = [g for g in groups if g[0, 0] <= t0 and g[-1, 0] >= t1 and len(g) >= 6]
    if len(covering) != 1:
        raise ValueError("无连续轨道段完整覆盖成像时刻，禁止跨缺口外推。")
    samples = covering[0]
    local = samples[(samples[:, 0] >= t0 - 35) & (samples[:, 0] <= t1 + 35)]
    if len(local) >= 8 and local[0, 0] <= t0 and local[-1, 0] >= t1:
        samples = local
    elif len(samples) > 18:
        samples = samples[
            max(0, np.searchsorted(samples[:, 0], t0) - 6) : np.searchsorted(samples[:, 0], t1) + 6
        ]
    return [
        dict(time=(epoch + timedelta(seconds=float(value))).isoformat(), position_ecef_m=[x, y, z])
        for value, x, y, z in samples
    ], key


def window(text, kind):
    low, high, left, right = [
        positive(text, name + " (w.r.t. " + kind + ")")
        for name in ("First_line", "Last_line", "First_pixel", "Last_pixel")
    ]
    if low > high or left > right:
        raise ValueError("无效裁剪范围")
    return low, high, left, right


def load_text(path):
    return Path(path).read_text(encoding="utf-8-sig", errors="replace")


def header(path, master, grid_iq=None):
    path = Path(path)
    text = load_text(path)
    readfiles = block(text, "readfiles")
    identity = " ".join(
        field(readfiles, key, False)
        for key in ("Product type specifier", "Sensor platform mission identifer", "Volume file", "Datafile", "Leader file")
    )
    if not re.search(
        r"(?:LT[-_ ]?1|LuTan[-_ ]?1)",
        identity + " " + field(text, "Input Mission", False),
        re.I,
    ):
        raise ValueError(f"{path.name} 没有 LT-1 标识，当前版本只处理陆探一号。")
    if re.search(r"BISTATIC|_BIST_|_BIS_|_TOPS|_SCAN", identity, re.I):
        raise ValueError("仅接收重复轨单基地条带式 LT-1 数据。")
    timing = time_utc(field(readfiles, "First_pixel_azimuth_time (UTC)"))
    if timing.tzinfo:
        raise ValueError("需要 UTC 时间或 Z 结尾时间")
    date0 = timing.replace(hour=0, minute=0, second=0, microsecond=0)
    prf = num(readfiles, "Pulse_Repetition_Frequency (computed, Hz)")
    fs = num(readfiles, "Range_sampling_rate (computed, MHz)") * 1e6
    tau = num(readfiles, "Range_time_to_first_pixel (2way) (ms)") / 1000.0
    wavelength = num(readfiles, "Radar_wavelength (m)")
    if not (100 < prf < 5e4 and 1e6 < fs < 2e9 and 0.002 < tau < 0.015 and 0.20 < wavelength < 0.30):
        raise ValueError("LT-1 的 PRF、距离采样率、首列时延或波长超出合理范围，请检查单位。")
    latitude = num(readfiles, "Scene_centre_latitude")
    longitude = num(readfiles, "Scene_centre_longitude")
    if abs(latitude) > 90 or abs(longitude) > 180:
        raise ValueError("中心经纬度无效")
    original_rows = positive(readfiles, "Number_of_lines_original")
    original_cols = positive(readfiles, "Number_of_pixels_original")
    crop = block(text, "crop", master)
    if master:
        y0, y1, x0, x1 = window(crop, "original_image")
        if y1 > original_rows or x1 > original_cols:
            raise ValueError("主景 crop 超过原图范围")
        data_format = field(crop, "Data_output_format")
    else:
        y0, y1, x0, x1 = 1, original_rows, 1, original_cols
        data_format = ""
    rows, cols = y1 - y0 + 1, x1 - x0 + 1
    if master and grid_iq is not None:
        recorded = Path(field(crop, "Data_output_file"))
        if not recorded.is_absolute():
            recorded = path.parent / recorded
        actual = Path(grid_iq)
        if not actual.is_file():
            raise FileNotFoundError(f"找不到图像幅度 {actual}")
        if recorded.resolve() != actual.resolve():
            raise ValueError(
                f"{path.name} 的 crop 段指向 {recorded}，与实际图像幅度 {actual} 不一致。"
            )
        tokens = data_format.lower().split()
        if not tokens or tokens[0] not in (
            "ci2", "complex_short", "cint16", "cr4", "complex_real4", "complex64"
        ):
            raise ValueError("暂不支持主景格式 " + data_format)
        sample_bytes = 4 if tokens[0] in ("ci2", "complex_short", "cint16") else 8
        expected = rows * cols * sample_bytes
        size = actual.stat().st_size
        if size != expected:
            raise ValueError(
                f"{actual.name} 长度不符，期望 {expected} 字节，实际 {size}。"
                "请检查裁剪、多视和数据类型。"
            )
    start_time = timing + timedelta(seconds=(y0 - 1) / prf)
    seconds = (start_time - date0).total_seconds()
    orbit, orbit_key = vectors(text, date0, seconds, seconds + (y1 - y0) / prf)
    return dict(
        first_line_utc=start_time.isoformat(), azimuth_time_interval_s=1 / prf,
        rows=rows, cols=cols, slant_range_time_s=tau + (x0 - 1) / fs,
        range_sampling_rate_hz=fs, radar_frequency_hz=C / wavelength, orbits=orbit,
        seed_lat=latitude, seed_lon=longitude, origin=(y0, x0), orbit_section=orbit_key,
        header_date=timing.strftime("%Y%m%d"), crop_format=data_format if master else "",
        source=str(path), leader=field(readfiles, "Leader file", False),
    )


def read_frame(slave_dir, master):
    slave_dir = Path(slave_dir)
    fields = parse_result_section(slave_dir / "coreg.out", "subtr_refphase")
    flat_path = data_output_path(slave_dir, fields).resolve()
    tokens = fields.get("Data_output_format", "").lower().split()
    if not tokens or tokens[0] not in ("complex_real4", "cr4", "complex64"):
        raise ValueError("去平地干涉图应为 complex_real4 (complex64)")
    y0 = positive_value(fields["First_line_(w.r.t._original_master)"], "First_line")
    y1 = positive_value(fields["Last_line_(w.r.t._original_master)"], "Last_line")
    x0 = positive_value(fields["First_pixel_(w.r.t._original_master)"], "First_pixel")
    x1 = positive_value(fields["Last_pixel_(w.r.t._original_master)"], "Last_pixel")
    looks_y = positive_value(fields["Multilookfactor_azimuth_direction"], "looks_y")
    looks_x = positive_value(fields["Multilookfactor_range_direction"], "looks_x")
    rows, cols = product_shape(fields)
    if rows < 1 or cols < 1:
        raise ValueError("无效的去平地输出尺寸")
    radar_window = RadarWindow(y0, y1, x0, x1)
    if (rows, cols) != radar_window.looked_shape((looks_y, looks_x)):
        raise ValueError("coreg.out 行列区间和多视尺寸不一致")
    origin_y, origin_x = master["origin"]
    y, x = y0 - origin_y, x0 - origin_x
    if (
        min(y, x) < 0
        or y + rows * looks_y > master["rows"]
        or x + cols * looks_x > master["cols"]
    ):
        raise ValueError("干涉图范围落在主景幅度网格之外，请检查同一干涉对的文件。")
    if not flat_path.is_file():
        raise FileNotFoundError(f"找不到去平地后的干涉图 {flat_path}")
    expected = rows * cols * 8
    size = flat_path.stat().st_size
    if size != expected:
        raise ValueError(
            f"{flat_path.name} 长度不符，期望 {expected} 字节，实际 {size}。"
        )
    return dict(
        y=y, x=x, lines=rows, cols=cols, looks_y=looks_y, looks_x=looks_x,
        original_window=[y0, y1, x0, x1],
    ), flat_path, radar_window
