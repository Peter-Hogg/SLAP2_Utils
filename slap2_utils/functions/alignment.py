"""Multi-rate ROI time alignment and event binning powered by pynapple."""

from __future__ import annotations

from typing import Dict, Mapping, Optional, Sequence, Tuple, Union

import numpy as np
import pynapple as nap

from ..utils import roi_utils
from ..utils.trace import Trace


def set_pynapple_backend(backend: str = "jax", suppress_conversion_warnings: bool = True) -> str:
    """Configure pynapple's compute backend (``"jax"`` for GPU via pynajax, or ``"numba"``).

    Parameters
    ----------
    backend : {"jax", "numba"}, optional
        Backend passed to ``pynapple.nap_config.set_backend`` (default ``"jax"``).
    suppress_conversion_warnings : bool, optional
        Suppress pynapple/pynajax numpy-to-jax conversion warnings (default True).

    Returns
    -------
    str
        Active backend name.
    """
    nap.nap_config.suppress_conversion_warnings = suppress_conversion_warnings
    nap.nap_config.set_backend(backend)
    return nap.nap_config.backend


def get_recording_intervals(datafile, referenceTimestamp=None) -> nap.IntervalSet:
    """Build a ``pynapple.IntervalSet`` of valid acquisition epochs from hardware flags.

    Parameters
    ----------
    datafile : DataFile or MultiDataFiles
        Loaded SLAP2 data file object providing ``getAcquisitionIntervals()``.
    referenceTimestamp : int or None, optional
        FPGA reference tick for t = 0. Defaults to the datafile's reference tick.

    Returns
    -------
    nap.IntervalSet
        Valid acquisition intervals in seconds.
    """
    intervals = datafile.getAcquisitionIntervals(referenceTimestamp=referenceTimestamp)
    if intervals.size == 0:
        return nap.IntervalSet(start=[], end=[])
    return nap.IntervalSet(start=intervals[:, 0], end=intervals[:, 1])


def _resolve_roi_z_idx(datafile, roi) -> int:
    """Resolve the 1-based Z-plane index for a ``slapROI``."""
    fast_zs = getattr(datafile, "fastZs", None)
    if fast_zs is None or len(fast_zs) == 0:
        return 1

    ac = getattr(getattr(datafile, "metaData", None), "AcquisitionContainer", None)
    new_format = bool(getattr(ac, "newFormat", False))
    roi_z = float(roi.z)

    if not new_format:
        fast_zs_arr = np.asarray(fast_zs, dtype=np.float64)
        # Legacy format prepends sentinel -10203 at index 0 so index == 1-based zIdx.
        if fast_zs_arr.size > 1:
            matches = np.flatnonzero(np.isclose(fast_zs_arr[1:], roi_z, atol=1e-6))
            if matches.size > 0:
                return int(matches[0]) + 1
        matches = np.flatnonzero(np.isclose(fast_zs_arr, roi_z, atol=1e-6))
        if matches.size > 0:
            return int(matches[0])
        return 1

    # New format: fastZs holds active 1-based z plane indices (typically [1, ...])
    fast_zs_arr = np.asarray(fast_zs)
    if fast_zs_arr.size == 1:
        return int(fast_zs_arr[0])

    # Check if roi.z directly matches a value in fastZs
    matches = np.flatnonzero(np.isclose(fast_zs_arr.astype(np.float64), roi_z, atol=1e-6))
    if matches.size > 0:
        return int(fast_zs_arr[matches[0]])

    # Otherwise check if zTrajectory maps physical z to plane index
    acq_plan = getattr(ac, "AcquisitionPlan", {}) or {}
    z_traj = acq_plan.get("zTrajectory", None)
    if z_traj is not None:
        z_traj_arr = np.asarray(z_traj, dtype=np.float64).ravel()
        unique_z = np.unique(z_traj_arr)
        z_matches = np.flatnonzero(np.isclose(unique_z, roi_z, atol=1e-3))
        if z_matches.size > 0 and z_matches[0] < fast_zs_arr.size:
            return int(fast_zs_arr[z_matches[0]])

    return int(fast_zs_arr[0])


def _estimate_effective_rate(tsd: nap.Tsd) -> float:
    """Return effective native sampling rate (Hz) over valid ``time_support`` epochs."""
    if len(tsd) < 2:
        return float("nan")
    tot_len = float(tsd.time_support.tot_length("s"))
    if tot_len <= 0:
        return float("nan")
    return float(tsd.rate)


