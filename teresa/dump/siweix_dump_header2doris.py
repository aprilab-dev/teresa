"""Read the per-image Siwei X SLC metadata and orbit into DORIS format."""
from datetime import datetime
from pathlib import Path
from xml.etree import ElementTree

from teresa.dump.bc_dump_header2doris import SPEED_OF_LIGHT, strftime_doris


def required(element, path):
    value = element.findtext(path)
    if not value or not value.strip():
        raise ValueError(f"Missing Siwei X metadata field: {path}")
    return value.strip()


def parse_utc(value):
    # Siwei X supplies nanoseconds. DORIS and datetime use microseconds.
    return datetime.fromisoformat(value[:26])


def siweix_dump_header2doris(source_meta_path, work_dir):
    root = ElementTree.parse(source_meta_path).getroot()
    if root.tag != "basicProduct":
        raise ValueError("Expected the per-image Siwei X SLC metadata XML")
    info = root.find("productInfo")
    scene = info.find("sceneInfo")
    center = scene.find("sceneCenterCoord")
    raster = info.find("imageDataInfo/imageRaster")
    complex_info = root.find("productSpecific/complexImageInfo")
    if required(complex_info, "imageDataStartWith") != "EARLYAZNEARRG":
        raise ValueError("Unsupported Siwei X image storage direction")

    mission = required(root, "generalHeader/mission")
    start = parse_utc(required(scene, "start/timeUTC"))
    stop = parse_utc(required(scene, "stop/timeUTC"))
    reference = start.replace(hour=0, minute=0, second=0, microsecond=0)
    range_time = float(required(scene, "rangeTime/firstPixel"))
    doppler = root.find(".//combinedDoppler")
    if required(doppler, "polynomialDegree") != "0":
        raise ValueError("Unsupported Siwei X Doppler polynomial degree")

    orbit = []
    for state in root.findall(".//stateVec"):
        time = parse_utc(required(state, "timeUTC"))
        state_values = [required(state, key) for key in
                        ("posX", "posY", "posZ", "velX", "velY", "velZ")]
        orbit.append((time, state_values))
    if (len(orbit) < 2 or orbit[0][0] > start or orbit[-1][0] < stop
            or any(a[0] >= b[0] for a, b in zip(orbit, orbit[1:]))):
        raise ValueError("Siwei X orbit vectors must be ordered and span the acquisition")

    fields = {
        "Volume file": source_meta_path,
        "Leader file": source_meta_path,
        "SAR_PROCESSOR": "PGS",
        "Product type specifier": "SLC",
        "Sensor platform mission identifer": mission,
        "Scene_centre_latitude": required(center, "lat"),
        "Scene_centre_longitude": required(center, "lon"),
        "Heading_platform": required(scene, "headingAngle"),
        "Reference_range": range_time * SPEED_OF_LIGHT / 2,
        "Ellipsoid_semi_major_axis": 6378137.0,
        "Ellipsoid_semi_minor_axis": 6356752.314245,
        "Radar_wavelength (m)": SPEED_OF_LIGHT / float(required(root, ".//instrument//centerFrequency")),
        "First_pixel_azimuth_time (UTC)": strftime_doris(start),
        "Last_pixel_azimuth_time (UTC)": strftime_doris(stop),
        "Pulse_Repetition_Frequency (computed, Hz)": required(complex_info, "commonPRF"),
        "Total_azimuth_band_width (Hz)": required(root, ".//totalProcessedAzimuthBandwidth"),
        "Azimuth_proc_bandwidth": required(root, ".//totalProcessedAzimuthBandwidth"),
        "Incidence_angle_mid_swath": required(center, "incidenceAngle"),
        "Xtrack_f_DC_constant (Hz, early edge)": required(doppler, "coefficient"),
        "Xtrack_f_DC_linear (Hz/s, early edge)": 0,
        "Xtrack_f_DC_quadratic (Hz/s/s, early edge)": 0,
        "Range_time_to_first_pixel (2way) (ms)": range_time * 1e3,
        "Range_sampling_rate (computed, MHz)": float(required(complex_info, "commonRSF")) / 1e6,
        "Total_range_band_width (MHz)": float(required(root, ".//totalProcessedRangeBandwidth")) / 1e6,
        "Antenna_side": required(info, "acquisitionInfo/lookDirection"),
        "Terrain_height": required(scene, "sceneAverageHeight"),
        "Datafile": "image.raw",
        "Dataformat": "complex_short",
        "Number_of_lines_original": required(raster, "numberOfRows"),
        "Number_of_pixels_original": required(raster, "numberOfColumns"),
        "Range_pixel_spacing": required(complex_info, "projectedSpacingRange/slantRange"),
        "Azimuth_pixel_spacing": required(complex_info, "projectedSpacingAzimuth"),
    }
    separator = "*" * 62
    steps = ("readfiles", "precise_orbits", "modify_orbits", "crop",
             "sim_amplitude", "master_timing", "oversample", "resample",
             "filt_azi", "filt_range", "NOT_USED")
    with (Path(work_dir) / "slave.res").open("w", encoding="utf-8") as output:
        print(separator, "*Processing_Status_Flag:", separator,
              "Start_process_control", sep="\n", file=output)
        for step in steps:
            tabs = "\t\t\t" if step == "crop" else "\t\t"
            print(f"{step}:{tabs}{int(step == 'readfiles')}", file=output)
        print("End_process_control", "", separator, "*_Start_readfiles:",
              separator, sep="\n", file=output)
        for key, value in fields.items():
            print(f"{key}:\t{value}", file=output)
        print(separator, "* End_readfiles:_NORMAL", separator, "",
              separator, "*_Start_leader_datapoints", separator,
              " t(s) X(m) Y(m) Z(m) VX(m/s) VY(m/s) VZ(m/s)",
              f"NUMBER_OF_DATAPOINTS: {len(orbit)}", sep="\n", file=output)
        for time, values in orbit:
            seconds = (time - reference).total_seconds()
            print(f" {seconds:.6f} {' '.join(values)}", file=output)
        print(separator, "* End_leader_datapoints:_NORMAL", separator,
              sep="\n", file=output)
