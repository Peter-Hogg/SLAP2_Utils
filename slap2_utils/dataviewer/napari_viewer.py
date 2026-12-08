"""Fast, zero-overhead lazy 3D/4D ROI volume viewer for SLAP2 using napari."""

from __future__ import annotations

import json
import os
from typing import Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
import pynapple as nap

from ..functions.alignment import _resolve_roi_z_idx, align_traces, extract_roi_tsds
from ..utils import roi_utils
from .pynaviz_viewer import _downsample_mask_max, _normalize_trace_matrix


class LazyROIVolume:
    """Zero-copy, O(1) LUT-indexed 4-D ``(T, Z, Y, X)`` array for ``napari``.

    Stores only a compact 3-D ``(Z, Y, X)`` ROI index map and the 2-D
    ``(T, n_rois)`` normalized trace matrix. Any 2-D ``(t, z)`` slice or 3-D
    ``(t, :, :, :)`` volume requested by ``napari`` is rendered in a single
    C-speed NumPy LUT lookup (``lut[index_map]``)—with zero Dask graph overhead
    and minimal RAM.
    """

    def __init__(self, index_map_3d: np.ndarray, norm_traces: np.ndarray, dtype=np.float32):
        self._index_map = np.ascontiguousarray(index_map_3d, dtype=np.int32)
        self._traces = np.ascontiguousarray(norm_traces, dtype=dtype)
        self.dtype = np.dtype(dtype)
        self.ndim = 4
        self.shape = (
            self._traces.shape[0],
            self._index_map.shape[0],
            self._index_map.shape[1],
            self._index_map.shape[2],
        )
        self.size = int(np.prod(self.shape, dtype=np.int64))
        self._n_rois = self._traces.shape[1]

    def __len__(self) -> int:
        return self.shape[0]

    def __getitem__(self, key):
        if not isinstance(key, tuple):
            key = (key,)
        # Expand Ellipsis if present
        if Ellipsis in key:
            idx = key.index(Ellipsis)
            n_missing = self.ndim - (len(key) - 1)
            key = key[:idx] + (slice(None),) * n_missing + key[idx + 1 :]
        if len(key) < self.ndim:
            key = key + (slice(None),) * (self.ndim - len(key))

        t_key, z_key, y_key, x_key = key
        spatial_idx = self._index_map[z_key, y_key, x_key]

        if isinstance(t_key, (int, np.integer)):
            lut = np.empty(self._n_rois + 1, dtype=self.dtype)
            lut[0] = 0
            lut[1:] = self._traces[int(t_key)]
            return lut[spatial_idx]

        # Multi-frame slice
        t_vals = self._traces[t_key]
        n_t = t_vals.shape[0]
        luts = np.zeros((n_t, self._n_rois + 1), dtype=self.dtype)
        luts[:, 1:] = t_vals
        return luts[:, spatial_idx]

    def __array__(self, dtype=None):
        arr = self[:]
        return arr.astype(dtype, copy=False) if dtype is not None else arr


