import os
import shutil

import numpy as np
import pytest

from slap2_utils.datafile import DataFile
from slap2_utils.multidatafiles import MultiDataFiles
from slap2_utils.utils.line_header import (
    FLAG_END_OF_ACQ,
    FLAG_START_OF_ACQ,
    decodeLineHeaderTimestamps,
    extractAcquisitionIntervals,
)


@pytest.fixture
def datafile():
    test_dir = os.path.dirname(__file__)
    return DataFile(os.path.join(test_dir, "testFile.dat"))


def test_decode_line_header_timestamps_handles_before_reference():
    ref = np.uint64(1_000_000)
    ticks = np.array([999_000, 1_000_000, 1_002_500], dtype=np.uint64)
    ts_s = decodeLineHeaderTimestamps(ticks, fpgaSystemClock_Hz=1000.0, referenceTimestamp=ref)
    np.testing.assert_allclose(ts_s, [-1.0, 0.0, 2.5])


def test_get_line_timestamps_matches_get_line_header(datafile):
    all_ts, flags = datafile.getLineTimestamps(return_flags=True)
    lines_per_cycle = int(datafile.header["linesPerCycle"])
    assert all_ts.shape == (lines_per_cycle, datafile.numCycles)
    assert all_ts.dtype == np.float64
    assert flags["rawFlags"].shape == all_ts.shape
    assert flags["startOfAcq"].shape == all_ts.shape
    assert flags["endOfAcq"].shape == all_ts.shape
    assert flags["acqNumber"].shape == all_ts.shape

    # Chronological order (Fortran / cycle-major flatten) must be non-decreasing
    chrono = all_ts.ravel(order="F")
    assert np.all(np.diff(chrono) >= 0)

    # Exact parity against getLineHeader across sampled lines and cycles
    sample_lines = [1, 2, 50, lines_per_cycle]
    sample_cycles = [1, 1, 10, datafile.numCycles]
    headers = datafile.getLineHeader(sample_lines, sample_cycles)
    subset_ts, subset_flags = datafile.getLineTimestamps(
        sample_lines, sample_cycles, return_flags=True
    )

    for idx, (li, ci, hdr) in enumerate(zip(sample_lines, sample_cycles, headers)):
        assert all_ts[li - 1, ci - 1] == pytest.approx(hdr["timestamp_s"], abs=1e-12)
        assert subset_ts[idx] == pytest.approx(hdr["timestamp_s"], abs=1e-12)
        assert subset_flags["rawFlags"][idx] == hdr["rawFlags"]
        assert subset_flags["startOfAcq"][idx] == hdr["flags"]["startOfAcq"]
        assert subset_flags["endOfAcq"][idx] == hdr["flags"]["endOfAcq"]
        assert subset_flags["acqNumber"][idx] == hdr["acqNumber"]


def test_get_line_timestamps_scalar_and_broadcast(datafile):
    scalar_ts = datafile.getLineTimestamps(2, 1)
    assert isinstance(scalar_ts, float)
    assert scalar_ts == pytest.approx(datafile.getLineHeader(2, 1)["timestamp_s"])

    broadcast_ts = datafile.getLineTimestamps([1, 2, 3], 1)
    assert broadcast_ts.shape == (3,)
    headers = datafile.getLineHeader([1, 2, 3], 1)
    np.testing.assert_allclose(broadcast_ts, [h["timestamp_s"] for h in headers])


def test_get_line_timestamps_validation(datafile):
    with pytest.raises(ValueError, match="together"):
        datafile.getLineTimestamps(lineIndices=[1])
    with pytest.raises(ValueError, match="positive integers"):
        datafile.getLineTimestamps([0], [1])
    with pytest.raises(ValueError, match="linesPerCycle"):
        datafile.getLineTimestamps([int(datafile.header["linesPerCycle"]) + 1], [1])
    with pytest.raises(ValueError, match="numCycles"):
        datafile.getLineTimestamps([1], [datafile.numCycles + 1])


def test_extract_acquisition_intervals_flag_cases():
    # Two complete epochs separated by a gap
    ts = np.array([0.0, 0.1, 0.2, 1.0, 1.1, 1.2])
    flags = np.array(
        [FLAG_START_OF_ACQ, 0, FLAG_END_OF_ACQ, FLAG_START_OF_ACQ, 0, FLAG_END_OF_ACQ],
        dtype=np.uint32,
    )
    intervals = extractAcquisitionIntervals(ts, flags)
    np.testing.assert_allclose(intervals, [[0.0, 0.2], [1.0, 1.2]])

    # No flags, split by acqNumber transition
    no_flags = np.zeros_like(flags)
    acq_nums = np.array([1, 1, 1, 2, 2, 2], dtype=np.uint32)
    intervals_acq = extractAcquisitionIntervals(ts, no_flags, acq_numbers=acq_nums)
    np.testing.assert_allclose(intervals_acq, [[0.0, 0.2], [1.0, 1.2]])

    # No flags and constant acqNumber -> single full interval
    intervals_single = extractAcquisitionIntervals(ts, no_flags, acq_numbers=np.ones_like(acq_nums))
    np.testing.assert_allclose(intervals_single, [[0.0, 1.2]])

    # Unclosed trailing epoch
    flags_open = np.array([FLAG_START_OF_ACQ, 0, FLAG_END_OF_ACQ, FLAG_START_OF_ACQ, 0, 0], dtype=np.uint32)
    intervals_open = extractAcquisitionIntervals(ts, flags_open)
    np.testing.assert_allclose(intervals_open, [[0.0, 0.2], [1.0, 1.2]])


def test_datafile_get_acquisition_intervals_real(datafile):
    intervals = datafile.getAcquisitionIntervals()
    assert intervals.ndim == 2
    assert intervals.shape[1] == 2
    assert intervals.shape[0] >= 1
    assert np.all(intervals[:, 1] >= intervals[:, 0])


def test_multidatafiles_get_line_timestamps_shared_reference(tmp_path):
    test_dir = os.path.dirname(__file__)
    shutil.copyfile(os.path.join(test_dir, "testFile.meta"), tmp_path / "rec.meta")
    shutil.copyfile(os.path.join(test_dir, "testFile.dat"), tmp_path / "rec-CYCLE1.dat")
    shutil.copyfile(os.path.join(test_dir, "testFile.dat"), tmp_path / "rec-CYCLE2.dat")

    mf = MultiDataFiles(str(tmp_path / "rec-CYCLE1.dat"))
    all_ts, flags = mf.getLineTimestamps(return_flags=True)
    lines_per_cycle = int(mf.header["linesPerCycle"])
    assert all_ts.shape == (lines_per_cycle, mf.numCycles)
    assert flags["startOfAcq"].shape == all_ts.shape

    # Global 1-based line index and (line, cycle) indexing match full grid
    global_idx = lines_per_cycle * 344 + 2  # line 2 of cycle 345 (first cycle of file 2)
    ts_global = mf.getLineTimestamps(global_idx)
    ts_pair = mf.getLineTimestamps(2, 345)
    assert ts_global == pytest.approx(ts_pair)
    assert ts_global == pytest.approx(all_ts[1, 344])
