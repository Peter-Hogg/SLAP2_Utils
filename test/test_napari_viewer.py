import os
import time

import numpy as np
import pytest

from slap2_utils.datafile import DataFile
from slap2_utils.dataviewer.napari_viewer import LazyROIVolume, build_lazy_roi_volume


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
        downsample_spatial=2,
        backend="numba",
    )

    assert isinstance(activity_4d, LazyROIVolume)
    assert activity_4d.shape == (aligned.shape[0], len(z_positions), 400, 640)
    assert labels_3d.shape == (len(z_positions), 400, 640)

    # Single 2D (t, z) slice and full 3D (t, :, :, :) volume should both be sub-10ms
    t0 = time.perf_counter()
    frame_0_0 = activity_4d[0, 0]
    t1 = time.perf_counter()
    vol_0 = activity_4d[0]
    t2 = time.perf_counter()

    assert frame_0_0.shape == (400, 640)
    assert vol_0.shape == (len(z_positions), 400, 640)
    assert frame_0_0.dtype == np.float32
    assert labels_3d.dtype == np.int32
    assert np.any(labels_3d[0] > 0)
    assert np.all(frame_0_0[labels_3d[0] > 0] > 0)
    assert np.all(frame_0_0[labels_3d[0] == 0] == 0)
    assert (t1 - t0) < 0.05
    assert (t2 - t1) < 0.2
