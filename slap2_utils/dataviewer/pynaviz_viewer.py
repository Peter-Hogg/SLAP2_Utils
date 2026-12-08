"""GPU-accelerated interactive trace visualization via pynaviz (pygfx + Qt)."""

from __future__ import annotations

from typing import Dict, Optional, Sequence, Union

import numpy as np
import pynapple as nap

from ..functions.alignment import (
    align_events,
    align_traces,
    extract_roi_tsds,
    set_pynapple_backend,
)
from ..utils import roi_utils


def _normalize_trace_matrix(values: np.ndarray, mode: str) -> np.ndarray:
    """Normalize a 2-D ``(n_times, n_rois)`` trace matrix for pseudo-intensity display."""
    arr = np.asarray(values, dtype=np.float32)
    if arr.size == 0 or mode == "none":
        return np.nan_to_num(arr, nan=0.0)

    if mode == "minmax":
        vmin = np.nanpercentile(arr, 1, axis=0, keepdims=True)
        vmax = np.nanpercentile(arr, 99, axis=0, keepdims=True)
        span = np.where((vmax - vmin) > 0, vmax - vmin, 1.0)
        norm = np.clip((arr - vmin) / span, 0.0, 1.0)
        # Keep inactive ROIs faintly visible (0.15) against black (0.0) background
        return np.nan_to_num(0.15 + 0.85 * norm, nan=0.15).astype(np.float32)

    if mode == "dff":
        f0 = np.nanpercentile(arr, 20, axis=0, keepdims=True)
        denom = np.where(np.abs(f0) > 1e-6, np.abs(f0), 1.0)
        dff = (arr - f0) / denom
        return np.nan_to_num(dff, nan=0.0).astype(np.float32)

    if mode == "zscore":
        mu = np.nanmean(arr, axis=0, keepdims=True)
        sd = np.nanstd(arr, axis=0, keepdims=True)
        sd = np.where(sd > 1e-6, sd, 1.0)
        return np.nan_to_num((arr - mu) / sd, nan=0.0).astype(np.float32)

    raise ValueError(
        f"normalize must be 'minmax', 'dff', 'zscore', or 'none', got {mode!r}"
    )


