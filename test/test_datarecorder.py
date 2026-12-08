import os

import h5py
import numpy as np
import pynapple as nap
import pytest

from slap2_utils.datafile import DataFile
from slap2_utils.datarecorder import (
    DataRecorderFile,
    discover_recorder_files,
    extract_ttl_events,
    extract_ttl_intervals,
    load_datarecorder,
)
from slap2_utils.dataviewer.pynaviz_viewer import build_scope_payload
from slap2_utils.utils.line_header import FLAG_DMD_SYNC_PIN


def _write_slap2_recorder_h5(path, channels_dict, sample_rate=5000.0, units=None, multipliers=None):
    """Create an HDF5 file matching SLAP2 DataRecorder.m's exact layout."""
    units = units or {}
    multipliers = multipliers or {}
    with h5py.File(path, "w") as f:
        f.attrs["samplerate"] = np.float64(sample_rate)
        for name, data in channels_dict.items():
            arr = np.asarray(data, dtype=np.float32)
            ds = f.create_dataset(name, data=arr, chunks=True, maxshape=(None,))
            # Match DataRecorder.m 63-byte null-padded units attribute
            unit_str = units.get(name, "V").encode("ascii")[:63].ljust(63, b"\x00")
            ds.attrs["units"] = np.bytes_(unit_str)
            ds.attrs["conversionMultiplier"] = np.float32(multipliers.get(name, 1.0))


def test_datarecorder_file_read_and_metadata(tmp_path):
    h5_path = tmp_path / "exp_00001.h5"
    n = 1000
    ttl = np.zeros(n, dtype=np.float32)
    ttl[100:200] = 5.0
    wheel = np.linspace(0, 10, n, dtype=np.float32)
    _write_slap2_recorder_h5(
        h5_path,
        {"TTL": ttl, "Wheel": wheel},
        sample_rate=5000.0,
        units={"TTL": "V", "Wheel": "cm/s"},
        multipliers={"TTL": 1.0, "Wheel": 2.5},
    )

    rec = DataRecorderFile(h5_path)
    assert rec.sample_rate == pytest.approx(5000.0)
    assert rec.num_samples == n
    assert rec.duration_s == pytest.approx(0.2)
    assert set(rec.channel_names) == {"TTL", "Wheel"}
    assert rec.units["TTL"] == "V"
    assert rec.units["Wheel"] == "cm/s"
    assert rec.conversion_multipliers["Wheel"] == pytest.approx(2.5)

    frame = rec.to_tsdframe(channels=["TTL", "Wheel"])
    assert isinstance(frame, nap.TsdFrame)
    assert frame.shape == (n, 2)
    assert list(frame.columns) == ["TTL", "Wheel"]
    assert list(frame.units) == ["V", "cm/s"]
    np.testing.assert_allclose(frame.t[:3], [0.0, 0.0002, 0.0004])


def test_discover_recorder_files_numeric_sort(tmp_path):
    for idx in [10, 2, 1]:
        _write_slap2_recorder_h5(tmp_path / f"session_{idx:05d}.h5", {"TTL": np.zeros(10)})

    # From .h5 path
    found = discover_recorder_files(tmp_path / "session_00001.h5")
    assert [os.path.basename(p) for p in found] == [
        "session_00001.h5",
        "session_00002.h5",
        "session_00010.h5",
    ]

    # From SLAP2 .dat path with _DMD2 suffix
    found_from_dat = discover_recorder_files(tmp_path / "session_DMD2.dat")
    assert [os.path.basename(p) for p in found_from_dat] == [
        "session_00001.h5",
        "session_00002.h5",
        "session_00010.h5",
    ]


def test_load_datarecorder_multitrial_aligned_to_datafile(tmp_path):
    class FakeDataFile:
        def getAcquisitionIntervals(self, referenceTimestamp=None):
            return np.array([[10.0, 11.0], [15.0, 16.0]], dtype=np.float64)

    _write_slap2_recorder_h5(tmp_path / "trial_00001.h5", {"TTL": np.ones(500)}, sample_rate=1000.0)
    _write_slap2_recorder_h5(tmp_path / "trial_00002.h5", {"TTL": np.full(500, 2.0)}, sample_rate=1000.0)

    frame = load_datarecorder(
        tmp_path / "trial_00001.h5",
        datafile=FakeDataFile(),
        discover_siblings=True,
    )
    assert frame.shape == (1000, 1)
    assert len(frame.time_support) == 2
    assert frame.time_support.start[0] == pytest.approx(10.0)
    assert frame.time_support.start[1] == pytest.approx(15.0)
    # Gap between trials is preserved
    assert not np.any((frame.t > 10.6) & (frame.t < 14.9))


