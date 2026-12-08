import os
import shutil

import numpy as np
import pynapple as nap
import pytest

from slap2_utils.datafile import DataFile
from slap2_utils.functions.alignment import (
    align_events,
    align_traces,
    extract_roi_tsds,
    get_recording_intervals,
)
from slap2_utils.multidatafiles import MultiDataFiles
from slap2_utils.utils.trace import Trace
from slap2_utils.utils.trace_pixel import TracePixel


@pytest.fixture
def datafile():
    test_dir = os.path.dirname(__file__)
    return DataFile(os.path.join(test_dir, "testFile.dat"))


def _make_mock_trace(lines_per_cycle, num_cycles, pixel_specs, ts_grid):
    class MockDF:
        def __init__(self):
            self.header = {"linesPerCycle": lines_per_cycle}
            self.numCycles = num_cycles

        def getLineTimestamps(self):
            return ts_grid

    tr = Trace(MockDF(), zIdx=1, chIdx=1)
    for line_idxs, data_rows, num_sel, num_tot in pixel_specs:
        tp = TracePixel()
        tp.lineIdxs = list(line_idxs)
        tp.data = [np.asarray(row, dtype=np.float64) for row in data_rows]
        tp.isLoaded = True
        tp.superPixelNumPixelsSelected = num_sel
        tp.superPixelNumPixels = num_tot
        tr.TracePixels.append(tp)
    return tr


def test_extract_native_integrate_shared_lines():
    # 4 lines per cycle, 3 cycles; 2 superpixels both sampled on lines [0, 2]
    ts_grid = np.arange(12, dtype=np.float64).reshape((4, 3), order="F") * 0.001
    specs = [
        ([0, 2], [[10, 20, 30], [40, 50, 60]], 2, 4),  # weight 0.5
        ([0, 2], [[100, 200, 300], [400, 500, 600]], 1, 1),  # weight 1.0
    ]
    tr = _make_mock_trace(4, 3, specs, ts_grid)

    t_sum, v_sum = tr.extract_native(aggregation="weighted_sum")
    expected_t = np.array([0.0, 0.002, 0.004, 0.006, 0.008, 0.010])
    expected_sum = np.array([105.0, 420.0, 210.0, 525.0, 315.0, 630.0])
    np.testing.assert_allclose(t_sum, expected_t)
    np.testing.assert_allclose(v_sum, expected_sum)

    t_mean, v_mean = tr.extract_native(aggregation="weighted_mean")
    np.testing.assert_allclose(t_mean, expected_t)
    np.testing.assert_allclose(v_mean, expected_sum / 1.5)


def test_extract_native_raster_multiline_passes():
    # 6 lines per cycle, 2 cycles; Raster ROI spans 2 consecutive lines per pass, 2 passes/cycle
    ts_grid = np.arange(12, dtype=np.float64).reshape((6, 2), order="F") * 0.001
    specs = [
        ([0, 3], [[10, 20], [30, 40]], 1, 1),
        ([1, 4], [[100, 200], [300, 400]], 1, 1),
    ]
    tr = _make_mock_trace(6, 2, specs, ts_grid)
    t, v = tr.extract_native(aggregation="weighted_sum")

    # Midpoint timestamps of passes (0,1), (3,4) in cycle 0 and cycle 1
    np.testing.assert_allclose(t, [0.0005, 0.0035, 0.0065, 0.0095])
    np.testing.assert_allclose(v, [110.0, 330.0, 220.0, 440.0])


def test_extract_native_irregular_superpixel_counts():
    ts_grid = np.arange(8, dtype=np.float64).reshape((4, 2), order="F") * 0.001
    specs = [
        ([0, 2], [[10, 20], [30, 40]], 1, 1),
        ([0], [[100, 200]], 1, 1),
    ]
    tr = _make_mock_trace(4, 2, specs, ts_grid)
    t, v = tr.extract_native(aggregation="weighted_sum")
    np.testing.assert_allclose(t, [0.0, 0.002, 0.004, 0.006])
    np.testing.assert_allclose(v, [110.0, 30.0, 220.0, 40.0])


