"""Reader and pynapple/FPGA time alignment for SLAP2 Data Recorder (.h5) files.

Matches the HDF5 schema written by ``+dabs/+generic/+datarecorder/DataRecorder.m``:
- Root attribute ``samplerate`` (float64, Hz)
- One 1-D chunked float32 dataset per configured analog channel
- Per-dataset attributes ``units`` (63-byte null-padded ASCII) and
  ``conversionMultiplier`` (float32, already applied to stored values)
"""

from __future__ import annotations

import os
import re
from typing import Dict, List, Optional, Sequence, Tuple, Union

import h5py
import numpy as np
import pynapple as nap

from .functions.alignment import get_recording_intervals
from .utils.line_header import FLAG_DMD_SYNC_PIN


def _decode_h5_string(val) -> str:
    """Decode HDF5 string/bytes/fixed-length char attribute, stripping null padding."""
    if val is None:
        return ""
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="replace").rstrip("\x00 ")
    if isinstance(val, np.bytes_):
        return bytes(val).decode("utf-8", errors="replace").rstrip("\x00 ")
    if isinstance(val, np.ndarray):
        if val.dtype.kind == "S":
            return b"".join(val.ravel().tolist()).decode("utf-8", errors="replace").rstrip("\x00 ")
        if val.dtype.kind in ("u", "i"):
            return bytes(val.astype(np.uint8).ravel().tolist()).decode("utf-8", errors="replace").rstrip("\x00 ")
        if val.size == 1:
            return _decode_h5_string(val.item())
    return str(val).rstrip("\x00 ")