def _format_metadata_columns(
    keys: Sequence,
    metadata: Optional[Mapping],
) -> Optional[Dict[str, list]]:
    """Convert per-ROI metadata dict ``{key: {field: val}}`` to column dict for TsdFrame."""
    if not metadata:
        return None
    sample_fields = []
    seen = set()
    for k in keys:
        entry = metadata.get(k)
        if isinstance(entry, Mapping):
            for field in entry:
                if field not in seen:
                    seen.add(field)
                    sample_fields.append(field)
    if not sample_fields:
        return None
    return {
        field: [metadata.get(k, {}).get(field, None) for k in keys]
        for field in sample_fields
    }


def extract_roi_tsds(
    datafile,
    chIdx: int = 1,
    roi_indices: Optional[Sequence[int]] = None,
    group_by_rate: bool = False,
    aggregation: str = "weighted_sum",
    time_support: Optional[nap.IntervalSet] = None,
    line_timestamps: Optional[np.ndarray] = None,
) -> Tuple[Union[Dict[int, nap.Tsd], Dict[Union[float, Tuple[float, int]], nap.TsdFrame]], nap.IntervalSet, Dict[int, dict]]:
    """Extract native-rate ``pynapple.Tsd`` traces for ROIs in a SLAP2 recording.

    Each ROI's mask is routed to ``rasterPixels`` or ``integrationPixels``
    according to ``roi.imageMode``, and its Z-plane index is resolved from
    ``roi.z`` and ``datafile.fastZs``.

    Parameters
    ----------
    datafile : DataFile or MultiDataFiles
        Loaded SLAP2 data file object.
    chIdx : int, optional
        1-based channel index (default is 1).
    roi_indices : sequence of int or None, optional
        0-based ROI indices to extract. Defaults to all ROIs in metadata.
    group_by_rate : bool, optional
        If False (default), return ``dict[int, nap.Tsd]`` keyed by ROI index.
        If True, group ROIs sharing identical native timestamp grids into
        ``nap.TsdFrame`` objects (with per-ROI metadata attached).
    aggregation : {"weighted_sum", "weighted_mean"}, optional
        Superpixel spatial aggregation mode passed to ``Trace.extract_native()``.
    time_support : nap.IntervalSet or None, optional
        Recording intervals. If None, computed via ``get_recording_intervals(datafile)``.
    line_timestamps : np.ndarray or None, optional
        Precomputed line timestamps of shape ``(linesPerCycle, numCycles)``.
        If None, computed once via ``datafile.getLineTimestamps()``.

    Returns
    -------
    traces : dict
        ``dict[int, nap.Tsd]`` when ``group_by_rate=False``, or a dict of
        ``nap.TsdFrame`` objects keyed by rounded effective rate (Hz) (or
        ``(rate, sub_idx)`` if multiple distinct phase grids share the same rate)
        when ``group_by_rate=True``.
    time_support : nap.IntervalSet
        Recording acquisition intervals.
    roi_metadata : dict[int, dict]
        Per-ROI metadata including ``roi_idx``, ``target_rate``,
        ``effective_rate``, ``image_mode``, ``z``, ``z_idx``, and ``roi_type``.
    """
    rois = datafile.metaData.AcquisitionContainer.ROIs
    if roi_indices is None:
        roi_indices = list(range(len(rois)))
    else:
        roi_indices = [int(i) for i in roi_indices]

    if line_timestamps is None:
        line_timestamps = datafile.getLineTimestamps()
    if time_support is None:
        time_support = get_recording_intervals(datafile)

    roi_tsds: Dict[int, nap.Tsd] = {}
    roi_metadata: Dict[int, dict] = {}

    for roi_idx in roi_indices:
        roi = rois[roi_idx]
        z_idx = _resolve_roi_z_idx(datafile, roi)
        mask = roi_utils.roiBoolean(datafile, roi_idx)

        image_mode = str(getattr(roi, "imageMode", "Integrate"))
        if image_mode.lower() == "raster":
            raster_pixels = mask
            integration_pixels = None
        else:
            raster_pixels = None
            integration_pixels = mask

        h_trace = Trace(datafile, zIdx=z_idx, chIdx=chIdx)
        timestamps_s, values = h_trace.extract_native_from_masks(
            rasterPixels=raster_pixels,
            integrationPixels=integration_pixels,
            line_timestamps=line_timestamps,
            aggregation=aggregation,
        )
        if timestamps_s.size == 0:
            # Fallback if ROI metadata imageMode doesn't match the scan plan (e.g. full-FOV raster)
            timestamps_s, values = h_trace.extract_native_from_masks(
                rasterPixels=mask,
                integrationPixels=mask,
                line_timestamps=line_timestamps,
                aggregation=aggregation,
            )

        tsd = nap.Tsd(t=timestamps_s, d=values, time_support=time_support)
        effective_rate = _estimate_effective_rate(tsd)

        roi_tsds[roi_idx] = tsd
        roi_metadata[roi_idx] = {
            "roi_idx": roi_idx,
            "target_rate": float(getattr(roi, "targetRate", np.nan)),
            "effective_rate": effective_rate,
            "image_mode": image_mode,
            "z": float(getattr(roi, "z", np.nan)),
            "z_idx": int(z_idx),
            "roi_type": str(getattr(roi, "roiType", "")),
        }

    if not group_by_rate:
        return roi_tsds, time_support, roi_metadata

    # Group ROIs that share identical native timestamp grids (zero silent resampling)
    groups: list[tuple[np.ndarray, list[int]]] = []
    for roi_idx, tsd in roi_tsds.items():
        t_arr = tsd.t
        placed = False
        for ref_t, member_idxs in groups:
            if ref_t.shape == t_arr.shape and (
                ref_t.size == 0 or np.allclose(ref_t, t_arr, rtol=0.0, atol=1e-9)
            ):
                member_idxs.append(roi_idx)
                placed = True
                break
        if not placed:
            groups.append((t_arr, [roi_idx]))

    rate_groups: Dict[Union[float, Tuple[float, int]], nap.TsdFrame] = {}
    rate_counts: Dict[float, int] = {}
    for ref_t, member_idxs in groups:
        eff_rate = roi_metadata[member_idxs[0]]["effective_rate"]
        rate_key_base = round(eff_rate, 2) if np.isfinite(eff_rate) else 0.0
        rate_counts[rate_key_base] = rate_counts.get(rate_key_base, 0) + 1

    seen_rate_counts: Dict[float, int] = {}
    for ref_t, member_idxs in groups:
        eff_rate = roi_metadata[member_idxs[0]]["effective_rate"]
        rate_key_base = round(eff_rate, 2) if np.isfinite(eff_rate) else 0.0
        if rate_counts[rate_key_base] == 1:
            key: Union[float, Tuple[float, int]] = rate_key_base
        else:
            sub_idx = seen_rate_counts.get(rate_key_base, 0)
            seen_rate_counts[rate_key_base] = sub_idx + 1
            key = (rate_key_base, sub_idx)

        data_2d = np.column_stack([roi_tsds[i].values for i in member_idxs])
        meta_cols = _format_metadata_columns(member_idxs, roi_metadata)
        rate_groups[key] = nap.TsdFrame(
            t=ref_t,
            d=data_2d,
            time_support=time_support,
            columns=member_idxs,
            metadata=meta_cols,
        )

    return rate_groups, time_support, roi_metadata


