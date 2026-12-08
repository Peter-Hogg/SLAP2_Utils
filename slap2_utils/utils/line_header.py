"""Parse binary line headers from SLAP2 data files."""

import datetime as _dt
from decimal import Decimal, ROUND_HALF_EVEN, localcontext
import struct

import numpy as np

from .matlab_datetime import MatlabDatetime


LINE_HEADER_MAGIC = 322379495
_BASE_HEADER = struct.Struct("<IIIIIhhQ")
_Z_FIELDS = struct.Struct("<ff")

FLAG_START_OF_ACQ = 1 << 0
FLAG_END_OF_ACQ = 1 << 1
FLAG_START_OF_CYCLE = 1 << 3
FLAG_END_OF_CYCLE = 1 << 4
FLAG_DMD_SYNC_PIN = 1 << 5
FLAG_SYNC_PENDING = 1 << 6

_ACQ_NUMBER_OFFSET = 12
_RAW_FLAGS_OFFSET = 16
_TIMESTAMP_OFFSET = 24


def decodeLineHeaderFlags(rawFlags):
    """Decode the flag bitfield stored in a SLAP2 line header."""
    rawFlags = int(rawFlags)
    return {
        "startOfAcq": bool(rawFlags & FLAG_START_OF_ACQ),
        "endOfAcq": bool(rawFlags & FLAG_END_OF_ACQ),
        "startOfCycle": bool(rawFlags & FLAG_START_OF_CYCLE),
        "endOfCylce": bool(rawFlags & FLAG_END_OF_CYCLE),
        "dmdSyncPin": bool(rawFlags & FLAG_DMD_SYNC_PIN),
        "syncPending": bool(rawFlags & FLAG_SYNC_PENDING),
    }


def decodeLineHeaderTimestamps(timestamps, fpgaSystemClock_Hz=None,
                               referenceTimestamp=None):
    """Vectorized conversion of FPGA timestamps (uint64) to seconds relative to referenceTimestamp."""
    ts = np.asarray(timestamps, dtype=np.uint64)
    if fpgaSystemClock_Hz is None or referenceTimestamp is None:
        return np.full(ts.shape, np.nan, dtype=np.float64)

    clockHz = float(fpgaSystemClock_Hz)
    if not np.isfinite(clockHz) or clockHz <= 0:
        return np.full(ts.shape, np.nan, dtype=np.float64)

    ref = np.uint64(int(referenceTimestamp))
    diff = np.where(
        ts >= ref,
        (ts - ref).astype(np.float64),
        -(ref - ts).astype(np.float64),
    )
    return diff / clockHz


