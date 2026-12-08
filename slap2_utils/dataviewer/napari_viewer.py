"""Lightweight, lazy-loaded 3D/4D ROI volume viewer for SLAP2 using dask + napari."""

from __future__ import annotations

import os
from typing import Dict, List, Optional, Sequence, Tuple, Union

import dask
import dask.array as da
import numpy as np
import pynapple as nap

from ..functions.alignment import _resolve_roi_z_idx, align_traces, extract_roi_tsds
from ..utils import roi_utils
from .pynaviz_viewer import _downsample_mask_max, _normalize_trace_matrix


def _get_z_planes_and_positions(datafile) -> Tuple[List[int], np.ndarray]:
    """Return ``(one_based_z_indices, z_positions)`` for all active Z-planes."""
    fast_zs = getattr(datafile, "fastZs", None)
    if fast_zs is None or len(fast_zs) == 0:
        return [1], np.array([0.0], dtype=np.float64)

    ac = getattr(getattr(datafile, "metaData", None), "AcquisitionContainer", None)
    new_format = bool(getattr(ac, "newFormat", False))
    arr = np.asarray(fast_zs, dtype=np.float64)

    if not new_format and arr.size > 1:
        # Legacy format prepends sentinel -10203 at index 0
        z_positions = arr[1:]
        z_indices = list(range(1, z_positions.size + 1))
        return z_indices, z_positions

    z_indices = [int(z) for z in arr]
    return z_indices, arr


def build_lazy_roi_volume(
    datafile,
    aligned_traces: Optional[nap.TsdFrame] = None,
    roi_metadata: Optional[Dict[int, dict]] = None,
    chIdx: int = 1,
    roi_indices: Optional[Sequence[int]] = None,
    target_rate: Optional[float] = None,
    method: str = "bin_average",
    normalize: str = "minmax",
    downsample_spatial: int = 1,
    backend: Optional[str] = None,
) -> Tuple[da.Array, da.Array, np.ndarray, nap.TsdFrame]:
    """Build lazy 4-D ``(T, Z, Y, X)`` activity and 3-D ``(Z, Y, X)`` label dask arrays.

    Only the currently viewed ``(t, z)`` slice is materialized on demand in
    ``napari``, keeping memory usage to a few megabytes even for full-resolution
    multi-Z recordings (e.g. 344 × 28 × 800 × 1280).

    Parameters
    ----------
    datafile : DataFile or MultiDataFiles
        Loaded SLAP2 recording.
    aligned_traces : nap.TsdFrame or None, optional
        Precomputed aligned ``(n_times, n_rois)`` traces. If ``None``, extracted
        and aligned automatically via ``extract_roi_tsds`` + ``align_traces``.
    roi_metadata : dict or None, optional
        Optional per-ROI metadata dict from ``extract_roi_tsds()``.
    chIdx : int, optional
        1-based channel index when extracting traces (default 1).
    roi_indices : sequence of int or None, optional
        Optional subset of 0-based ROI indices.
    target_rate : float or None, optional
        Target alignment rate (Hz) when computing ``aligned_traces``.
    method : {"bin_average", "interpolate"}, optional
        Alignment method when computing ``aligned_traces``.
    normalize : {"minmax", "dff", "zscore", "none"}, optional
        Per-ROI normalization for pseudo-intensity coloring (default ``"minmax"``).
    downsample_spatial : int, optional
        Optional spatial downsampling factor (default 1 = full DMD resolution).
    backend : {"jax", "numba", None}, optional
        Optional pynapple compute backend for trace alignment.

    Returns
    -------
    activity_4d : dask.array.Array
        Lazy ``(n_times, n_z, H_ds, W_ds)`` float32 array of pseudo-colored ROI activity.
    labels_3d : dask.array.Array
        Lazy ``(n_z, H_ds, W_ds)`` int32 array with ``roi_idx + 1`` labels.
    z_positions : np.ndarray
        1-D array of Z-plane positions corresponding to the ``Z`` axis.
    aligned_traces : nap.TsdFrame
        The aligned ``(n_times, n_rois)`` trace matrix backing ``activity_4d``.
    """
    if aligned_traces is None:
        rate_groups, ep, roi_metadata = extract_roi_tsds(
            datafile,
            chIdx=chIdx,
            roi_indices=roi_indices,
            group_by_rate=True,
        )
        aligned_traces = align_traces(
            rate_groups,
            target_rate=target_rate,
            method=method,
            time_support=ep,
            metadata=roi_metadata,
            backend=backend,
        )

    h = int(datafile.header["dmdPixelsPerColumn"])
    w = int(datafile.header["dmdPixelsPerRow"])
    factor = max(1, int(downsample_spatial))
    h_ds = h // factor
    w_ds = w // factor

    z_indices, z_positions = _get_z_planes_and_positions(datafile)
    z_to_plane = {int(z_id): plane_idx for plane_idx, z_id in enumerate(z_indices)}
    n_z = len(z_indices)

    norm_vals = _normalize_trace_matrix(aligned_traces.values, mode=normalize)
    n_times = int(norm_vals.shape[0])

    # Precompute compact flat pixel indices per Z plane (a few KB total)
    plane_rois: List[List[Tuple[int, int, np.ndarray]]] = [[] for _ in range(n_z)]
    rois = datafile.metaData.AcquisitionContainer.ROIs
    for col_pos, roi_idx in enumerate(aligned_traces.columns):
        if not isinstance(roi_idx, (int, np.integer)):
            continue
        r_idx = int(roi_idx)
        if roi_metadata is not None and r_idx in roi_metadata:
            z_id = int(roi_metadata[r_idx]["z_idx"])
        else:
            z_id = _resolve_roi_z_idx(datafile, rois[r_idx])
        plane_idx = z_to_plane.get(z_id, 0)

        mask = roi_utils.roiBoolean(datafile, r_idx)
        mask_ds = _downsample_mask_max(mask, factor)
        pix_idxs = np.flatnonzero(mask_ds.ravel()).astype(np.int32)
        if pix_idxs.size > 0:
            plane_rois[plane_idx].append((col_pos, r_idx + 1, pix_idxs))

    @dask.delayed
    def _render_activity_slice(t_idx: int, p_idx: int) -> np.ndarray:
        frame = np.zeros(h_ds * w_ds, dtype=np.float32)
        for col_pos, _, pix_idxs in plane_rois[p_idx]:
            frame[pix_idxs] = norm_vals[t_idx, col_pos]
        return frame.reshape((1, 1, h_ds, w_ds))

    @dask.delayed
    def _render_label_slice(p_idx: int) -> np.ndarray:
        frame = np.zeros(h_ds * w_ds, dtype=np.int32)
        for _, label_id, pix_idxs in plane_rois[p_idx]:
            frame[pix_idxs] = label_id
        return frame.reshape((1, h_ds, w_ds))

    # Build lazy 4D (T, Z, Y, X) dask array
    if n_times == 0 or n_z == 0:
        activity_4d = da.zeros((n_times, n_z, h_ds, w_ds), chunks=(1, 1, h_ds, w_ds), dtype=np.float32)
    else:
        t_rows = []
        for t_idx in range(n_times):
            z_blocks = [
                da.from_delayed(
                    _render_activity_slice(t_idx, p_idx),
                    shape=(1, 1, h_ds, w_ds),
                    dtype=np.float32,
                )
                for p_idx in range(n_z)
            ]
            t_rows.append(da.concatenate(z_blocks, axis=1))
        activity_4d = da.concatenate(t_rows, axis=0)

    # Build lazy 3D (Z, Y, X) labels dask array
    if n_z == 0:
        labels_3d = da.zeros((0, h_ds, w_ds), chunks=(1, h_ds, w_ds), dtype=np.int32)
    else:
        labels_3d = da.concatenate(
            [
                da.from_delayed(
                    _render_label_slice(p_idx),
                    shape=(1, h_ds, w_ds),
                    dtype=np.int32,
                )
                for p_idx in range(n_z)
            ],
            axis=0,
        )

    return activity_4d, labels_3d, z_positions, aligned_traces


