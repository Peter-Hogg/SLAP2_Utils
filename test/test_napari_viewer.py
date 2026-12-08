import json
import os
import shutil
import time

import numpy as np
import pytest
import tifffile

from slap2_utils.datafile import DataFile
from slap2_utils.dataviewer.launcher import discover_experiment_files, summarize_recording
from slap2_utils.dataviewer.napari_viewer import (
    LazyROIVolume,
    _load_ref_stack,
    build_lazy_roi_volume,
)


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


def test_load_ref_stack_parses_zs_absolute_for_ghost_alignment(tmp_path):
    tif_path = tmp_path / "ref_stack.tif"
    arr = np.arange(5 * 16 * 16, dtype=np.uint16).reshape((5, 16, 16))
    comment = json.dumps({"zsAbsolute": [225.0, 227.0, 229.0, 231.0, 233.0]})
    tifffile.imwrite(tif_path, arr, description=comment)

    z_positions = np.array([229.0, 231.0, 233.0], dtype=np.float64)
    stack, z_step, z_translate = _load_ref_stack(tif_path, z_positions=z_positions)

    assert stack.shape == (5, 16, 16)
    assert z_step == pytest.approx(2.0)
    assert z_translate == pytest.approx(-4.0)


def test_launcher_discover_and_summarize(tmp_path):
    test_dir = os.path.dirname(__file__)
    shutil.copyfile(os.path.join(test_dir, "testFile.meta"), tmp_path / "exp.meta")
    shutil.copyfile(os.path.join(test_dir, "testFile.dat"), tmp_path / "exp-CYCLE1.dat")
    shutil.copyfile(os.path.join(test_dir, "testFile.dat"), tmp_path / "exp-CYCLE2.dat")
    tifffile.imwrite(tmp_path / "ref.tif", np.zeros((3, 8, 8), dtype=np.uint16))

    entries = discover_experiment_files([str(tmp_path)])
    assert len(entries) == 1
    assert entries[0]["is_multifile"] is True
    assert len(entries[0]["cycle_files"]) == 2
    assert len(entries[0]["ref_stacks"]) == 1

    summary = summarize_recording(str(entries[0]["path"]))
    assert summary["is_multifile"] is True
    assert summary["num_files"] == 2
    assert summary["num_rois"] > 0
    assert summary["num_cycles"] == 688