def extractLineHeaderFields(
    rawData,
    lineHeaderIdxs,
    bytesPerCycle,
    numCycles,
    lineIndices=None,
    cycleIndices=None,
    include_flags=False,
    include_acq_number=False,
):
    """Vectorized extraction of timestamp (and optionally rawFlags/acqNumber) from line headers.

    Parameters
    ----------
    rawData : np.ndarray
        1-D int16 array or memmap of the SLAP2 binary data file.
    lineHeaderIdxs : array_like
        1-based int16 sample indices for each line header in cycle 1.
    bytesPerCycle : int
        Number of bytes per acquisition cycle.
    numCycles : int
        Number of complete cycles in ``rawData``.
    lineIndices : array_like or None, optional
        1-based line indices. When both ``lineIndices`` and ``cycleIndices`` are
        ``None``, extracts all ``(linesPerCycle, numCycles)`` headers.
    cycleIndices : array_like or None, optional
        1-based cycle indices matching ``lineIndices`` (scalar broadcast allowed).
    include_flags : bool, optional
        If True, also extract ``rawFlags`` (uint32).
    include_acq_number : bool, optional
        If True, also extract ``acqNumber`` (uint32).

    Returns
    -------
    dict
        Dictionary containing ``"timestamp"`` (uint64 ndarray), and optionally
        ``"rawFlags"`` (uint32 ndarray) and ``"acqNumber"`` (uint32 ndarray).
        When ``lineIndices is None and cycleIndices is None``, arrays have shape
        ``(linesPerCycle, numCycles)``; otherwise they are 1-D aligned with the
        requested indices.
    """
    header_idxs = np.asarray(lineHeaderIdxs, dtype=np.int64)
    lines_per_cycle = int(header_idxs.size)
    bytes_per_cycle = int(bytesPerCycle)
    num_cycles = int(numCycles)
    raw_bytes = np.asarray(rawData).view(np.uint8)

    if lineIndices is None and cycleIndices is None:
        if lines_per_cycle == 0 or num_cycles == 0:
            empty_shape = (lines_per_cycle, num_cycles)
            result = {"timestamp": np.empty(empty_shape, dtype=np.uint64)}
            if include_flags:
                result["rawFlags"] = np.empty(empty_shape, dtype=np.uint32)
            if include_acq_number:
                result["acqNumber"] = np.empty(empty_shape, dtype=np.uint32)
            return result

        first_byte = (int(header_idxs[0]) - 1) * 2
        rel_offsets = (header_idxs - 1) * 2 - first_byte
        end_byte = first_byte + num_cycles * bytes_per_cycle
        if end_byte > raw_bytes.size:
            raise ValueError(
                f"File too small for {num_cycles} cycles of {bytes_per_cycle} bytes"
            )
        cycle_view = raw_bytes[first_byte:end_byte].reshape(num_cycles, bytes_per_cycle)

        ts_cols = rel_offsets[:, None] + (_TIMESTAMP_OFFSET + np.arange(8, dtype=np.int64))[None, :]
        ts_bytes = np.ascontiguousarray(cycle_view[:, ts_cols])
        timestamps = ts_bytes.view("<u8")[..., 0].T.copy()

        result = {"timestamp": timestamps}
        if include_flags:
            flag_cols = rel_offsets[:, None] + (_RAW_FLAGS_OFFSET + np.arange(4, dtype=np.int64))[None, :]
            flag_bytes = np.ascontiguousarray(cycle_view[:, flag_cols])
            result["rawFlags"] = flag_bytes.view("<u4")[..., 0].T.copy()
        if include_acq_number:
            acq_cols = rel_offsets[:, None] + (_ACQ_NUMBER_OFFSET + np.arange(4, dtype=np.int64))[None, :]
            acq_bytes = np.ascontiguousarray(cycle_view[:, acq_cols])
            result["acqNumber"] = acq_bytes.view("<u4")[..., 0].T.copy()
        return result

    line_vals = np.asarray(lineIndices, dtype=np.int64).ravel()
    cycle_vals = np.asarray(cycleIndices, dtype=np.int64).ravel()
    if line_vals.size == 0 and cycle_vals.size == 0:
        result = {"timestamp": np.empty(0, dtype=np.uint64)}
        if include_flags:
            result["rawFlags"] = np.empty(0, dtype=np.uint32)
        if include_acq_number:
            result["acqNumber"] = np.empty(0, dtype=np.uint32)
        return result

    starts = (header_idxs[line_vals - 1] - 1) * 2 + (cycle_vals - 1) * bytes_per_cycle

    ts_idx = starts[:, None] + (_TIMESTAMP_OFFSET + np.arange(8, dtype=np.int64))[None, :]
    timestamps = np.ascontiguousarray(raw_bytes[ts_idx]).view("<u8")[:, 0].copy()
    result = {"timestamp": timestamps}

    if include_flags:
        flag_idx = starts[:, None] + (_RAW_FLAGS_OFFSET + np.arange(4, dtype=np.int64))[None, :]
        result["rawFlags"] = np.ascontiguousarray(raw_bytes[flag_idx]).view("<u4")[:, 0].copy()
    if include_acq_number:
        acq_idx = starts[:, None] + (_ACQ_NUMBER_OFFSET + np.arange(4, dtype=np.int64))[None, :]
        result["acqNumber"] = np.ascontiguousarray(raw_bytes[acq_idx]).view("<u4")[:, 0].copy()
    return result