def test_align_traces_multi_rate_with_epoch_gap():
    # Two disjoint epochs: [0.0, 1.0] and [2.0, 3.0]
    ep = nap.IntervalSet(start=[0.0, 2.0], end=[1.0, 3.0])

    # ROI 0 at 1000 Hz, ROI 1 at 200 Hz
    t_fast = np.concatenate([np.arange(0.0, 1.0, 0.001), np.arange(2.0, 3.0, 0.001)])
    t_slow = np.concatenate([np.arange(0.0, 1.0, 0.005), np.arange(2.0, 3.0, 0.005)])

    roi_tsds = {
        0: nap.Tsd(t=t_fast, d=np.sin(2 * np.pi * t_fast), time_support=ep),
        1: nap.Tsd(t=t_slow, d=np.cos(2 * np.pi * t_slow), time_support=ep),
    }
    meta = {
        0: {"target_rate": 1000.0, "image_mode": "Integrate"},
        1: {"target_rate": 200.0, "image_mode": "Raster"},
    }

    # Default method='bin_average' downsamples to min native rate (200 Hz)
    aligned = align_traces(roi_tsds, metadata=meta)
    assert isinstance(aligned, nap.TsdFrame)
    assert aligned.shape[1] == 2
    assert list(aligned.columns) == [0, 1]
    assert list(aligned.image_mode) == ["Integrate", "Raster"]
    # No timestamps inside the [1.0, 2.0] gap
    assert not np.any((aligned.t > 1.0) & (aligned.t < 2.0))
    # Median dt matches 200 Hz (0.005 s)
    assert float(np.median(aligned.time_diff().values)) == pytest.approx(0.005, rel=1e-2)

    # Explicit interpolate to 500 Hz
    aligned_interp = align_traces(roi_tsds, target_rate=500.0, method="interpolate", metadata=meta)
    assert isinstance(aligned_interp, nap.TsdFrame)
    assert aligned_interp.shape[1] == 2
    assert not np.any((aligned_interp.t > 1.0) & (aligned_interp.t < 2.0))
    assert float(np.median(aligned_interp.time_diff().values)) == pytest.approx(0.002, rel=1e-2)

    # Event binning onto the same common grid
    events = nap.TsGroup(
        {
            0: nap.Ts(t=[0.012, 0.013, 2.051], time_support=ep),
            1: nap.Ts(t=[0.502, 2.501], time_support=ep),
        },
        time_support=ep,
    )
    binned = align_events(events, target_grid=aligned)
    assert isinstance(binned, nap.TsdFrame)
    assert binned.shape == aligned.shape
    np.testing.assert_allclose(binned.t, aligned.t)
    assert int(np.sum(binned[:, 0].values)) == 3
    assert int(np.sum(binned[:, 1].values)) == 2


def test_extract_roi_tsds_and_align_real_datafile(datafile):
    ep = get_recording_intervals(datafile)
    assert isinstance(ep, nap.IntervalSet)
    assert len(ep) >= 1

    roi_tsds, time_support, roi_meta = extract_roi_tsds(datafile, chIdx=1)
    n_rois = len(datafile.metaData.AcquisitionContainer.ROIs)
    assert len(roi_tsds) == n_rois
    assert len(roi_meta) == n_rois

    for roi_idx, tsd in roi_tsds.items():
        assert isinstance(tsd, nap.Tsd)
        assert len(tsd) > 0
        assert np.all(np.isfinite(tsd.values))
        assert np.all(np.diff(tsd.t) >= 0)
        assert roi_meta[roi_idx]["effective_rate"] > 0

    # Rate-grouped TsdFrames
    grouped, _, _ = extract_roi_tsds(datafile, chIdx=1, group_by_rate=True)
    assert len(grouped) >= 1
    total_cols = sum(frame.shape[1] for frame in grouped.values())
    assert total_cols == n_rois
    for frame in grouped.values():
        assert isinstance(frame, nap.TsdFrame)

    # Common-grid alignment
    aligned = align_traces(roi_tsds, metadata=roi_meta)
    assert isinstance(aligned, nap.TsdFrame)
    assert aligned.shape[1] == n_rois
    assert len(aligned) > 0


