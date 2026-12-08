import os
import re
from typing import List, Optional, Sequence, Tuple

import numpy as np

from .datafile import DataFile
from .utils.line_header import extractAcquisitionIntervals


class MultiDataFiles:
    """
    Aggregate multiple SLAP2 DataFile instances that belong to the same
    acquisition but were split across files (e.g., multiple cycles).

    This mirrors the MATLAB `MultiDataFiles` class behavior:
    - Discover sibling `.dat` files by stripping an optional `-CYCLE<idx>` suffix
      from a provided filename and loading all matching files.
    - Sort constituent files chronologically.
    - Expose key `DataFile`-like attributes from the first file for convenience
      and compute aggregate counters like `numCycles` and `totalNumLines`.
    """

    def __init__(self, filename: Optional[str] = None):
        if not filename:
            raise ValueError("filename must be provided in Python implementation")

        if not os.path.isfile(filename):
            raise FileNotFoundError(f"File not found: {filename}")

        base_dir, base_name = os.path.split(filename)
        search_dir = base_dir or "."
        name_no_ext, ext = os.path.splitext(base_name)
        if ext.lower() != ".dat":
            raise AssertionError("Not a SLAP2 .dat file")

        # Strip optional '-CYCLE-<digits>' suffix from basename to create a group stem
        # MATLAB used: regexprep(n_base,'-CYCLE-?[0-9]+$','')
        stem = re.sub(r"-CYCLE-?[0-9]+$", "", name_no_ext, flags=re.IGNORECASE)

        # Collect all .dat files whose name starts with the stem
        candidate_files = [
            os.path.join(base_dir, f) if base_dir else f
            for f in os.listdir(search_dir)
            if f.lower().endswith(".dat") and os.path.splitext(f)[0].startswith(stem)
        ]

        if not candidate_files:
            raise FileNotFoundError("No matching .dat files found for multi-file aggregation")

        # Load DataFile objects
        self.hDataFiles: List[DataFile] = [DataFile(f) for f in candidate_files]

        # Sort in-place
        self._sort_files_in_place()

        # Mirror selected public attributes from the first file for convenience
        first = self.hDataFiles[0]
        self.filename = getattr(first, "filename", first.datFileName)
        self.metaDataFileName = getattr(first, "metaDataFileName", "")
        self.header = first.header
        self.metaData = first.metaData
        self.lineDataStartIdxs = first.lineDataStartIdxs
        self.lineDataNumElements = first.lineDataNumElements
        self.lineHeaderIdxs = first.lineHeaderIdxs
        self.datFileName = first.datFileName
        self.fastZs = getattr(first, "fastZs", None)
        self.zPixelReplacementMaps = getattr(first, "zPixelReplacementMaps", None)
        self.lineNumSuperPixels = getattr(first, "lineNumSuperPixels", None)
        self.lineSuperPixelIDs = first.lineSuperPixelIDs
        self.lineSuperPixelZIdxs = getattr(first, "lineSuperPixelZIdxs", [])
        self.lineFastZIdxs = first.lineFastZIdxs
        self.firstLineTimestamp = getattr(first, "firstLineTimestamp", None)

        # Aggregates
        self.numCycles = int(np.sum([df.numCycles for df in self.hDataFiles]))
        self.totalNumLines = int(self.numCycles * int(self.header['linesPerCycle']))

    def _sort_files_in_place(self) -> None:
        """
        Sort constituent `DataFile` instances in-place.

        Prefer the same first-line FPGA timestamp used by the MATLAB reader.
        Fall back to a filename cycle index for older custom DataFile objects.
        """
        def extractCycleIndex(df: DataFile) -> int:
            name = os.path.splitext(os.path.basename(df.datFileName))[0]
            m = re.search(r"-CYCLE-?([0-9]+)$", name, flags=re.IGNORECASE)
            if m:
                try:
                    return int(m.group(1))
                except Exception:
                    return 1_000_000_000
            m2 = re.search(r"-TRIAL([0-9]+)$", name, flags=re.IGNORECASE)
            if m2:
                try:
                    return int(m2.group(1))
                except Exception:
                    return 1_000_000_000
            return 1_000_000_000

        def sortKey(df: DataFile):
            timestamp = getattr(df, 'firstLineTimestamp', None)
            if timestamp is not None:
                try:
                    return 0, int(timestamp), df.datFileName
                except (TypeError, ValueError):
                    pass
            return 1, extractCycleIndex(df), df.datFileName

        self.hDataFiles.sort(key=sortKey)

    def delete(self) -> None:
        """Placeholder for MATLAB parity (no-op in Python)."""
        pass

    def checkFileIntegrity(self) -> None:
        """Placeholder for MATLAB parity."""
        return None

    def getLineDataIdxs(
        self,
        lineIdx: Sequence[int],
        cycleIdx: Optional[Sequence[int]] = None
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """
        Map global (lineIdx, cycleIdx) to per-file indices and offsets.

        Returns
        -------
        tuple
            (lineDataStartIdx, lineDataNumElements, fileIdx, cycleIdx_file)
            All arrays are 1-D numpy arrays aligned with inputs.
        """
        lines_per_cycle = int(self.header['linesPerCycle'])

        lineIdx = np.asarray(lineIdx, dtype=np.int64).ravel()
        if cycleIdx is None:
            cycleIdx = np.floor((lineIdx - 1) / lines_per_cycle).astype(np.int64) + 1
            lineIdx = ((lineIdx - 1) % lines_per_cycle).astype(np.int64) + 1
        else:
            cycleIdx = np.asarray(cycleIdx, dtype=np.int64).ravel()

        if np.any(lineIdx < 1) or np.any(cycleIdx < 1):
            raise ValueError("Indices must be positive (Matlab-style)")
        if np.any(lineIdx > lines_per_cycle):
            raise ValueError("Line indices must be <= linesPerCycle")
        if np.any(cycleIdx > self.numCycles):
            raise ValueError("Cycle indices must be <= numCycles")

        file_cycles = np.array([df.numCycles for df in self.hDataFiles], dtype=np.int64)
        file_cycles_end = np.cumsum(file_cycles)
        file_cycles_start = np.empty_like(file_cycles_end)
        file_cycles_start[0] = 1
        file_cycles_start[1:] = file_cycles_end[:-1] + 1

        fileIdx = np.sum((file_cycles_start[:, None] <= cycleIdx[None, :]), axis=0)
        fileIdx = fileIdx.astype(np.int64)

        cycleIdx_file = cycleIdx - file_cycles_start[fileIdx - 1] + 1

        bytes_per_cycle = int(self.header['bytesPerCycle'])
        cycle_offset = (cycleIdx_file - 1) * bytes_per_cycle // 2
        lineDataStartIdx = np.asarray(self.lineDataStartIdxs, dtype=np.int64)[lineIdx - 1] + cycle_offset
        lineDataNumElements = np.asarray(self.lineDataNumElements, dtype=np.int64)[lineIdx - 1]

        return lineDataStartIdx, lineDataNumElements, fileIdx, cycleIdx_file

    def getLineData(
        self,
        lineIndices: Sequence[int],
        cycleIndices: Optional[Sequence[int]] = None,
        iChannel: Optional[Sequence[int]] = None
    ) -> List[np.ndarray]:
        """
        Retrieve line data spanning multiple files. Returns a list aligned to
        the input index order.
        """
        _, _, fileIdxs, localCycleIdxs = self.getLineDataIdxs(lineIndices, cycleIndices)

        fileIdxs = np.asarray(fileIdxs, dtype=np.int64)
        localCycleIdxs = np.asarray(localCycleIdxs, dtype=np.int64)
        lineIndices = np.asarray(lineIndices, dtype=np.int64).ravel()

        if cycleIndices is None:
            lines_per_cycle = int(self.header['linesPerCycle'])
            localLineIdxs = ((lineIndices - 1) % lines_per_cycle) + 1
        else:
            localLineIdxs = lineIndices

        unique_files = np.unique(fileIdxs)
        outputs: List[Optional[np.ndarray]] = [None] * lineIndices.shape[0]

        for uf in unique_files:
            mask = (fileIdxs == uf)
            li = localLineIdxs[mask]
            ci = localCycleIdxs[mask]
            block = self.hDataFiles[int(uf) - 1].getLineData(li, ci, iChannel)
            idxs = np.flatnonzero(mask)
            for j, k in enumerate(idxs):
                outputs[k] = block[j]

        return outputs  # type: ignore[return-value]

    def getLineHeader(self, lineIndices, cycleIndices=None):
        """Retrieve parsed line headers spanning constituent data files.

        Indices are one-based for compatibility with ``DataFile`` and the
        MATLAB reader. A scalar cycle index is broadcast across line indices;
        when ``cycleIndices`` is ``None``, ``lineIndices`` are treated as
        global one-based line indices across cycles.
        """
        lineValues = np.asarray(lineIndices)
        if cycleIndices is None:
            scalarResult = lineValues.ndim == 0
            lineValues = lineValues.ravel()
            if lineValues.size == 0:
                return []
            try:
                finite = np.all(np.isfinite(lineValues))
                integral = np.all(lineValues == np.floor(lineValues))
            except TypeError as exc:
                raise ValueError("All indices must be finite integers") from exc
            if not finite or not integral:
                raise ValueError("All indices must be finite integers")
            lineValues = lineValues.astype(np.int64)
            _, _, fileIndices, localCycles = self.getLineDataIdxs(lineValues, None)
            lines_per_cycle = int(self.header['linesPerCycle'])
            localLines = ((lineValues - 1) % lines_per_cycle) + 1
        else:
            cycleValues = np.asarray(cycleIndices)
            scalarResult = lineValues.ndim == 0 and cycleValues.ndim == 0
            lineValues = lineValues.ravel()
            cycleValues = cycleValues.ravel()
            if lineValues.size == 0 and cycleValues.size == 0:
                return []
            if cycleValues.size == 1 and lineValues.size > 1:
                cycleValues = np.full(lineValues.shape, cycleValues[0])
            if lineValues.size != cycleValues.size:
                raise ValueError("Number of cycle indices must match number of line indices")

            try:
                finite = np.all(np.isfinite(lineValues)) and np.all(np.isfinite(cycleValues))
                integral = (np.all(lineValues == np.floor(lineValues)) and
                            np.all(cycleValues == np.floor(cycleValues)))
            except TypeError as exc:
                raise ValueError("All indices must be finite integers") from exc
            if not finite or not integral:
                raise ValueError("All indices must be finite integers")

            lineValues = lineValues.astype(np.int64)
            cycleValues = cycleValues.astype(np.int64)
            _, _, fileIndices, localCycles = self.getLineDataIdxs(
                lineValues, cycleValues
            )
            localLines = lineValues

        outputs = [None] * localLines.size
        for fileIndex in np.unique(fileIndices):
            mask = fileIndices == fileIndex
            headers = self.hDataFiles[int(fileIndex) - 1].getLineHeader(
                localLines[mask], localCycles[mask]
            )
            if isinstance(headers, dict):
                headers = [headers]
            for outputIndex, header in zip(np.flatnonzero(mask), headers):
                outputs[outputIndex] = header

        return outputs[0] if scalarResult else outputs

    def getLineTimestamps(
        self,
        lineIndices=None,
        cycleIndices=None,
        referenceTimestamp=None,
        return_flags: bool = False,
    ):
        """Vectorized extraction of line timestamps spanning constituent data files.

        All timestamps are expressed in seconds relative to a single shared
        ``referenceTimestamp`` (defaulting to the first constituent file's
        ``header['referenceTimestamp']``).

        Parameters
        ----------
        lineIndices : array_like or None, optional
            One-based line indices. When both ``lineIndices`` and
            ``cycleIndices`` are ``None``, returns all line timestamps with
            shape ``(linesPerCycle, numCycles)``. When ``cycleIndices`` is
            ``None`` and ``lineIndices`` is provided, treats ``lineIndices``
            as global one-based line indices across cycles.
        cycleIndices : array_like or None, optional
            One-based cycle indices. A scalar is broadcast across ``lineIndices``.
        referenceTimestamp : int or None, optional
            Common FPGA reference tick. Defaults to
            ``self.header.get('referenceTimestamp')``.
        return_flags : bool, optional
            If True, also return a dict with ``"rawFlags"``, ``"startOfAcq"``,
            ``"endOfAcq"``, and ``"acqNumber"``.

        Returns
        -------
        np.ndarray or float or tuple
            Relative timestamps in seconds (float64), or ``(timestamps_s, flags)``
            when ``return_flags=True``.
        """
        ref_ts = (
            self.header.get("referenceTimestamp")
            if referenceTimestamp is None
            else referenceTimestamp
        )

        if lineIndices is None and cycleIndices is None:
            lines_per_cycle = int(self.header["linesPerCycle"])
            if not self.hDataFiles or self.numCycles == 0:
                empty = np.empty((lines_per_cycle, 0), dtype=np.float64)
                if not return_flags:
                    return empty
                return empty, {
                    "rawFlags": np.empty((lines_per_cycle, 0), dtype=np.uint32),
                    "startOfAcq": np.empty((lines_per_cycle, 0), dtype=bool),
                    "endOfAcq": np.empty((lines_per_cycle, 0), dtype=bool),
                    "acqNumber": np.empty((lines_per_cycle, 0), dtype=np.uint32),
                }

            ts_parts = []
            flag_parts = {"rawFlags": [], "startOfAcq": [], "endOfAcq": [], "acqNumber": []}
            for df in self.hDataFiles:
                if return_flags:
                    ts_df, fl_df = df.getLineTimestamps(
                        referenceTimestamp=ref_ts, return_flags=True
                    )
                    ts_parts.append(ts_df)
                    for k in flag_parts:
                        flag_parts[k].append(fl_df[k])
                else:
                    ts_parts.append(
                        df.getLineTimestamps(referenceTimestamp=ref_ts, return_flags=False)
                    )

            timestamps_s = np.concatenate(ts_parts, axis=1)
            if not return_flags:
                return timestamps_s
            flags = {k: np.concatenate(v, axis=1) for k, v in flag_parts.items()}
            return timestamps_s, flags

        if lineIndices is None and cycleIndices is not None:
            raise ValueError("lineIndices must be provided when cycleIndices is specified")

        lineValues = np.asarray(lineIndices)
        if cycleIndices is None:
            scalarResult = lineValues.ndim == 0
            lineValues = lineValues.ravel()
            if lineValues.size == 0:
                empty = np.empty(0, dtype=np.float64)
                if not return_flags:
                    return empty
                return empty, {
                    "rawFlags": np.empty(0, dtype=np.uint32),
                    "startOfAcq": np.empty(0, dtype=bool),
                    "endOfAcq": np.empty(0, dtype=bool),
                    "acqNumber": np.empty(0, dtype=np.uint32),
                }
            try:
                finite = np.all(np.isfinite(lineValues))
                integral = np.all(lineValues == np.floor(lineValues))
            except TypeError as exc:
                raise ValueError("All indices must be finite integers") from exc
            if not finite or not integral:
                raise ValueError("All indices must be finite integers")
            lineValues = lineValues.astype(np.int64)
            _, _, fileIndices, localCycles = self.getLineDataIdxs(lineValues, None)
            lines_per_cycle = int(self.header["linesPerCycle"])
            localLines = ((lineValues - 1) % lines_per_cycle) + 1
        else:
            cycleValues = np.asarray(cycleIndices)
            scalarResult = lineValues.ndim == 0 and cycleValues.ndim == 0
            lineValues = lineValues.ravel()
            cycleValues = cycleValues.ravel()
            if lineValues.size == 0 and cycleValues.size == 0:
                empty = np.empty(0, dtype=np.float64)
                if not return_flags:
                    return empty
                return empty, {
                    "rawFlags": np.empty(0, dtype=np.uint32),
                    "startOfAcq": np.empty(0, dtype=bool),
                    "endOfAcq": np.empty(0, dtype=bool),
                    "acqNumber": np.empty(0, dtype=np.uint32),
                }
            if cycleValues.size == 1 and lineValues.size > 1:
                cycleValues = np.full(lineValues.shape, cycleValues[0])
            if lineValues.size != cycleValues.size:
                raise ValueError("Number of cycle indices must match number of line indices")
            try:
                finite = np.all(np.isfinite(lineValues)) and np.all(np.isfinite(cycleValues))
                integral = (
                    np.all(lineValues == np.floor(lineValues))
                    and np.all(cycleValues == np.floor(cycleValues))
                )
            except TypeError as exc:
                raise ValueError("All indices must be finite integers") from exc
            if not finite or not integral:
                raise ValueError("All indices must be finite integers")
            lineValues = lineValues.astype(np.int64)
            cycleValues = cycleValues.astype(np.int64)
            _, _, fileIndices, localCycles = self.getLineDataIdxs(lineValues, cycleValues)
            localLines = lineValues

        n = localLines.size
        timestamps_s = np.empty(n, dtype=np.float64)
        if return_flags:
            flags = {
                "rawFlags": np.empty(n, dtype=np.uint32),
                "startOfAcq": np.empty(n, dtype=bool),
                "endOfAcq": np.empty(n, dtype=bool),
                "acqNumber": np.empty(n, dtype=np.uint32),
            }

        for fileIndex in np.unique(fileIndices):
            mask = fileIndices == fileIndex
            df = self.hDataFiles[int(fileIndex) - 1]
            if return_flags:
                ts_block, fl_block = df.getLineTimestamps(
                    localLines[mask],
                    localCycles[mask],
                    referenceTimestamp=ref_ts,
                    return_flags=True,
                )
                timestamps_s[mask] = ts_block
                for k in flags:
                    flags[k][mask] = fl_block[k]
            else:
                timestamps_s[mask] = df.getLineTimestamps(
                    localLines[mask],
                    localCycles[mask],
                    referenceTimestamp=ref_ts,
                    return_flags=False,
                )

        if scalarResult:
            ts_out = float(timestamps_s[0])
            if not return_flags:
                return ts_out
            return ts_out, {
                "rawFlags": np.uint32(flags["rawFlags"][0]),
                "startOfAcq": bool(flags["startOfAcq"][0]),
                "endOfAcq": bool(flags["endOfAcq"][0]),
                "acqNumber": np.uint32(flags["acqNumber"][0]),
            }

        return (timestamps_s, flags) if return_flags else timestamps_s

    def getAcquisitionIntervals(self, referenceTimestamp=None) -> np.ndarray:
        """Return ``(start_s, end_s)`` acquisition epoch intervals across all constituent files."""
        timestamps_s, flags = self.getLineTimestamps(
            referenceTimestamp=referenceTimestamp,
            return_flags=True,
        )
        return extractAcquisitionIntervals(
            timestamps_s.ravel(order="F"),
            flags["rawFlags"].ravel(order="F"),
            acq_numbers=flags["acqNumber"].ravel(order="F"),
        )