class DataRecorderFile:
    """Lightweight, context-safe reader for a SLAP2 Data Recorder HDF5 (``.h5``) file.

    Parameters
    ----------
    path : str or os.PathLike
        Path to a Data Recorder ``.h5`` file.
    """

    def __init__(self, path: Union[str, os.PathLike]):
        self.path = os.fspath(path)
        if not os.path.isfile(self.path):
            raise FileNotFoundError(f"Data Recorder file not found: {self.path}")

        self.sample_rate: Optional[float] = None
        self.channel_names: List[str] = []
        self.units: Dict[str, str] = {}
        self.conversion_multipliers: Dict[str, float] = {}
        self.channel_lengths: Dict[str, int] = {}

        with h5py.File(self.path, "r") as f:
            if "samplerate" in f.attrs:
                self.sample_rate = float(np.asarray(f.attrs["samplerate"]).ravel()[0])
            for name, obj in f.items():
                if isinstance(obj, h5py.Dataset) and obj.ndim == 1:
                    self.channel_names.append(name)
                    self.channel_lengths[name] = int(obj.shape[0])
                    self.units[name] = _decode_h5_string(obj.attrs.get("units", ""))
                    cm = obj.attrs.get("conversionMultiplier", 1.0)
                    self.conversion_multipliers[name] = float(np.asarray(cm).ravel()[0])

        self.num_samples: int = (
            min(self.channel_lengths.values()) if self.channel_lengths else 0
        )

    @property
    def duration_s(self) -> float:
        """Recording duration in seconds (or NaN if ``sample_rate`` is missing)."""
        if not self.sample_rate or self.sample_rate <= 0:
            return float("nan")
        return float(self.num_samples) / float(self.sample_rate)

    def read_channel(
        self,
        name: str,
        start: int = 0,
        stop: Optional[int] = None,
    ) -> np.ndarray:
        """Read a 1-D slice of a single recorded channel."""
        if name not in self.channel_lengths:
            raise KeyError(
                f"Channel {name!r} not found in {self.path}. Available: {self.channel_names}"
            )
        with h5py.File(self.path, "r") as f:
            return np.asarray(f[name][start:stop], dtype=np.float64)

    def read_all(
        self,
        channels: Optional[Sequence[str]] = None,
        start: int = 0,
        stop: Optional[int] = None,
    ) -> Tuple[List[str], np.ndarray]:
        """Read multiple channels as a 2-D ``(n_samples, n_channels)`` float64 array."""
        ch_names = list(self.channel_names) if channels is None else list(channels)
        if not ch_names:
            return [], np.empty((0, 0), dtype=np.float64)
        for ch in ch_names:
            if ch not in self.channel_lengths:
                raise KeyError(
                    f"Channel {ch!r} not found in {self.path}. Available: {self.channel_names}"
                )

        max_len = min(self.channel_lengths[ch] for ch in ch_names)
        actual_stop = max_len if stop is None else min(int(stop), max_len)
        actual_start = max(0, int(start))
        n_rows = max(0, actual_stop - actual_start)

        data = np.empty((n_rows, len(ch_names)), dtype=np.float64)
        with h5py.File(self.path, "r") as f:
            for col_idx, ch in enumerate(ch_names):
                data[:, col_idx] = f[ch][actual_start:actual_stop]
        return ch_names, data

    def timestamps(
        self,
        t0: float = 0.0,
        start: int = 0,
        stop: Optional[int] = None,
        sample_rate: Optional[float] = None,
    ) -> np.ndarray:
        """Compute uniform timestamps in seconds for samples ``[start, stop)``."""
        sr = self.sample_rate if sample_rate is None else float(sample_rate)
        if sr is None or not np.isfinite(sr) or sr <= 0:
            raise ValueError("A positive sample_rate is required to compute timestamps")
        actual_stop = self.num_samples if stop is None else int(stop)
        actual_start = max(0, int(start))
        if actual_stop <= actual_start:
            return np.empty(0, dtype=np.float64)
        return float(t0) + np.arange(actual_start, actual_stop, dtype=np.float64) / float(sr)

    def to_tsd(
        self,
        channel: str,
        t0: float = 0.0,
        time_support: Optional[nap.IntervalSet] = None,
        sample_rate: Optional[float] = None,
    ) -> nap.Tsd:
        """Load a single channel as a ``pynapple.Tsd``."""
        vals = self.read_channel(channel)
        t = self.timestamps(t0=t0, start=0, stop=vals.size, sample_rate=sample_rate)
        return nap.Tsd(t=t, d=vals, time_support=time_support)

    def to_tsdframe(
        self,
        channels: Optional[Sequence[str]] = None,
        t0: float = 0.0,
        time_support: Optional[nap.IntervalSet] = None,
        sample_rate: Optional[float] = None,
    ) -> nap.TsdFrame:
        """Load channels as a ``pynapple.TsdFrame`` with units & multiplier metadata."""
        ch_names, data = self.read_all(channels=channels)
        t = self.timestamps(t0=t0, start=0, stop=data.shape[0], sample_rate=sample_rate)
        metadata = {
            "units": [self.units.get(ch, "") for ch in ch_names],
            "conversion_multiplier": [
                self.conversion_multipliers.get(ch, 1.0) for ch in ch_names
            ],
        }
        return nap.TsdFrame(
            t=t,
            d=data,
            time_support=time_support,
            columns=ch_names,
            metadata=metadata,
        )


def discover_recorder_files(path_or_stem: Union[str, os.PathLike]) -> List[str]:
    """Discover sibling Data Recorder ``<stem>_<NNNNN>.h5`` files sorted by trial index.

    Accepts a single ``.h5`` file, a SLAP2 ``.dat``/``.meta`` file, or a path stem.
    """
    raw_path = os.fspath(path_or_stem)
    base_dir, name = os.path.split(raw_path)
    search_dir = base_dir or "."
    stem, ext = os.path.splitext(name)

    if ext.lower() == ".h5":
        stem = re.sub(r"_\d+$", "", stem)
    elif ext.lower() in (".dat", ".meta"):
        stem = re.sub(r"-TRIAL\d+", "", stem, flags=re.IGNORECASE)
        stem = re.sub(r"-CYCLE-?\d+", "", stem, flags=re.IGNORECASE)
        stem = re.sub(r"_DMD\d+$", "", stem, flags=re.IGNORECASE)

    pattern = re.compile(rf"^{re.escape(stem)}_(\d+)\.h5$", flags=re.IGNORECASE)
    matched: List[Tuple[int, str]] = []
    if os.path.isdir(search_dir):
        for fname in os.listdir(search_dir):
            m = pattern.match(fname)
            if m:
                full = os.path.join(base_dir, fname) if base_dir else fname
                matched.append((int(m.group(1)), full))

    matched.sort(key=lambda pair: (pair[0], pair[1]))
    if matched:
        return [p for _, p in matched]
    if os.path.isfile(raw_path) and raw_path.lower().endswith(".h5"):
        return [raw_path]
    return []