def extractAcquisitionIntervals(timestamps_s, raw_flags, acq_numbers=None):
    """Derive ``(start_s, end_s)`` acquisition intervals from line timestamps and flags.

    Parameters
    ----------
    timestamps_s : np.ndarray
        1-D chronological array of line timestamps in seconds.
    raw_flags : np.ndarray
        1-D array of uint32 ``rawFlags`` aligned with ``timestamps_s``.
    acq_numbers : np.ndarray, optional
        1-D array of uint32 ``acqNumber`` values aligned with ``timestamps_s``.

    Returns
    -------
    np.ndarray
        2-D float64 array of shape ``(n_epochs, 2)`` with ``[start_s, end_s]`` rows.
    """
    ts = np.asarray(timestamps_s, dtype=np.float64).ravel()
    flags = np.asarray(raw_flags, dtype=np.uint32).ravel()
    if ts.size == 0:
        return np.empty((0, 2), dtype=np.float64)
    if ts.size != flags.size:
        raise ValueError("timestamps_s and raw_flags must have the same length")

    starts_mask = (flags & FLAG_START_OF_ACQ) != 0
    ends_mask = (flags & FLAG_END_OF_ACQ) != 0

    start_idxs = np.flatnonzero(starts_mask)
    end_idxs = np.flatnonzero(ends_mask)

    # If no explicit start/end flags exist, split on acqNumber transitions if available
    if start_idxs.size == 0 and end_idxs.size == 0:
        if acq_numbers is not None:
            acqs = np.asarray(acq_numbers).ravel()
            if acqs.size == ts.size and acqs.size > 1:
                change_idxs = np.flatnonzero(acqs[1:] != acqs[:-1])
                if change_idxs.size > 0:
                    s_idx = np.concatenate(([0], change_idxs + 1))
                    e_idx = np.concatenate((change_idxs, [ts.size - 1]))
                    return np.column_stack((ts[s_idx], ts[e_idx])).astype(np.float64)
        return np.array([[ts[0], ts[-1]]], dtype=np.float64)

    intervals = []
    # Handle an endOfAcq appearing before the first startOfAcq
    e_ptr = 0
    if end_idxs.size > 0 and (start_idxs.size == 0 or end_idxs[0] < start_idxs[0]):
        intervals.append((ts[0], ts[end_idxs[0]]))
        e_ptr = 1

    for i, s_idx in enumerate(start_idxs):
        next_s = start_idxs[i + 1] if i + 1 < start_idxs.size else ts.size
        while e_ptr < end_idxs.size and end_idxs[e_ptr] < s_idx:
            e_ptr += 1
        if e_ptr < end_idxs.size and end_idxs[e_ptr] < next_s:
            e_idx = end_idxs[e_ptr]
            e_ptr += 1
        else:
            e_idx = next_s - 1
        intervals.append((ts[s_idx], ts[e_idx]))

    return np.asarray(intervals, dtype=np.float64).reshape(-1, 2)


def decodeLineHeaderTimestamp(timestamp, fpgaSystemClock_Hz=None,
                              referenceTimestamp=None):
    """Convert an FPGA timestamp to seconds relative to a reference tick."""
    if fpgaSystemClock_Hz is None or referenceTimestamp is None:
        return np.nan

    clockHz = float(fpgaSystemClock_Hz)
    if not np.isfinite(clockHz) or clockHz <= 0:
        return np.nan

    return (int(timestamp) - int(referenceTimestamp)) / clockHz


def decodeLineHeaderAbsoluteTimestamp(timestamp, fpgaSystemClock_Hz=None,
                                      fpgaTimeReference=None):
    """Convert an FPGA timestamp to an absolute ``datetime.datetime``.

    Computes the MATLAB-equivalent relationship::

        timestamp_date = fpgaTimeReference + timestamp / fpgaSystemClock_Hz

    Parameters
    ----------
    timestamp : int
        Raw 64-bit FPGA clock tick recorded in the line header.
    fpgaSystemClock_Hz : float, optional
        FPGA clock rate in Hz.
    fpgaTimeReference : datetime.datetime, np.datetime64, or None, optional
        Decoded FPGA time reference (tick 0). Naive ``datetime.datetime``
        inputs produce naive outputs; timezone-aware inputs produce
        timezone-aware outputs in the same timezone (adding elapsed physical
        time in UTC before converting to the target timezone). ``None`` and
        ``np.datetime64('NaT')`` return ``None``.

    Returns
    -------
    datetime.datetime or None
        Absolute line timestamp, or ``None`` when ``fpgaTimeReference`` is
        missing/``NaT`` or ``fpgaSystemClock_Hz`` is missing or non-positive.
    """
    if fpgaTimeReference is None:
        return None
    if isinstance(fpgaTimeReference, np.datetime64):
        if np.isnat(fpgaTimeReference):
            return None
        raise TypeError(
            "fpgaTimeReference must be a datetime.datetime or None"
        )
    if not isinstance(fpgaTimeReference, _dt.datetime):
        raise TypeError(
            f"fpgaTimeReference must be a datetime.datetime or None, got {type(fpgaTimeReference).__name__}"
        )

    if fpgaSystemClock_Hz is None:
        return None
    clockHz = float(fpgaSystemClock_Hz)
    if not np.isfinite(clockHz) or clockHz <= 0:
        return None

    if isinstance(fpgaTimeReference, MatlabDatetime):
        return fpgaTimeReference.add_fpga_ticks(int(timestamp), clockHz)

    with localcontext() as ctx:
        ctx.prec = 50
        clock_dec = (
            Decimal(int(clockHz))
            if clockHz.is_integer()
            else Decimal.from_float(clockHz)
        )
        delta_us = int(
            ((Decimal(int(timestamp)) * Decimal(1_000_000)) / clock_dec).to_integral_value(
                rounding=ROUND_HALF_EVEN
            )
        )

    delta = _dt.timedelta(microseconds=delta_us)
    if fpgaTimeReference.tzinfo is None:
        return fpgaTimeReference + delta

    utc_dt = fpgaTimeReference.astimezone(_dt.timezone.utc) + delta
    if fpgaTimeReference.tzinfo == _dt.timezone.utc:
        return utc_dt
    return utc_dt.astimezone(fpgaTimeReference.tzinfo)