def test_extract_roi_tsds_multidatafiles(tmp_path):
    test_dir = os.path.dirname(__file__)
    shutil.copyfile(os.path.join(test_dir, "testFile.meta"), tmp_path / "rec.meta")
    shutil.copyfile(os.path.join(test_dir, "testFile.dat"), tmp_path / "rec-CYCLE1.dat")
    shutil.copyfile(os.path.join(test_dir, "testFile.dat"), tmp_path / "rec-CYCLE2.dat")

    single = DataFile(str(tmp_path / "rec-CYCLE1.dat"))
    multi = MultiDataFiles(str(tmp_path / "rec-CYCLE1.dat"))

    single_tsds, _, _ = extract_roi_tsds(single, roi_indices=[0])
    multi_tsds, _, _ = extract_roi_tsds(multi, roi_indices=[0])

    assert len(multi_tsds[0]) == 2 * len(single_tsds[0])


def test_align_traces_accepts_rate_grouped_frames_and_matches_tsd_dict(datafile):
    roi_tsds, ep, meta = extract_roi_tsds(datafile, chIdx=1)
    grouped, _, _ = extract_roi_tsds(datafile, chIdx=1, group_by_rate=True)

    aligned_from_tsds = align_traces(roi_tsds, time_support=ep, metadata=meta)
    aligned_from_groups = align_traces(grouped, time_support=ep, metadata=meta)

    assert aligned_from_groups.shape == aligned_from_tsds.shape
    np.testing.assert_allclose(aligned_from_groups.t, aligned_from_tsds.t)
    # Reorder columns to match if grouping changed column order
    col_order = [list(aligned_from_groups.columns).index(c) for c in aligned_from_tsds.columns]
    np.testing.assert_allclose(
        aligned_from_groups.values[:, col_order],
        aligned_from_tsds.values,
        equal_nan=True,
    )


def test_build_scope_payload_and_jax_backend(datafile):
    from slap2_utils.dataviewer.pynaviz_viewer import build_scope_payload
    from slap2_utils.functions.alignment import set_pynapple_backend

    ep = get_recording_intervals(datafile)
    stim_times = [[ep.start[0] + 0.1, ep.start[0] + 0.5], [ep.start[0] + 0.3]]
    events = nap.TsGroup(
        {0: nap.Ts(t=[ep.start[0] + 0.2], time_support=ep)},
        time_support=ep,
    )

    payload = build_scope_payload(
        datafile,
        chIdx=1,
        stim_times=stim_times,
        events=events,
        backend="numba",
    )
    assert "aligned_traces" in payload
    assert "epochs" in payload
    assert "roi_activity" in payload
    assert "stim" in payload
    assert "events" in payload
    assert "binned_events" in payload
    assert isinstance(payload["aligned_traces"], nap.TsdFrame)
    assert isinstance(payload["epochs"], nap.IntervalSet)
    assert isinstance(payload["roi_activity"], nap.TsdTensor)
    assert payload["roi_activity"].shape[0] == payload["aligned_traces"].shape[0]
    assert np.any(np.asarray(payload["roi_activity"].values) > 0)

    # Verify pynajax (JAX backend) produces matching alignment results
    try:
        import pynajax  # noqa: F401
    except ImportError:
        pytest.skip("pynajax not installed")

    try:
        payload_jax = build_scope_payload(
            datafile,
            chIdx=1,
            backend="jax",
        )
        np.testing.assert_allclose(
            np.asarray(payload_jax["aligned_traces"].values),
            np.asarray(payload["aligned_traces"].values),
            rtol=1e-5,
            atol=1e-5,
            equal_nan=True,
        )
    finally:
        set_pynapple_backend("numba")