def _build_uniform_target_ts(ep: nap.IntervalSet, target_rate: float) -> nap.Ts:
    """Create a uniform ``nap.Ts`` grid at ``target_rate`` Hz inside each epoch of ``ep``."""
    dt = 1.0 / float(target_rate)
    chunks = []
    for start, end in ep.values:
        if end < start:
            continue
        n_steps = int(np.floor((end - start) / dt)) + 1
        t_chunk = start + np.arange(n_steps, dtype=np.float64) * dt
        t_chunk = t_chunk[t_chunk <= end + 1e-12]
        if t_chunk.size > 0:
            chunks.append(t_chunk)
    t_all = np.concatenate(chunks) if chunks else np.empty(0, dtype=np.float64)
    return nap.Ts(t=t_all, time_support=ep)


def _group_tsds_by_timestamps(
    keys: Sequence,
    tsds: Sequence[nap.Tsd],
    ep: nap.IntervalSet,
) -> list[tuple[list[int], nap.TsdFrame]]:
    """Group ``Tsd``s sharing identical timestamp arrays into 2-D ``TsdFrame`` batches.

    Returns a list of ``(original_positions, batch_tsdframe)`` tuples so batched
    2-D matrix operations (especially GPU-accelerated via ``pynajax``) execute
    once per unique timestamp grid rather than once per ROI.
    """
    # Bucket by (length, first_t, last_t) for O(1) average lookup before exact allclose check
    buckets: Dict[Tuple[int, float, float], list[Tuple[np.ndarray, list[int]]]] = {}
    for pos, tsd in enumerate(tsds):
        t_arr = np.asarray(tsd.t, dtype=np.float64)
        sig = (
            t_arr.size,
            round(float(t_arr[0]), 9) if t_arr.size else 0.0,
            round(float(t_arr[-1]), 9) if t_arr.size else 0.0,
        )
        candidates = buckets.setdefault(sig, [])
        placed = False
        for ref_t, positions in candidates:
            if ref_t.size == 0 or np.allclose(ref_t, t_arr, rtol=0.0, atol=1e-9):
                positions.append(pos)
                placed = True
                break
        if not placed:
            candidates.append((t_arr, [pos]))

    batches: list[tuple[list[int], nap.TsdFrame]] = []
    for candidates in buckets.values():
        for ref_t, positions in candidates:
            data_2d = np.column_stack([np.asarray(tsds[p].values) for p in positions])
            batch_cols = [keys[p] for p in positions]
            batch_frame = nap.TsdFrame(
                t=ref_t,
                d=data_2d,
                time_support=ep,
                columns=batch_cols,
            )
            batches.append((positions, batch_frame))
    return batches