def test_load_datarecorder_hardware_sync_removes_offset_and_drift(tmp_path):
    # True FPGA pulses at t_fpga = 10.0, 20.0, 30.0 s
    # DAQ clock has +0.5 s offset and +1000 ppm (0.1%) drift: t_fpga = 1.001 * t_daq + 9.5
    sr = 1000.0
    n = 25000  # 25 s on DAQ clock
    sync = np.zeros(n, dtype=np.float32)
    true_fpga_pulses = np.array([10.0, 20.0, 30.0])
    daq_pulse_times = (true_fpga_pulses - 9.5) / 1.001
    for pt in daq_pulse_times:
        idx = int(round(pt * sr))
        sync[idx : idx + 20] = 5.0

    sig = np.sin(2 * np.pi * np.arange(n) / sr).astype(np.float32)
    h5_path = tmp_path / "cont_00001.h5"
    _write_slap2_recorder_h5(h5_path, {"Sync": sync, "Photodiode": sig}, sample_rate=sr)

    class FakeSyncDF:
        def getAcquisitionIntervals(self):
            return np.column_stack([true_fpga_pulses, true_fpga_pulses + 5.0])

        def getLineTimestamps(self, return_flags=False):
            t_grid = np.linspace(0.0, 35.0, 35001).reshape((1, -1))
            raw_flags = np.zeros_like(t_grid, dtype=np.uint32)
            for pt in true_fpga_pulses:
                idx = int(round(pt * 1000))
                raw_flags[0, idx : idx + 5] = FLAG_DMD_SYNC_PIN
            return t_grid, {"rawFlags": raw_flags}

    # Test both startOfAcq and dmdSyncPin sync sources
    for src in ("startOfAcq", "dmdSyncPin"):
        aligned = load_datarecorder(
            h5_path,
            datafile=FakeSyncDF(),
            channels=["Photodiode"],
            sync_channel="Sync",
            sync_source=src,
        )
        assert list(aligned.columns) == ["Photodiode"]
        # First sample (t_daq=0) should map to t_fpga = 9.5 s
        assert aligned.t[0] == pytest.approx(9.5, abs=2e-3)
        # Sample at t_daq=20.0 s should map to 1.001*20 + 9.5 = 29.52 s
        assert aligned.t[20000] == pytest.approx(29.52, abs=2e-3)


def test_extract_ttl_events_and_intervals():
    ep = nap.IntervalSet(start=[0.0, 2.0], end=[1.0, 3.0])
    t = np.concatenate([np.arange(0.0, 1.0, 0.001), np.arange(2.0, 3.0, 0.001)])
    v = np.zeros_like(t)
    # Pulse 1: [0.100, 0.200), Pulse 2: [0.500, 0.600), Pulse 3: [2.300, 2.500)
    v[(t >= 0.100) & (t < 0.200)] = 5.0
    v[(t >= 0.500) & (t < 0.600)] = 5.0
    v[(t >= 2.300) & (t < 2.500)] = 5.0
    tsd = nap.Tsd(t=t, d=v, time_support=ep)

    rises = extract_ttl_events(tsd, threshold=2.5, edge="rising")
    falls = extract_ttl_events(tsd, threshold=2.5, edge="falling")
    np.testing.assert_allclose(rises.t, [0.100, 0.500, 2.300], atol=1e-3)
    np.testing.assert_allclose(falls.t, [0.200, 0.600, 2.500], atol=1e-3)

    intervals = extract_ttl_intervals(tsd, threshold=2.5)
    assert len(intervals) == 3
    np.testing.assert_allclose(intervals.start, [0.100, 0.500, 2.300], atol=1e-3)
    np.testing.assert_allclose(intervals.end, [0.199, 0.599, 2.499], atol=2e-3)


def test_pynaviz_payload_includes_data_recorder(tmp_path):
    test_dir = os.path.dirname(__file__)
    df = DataFile(os.path.join(test_dir, "testFile.dat"))
    h5_path = tmp_path / "aux_00001.h5"
    _write_slap2_recorder_h5(
        h5_path,
        {"TTL": np.zeros(5000, dtype=np.float32), "Wheel": np.ones(5000, dtype=np.float32)},
        sample_rate=5000.0,
    )

    payload = build_scope_payload(df, chIdx=1, roi_indices=[0, 1], recorder=h5_path, backend="numba")
    assert "data_recorder" in payload
    assert isinstance(payload["data_recorder"], nap.TsdFrame)
    assert list(payload["data_recorder"].columns) == ["TTL", "Wheel"]
