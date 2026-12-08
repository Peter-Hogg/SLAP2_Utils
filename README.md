# slap2-utils
[![Tests](https://github.com/Peter-Hogg/SLAP2_Utils/actions/workflows/python-test.yml/badge.svg)](https://github.com/Peter-Hogg/SLAP2_Utils/actions/workflows/python-test.yml)[![Documentation](https://github.com/Peter-Hogg/SLAP2_Utils/actions/workflows/sphinx.yml/badge.svg)](https://peter-hogg.github.io/SLAP2_Utils/)[![DOI](https://joss.theoj.org/papers/10.21105/joss.08054/status.svg)](https://doi.org/10.21105/joss.08054)
## Overview
The `slap2-utils` library is designed to facilitate the reading of SLAP2 (Scanned Line Angular Projection Microscopy version 2) binary files using Python. This utility aims to support researchers and developers working with data from SLAP2 two-photon microscopes by providing an interface to manipulate and analyze these files directly in Python as an alternative to a Matlab-based workflow. The SLAP2 microscope is a commercially available kit from MBF Bioscience (https://www.mbfbioscience.com/products/slap2). The detailed documentation can be found by clicking the documentation icon above `Overview`.

## Features
- **Reading SLAP2 Binary Files**: Convert SLAP2 proprietary binary data into accessible formats for Python.
- **Metadata Parsing**: Extract and utilize metadata associated with SLAP2 data files.
- **Data Manipulation**: Tools to manipulate and process data points read from the binary file.
- **Trace Extraction**: Tools to extract and generate traces from ROIs imaged in integrated scan mode.
- **Data Inspection**: A GUI to inspect and review data stored in the binary file.

## Line headers

SLAP2 line headers contain the microscope's recorded online X/Y motion offsets
in pixels, Z offset in micrometers, FPGA timestamp, acquisition flags, and line
identifiers. Use `DataFile` for one `.dat` file or `MultiDataFiles` for a
recording split across cycle files.

```python
from slap2_utils.multidatafiles import MultiDataFiles

multi_file = MultiDataFiles("recording-CYCLE1.dat")
header = multi_file.getLineHeader(1, 1)
x_pixels = header["xOffset_pix"]
y_pixels = header["yOffset_pix"]
z_um = header["zOffset_um"]
relative_s = header["timestamp_s"]
absolute_dt = header["timestamp_date"]
```

`getLineHeader` uses one-based line-within-cycle and cycle indices for
compatibility with the existing reader API and MATLAB. `timestamp_s` reports
seconds relative to `header["referenceTimestamp"]`, while `timestamp_date`
computes `metaData.fpgaTimeReference + timestamp / fpgaSystemClock_Hz` as a
Python `datetime.datetime` (naive when the MATLAB `fpgaTimeReference` is
unzoned, timezone-aware when a MATLAB `TimeZone` is present, or `None` when
`fpgaTimeReference` is missing or `NaT`). It exposes offsets recorded by the
microscope; analysis packages are responsible for selecting, formatting, or
applying those offsets.

## Installation

Install with [uv](https://docs.astral.sh/uv/) (recommended):
```bash
uv add slap2-utils
```

Or with pip:
```bash
pip install slap2-utils
```

For local development with `uv`:
```bash
git clone https://github.com/Peter-Hogg/SLAP2_Utils.git
cd SLAP2_Utils
uv sync --dev --extra gpu   # includes CUDA 12 JAX (pynajax) + pynaviz
uv run pytest
```

## Multi-rate Alignment, GPU Backend (`pynajax`), and Viewer (`pynaviz`)

```python
from slap2_utils import DataFile
from slap2_utils.functions import extract_roi_tsds, align_traces, set_pynapple_backend
from slap2_utils.dataviewer.pynaviz_viewer import view_traces

set_pynapple_backend("jax")  # GPU-accelerated pynapple via pynajax

df = DataFile("recording.dat")
roi_tsds, epochs, meta = extract_roi_tsds(df, chIdx=1, group_by_rate=True)
aligned = align_traces(roi_tsds, time_support=epochs, metadata=meta)

# Launch GPU-accelerated interactive viewer (pygfx + Qt)
view_traces(df, chIdx=1)
```
## Contributing

Contributions are welcome! If you'd like to contribute, please fork the repository and use a new branch for your contributions. Pull requests are welcome. Please report bugs, as we're still refining this library over time.

## License

This project is licensed under the Mozilla Public License Version 2.0 - see the LICENSE.md file for details.

## Credits and Acknowledgements
This library was developed by Peter Hogg and Jerry Tong. It's a rework of several Matlab tools from MBF with added utility functions. Thanks to all contributors who have helped in refining this tool and helped with the project.