def extract_ttl_events(
    signal_tsd: nap.Tsd,
    threshold: float = 2.5,
    edge: str = "rising",
    min_interval_s: float = 0.0,
) -> nap.Ts:
    """Detect TTL threshold crossings on a ``nap.Tsd``, respecting ``time_support`` gaps.

    Parameters
    ----------
    signal_tsd : nap.Tsd
        Analog or digital TTL trace.
    threshold : float, optional
        Voltage/amplitude threshold for high vs low state (default 2.5).
    edge : {"rising", "falling", "both"}, optional
        Which edge transitions to return (default ``"rising"``).
    min_interval_s : float, optional
        Minimum refractory interval (seconds) between consecutive detected edges.

    Returns
    -------
    nap.Ts
        Event timestamps with the same ``time_support`` as ``signal_tsd``.
    """
    if edge not in ("rising", "falling", "both"):
        raise ValueError(f"edge must be 'rising', 'falling', or 'both', got {edge!r}")

    ep = signal_tsd.time_support
    event_times: List[np.ndarray] = []

    for start, end in ep.values:
        chunk = signal_tsd.get(start, end)
        if len(chunk) < 2:
            continue
        vals = np.asarray(chunk.values, dtype=np.float64)
        t = np.asarray(chunk.t, dtype=np.float64)
        high = vals >= float(threshold)
        if edge == "rising":
            idx = np.flatnonzero((~high[:-1]) & high[1:]) + 1
        elif edge == "falling":
            idx = np.flatnonzero(high[:-1] & (~high[1:])) + 1
        else:
            idx = np.flatnonzero(high[:-1] != high[1:]) + 1
        if idx.size > 0:
            event_times.append(t[idx])

    if not event_times:
        return nap.Ts(t=np.empty(0, dtype=np.float64), time_support=ep)

    t_all = np.concatenate(event_times)
    if min_interval_s > 0 and t_all.size > 1:
        kept = [t_all[0]]
        for t_ev in t_all[1:]:
            if t_ev - kept[-1] >= min_interval_s:
                kept.append(t_ev)
        t_all = np.asarray(kept, dtype=np.float64)

    return nap.Ts(t=t_all, time_support=ep)


def extract_ttl_intervals(
    signal_tsd: nap.Tsd,
    threshold: float = 2.5,
    active_high: bool = True,
    min_duration_s: float = 0.0,
) -> nap.IntervalSet:
    """Extract TTL high (or low) pulse epochs as a ``pynapple.IntervalSet``."""
    ep = signal_tsd.time_support
    starts: List[float] = []
    ends: List[float] = []

    for ep_start, ep_end in ep.values:
        chunk = signal_tsd.get(ep_start, ep_end)
        if len(chunk) == 0:
            continue
        vals = np.asarray(chunk.values, dtype=np.float64)
        t = np.asarray(chunk.t, dtype=np.float64)
        active = (vals >= float(threshold)) if active_high else (vals < float(threshold))
        padded = np.concatenate(([False], active, [False]))
        diff = np.diff(padded.astype(np.int8))
        s_idx = np.flatnonzero(diff == 1)
        e_idx = np.flatnonzero(diff == -1) - 1
        for si, ei in zip(s_idx, e_idx):
            s_t, e_t = float(t[si]), float(t[ei])
            if e_t - s_t >= min_duration_s:
                starts.append(s_t)
                ends.append(e_t)

    if not starts:
        return nap.IntervalSet(start=[], end=[])
    return nap.IntervalSet(start=starts, end=ends)