def _downsample_mask_max(mask: np.ndarray, factor: int) -> np.ndarray:
    """Block-max downsample a 2-D boolean mask so thin ROI shapes remain visible."""
    if factor <= 1:
        return mask
    h, w = mask.shape
    h_trim = (h // factor) * factor
    w_trim = (w // factor) * factor
    return (
        mask[:h_trim, :w_trim]
        .reshape(h_trim // factor, factor, w_trim // factor, factor)
        .any(axis=(1, 3))
    )


def build_roi_activity_tensor(
    datafile,
    aligned_traces: nap.TsdFrame,
    roi_metadata: Optional[Dict[int, dict]] = None,
    normalize: str = "minmax",
    downsample_spatial: Optional[int] = None,
    max_memory_mb: float = 512.0,
    z_idx: Optional[int] = None,
    ref_image: Optional[np.ndarray] = None,
) -> nap.TsdTensor:
    """Build a 3-D ``(n_times, H, W)`` ``nap.TsdTensor`` of pseudo-colored ROI shapes.

    Each ROI's spatial footprint is painted with its aligned fluorescence
    intensity at every timestamp so ``pynaviz.scope()`` can play/scrub the
    2-D ROI activity movie synchronized with ``aligned_traces``.

    Parameters
    ----------
    datafile : DataFile or MultiDataFiles
        SLAP2 recording providing ROI shapes and DMD dimensions.
    aligned_traces : nap.TsdFrame
        Aligned ``(n_times, n_rois)`` traces whose column labels are 0-based ROI indices.
    roi_metadata : dict or None, optional
        Optional per-ROI metadata dict from ``extract_roi_tsds()`` (used for ``z_idx`` filtering).
    normalize : {"minmax", "dff", "zscore", "none"}, optional
        Per-ROI intensity normalization for pseudo-coloring (default ``"minmax"``,
        mapping each ROI to ``[0.15, 1.0]`` so ROI shapes stay visible at baseline).
    downsample_spatial : int or None, optional
        Integer spatial downsampling factor. If ``None``, automatically chooses
        the smallest factor in ``{1, 2, 4, 8}`` keeping the float32 movie under
        ``max_memory_mb``.
    max_memory_mb : float, optional
        Soft memory cap (MB) when auto-selecting ``downsample_spatial`` (default 512).
    z_idx : int or None, optional
        If provided, only render ROIs belonging to this 1-based Z-plane.
    ref_image : np.ndarray or None, optional
        Optional 2-D anatomical reference image blended softly into the background.

    Returns
    -------
    nap.TsdTensor
        3-D movie ``(n_times, H_ds, W_ds)`` with the exact same timestamps and
        ``time_support`` as ``aligned_traces``.
    """
    h = int(datafile.header["dmdPixelsPerColumn"])
    w = int(datafile.header["dmdPixelsPerRow"])
    t_arr = np.asarray(aligned_traces.t, dtype=np.float64)
    n_times = t_arr.size

    if downsample_spatial is None:
        factor = 1
        for cand in (1, 2, 4, 8):
            est_mb = (n_times * (h // cand) * (w // cand) * 4) / (1024.0 * 1024.0)
            factor = cand
            if est_mb <= max_memory_mb:
                break
    else:
        factor = max(1, int(downsample_spatial))

    h_ds = h // factor
    w_ds = w // factor

    norm_vals = _normalize_trace_matrix(aligned_traces.values, mode=normalize)
    movie_flat = np.zeros((n_times, h_ds * w_ds), dtype=np.float32)

    if ref_image is not None:
        bg = np.asarray(ref_image, dtype=np.float32)
        if bg.ndim == 3:
            bg = np.mean(bg, axis=0)
        if bg.shape == (h, w) and factor > 1:
            bg = bg[: h_ds * factor, : w_ds * factor].reshape(
                h_ds, factor, w_ds, factor
            ).mean(axis=(1, 3))
        if bg.shape == (h_ds, w_ds):
            bg_min, bg_max = float(np.nanmin(bg)), float(np.nanmax(bg))
            if bg_max > bg_min:
                bg = 0.12 * np.clip((bg - bg_min) / (bg_max - bg_min), 0.0, 1.0)
            movie_flat[:] = np.nan_to_num(bg, nan=0.0).ravel()[None, :]

    cols = list(aligned_traces.columns)
    for col_pos, roi_idx in enumerate(cols):
        if not isinstance(roi_idx, (int, np.integer)):
            continue
        if z_idx is not None and roi_metadata is not None:
            meta_z = roi_metadata.get(int(roi_idx), {}).get("z_idx")
            if meta_z is not None and int(meta_z) != int(z_idx):
                continue

        mask = roi_utils.roiBoolean(datafile, int(roi_idx))
        mask_ds = _downsample_mask_max(mask, factor)
        pix_idxs = np.flatnonzero(mask_ds.ravel())
        if pix_idxs.size == 0:
            continue
        movie_flat[:, pix_idxs] = norm_vals[:, col_pos : col_pos + 1]

    movie = movie_flat.reshape((n_times, h_ds, w_ds))
    # pygfx.Texture requires a CPU buffer (memoryview) to upload to wgpu/Vulkan;
    # keep the TsdTensor backed by a CPU numpy array even when pynajax ("jax") is active.
    prev_backend = nap.nap_config.backend
    if prev_backend != "numba":
        nap.nap_config.set_backend("numba")
    try:
        return nap.TsdTensor(
            t=t_arr,
            d=movie,
            time_support=aligned_traces.time_support,
        )
    finally:
        if prev_backend != "numba":
            nap.nap_config.set_backend(prev_backend)


def _format_stim_times(stim_times, time_support: nap.IntervalSet) -> Union[nap.Ts, nap.TsGroup]:
    """Convert SLAP2 stim time arrays into a ``nap.Ts`` or ``nap.TsGroup``."""
    if isinstance(stim_times, (nap.Ts, nap.TsGroup)):
        return stim_times
    if isinstance(stim_times, (list, tuple)) and len(stim_times) > 0 and isinstance(
        stim_times[0], (list, tuple, np.ndarray)
    ):
        return nap.TsGroup(
            {
                i: nap.Ts(t=np.asarray(ch, dtype=np.float64), time_support=time_support)
                for i, ch in enumerate(stim_times)
            },
            time_support=time_support,
        )
    return nap.Ts(t=np.asarray(stim_times, dtype=np.float64), time_support=time_support)


def build_scope_payload(
    datafile,
    chIdx: int = 1,
    roi_indices: Optional[Sequence[int]] = None,
    target_rate: Optional[float] = None,
    method: str = "bin_average",
    stim_times=None,
    events: Optional[nap.TsGroup] = None,
    recorder=None,
    include_roi_movie: bool = True,
    roi_movie_normalize: str = "minmax",
    roi_movie_downsample: Optional[int] = None,
    roi_movie_z_idx: Optional[int] = None,
    ref_image: Optional[np.ndarray] = None,
    include_native_groups: bool = True,
    max_native_groups: int = 16,
    backend: Optional[str] = None,
) -> Dict[str, object]:
    """Build a synchronized dictionary of pynapple objects for ``pynaviz.scope()``.

    Parameters
    ----------
    datafile : DataFile or MultiDataFiles
        Loaded SLAP2 recording.
    chIdx : int, optional
        1-based channel index (default 1).
    roi_indices : sequence of int or None, optional
        Subset of 0-based ROI indices. Defaults to all ROIs.
    target_rate : float or None, optional
        Common aligned sampling rate (Hz). Defaults to minimum native rate.
    method : {"bin_average", "interpolate"}, optional
        Alignment method for ``aligned_traces`` (default ``"bin_average"``).
    stim_times : array_like, list of arrays, nap.Ts, or nap.TsGroup, optional
        Optional stimulus timestamps to overlay in the viewer.
    events : nap.TsGroup or None, optional
        Optional native-rate detected events (e.g. from downstream detector).
    include_native_groups : bool, optional
        If True and multiple rate groups exist (up to ``max_native_groups``),
        include each native-rate ``TsdFrame`` alongside ``aligned_traces``.
    max_native_groups : int, optional
        Maximum number of native rate-group entries to add to the variable panel
        (default 16) so large 3D scans with hundreds of distinct line phases do
        not flood the UI. Set to ``None`` to include all groups.
    backend : {"jax", "numba", None}, optional
        Optional pynapple compute backend (e.g. ``"jax"`` for GPU via pynajax).

    Returns
    -------
    dict
        Mapping of panel names to pynapple objects ready for ``pynaviz.scope()``.
    """
    if backend is not None:
        set_pynapple_backend(backend)

    rate_groups, time_support, roi_metadata = extract_roi_tsds(
        datafile,
        chIdx=chIdx,
        roi_indices=roi_indices,
        group_by_rate=True,
    )
    aligned = align_traces(
        rate_groups,
        target_rate=target_rate,
        method=method,
        time_support=time_support,
        metadata=roi_metadata,
    )

    payload: Dict[str, object] = {
        "aligned_traces": aligned,
        "epochs": time_support,
    }

    if aligned.shape[0] > 0 and aligned.shape[1] > 0 and roi_movie_normalize != "none":
        norm_arr = _normalize_trace_matrix(aligned.values, mode=roi_movie_normalize)
        payload["normalized_traces"] = nap.TsdFrame(
            t=np.asarray(aligned.t, dtype=np.float64),
            d=norm_arr,
            time_support=aligned.time_support,
            columns=list(aligned.columns),
            metadata=aligned.metadata if hasattr(aligned, "metadata") else None,
        )

    if include_roi_movie and aligned.shape[0] > 0 and aligned.shape[1] > 0:
        payload["roi_activity"] = build_roi_activity_tensor(
            datafile,
            aligned,
            roi_metadata=roi_metadata,
            normalize=roi_movie_normalize,
            downsample_spatial=roi_movie_downsample,
            z_idx=roi_movie_z_idx,
            ref_image=ref_image,
        )

    within_limit = max_native_groups is None or len(rate_groups) <= max_native_groups
    if include_native_groups and len(rate_groups) > 1 and within_limit:
        for key, frame in rate_groups.items():
            if isinstance(key, tuple):
                label = f"native_{key[0]}Hz_g{key[1]}"
            else:
                label = f"native_{key}Hz"
            payload[label] = frame

    if stim_times is not None:
        payload["stim"] = _format_stim_times(stim_times, time_support)

    if events is not None:
        payload["events"] = events
        payload["binned_events"] = align_events(events, target_grid=aligned)

    if recorder is not None:
        if isinstance(recorder, (nap.Tsd, nap.TsdFrame)):
            payload["data_recorder"] = recorder
        else:
            from ..datarecorder import load_datarecorder

            payload["data_recorder"] = load_datarecorder(recorder, datafile=datafile)

    return payload


def view_traces(
    datafile,
    chIdx: int = 1,
    roi_indices: Optional[Sequence[int]] = None,
    target_rate: Optional[float] = None,
    method: str = "bin_average",
    stim_times=None,
    events: Optional[nap.TsGroup] = None,
    recorder=None,
    include_roi_movie: bool = True,
    roi_movie_normalize: str = "minmax",
    roi_movie_downsample: Optional[int] = None,
    roi_movie_z_idx: Optional[int] = None,
    ref_image: Optional[np.ndarray] = None,
    include_native_groups: bool = True,
    max_native_groups: int = 16,
    backend: Optional[str] = "jax",
    layout_path: Optional[str] = None,
):
    """Launch the GPU-accelerated ``pynaviz.scope`` interactive viewer for SLAP2 traces."""
    import pynaviz

    payload = build_scope_payload(
        datafile,
        chIdx=chIdx,
        roi_indices=roi_indices,
        target_rate=target_rate,
        method=method,
        stim_times=stim_times,
        events=events,
        recorder=recorder,
        include_roi_movie=include_roi_movie,
        roi_movie_normalize=roi_movie_normalize,
        roi_movie_downsample=roi_movie_downsample,
        roi_movie_z_idx=roi_movie_z_idx,
        ref_image=ref_image,
        include_native_groups=include_native_groups,
        max_native_groups=max_native_groups,
        backend=backend,
    )
    return pynaviz.scope(payload, layout_path=layout_path)