def _get_z_planes_and_positions(datafile) -> Tuple[List[int], np.ndarray]:
    """Return ``(one_based_z_indices, z_positions)`` for all active Z-planes."""
    fast_zs = getattr(datafile, "fastZs", None)
    if fast_zs is None or len(fast_zs) == 0:
        return [1], np.array([0.0], dtype=np.float64)

    ac = getattr(getattr(datafile, "metaData", None), "AcquisitionContainer", None)
    new_format = bool(getattr(ac, "newFormat", False))
    arr = np.asarray(fast_zs, dtype=np.float64)

    if not new_format and arr.size > 1:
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
    downsample_spatial: int = 2,
    backend: Optional[str] = None,
) -> Tuple[LazyROIVolume, np.ndarray, np.ndarray, nap.TsdFrame]:
    """Build a fast, LUT-indexed lazy 4-D ``(T, Z, Y, X)`` volume and 3-D ``(Z, Y, X)`` labels.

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
        Spatial downsampling factor (default 2 → 400×640, fast for both 2D and 3D OpenGL).
    backend : {"jax", "numba", None}, optional
        Optional pynapple compute backend for trace alignment.

    Returns
    -------
    activity_4d : LazyROIVolume
        Fast lazy ``(n_times, n_z, H_ds, W_ds)`` float32 array of pseudo-colored ROI activity.
    labels_3d : np.ndarray
        Compact ``(n_z, H_ds, W_ds)`` int32 array with ``roi_idx + 1`` labels.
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

    # Build compact (n_z, H_ds, W_ds) maps:
    # - col_map stores (col_pos + 1) for O(1) LUT indexing
    # - labels_3d stores (roi_idx + 1) for human-readable napari Labels hover IDs
    col_map = np.zeros((n_z, h_ds, w_ds), dtype=np.int32)
    labels_3d = np.zeros((n_z, h_ds, w_ds), dtype=np.int32)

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
        col_map[plane_idx][mask_ds] = col_pos + 1
        labels_3d[plane_idx][mask_ds] = r_idx + 1

    activity_4d = LazyROIVolume(col_map, norm_vals, dtype=np.float32)
    return activity_4d, labels_3d, z_positions, aligned_traces


def _load_ref_stack(
    ref_stack: Union[str, os.PathLike, np.ndarray],
    z_positions: np.ndarray,
    channel_idx: int = 0,
) -> Tuple[np.ndarray, float, float]:
    """Load a SLAP2 reference stack TIFF or array and compute ``(stack_3d, z_step, z_translate)``.

    If ``ref_stack`` is a SLAP2 reference TIFF containing ``zsAbsolute`` in its
    TIFF comment JSON, aligns its Z-axis in physical micrometers to ``z_positions``.
    """
    ref_zs = None
    if isinstance(ref_stack, (str, os.PathLike)):
        import tifffile

        path_str = os.fspath(ref_stack)
        try:
            comment = tifffile.tiffcomment(path_str)
            if comment:
                info = json.loads(comment)
                zs_abs = info.get("zsAbsolute")
                if zs_abs is not None:
                    ref_zs = np.atleast_1d(np.asarray(zs_abs, dtype=np.float64))
        except Exception:
            ref_zs = None
        stack_arr = tifffile.imread(path_str)
    else:
        stack_arr = np.asarray(ref_stack)

    # Collapse 4D (channel, z, y, x) or (z, channel, y, x) to 3D (z, y, x)
    if stack_arr.ndim == 4:
        if stack_arr.shape[0] <= 4:
            stack_arr = stack_arr[min(channel_idx, stack_arr.shape[0] - 1)]
        else:
            stack_arr = stack_arr[:, min(channel_idx, stack_arr.shape[1] - 1)]

    z_step = 1.0
    z_translate = 0.0
    if ref_zs is not None and ref_zs.size >= 2:
        diffs = np.diff(ref_zs)
        pos_diffs = np.abs(diffs[diffs != 0])
        if pos_diffs.size > 0:
            z_step = float(np.median(pos_diffs))
        if z_positions.size > 0:
            z_translate = float(ref_zs[0] - z_positions[0])
    elif z_positions.size >= 2:
        diffs = np.diff(z_positions)
        pos_diffs = np.abs(diffs[diffs != 0])
        if pos_diffs.size > 0:
            z_step = float(np.median(pos_diffs))

    return stack_arr, z_step, z_translate


def view_rois_3d(
    datafile,
    chIdx: int = 1,
    aligned_traces: Optional[nap.TsdFrame] = None,
    roi_metadata: Optional[Dict[int, dict]] = None,
    roi_indices: Optional[Sequence[int]] = None,
    ref_stack: Optional[Union[str, os.PathLike, np.ndarray]] = None,
    ref_opacity: float = 0.35,
    target_rate: Optional[float] = None,
    method: str = "bin_average",
    normalize: str = "minmax",
    downsample_spatial: int = 2,
    colormap: str = "magma",
    show_labels: bool = True,
    backend: Optional[str] = "jax",
    run: bool = True,
):
    """Open a fast, lazy-loaded 3D/4D SLAP2 ROI activity viewer in ``napari``.

    Supports ghosting an anatomical reference Z-stack (``.tif`` or ndarray)
    aligned in physical Z-microns behind the additive pseudo-colored ROI layer.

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

    z_step = 1.0
    if z_positions.size >= 2:
        diffs = np.diff(z_positions)
        pos_diffs = np.abs(diffs[diffs != 0])
        if pos_diffs.size > 0:
            z_step = float(np.median(pos_diffs))

    if ref_stack is not None:
        stack_arr, ref_z_step, ref_z_translate = _load_ref_stack(
            ref_stack, z_positions=z_positions, channel_idx=max(0, int(chIdx) - 1)
        )
        p_low, p_high = np.nanpercentile(stack_arr, [1.0, 99.5])
        contrast = (float(p_low), float(p_high)) if p_high > p_low else None
        if stack_arr.ndim == 3:
            ref_scale = (ref_z_step, 1.0, 1.0)
            ref_translate = (ref_z_translate, 0.0, 0.0)
        else:
            ref_scale = (1.0, 1.0)
            ref_translate = (0.0, 0.0)
        viewer.add_image(
            stack_arr,
            name="ref_stack (ghost)",
            colormap="gray",
            opacity=float(ref_opacity),
            blending="translucent",
            contrast_limits=contrast,
            scale=ref_scale,
            translate=ref_translate,
        )

    viewer.add_image(
        activity_4d,
        name="roi_activity",
        colormap=colormap,
        blending="additive" if ref_stack is not None else "translucent",
        contrast_limits=(0.0, 1.0) if normalize == "minmax" else None,
        scale=(1.0, z_step, float(downsample_spatial), float(downsample_spatial)),
        multiscale=False,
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