def align_traces(
    roi_tsds: Union[
        Mapping[Union[int, str, float, Tuple[float, int]], Union[nap.Tsd, nap.TsdFrame]],
        Sequence[nap.Tsd],
    ],
    target_rate: Optional[float] = None,
    method: str = "bin_average",
    time_support: Optional[nap.IntervalSet] = None,
    target_timestamps: Optional[Union[np.ndarray, nap.Ts, nap.Tsd, nap.TsdFrame]] = None,
    metadata: Optional[Mapping] = None,
    backend: Optional[str] = None,
) -> nap.TsdFrame:
    """Align multi-rate ROI traces onto a common ``nap.TsdFrame`` timebase.

    ROIs sharing identical native timestamp grids are batched into 2-D
    ``TsdFrame`` matrices so ``bin_average`` / ``interpolate`` run as vectorized
    matrix operations (GPU-accelerated when ``backend="jax"`` / ``pynajax`` is
    active).

    Parameters
    ----------
    roi_tsds : Mapping or sequence of nap.Tsd or Mapping of rate-grouped nap.TsdFrame
        Native-rate ROI traces (either ``dict[roi_id, nap.Tsd]``, a sequence of
        ``nap.Tsd``, or the rate-grouped ``dict[rate, nap.TsdFrame]`` returned
        by ``extract_roi_tsds(..., group_by_rate=True)``).
    target_rate : float or None, optional
        Target sampling rate in Hz. If ``None`` (and ``target_timestamps`` is
        ``None``), defaults to the minimum native sampling rate across all ROIs.
    method : {"bin_average", "interpolate"}, optional
        Alignment method (default is ``"bin_average"``).
    time_support : nap.IntervalSet or None, optional
        Common valid intervals. If ``None``, uses the intersection of input
        ``time_support``s.
    target_timestamps : array_like, nap.Ts, nap.Tsd, or nap.TsdFrame, optional
        Explicit target timestamp grid (only used with ``method="interpolate"``).
    metadata : Mapping or None, optional
        Optional per-ROI metadata dict (e.g. returned by ``extract_roi_tsds``)
        to attach to the output ``TsdFrame``.
    backend : {"jax", "numba", None}, optional
        Optional pynapple backend to activate before running alignment.

    Returns
    -------
    nap.TsdFrame
        Aligned ``(n_times, n_rois)`` time series with shared ``time_support``.
    """
    if method not in ("bin_average", "interpolate"):
        raise ValueError(f"method must be 'bin_average' or 'interpolate', got {method!r}")

    if backend is not None:
        set_pynapple_backend(backend)

    # Normalize inputs into either pre-grouped TsdFrames or flat (keys, tsds)
    pre_grouped_frames: Optional[list[nap.TsdFrame]] = None
    if isinstance(roi_tsds, Mapping):
        values_list = list(roi_tsds.values())
        if values_list and all(isinstance(v, nap.TsdFrame) for v in values_list):
            pre_grouped_frames = values_list
            keys = []
            for frame in pre_grouped_frames:
                keys.extend(list(frame.columns))
            tsds: list[nap.Tsd] = []
        else:
            keys = list(roi_tsds.keys())
            tsds = [roi_tsds[k] for k in keys]
    else:
        tsds = list(roi_tsds)
        keys = list(range(len(tsds)))

    if pre_grouped_frames is None and not tsds:
        return nap.TsdFrame(t=np.empty(0, dtype=np.float64), d=np.empty((0, 0), dtype=np.float64))
    if pre_grouped_frames is not None and not keys:
        return nap.TsdFrame(t=np.empty(0, dtype=np.float64), d=np.empty((0, 0), dtype=np.float64))

    if time_support is None:
        objs = pre_grouped_frames if pre_grouped_frames is not None else tsds
        ep = objs[0].time_support
        for obj in objs[1:]:
            ep = ep.intersect(obj.time_support)
    else:
        ep = time_support

    if pre_grouped_frames is not None:
        batches: list[tuple[list[int], nap.TsdFrame]] = []
        offset = 0
        for frame in pre_grouped_frames:
            n_cols = frame.shape[1]
            batches.append((list(range(offset, offset + n_cols)), frame))
            offset += n_cols
    else:
        batches = _group_tsds_by_timestamps(keys, tsds, ep)

    def _infer_min_rate() -> float:
        rates = []
        for _, batch in batches:
            if len(batch) >= 2:
                tot_len = float(batch.time_support.tot_length("s"))
                if tot_len > 0:
                    r = float(batch.rate)
                    if np.isfinite(r) and r > 0:
                        rates.append(r)
        if not rates:
            raise ValueError("Could not infer target_rate from input traces")
        return min(rates)

    if method == "bin_average":
        if target_timestamps is not None:
            raise ValueError("target_timestamps is only supported with method='interpolate'")
        if target_rate is None:
            target_rate = _infer_min_rate()
        if target_rate <= 0:
            raise ValueError(f"target_rate must be positive, got {target_rate}")

        bin_size = 1.0 / float(target_rate)
        aligned_batches = [
            (positions, batch.bin_average(bin_size=bin_size, ep=ep))
            for positions, batch in batches
        ]
    else:
        if target_timestamps is not None:
            if isinstance(target_timestamps, (nap.Ts, nap.Tsd, nap.TsdFrame)):
                target_ts = target_timestamps
                if time_support is None:
                    ep = ep.intersect(target_ts.time_support)
            else:
                target_ts = nap.Ts(
                    t=np.asarray(target_timestamps, dtype=np.float64),
                    time_support=ep,
                )
        else:
            if target_rate is None:
                target_rate = _infer_min_rate()
            if target_rate <= 0:
                raise ValueError(f"target_rate must be positive, got {target_rate}")
            target_ts = _build_uniform_target_ts(ep, target_rate)

        aligned_batches = [
            (positions, batch.interpolate(target_ts, ep=ep))
            for positions, batch in batches
        ]

    grid_t = np.asarray(aligned_batches[0][1].t, dtype=np.float64)
    grid_ep = aligned_batches[0][1].time_support
    out_data = np.empty((grid_t.size, len(keys)), dtype=np.float64)
    for positions, aligned_batch in aligned_batches:
        arr = np.asarray(aligned_batch.values, dtype=np.float64)
        if arr.ndim == 1:
            arr = arr[:, None]
        out_data[:, positions] = arr

    meta_cols = _format_metadata_columns(keys, metadata)
    return nap.TsdFrame(
        t=grid_t,
        d=out_data,
        time_support=grid_ep,
        columns=keys,
        metadata=meta_cols,
    )


