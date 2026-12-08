import os

import dask.array as da
import numpy as np
import pytest

from slap2_utils.datafile import DataFile
from slap2_utils.dataviewer.napari_viewer import build_lazy_roi_volume


def test_build_lazy_roi_volume_3d_example_scan():
    repo_root = os.path.dirname(os.path.dirname(__file__))
    example_dat = os.path.join(repo_root, "slap2_utils", "examples", "3DExampleScan.dat")
    if not os.path.isfile(example_dat):
        pytest.skip("3DExampleScan.dat not found")

    df = DataFile(example_dat)
    activity_4d, labels_3d, z_positions, aligned = build_lazy_roi_volume(
        df,
        chIdx=1,
        roi_indices=list(range(10)),
        downsample_spatial=1,
        backend="numba",
    )

    assert isinstance(activity_4d, da.Array)
    assert isinstance(labels_3d, da.Array)
    assert activity_4d.shape == (aligned.shape[0], len(z_positions), 800, 1280)
    assert labels_3d.shape == (len(z_positions), 800, 1280)
    assert activity_4d.chunks[0][0] == 1
    assert activity_4d.chunks[1][0] == 1

    # Compute just one (t, z) slice lazily (uses < 4 MB RAM, never materializes full 4D array)
    frame_0_0 = activity_4d[0, 0].compute()
    label_0 = labels_3d[0].compute()
    assert frame_0_0.shape == (800, 1280)
    assert frame_0_0.dtype == np.float32
    assert label_0.dtype == np.int32
    assert np.any(label_0 > 0)
    assert np.all(frame_0_0[label_0 > 0] > 0)
    assert np.all(frame_0_0[label_0 == 0] == 0)