def parseLineHeader(data, fpgaSystemClock_Hz=None, referenceTimestamp=None,
                    fpgaTimeReference=None):
    """Parse a SLAP2 line header, ignoring bytes after the known fields.

    Parameters
    ----------
    data : bytes-like
        Complete binary line header in little-endian byte order.
    fpgaSystemClock_Hz : float, optional
        FPGA clock rate used to derive ``timestamp_s`` and ``timestamp_date``.
    referenceTimestamp : int, optional
        FPGA tick used as zero for ``timestamp_s``.
    fpgaTimeReference : datetime.datetime or None, optional
        Decoded MATLAB ``fpgaTimeReference`` (FPGA tick 0) used to compute
        ``timestamp_date``. When ``None`` or ``NaT``, ``timestamp_date`` is
        ``None``.

    Returns
    -------
    dict
        Parsed fields using the MATLAB reader's public field names, including
        relative ``timestamp_s`` and absolute ``timestamp_date``.
    """
    raw = memoryview(data).cast("B")
    if len(raw) != 32 and len(raw) < 40:
        raise ValueError(
            "SLAP2 line headers must contain exactly 32 or at least 40 bytes"
        )

    (lineSizeBytes, magicNumber, lineNumber, acqNumber, rawFlags,
     xOffset_pix, yOffset_pix, timestamp) = _BASE_HEADER.unpack_from(raw)

    if magicNumber != LINE_HEADER_MAGIC:
        raise ValueError(
            "SLAP2 line-header magic number does not match the expected value"
        )

    if len(raw) >= 40:
        zOffset_um, zFeedback_um = _Z_FIELDS.unpack_from(raw, 32)
    else:
        zOffset_um = 0.0
        zFeedback_um = np.nan

    timestamp_s = decodeLineHeaderTimestamp(
        timestamp,
        fpgaSystemClock_Hz=fpgaSystemClock_Hz,
        referenceTimestamp=referenceTimestamp,
    )
    timestamp_date = decodeLineHeaderAbsoluteTimestamp(
        timestamp,
        fpgaSystemClock_Hz=fpgaSystemClock_Hz,
        fpgaTimeReference=fpgaTimeReference,
    )

    return {
        "lineSizeBytes": np.uint32(lineSizeBytes),
        "magicNumber": np.uint32(magicNumber),
        "lineNumber": np.uint32(lineNumber),
        "acqNumber": np.uint32(acqNumber),
        "rawFlags": np.uint32(rawFlags),
        "xOffset_pix": int(xOffset_pix),
        "yOffset_pix": int(yOffset_pix),
        "timestamp": np.uint64(timestamp),
        "zOffset_um": np.float32(zOffset_um),
        "zFeedback_um": np.float32(zFeedback_um),
        "flags": decodeLineHeaderFlags(rawFlags),
        "timestamp_s": timestamp_s,
        "timestamp_date": timestamp_date,
    }