def align_events(
    events_tsgroup: nap.TsGroup,
    target_grid: Optional[Union[nap.Tsd, nap.TsdFrame]] = None,
    bin_size: Optional[float] = None,
    ep: Optional[nap.IntervalSet] = None,
) -> nap.TsdFrame:
    """Bin a ``pynapple.TsGroup`` of native-rate events onto a common grid.

    Parameters
    ----------
    events_tsgroup : nap.TsGroup
        Per-ROI event timestamps detected on native-rate traces.
    target_grid : nap.Tsd or nap.TsdFrame, optional
        Aligned trace grid (e.g. returned by ``align_traces()``) from which
        ``bin_size`` and ``ep`` are inferred if not explicitly supplied.
    bin_size : float or None, optional
        Bin width in seconds. If ``None``, inferred from ``target_grid.time_diff()``.
    ep : nap.IntervalSet or None, optional
        Epochs over which to bin events. Defaults to ``target_grid.time_support``
        when ``target_grid`` is provided, otherwise ``events_tsgroup.time_support``.

    Returns
    -------
    nap.TsdFrame
        Binned event counts ``(n_bins, n_rois)`` matching the common grid.
    """
    if target_grid is not None:
        if ep is None:
            ep = target_grid.time_support
        if bin_size is None:
            dt = target_grid.time_diff()
            pos_dt = dt.values[dt.values > 0]
            if pos_dt.size == 0:
                raise ValueError("Could not infer bin_size from target_grid")
            bin_size = float(np.median(pos_dt))

    if bin_size is None:
        raise ValueError("Either target_grid or bin_size must be provided")
    if bin_size <= 0:
        raise ValueError(f"bin_size must be positive, got {bin_size}")

    return events_tsgroup.count(bin_size=bin_size, ep=ep)
