"""Convert Siwei X two-band SLC TIFF to DORIS complex_short."""
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
import rasterio
from rasterio.windows import Window

from teresa.dump.bc_dump_data import bc3_to_res


def siweix_dump_data(source_data_path, work_dir):
    work_dir = Path(work_dir)
    result = work_dir / "slave.res"
    if not result.is_file():
        raise FileNotFoundError(result)

    with rasterio.open(source_data_path) as source:
        if source.dtypes != ("int16", "int16"):
            raise ValueError(f"Expected two signed Int16 I/Q bands: {source_data_path}")
        rows, cols = source.shape
        temporary_path = None
        try:
            with NamedTemporaryFile(dir=work_dir, delete=False) as output:
                temporary_path = Path(output.name)
                for row in range(0, rows, 128):
                    window = Window(0, row, cols, min(128, rows - row))
                    bands = source.read((1, 2), window=window)
                    np.asarray(bands.transpose(1, 2, 0), dtype="<i2").tofile(output)
            os.replace(temporary_path, work_dir / "image.raw")
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    # The existing crop writer emits the standard complex_short crop section.
    bc3_to_res(result, 1, rows, 1, cols)
