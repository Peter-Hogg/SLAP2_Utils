# Imports necessary libraries and initializes some variables.
import numpy as np
from .trace_pixel import TracePixel
import copy

class Trace:
    """
    A class used to read raw data and generate traces from a SLAP2 data file.

    Parameters
    ----------
    dataFile : ``DataFile``
        The data file containing raw data to generate the trace from.
    zIdx : int, ``optional``
        The Z index of the trace (default is 0).
    chIdx : int, ``optional``
        The channel index of the trace (default is 0).

    Attributes
    ----------
    dataFile : ``DataFile``
        The data file containing raw data.
    zIdx : int
        Z index used in this trace.
    chIdx : int
        Channel index.
    TracePixels : list of ``TracePixel``
        List of TracePixel objects associated with this trace.
    pixelIdxs : list of int
        List of pixel indices for this trace.

    Notes
    -----
    Additional methods allow setting pixel indices, processing traces,
    and accessing raw or averaged superpixel data.
    """
    
    def __init__(self, dataFile, zIdx=0, chIdx=0):
        # Initializes the Trace object with provided parameters.
        # Sets default values for TracePixels and pixelIdxs.
        self.dataFile = dataFile
        self.zIdx = zIdx
        self.chIdx = chIdx
        self.TracePixels = []
        self.pixelIdxs = []

    @property
    # Defines a property superPixelIds that returns a list of superpixel IDs.
    def superPixelIds(self):
        """
        Gets a list of superpixel IDs for the trace.

        Returns
        -------
        list
            A list of superpixel IDs.
        """
        return [pixel.superPixelId for pixel in self.TracePixels]

    
    # Sets pixel indexes based on provided raster and integration pixel maps from the input.
    # TracePixels are called after pixelIdxs are provided.
    def setPixelIdxs(self, rasterPixels=None, integrationPixels=None):
        """
        Sets the pixel indices based on the provided raster and integration pixel maps.

        Parameters
        ----------
        rasterPixels : np.ndarray, optional
            An array of raster pixel indices (default is None).
        integrationPixels : np.ndarray, optional
            An array of integration pixel indices (default is None).

        Returns
        -------
        None
        """
        
        # Replace None with empty arrays
        if type(rasterPixels) == type(None):
            rasterPixels = np.array([])

        if type(integrationPixels) == type(None):
            integrationPixels = np.array([])


        if ~np.any(rasterPixels):
            rasterPixels = np.array([])
            
        elif (isinstance(rasterPixels, np.ndarray) and np.issubdtype(rasterPixels.dtype, np.bool_)):
            rasterPixels = self.checkMapDims(rasterPixels)
            rasterPixels = np.where(rasterPixels.ravel('f'))[0] + 1

        if ~np.any(integrationPixels):
            integrationPixels = np.array([])
            
        elif  (isinstance(integrationPixels, np.ndarray) and np.issubdtype(integrationPixels.dtype, np.bool_)):
            integrationPixels = self.checkMapDims(integrationPixels)
            integrationPixels= np.where(integrationPixels.ravel('f'))[0]+int(self.dataFile.header['dmdPixelsPerRow']*self.dataFile.header['dmdPixelsPerColumn'])+1

        pixelIdxs_ = np.uint32(np.concatenate((rasterPixels, integrationPixels), axis=None))

        # Loads up tracepixels using the getTracePixels function
        self.TracePixels = self.getTracePixels(pixelIdxs_)

        self.pixelIdxs = pixelIdxs_

    
    def checkMapDims(self, map_):
        """
        Checks and adjusts the dimensions of a map based on DMD (Digital Micromirror Device) pixel parameters.

        Parameters
        ----------
        map_ : np.ndarray
            The map to check and adjust.

        Returns
        -------
        np.ndarray
            The adjusted map.
        """
        
        dmdPixelsPerRow = self.dataFile.header['dmdPixelsPerRow']
        dmdPixelsPerColumn = self.dataFile.header['dmdPixelsPerColumn']

        # Check both ways: if one way does not match up, check whether the shape fits the transposed version
        if dmdPixelsPerColumn != dmdPixelsPerRow and map_.shape == (dmdPixelsPerColumn, dmdPixelsPerRow):
            map_ = map_.T

        assert map_.shape == (dmdPixelsPerRow, dmdPixelsPerColumn), \
            f"Incorrect map size. Map needs to be size [{dmdPixelsPerRow},{dmdPixelsPerColumn}]"
        return map_

    
    # This is a bit different from MatLab version due to the inherent object-oriented programming difference.
    def process(self, windowWidth_lines, expectedWindowWidth_lines):
        """
        Processes the trace by loading the TracePixels and deconvolving the data.

        Parameters
        ----------
        windowWidth_lines : int
            The width of the convolution window in lines.
        expectedWindowWidth_lines : int
            The expected width of the convolution window in lines.

        Returns
        -------
        tuple
            A tuple containing the processed trace, sumDataWeighted, sumExpected, and sumExpectedWeighted.
        """
        
        for i,j in enumerate(self.TracePixels):
            j.load()

        #Different convolution algorithms are applied to compensate for the inconsistent interval in data
        tempKernel = np.exp(-np.abs(np.arange(-4*windowWidth_lines, 4*windowWidth_lines+1) / windowWidth_lines))
        tempKernel = tempKernel.astype('float32')

        expectedKernel = np.ones(expectedWindowWidth_lines, dtype='float32')

        if self.dataFile.header['linesPerCycle'] == 0 or self.dataFile.numCycles == 0:
            numLines = 0
        else:
            numLines = int(self.dataFile.header['linesPerCycle'] * self.dataFile.numCycles)

        # All 3 sum variables here are utilized for deconvolution algorithm
        sumDataWeighted = np.zeros(numLines, dtype='float32')
        sumExpected = np.zeros(numLines, dtype='float32')
        sumExpectedWeighted = np.zeros(numLines, dtype='float32')


        # Getting the lane data and convolving the data
        for tracePix in self.TracePixels:
            lineData = np.zeros((int(self.dataFile.header['linesPerCycle']), int(self.dataFile.numCycles)), dtype='float32')
            sampled = np.zeros((int(self.dataFile.header['linesPerCycle']), int(self.dataFile.numCycles)), dtype='float32')

            lineData[tracePix.lineIdxs,:] = np.array(tracePix.data)
            sampled[tracePix.lineIdxs, :] = 1
            lineData = lineData.flatten('F')
            sampled = sampled.flatten('F')

            # Calculation are based on expected and expectedN
            spatialWeight = tracePix.superPixelNumPixelsSelected / tracePix.superPixelNumPixels
            weightedData = np.convolve(lineData, tempKernel * spatialWeight, mode='same')

            tempWeights = np.convolve(sampled, tempKernel, mode='same')
            npad = len(expectedKernel) - 1
            
            expected = np.convolve(lineData, expectedKernel, mode='full')
            first = npad - npad//2
            expected=expected[first:first+len(lineData)]

            npad1 = len(expectedKernel) - 1
            expectedN = np.convolve(sampled, expectedKernel, mode='full')
            first2 = npad1 - npad1//2 
            expectedN=expectedN[first2:first2+len(sampled)]

            expected = expected / (expectedN + np.finfo(float).eps)

            expectedWeighted = expected * tempWeights
            sumDataWeighted = sumDataWeighted + weightedData
            sumExpected += expected
            sumExpectedWeighted += expectedWeighted

        # Reconstruct the trace here
        trace = sumDataWeighted / (sumExpectedWeighted + np.finfo(float).eps) * sumExpected

        # To be added: slap2dataview post-process conditional

        return trace, sumDataWeighted, sumExpected, sumExpectedWeighted

    def _load_trace_pixel_data(self, trace_pixel):
        """Return a 2D float64 array of shape ``(len(lineIdxs), numCycles)`` for a TracePixel.

        Supports both single ``DataFile`` and ``MultiDataFiles`` instances without
        re-opening memory maps per pixel.
        """
        if trace_pixel.isLoaded and trace_pixel.data is not None:
            if len(trace_pixel.data) == 0:
                return np.empty((0, int(self.dataFile.numCycles)), dtype=np.float64)
            return np.asarray(trace_pixel.data, dtype=np.float64)

        byte_offsets = trace_pixel.byteOffsets
        if not byte_offsets:
            trace_pixel.data = []
            trace_pixel.isLoaded = True
            return np.empty((0, int(self.dataFile.numCycles)), dtype=np.float64)

        sub_files = getattr(self.dataFile, "hDataFiles", None)
        if sub_files is None:
            if hasattr(self.dataFile, "rawData") and len(self.dataFile.rawData) > 0:
                sub_files = [self.dataFile]
            else:
                # Fallback to legacy TracePixel.load() for custom/mock objects
                trace_pixel.load()
                return np.asarray(trace_pixel.data, dtype=np.float64)

        pix_sample_offsets = np.asarray(byte_offsets, dtype=np.int64) // 2
        blocks = []
        for df in sub_files:
            n_cyc = int(df.numCycles)
            if n_cyc == 0:
                continue
            first_offset = int(df.header["firstCycleOffsetBytes"])
            bytes_per_cycle = int(df.header["bytesPerCycle"])
            cycle_sample_offsets = (
                first_offset + np.arange(n_cyc, dtype=np.int64) * bytes_per_cycle
            ) // 2
            sample_idxs = pix_sample_offsets[:, None] + cycle_sample_offsets[None, :] - 1
            raw = df.rawData
            max_idx = len(raw) - 1
            if max_idx >= 0 and np.any(sample_idxs > max_idx):
                sample_idxs = np.clip(sample_idxs, 0, max_idx)
            blocks.append(raw[sample_idxs])

        if not blocks:
            arr = np.empty((len(byte_offsets), 0), dtype=np.int16)
        elif len(blocks) == 1:
            arr = blocks[0].copy()
        else:
            arr = np.concatenate(blocks, axis=1)

        # Match MATLAB TracePixel.m: intmin('int16') (-32768) is the invalid/masked pixel sentinel
        if arr.size > 0:
            arr[arr == np.iinfo(np.int16).min] = 0

        trace_pixel.data = [arr[i, :] for i in range(arr.shape[0])]
        trace_pixel.isLoaded = True
        return arr.astype(np.float64, copy=False)

    def extract_native(self, line_timestamps=None, aggregation="weighted_sum"):
        """Extract the trace at its native hardware acquisition timestamps.

        Unlike :meth:`process`, this method does not expand the signal onto the
        full line grid or apply temporal convolution. It uses each
        ``TracePixel``'s ``lineIdxs`` together with the hardware line timestamps
        from ``dataFile.getLineTimestamps()``.

        Parameters
        ----------
        line_timestamps : np.ndarray or None, optional
            Precomputed line timestamps in seconds, of shape
            ``(linesPerCycle, numCycles)`` or 1-D chronological length
            ``linesPerCycle * numCycles``. If ``None``, computed via
            ``self.dataFile.getLineTimestamps()``.
        aggregation : {"weighted_sum", "weighted_mean"}, optional
            How to combine spatially weighted superpixels belonging to the ROI
            (default is ``"weighted_sum"``).

        Returns
        -------
        timestamps_s : np.ndarray
            1-D float64 array of native sample timestamps in seconds, sorted
            chronologically.
        values : np.ndarray
            1-D float64 array of trace values aligned with ``timestamps_s``.
        """
        if aggregation not in ("weighted_sum", "weighted_mean"):
            raise ValueError(
                f"aggregation must be 'weighted_sum' or 'weighted_mean', got {aggregation!r}"
            )

        lines_per_cycle = int(self.dataFile.header["linesPerCycle"])
        num_cycles = int(self.dataFile.numCycles)
        if lines_per_cycle == 0 or num_cycles == 0 or not self.TracePixels:
            return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64)

        active_pixels = [tp for tp in self.TracePixels if len(tp.lineIdxs) > 0]
        if not active_pixels:
            return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64)

        if line_timestamps is None:
            ts_grid = self.dataFile.getLineTimestamps()
        else:
            ts_grid = np.asarray(line_timestamps, dtype=np.float64)
            if ts_grid.ndim == 1:
                ts_grid = ts_grid.reshape((lines_per_cycle, num_cycles), order="F")
            elif ts_grid.shape != (lines_per_cycle, num_cycles):
                raise ValueError(
                    f"line_timestamps shape {ts_grid.shape} does not match "
                    f"({lines_per_cycle}, {num_cycles})"
                )

        pixel_data = []
        pixel_weights = []
        pixel_line_idxs = []
        for tp in active_pixels:
            data_2d = self._load_trace_pixel_data(tp)
            w = (
                float(tp.superPixelNumPixelsSelected) / float(tp.superPixelNumPixels)
                if tp.superPixelNumPixels > 0
                else 1.0
            )
            pixel_data.append(data_2d)
            pixel_weights.append(w)
            pixel_line_idxs.append(np.asarray(tp.lineIdxs, dtype=np.int64))

        visits_per_cycle = [len(idxs) for idxs in pixel_line_idxs]
        if len(set(visits_per_cycle)) == 1:
            # Uniform visit count per cycle across all superpixels in this ROI
            # (covers both single-line/shared-line Integrate ROIs and multi-line Raster ROIs).
            n_visits = visits_per_cycle[0]
            weighted_sum = np.zeros((n_visits, num_cycles), dtype=np.float64)
            ts_sum = np.zeros((n_visits, num_cycles), dtype=np.float64)
            total_weight = float(sum(pixel_weights))

            for data_2d, w, l_idxs in zip(pixel_data, pixel_weights, pixel_line_idxs):
                weighted_sum += w * data_2d
                ts_sum += ts_grid[l_idxs, :]

            ts_2d = ts_sum / float(len(active_pixels))
            vals_2d = (
                weighted_sum / total_weight
                if (aggregation == "weighted_mean" and total_weight > 0)
                else weighted_sum
            )
        else:
            # Irregular fallback: aggregate across unique line indices present in this ROI.
            unique_lines = np.unique(np.concatenate(pixel_line_idxs))
            line_to_row = {int(l): i for i, l in enumerate(unique_lines)}
            weighted_sum = np.zeros((unique_lines.size, num_cycles), dtype=np.float64)
            weight_per_line = np.zeros(unique_lines.size, dtype=np.float64)

            for data_2d, w, l_idxs in zip(pixel_data, pixel_weights, pixel_line_idxs):
                for k, l_idx in enumerate(l_idxs):
                    row = line_to_row[int(l_idx)]
                    weighted_sum[row, :] += w * data_2d[k, :]
                    weight_per_line[row] += w

            ts_2d = ts_grid[unique_lines, :]
            if aggregation == "weighted_mean":
                denom = np.where(weight_per_line > 0, weight_per_line, 1.0)[:, None]
                vals_2d = weighted_sum / denom
            else:
                vals_2d = weighted_sum

        timestamps_s = ts_2d.ravel(order="F")
        values = vals_2d.ravel(order="F")

        if timestamps_s.size > 1 and np.any(timestamps_s[1:] < timestamps_s[:-1]):
            order = np.argsort(timestamps_s, kind="mergesort")
            timestamps_s = timestamps_s[order]
            values = values[order]

        return timestamps_s, values

    def _resolve_valid_superpixels(self, rasterPixels=None, integrationPixels=None):
        """Map boolean masks to ``(validSuperPixelIDs, validCounts, sp_count_map)`` without building TracePixel objects."""
        dmdNumPix = int(
            self.dataFile.header["dmdPixelsPerRow"]
            * self.dataFile.header["dmdPixelsPerColumn"]
        )
        parts = []
        if rasterPixels is not None and np.any(rasterPixels):
            if isinstance(rasterPixels, np.ndarray) and np.issubdtype(rasterPixels.dtype, np.bool_):
                r_map = self.checkMapDims(rasterPixels)
                parts.append(np.where(r_map.ravel("f"))[0] + 1)
            else:
                parts.append(np.asarray(rasterPixels).ravel())
        if integrationPixels is not None and np.any(integrationPixels):
            if isinstance(integrationPixels, np.ndarray) and np.issubdtype(integrationPixels.dtype, np.bool_):
                i_map = self.checkMapDims(integrationPixels)
                parts.append(np.where(i_map.ravel("f"))[0] + dmdNumPix + 1)
            else:
                parts.append(np.asarray(integrationPixels).ravel())

        if not parts:
            return np.empty(0, dtype=np.uint32), np.empty(0, dtype=np.int64), {}

        pixelIDs = np.unique(np.concatenate(parts).astype(np.int64)) - 1
        src_sorted, dst_sorted, sp_count_map = self._get_z_replacement_lookup()
        if pixelIDs.size == 0 or src_sorted.size == 0:
            return np.empty(0, dtype=np.uint32), np.empty(0, dtype=np.int64), sp_count_map

        pos = np.searchsorted(src_sorted, pixelIDs, side="left")
        in_bounds = pos < src_sorted.size
        matched = np.zeros(pixelIDs.shape, dtype=bool)
        matched[in_bounds] = src_sorted[pos[in_bounds]] == pixelIDs[in_bounds]
        valid_ids = dst_sorted[pos[matched]]
        valid_ids, valid_counts = np.unique(valid_ids, return_counts=True)
        return valid_ids, valid_counts, sp_count_map

    def extract_native_from_masks(
        self,
        rasterPixels=None,
        integrationPixels=None,
        line_timestamps=None,
        aggregation="weighted_sum",
        large_roi_threshold=4096,
    ):
        """Extract native-rate ``(timestamps_s, values)`` directly from boolean masks.

        For standard ROIs (<= ``large_roi_threshold`` superpixels), delegates to
        ``setPixelIdxs`` + ``extract_native``. For large raster ROIs (e.g.
        full-FOV 1,024,000-pixel scans), aggregates directly from memory-mapped
        cycle slices without instantiating per-pixel ``TracePixel`` objects.
        """
        if aggregation not in ("weighted_sum", "weighted_mean"):
            raise ValueError(
                f"aggregation must be 'weighted_sum' or 'weighted_mean', got {aggregation!r}"
            )

        valid_ids, valid_counts, sp_count_map = self._resolve_valid_superpixels(
            rasterPixels=rasterPixels,
            integrationPixels=integrationPixels,
        )
        if valid_ids.size == 0:
            return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64)

        if valid_ids.size <= large_roi_threshold:
            self.setPixelIdxs(rasterPixels=rasterPixels, integrationPixels=integrationPixels)
            return self.extract_native(
                line_timestamps=line_timestamps,
                aggregation=aggregation,
            )

        # Fast vectorized cycle-sliced path for large raster ROIs (e.g. full-FOV)
        lines_per_cycle = int(self.dataFile.header["linesPerCycle"])
        num_cycles = int(self.dataFile.numCycles)
        if lines_per_cycle == 0 or num_cycles == 0:
            return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64)

        if line_timestamps is None:
            ts_grid = self.dataFile.getLineTimestamps()
        else:
            ts_grid = np.asarray(line_timestamps, dtype=np.float64)
            if ts_grid.ndim == 1:
                ts_grid = ts_grid.reshape((lines_per_cycle, num_cycles), order="F")

        # valid_ids is already sorted from np.unique
        weights_by_valid = np.array(
            [
                float(cnt) / float(sp_count_map[int(sp)])
                if sp_count_map.get(int(sp), 0) > 0
                else 1.0
                for sp, cnt in zip(valid_ids, valid_counts)
            ],
            dtype=np.float64,
        )
        all_unit_weights = bool(np.allclose(weights_by_valid, 1.0))

        first_cycle_offset_samples = int(self.dataFile.header["firstCycleOffsetBytes"]) // 2
        ch_mult = int(self.chIdx) - 1

        # Collect active lines for self.zIdx
        active_lines = []
        total_weight = 0.0
        for lineIdx in range(len(self.dataFile.lineSuperPixelIDs)):
            if int(self.dataFile.lineFastZIdxs[lineIdx]) != int(self.zIdx):
                continue
            raw_sp = self.dataFile.lineSuperPixelIDs[lineIdx]
            if isinstance(raw_sp, list):
                sp_ids = raw_sp[0] if len(raw_sp) > 0 else np.empty(0, dtype=np.uint32)
            elif getattr(raw_sp, "ndim", 1) > 1:
                sp_ids = raw_sp[0] if raw_sp.size > 0 else np.empty(0, dtype=np.uint32)
            else:
                sp_ids = np.asarray(raw_sp).ravel()

            n_sp = int(sp_ids.size)
            if n_sp == 0:
                continue

            pos = np.searchsorted(valid_ids, sp_ids, side="left")
            in_bounds = pos < valid_ids.size
            matched = np.zeros(n_sp, dtype=bool)
            matched[in_bounds] = valid_ids[pos[in_bounds]] == sp_ids[in_bounds]
            if not np.any(matched):
                continue

            rel_start = (
                int(self.dataFile.lineDataStartIdxs[lineIdx])
                - 1
                + n_sp * ch_mult
                - first_cycle_offset_samples
            )
            full_line = bool(np.all(matched))
            if full_line and all_unit_weights:
                active_lines.append((lineIdx, rel_start, n_sp, None, None))
                total_weight += float(n_sp)
            else:
                m_idx = np.flatnonzero(matched)
                m_w = weights_by_valid[pos[m_idx]]
                active_lines.append((lineIdx, rel_start, n_sp, m_idx, m_w))
                total_weight += float(np.sum(m_w))

        if not active_lines:
            return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64)

        sub_files = getattr(self.dataFile, "hDataFiles", None)
        if sub_files is None:
            sub_files = [self.dataFile]

        int16_min = np.iinfo(np.int16).min
        vals = np.zeros(num_cycles, dtype=np.float64)
        cyc_offset = 0
        for df in sub_files:
            n_cyc = int(df.numCycles)
            if n_cyc == 0:
                continue
            f_first = int(df.header["firstCycleOffsetBytes"]) // 2
            f_stride = int(df.header["bytesPerCycle"]) // 2
            cyc_view = df.rawData[f_first : f_first + n_cyc * f_stride].reshape(n_cyc, f_stride)
            chunk_sum = np.zeros(n_cyc, dtype=np.float64)
            for _, rel_start, n_sp, m_idx, m_w in active_lines:
                block = cyc_view[:, rel_start : rel_start + n_sp]
                if m_idx is None:
                    # Match MATLAB TracePixel.m: zero out intmin('int16') (-32768) sentinel pixels
                    valid_mask = block != int16_min
                    chunk_sum += np.where(valid_mask, block, 0).sum(axis=1, dtype=np.float64)
                else:
                    sub = block[:, m_idx]
                    valid_mask = sub != int16_min
                    chunk_sum += np.where(valid_mask, sub, 0) @ m_w
            vals[cyc_offset : cyc_offset + n_cyc] = chunk_sum
            cyc_offset += n_cyc

        if aggregation == "weighted_mean" and total_weight > 0:
            vals /= total_weight

        active_line_idxs = np.array([entry[0] for entry in active_lines], dtype=np.int64)
        timestamps_s = np.mean(ts_grid[active_line_idxs, :], axis=0)
        return timestamps_s, vals


    def getRawSuperPixel(self,superpixel=1):
        """
        Obtains the raw data for a specific superpixel.

        Parameters
        ----------
        superpixel : int, optional
            The superpixel index to retrieve data for (default is 1).

        Returns
        -------
        list
            A list of raw data for the specified superpixel.
        """
        for j in self.TracePixels:
            if not j.loaded:
                print("You have not loaded the trace properly!")
                break 

        rawlist=[]

        # Loop through the data, see if it is volumetric or not
        # This is for non volumetric
        if len(self.TracePixels[superpixel].data[0]) == 1:
            for i in range(len(self.TracePixels[superpixel].data)):
                rawlist.append(self.TracePixels[superpixel].data[i])
            return rawlist

        # This is for volumetric
        else:
            for i in range(len(self.TracePixels[superpixel].data)):
                for j in range(len(self.TracePixels[superpixel].data[i])):
                    rawlist.append(self.TracePixels[superpixel].data[i][j])
            return rawlist

    
    def getRawAverageSuperPixel(self,superpixel=1):
        """
        Obtains the averaged raw data for a specific superpixel (volumetric trace only).

        Parameters
        ----------
        superpixel : int, optional
            The superpixel index to retrieve data for (default is 1).

        Returns
        -------
        list
            A list of averaged raw data for the specified superpixel.
        """
        rawlist = []

        # Sanity check for inputs
        for j in self.TracePixels:
            if not j.loaded:
                print("You have not loaded the trace properly!")
                break 

            if len(self.TracePixels[superpixel].data[0]) == 1:
                print("This is not a volumetric trace!")
                break

        # Loading the average of the superpixel in volumetric trace
        else:
            for i in range(len(self.TracePixels[superpixel].data)):
                average=0
                for j in range(len(self.TracePixels[superpixel].data[i])):
                    average+=self.TracePixels[superpixel].data[i][j]
                average=round(average/3)
                rawlist.append(average)
            return rawlist

    
    # A function that stores the order of the superpixel in an roi. How it is stored and retrieved from the memory is unordered
    def orderadjust(self):
        """
        Adjusts the order of the TracePixels based on their y-index.

        Returns
        -------
        None
        """
        
        # Here we are using math to calculate the y index of the data
        for pixels in self.TracePixels:
            pixels.y =(pixels.superPixelId - 1024000) % 1280

        # Sorting the data according to y index
        ordered_trace = sorted(self.TracePixels, key=lambda trace_pixel:trace_pixel.y)

        # Replacing nonordered data here
        self.TracePixels = ordered_trace


    def _get_z_replacement_lookup(self):
        """Return cached sorted replacement map and superpixel pixel counts for ``self.zIdx``."""
        cache = getattr(self.dataFile, "_z_replacement_cache", None)
        if cache is None:
            cache = {}
            try:
                self.dataFile._z_replacement_cache = cache
            except AttributeError:
                pass

        if self.zIdx in cache:
            return cache[self.zIdx]

        dmdNumPix = int(
            self.dataFile.header["dmdPixelsPerRow"]
            * self.dataFile.header["dmdPixelsPerColumn"]
        )
        raw_map = self.dataFile.zPixelReplacementMaps[self.zIdx - 1]
        if raw_map is None or len(raw_map) == 0:
            pixelReplacementMap = np.zeros((2, 0), dtype=np.uint32)
        else:
            pixelReplacementMap = np.array(raw_map, copy=True)
            if pixelReplacementMap.ndim == 1:
                if pixelReplacementMap.size % 2 == 0:
                    pixelReplacementMap = pixelReplacementMap.reshape((2, -1))
                else:
                    raise ValueError(
                        f"Unexpected 1D pixelReplacementMap with odd length: {pixelReplacementMap.size}"
                    )
            elif pixelReplacementMap.ndim == 2 and pixelReplacementMap.shape[0] != 2:
                if pixelReplacementMap.shape[1] == 2:
                    pixelReplacementMap = pixelReplacementMap.T
                else:
                    raise ValueError(
                        f"Unexpected shape for pixelReplacementMap: {pixelReplacementMap.shape}"
                    )

        if pixelReplacementMap.shape[1] > 0:
            intMask = pixelReplacementMap[1, :] >= dmdNumPix
            if np.any(intMask):
                pixelReplacementMap[0, intMask] = pixelReplacementMap[0, intMask] + dmdNumPix

            src = pixelReplacementMap[0]
            dst = pixelReplacementMap[1]
            order = np.argsort(src, kind="stable")
            src_sorted = src[order]
            dst_sorted = dst[order]
            sp_ids, sp_counts = np.unique(dst, return_counts=True)
            sp_count_map = dict(zip(sp_ids.tolist(), sp_counts.tolist()))
        else:
            src_sorted = np.empty(0, dtype=np.uint32)
            dst_sorted = np.empty(0, dtype=np.uint32)
            sp_count_map = {}

        entry = (src_sorted, dst_sorted, sp_count_map)
        cache[self.zIdx] = entry
        return entry

    def _get_superpixel_line_index(self):
        """Build and cache ``{zIdx: {superPixelId: (lineIdxs, baseByteOffsets, chStrides)}}``."""
        index = getattr(self.dataFile, "_superpixel_line_index", None)
        if index is not None:
            return index

        first_cycle_offset = int(self.dataFile.header["firstCycleOffsetBytes"])
        index = {}
        for lineIdx in range(len(self.dataFile.lineSuperPixelIDs)):
            z = int(self.dataFile.lineFastZIdxs[lineIdx])
            rawLineSuperPixels = self.dataFile.lineSuperPixelIDs[lineIdx]
            if isinstance(rawLineSuperPixels, list):
                lineSuperPixelIDs = (
                    rawLineSuperPixels[0]
                    if len(rawLineSuperPixels) > 0
                    else np.array([], dtype=np.uint32)
                )
            elif getattr(rawLineSuperPixels, "ndim", 1) > 1:
                lineSuperPixelIDs = (
                    rawLineSuperPixels[0]
                    if rawLineSuperPixels.size > 0
                    else np.array([], dtype=np.uint32)
                )
            else:
                lineSuperPixelIDs = np.asarray(rawLineSuperPixels).ravel()

            n_sp = int(lineSuperPixelIDs.size)
            if n_sp == 0:
                continue

            z_dict = index.setdefault(z, {})
            line_start_bytes = int(self.dataFile.lineDataStartIdxs[lineIdx]) * 2
            ch_stride = n_sp * 2

            uniq_ids, first_pos = np.unique(lineSuperPixelIDs, return_index=True)
            for sp_id, pos in zip(uniq_ids.tolist(), first_pos.tolist()):
                base_offset = int(pos * 2 + line_start_bytes - first_cycle_offset)
                rec = z_dict.get(sp_id)
                if rec is None:
                    z_dict[sp_id] = ([lineIdx], [base_offset], [ch_stride])
                else:
                    rec[0].append(lineIdx)
                    rec[1].append(base_offset)
                    rec[2].append(ch_stride)

        try:
            self.dataFile._superpixel_line_index = index
        except AttributeError:
            pass
        return index

    def getTracePixels(self, pixelIdxs):
        """
        Sets up the initial TracePixel fields and returns the TracePixels with new and existing TracePixels.

        Parameters
        ----------
        pixelIdxs : np.ndarray
            An array of pixel indices to set up TracePixels for.

        Returns
        -------
        list
            A list of TracePixel objects.
        """
        pixelIDs = np.unique(np.asarray(pixelIdxs, dtype=np.int64)) - 1
        src_sorted, dst_sorted, sp_count_map = self._get_z_replacement_lookup()

        if pixelIDs.size > 0 and src_sorted.size > 0:
            pos = np.searchsorted(src_sorted, pixelIDs, side="left")
            in_bounds = pos < src_sorted.size
            matched = np.zeros(pixelIDs.shape, dtype=bool)
            matched[in_bounds] = src_sorted[pos[in_bounds]] == pixelIDs[in_bounds]
            validSuperPixelIDs = dst_sorted[pos[matched]]
            validSuperPixelIDs, validCounts = np.unique(validSuperPixelIDs, return_counts=True)
        else:
            validSuperPixelIDs = np.empty(0, dtype=np.uint32)
            validCounts = np.empty(0, dtype=np.int64)

        existingSuperPixelIDs = [pixel.superPixelId for pixel in self.TracePixels]
        if existingSuperPixelIDs and validSuperPixelIDs.size > 0:
            _, ia, ib = np.intersect1d(
                validSuperPixelIDs, existingSuperPixelIDs, return_indices=True
            )
            validSuperPixelIDs = np.delete(validSuperPixelIDs, ia)
            validCounts = np.delete(validCounts, ia)
            ExistingTracePixels = [self.TracePixels[i] for i in ib]
        else:
            ExistingTracePixels = []

        line_index = self._get_superpixel_line_index()
        z_lookup = line_index.get(int(self.zIdx), {})
        ch_offset_mult = int(self.chIdx) - 1

        file_name = self.dataFile.filename
        bytes_per_cycle = self.dataFile.header["bytesPerCycle"]
        first_cycle_offset = self.dataFile.header["firstCycleOffsetBytes"]
        num_cycles = self.dataFile.numCycles
        lines_per_cycle = self.dataFile.header["linesPerCycle"]

        NewTracePixels = []
        for sp_id, sel_count in zip(validSuperPixelIDs, validCounts):
            tp = TracePixel()
            tp.fileName = file_name
            tp.bytesPerCycle = bytes_per_cycle
            tp.firstCycleOffsetBytes = first_cycle_offset
            tp.numCycles = num_cycles
            tp.linesPerCycle = lines_per_cycle
            tp.superPixelId = sp_id
            tp.superPixelNumPixels = sp_count_map.get(int(sp_id), 0)
            tp.superPixelNumPixelsSelected = sel_count

            rec = z_lookup.get(int(sp_id))
            if rec is not None:
                l_idxs, base_offs, ch_strides = rec
                tp.lineIdxs = list(l_idxs)
                tp.byteOffsets = [
                    b + s * ch_offset_mult for b, s in zip(base_offs, ch_strides)
                ]

            NewTracePixels.append(tp)

        NewTracePixels.extend(ExistingTracePixels)
        return NewTracePixels


def ismembc2(A, B):
    """
    Fast vectorized membership test returning first-occurrence indices in B for elements of A.
    """
    A = np.asarray(A)
    B = np.asarray(B)
    if A.size == 0 or B.size == 0:
        return []
    order = np.argsort(B, kind="stable")
    sorted_B = B[order]
    pos = np.searchsorted(sorted_B, A, side="left")
    in_bounds = pos < sorted_B.size
    matched = np.zeros(A.shape, dtype=bool)
    matched[in_bounds] = sorted_B[pos[in_bounds]] == A[in_bounds]
    return order[pos[matched]].tolist()