def view_rois_3d(
    datafile,
    chIdx: int = 1,
    aligned_traces: Optional[nap.TsdFrame] = None,
    roi_metadata: Optional[Dict[int, dict]] = None,
    roi_indices: Optional[Sequence[int]] = None,
    ref_stack: Optional[Union[str, os.PathLike, np.ndarray]] = None,
    target_rate: Optional[float] = None,
    method: str = "bin_average",
    normalize: str = "minmax",
    downsample_spatial: int = 1,
    colormap: str = "magma",
    show_labels: bool = True,
    backend: Optional[str] = "jax",
    run: bool = True,
):
    """Open a lazy-loaded 3D/4D SLAP2 ROI activity viewer in ``napari``.

    Requires the optional ``napari`` extra (``uv sync --extra napari``).

    Returns
    -------
    napari.Viewer
        The opened napari viewer instance.
    """
    try:
        import napari
    except ImportError as exc:
        raise ImportError(
            "napari is required for view_rois_3d(). Install it with: uv sync --extra napari"
        ) from exc

    activity_4d, labels_3d, z_positions, _ = build_lazy_roi_volume(
        datafile,
        aligned_traces=aligned_traces,
        roi_metadata=roi_metadata,
        chIdx=chIdx,
        roi_indices=roi_indices,
        target_rate=target_rate,
        method=method,
        normalize=normalize,
        downsample_spatial=downsample_spatial,
        backend=backend,
    )

    viewer = napari.Viewer(title=f"SLAP2 3D ROIs - {os.path.basename(datafile.filename)}")

    if ref_stack is not None:
        if isinstance(ref_stack, (str, os.PathLike)):
            import tifffile

            stack_arr = tifffile.imread(os.fspath(ref_stack))
        else:
            stack_arr = np.asarray(ref_stack)
        viewer.add_image(stack_arr, name="ref_stack", colormap="gray", blending="additive")

    # Compute sensible Z aspect scaling if multiple Z planes exist
    z_step = 1.0
    if z_positions.size >= 2:
        diffs = np.diff(z_positions)
        pos_diffs = np.abs(diffs[diffs != 0])
        if pos_diffs.size > 0:
            z_step = float(np.median(pos_diffs))

    viewer.add_image(
        activity_4d,
        name="roi_activity",
        colormap=colormap,
        contrast_limits=(0.0, 1.0) if normalize == "minmax" else None,
        scale=(1.0, z_step, float(downsample_spatial), float(downsample_spatial)),
    )

    if show_labels:
        viewer.add_labels(
            labels_3d,
            name="roi_labels",
            opacity=0.35,
            visible=False,
            scale=(z_step, float(downsample_spatial), float(downsample_spatial)),
        )

    viewer.dims.axis_labels = ("time", "z", "y", "x")
    if run:
        napari.run()
    return viewer