def _get_fpga_sync_times(datafile, sync_source: str) -> np.ndarray:
    """Extract hardware reference sync timestamps (seconds) from a SLAP2 datafile."""
    if sync_source == "startOfAcq":
        intervals = datafile.getAcquisitionIntervals()
        return intervals[:, 0] if intervals.size > 0 else np.empty(0, dtype=np.float64)
    if sync_source == "dmdSyncPin":
        ts_2d, flags = datafile.getLineTimestamps(return_flags=True)
        ts = ts_2d.ravel(order="F")
        pin = (flags["rawFlags"].ravel(order="F") & FLAG_DMD_SYNC_PIN) != 0
        if pin.size < 2:
            return np.empty(0, dtype=np.float64)
        rises = np.flatnonzero((~pin[:-1]) & pin[1:]) + 1
        if pin[0]:
            rises = np.concatenate(([0], rises))
        return ts[rises]
    raise ValueError(
        f"sync_source must be 'startOfAcq' or 'dmdSyncPin', got {sync_source!r}"
    )


def _apply_clock_sync(
    t_daq: np.ndarray,
    daq_edges: np.ndarray,
    fpga_edges: np.ndarray,
) -> np.ndarray:
    """Map DAQ timestamps onto the SLAP2 FPGA clock using matched sync edges."""
    n = min(daq_edges.size, fpga_edges.size)
    if n == 0:
        raise ValueError("No sync pulses found to align Data Recorder with SLAP2 FPGA clock")
    d = daq_edges[:n]
    f = fpga_edges[:n]
    if n == 1:
        return t_daq + (f[0] - d[0])
    # Linear fit t_fpga = slope * t_daq + intercept corrects both offset and clock drift
    slope, intercept = np.polyfit(d, f, 1)
    return slope * t_daq + intercept


