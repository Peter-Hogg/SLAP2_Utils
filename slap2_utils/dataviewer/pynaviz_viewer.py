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
        include_native_groups=include_native_groups,
        max_native_groups=max_native_groups,
        backend=backend,
    )
    return pynaviz.scope(payload, layout_path=layout_path)
