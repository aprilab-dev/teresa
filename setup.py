from setuptools import find_namespace_packages, setup

setup(
    name="teresa",
    version="0.1.0",
    packages=find_namespace_packages(include=["teresa*"]),
    include_package_data=True,
    package_data={
        "teresa.processor": ["dorisin/*.dorisin", "graphs/*.xml"],
        "teresa.visualization": ["report.html"],
        "teresa.processor.terrain": ["egm96.npy", "SOURCES.md"],
    },
    install_requires=["click", "numpy", "scipy", "rasterio", "numba", "psutil", "PyYAML", "h5py", "affine", "matplotlib", "lxml"],
    entry_points={
        "console_scripts": [
            "teresa = teresa.cli:cli",
        ]
    },
)