def load_datarecorder(
    paths: Union[str, os.PathLike, DataRecorderFile, Sequence[Union[str, os.PathLike, DataRecorderFile]]],
    datafile=None,
    channels: Optional[Sequence[str]] = None,
    sync_channel: Optional[str] = None,
    sync_threshold: float = 2.5,
    sync_source: str = "startOfAcq",
    discover_siblings: bool = False,
    trial_starts: Optional[Sequence[float]] = None,
) -> nap.TsdFrame:
    """Load one or more SLAP2 Data Recorder ``.h5`` files as a ``pynapple.TsdFrame``.

    Supports three flexible timing modes:
    1. **Standalone (``datafile=None``):** Uniform DAQ timestamps starting at ``t=0``
       (or at ``trial_starts[k]`` if supplied).
    2. **Trial-aligned (``datafile`` provided, ``sync_channel=None``):** Pairs each
       ``.h5`` file with the corresponding acquisition epoch from
       ``get_recording_intervals(datafile)`` so multi-trial ``autoStart`` recordings
       share the SLAP2 hardware timebase and inter-trial gaps.
    3. **Hardware-sync aligned (``datafile`` + ``sync_channel`` provided):** Fits
       rising edges of ``sync_channel`` against SLAP2 ``startOfAcq`` or
       ``dmdSyncPin`` line-header timestamps to remove software-trigger jitter and
       DAQ-vs-FPGA clock drift.

    Parameters
    ----------
    paths : path, DataRecorderFile, or sequence thereof
        Single ``.h5`` file or ordered list of per-trial ``.h5`` files.
    datafile : DataFile or MultiDataFiles, optional
        SLAP2 recording to align timestamps against.
    channels : sequence of str or None, optional
        Subset of channel names to load. Defaults to all channels.
    sync_channel : str or None, optional
        Name of a Data Recorder channel carrying SLAP2 sync/trigger pulses.
    sync_threshold : float, optional
        Threshold for detecting rising sync edges (default 2.5).
    sync_source : {"startOfAcq", "dmdSyncPin"}, optional
        SLAP2 hardware flag source to align ``sync_channel`` edges against.
    discover_siblings : bool, optional
        If True and a single path is passed, auto-discover sibling
        ``<stem>_<NNNNN>.h5`` files.
    trial_starts : sequence of float or None, optional
        Explicit start times (seconds) for each file when ``datafile`` is None.

    Returns
    -------
    nap.TsdFrame
        Synchronized multi-channel auxiliary trace with ``units`` and
        ``conversion_multiplier`` metadata attached.
    """
    if isinstance(paths, (str, os.PathLike)):
        if discover_siblings:
            discovered = discover_recorder_files(paths)
            file_list = [DataRecorderFile(p) for p in discovered]
        else:
            file_list = [DataRecorderFile(paths)]
    elif isinstance(paths, DataRecorderFile):
        file_list = [paths]
    else:
        file_list = [
            p if isinstance(p, DataRecorderFile) else DataRecorderFile(p)
            for p in paths
        ]

    if not file_list:
        raise FileNotFoundError("No Data Recorder .h5 files found")

    # Determine trial start offsets
    if trial_starts is not None:
        starts_s = [float(s) for s in trial_starts]
        if len(starts_s) != len(file_list):
            raise ValueError("trial_starts length must match number of Data Recorder files")
    elif datafile is not None and sync_channel is None:
        ep = get_recording_intervals(datafile)
        if len(ep) == 0:
            starts_s = [0.0] * len(file_list)
        elif len(file_list) == 1:
            starts_s = [float(ep.start[0])]
        else:
            if len(ep) < len(file_list):
                raise ValueError(
                    f"Found {len(file_list)} Data Recorder files but only {len(ep)} "
                    "SLAP2 acquisition epochs"
                )
            starts_s = [float(ep.start[k]) for k in range(len(file_list))]
    else:
        # Standalone or hardware-sync continuous mode
        starts_s = []
        cursor = 0.0
        for rec in file_list:
            starts_s.append(cursor)
            cursor += rec.duration_s if np.isfinite(rec.duration_s) else 0.0

    ref_rec = file_list[0]
    ch_names = list(ref_rec.channel_names) if channels is None else list(channels)

    t_parts: List[np.ndarray] = []
    d_parts: List[np.ndarray] = []
    ep_starts: List[float] = []
    ep_ends: List[float] = []

    # Load sync channel too if requested for hardware alignment
    need_extra_sync = sync_channel is not None and sync_channel not in ch_names
    sync_parts: List[np.ndarray] = []

    for rec, t0 in zip(file_list, starts_s):
        _, data = rec.read_all(channels=ch_names)
        t = rec.timestamps(t0=t0, start=0, stop=data.shape[0])
        if t.size == 0:
            continue
        t_parts.append(t)
        d_parts.append(data)
        ep_starts.append(float(t[0]))
        ep_ends.append(float(t[-1]))
        if need_extra_sync:
            sync_parts.append(rec.read_channel(sync_channel, start=0, stop=data.shape[0]))

    if not t_parts:
        return nap.TsdFrame(
            t=np.empty(0, dtype=np.float64),
            d=np.empty((0, len(ch_names)), dtype=np.float64),
            columns=ch_names,
        )

    t_all = np.concatenate(t_parts)
    d_all = np.vstack(d_parts)
    support = nap.IntervalSet(start=ep_starts, end=ep_ends)

    if sync_channel is not None:
        if datafile is None:
            raise ValueError("datafile must be provided when sync_channel is specified")
        if need_extra_sync:
            sync_vals = np.concatenate(sync_parts)
        else:
            sync_vals = d_all[:, ch_names.index(sync_channel)]
        sync_tsd = nap.Tsd(t=t_all, d=sync_vals, time_support=support)
        daq_edges = np.asarray(
            extract_ttl_events(sync_tsd, threshold=sync_threshold, edge="rising").t,
            dtype=np.float64,
        )
        fpga_edges = _get_fpga_sync_times(datafile, sync_source=sync_source)
        t_all = _apply_clock_sync(t_all, daq_edges, fpga_edges)
        ep_starts_synced = _apply_clock_sync(np.asarray(ep_starts), daq_edges, fpga_edges)
        ep_ends_synced = _apply_clock_sync(np.asarray(ep_ends), daq_edges, fpga_edges)
        support = nap.IntervalSet(start=ep_starts_synced, end=ep_ends_synced)

    metadata = {
        "units": [ref_rec.units.get(ch, "") for ch in ch_names],
        "conversion_multiplier": [
            ref_rec.conversion_multipliers.get(ch, 1.0) for ch in ch_names
        ],
    }
    return nap.TsdFrame(
        t=t_all,
        d=d_all,
        time_support=support,
        columns=ch_names,
        metadata=metadata,
    )
