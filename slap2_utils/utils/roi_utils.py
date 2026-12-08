import numpy as np
import tifffile
import json

def _fill_roi_mask(mask, roi):
    """Fill a 2D ``(dmdPixelsPerColumn, dmdPixelsPerRow)`` mask for a ``slapROI``."""
    roi_shape = np.asarray(roi.shapeData)
    n_rows, n_cols = mask.shape

    if getattr(roi, "roiType", None) == "RectangleRoi" or (
        roi_shape.ndim == 2 and roi_shape.shape[0] == 4 and roi_shape.shape[1] == 1
    ):
        # MATLAB RectangleRoi shapeData is [x, y, width, height] (1-based)
        vals = roi_shape.ravel().astype(float)
        x0 = max(0, int(np.floor(vals[0])) - 1)
        y0 = max(0, int(np.floor(vals[1])) - 1)
        w = max(0, int(np.round(vals[2])))
        h = max(0, int(np.round(vals[3])))
        x1 = min(n_cols, x0 + w)
        y1 = min(n_rows, y0 + h)
        mask[y0:y1, x0:x1] = True if mask.dtype == bool else 1
        return mask

    rows = np.clip(roi_shape[0].astype(int) - 1, 0, n_rows - 1)
    cols = np.clip(roi_shape[1].astype(int) - 1, 0, n_cols - 1)
    mask[rows, cols] = True if mask.dtype == bool else 1
    return mask


def roiImg(datafile, idx):
    """Return ROI coordinates as a 2D array.

    The function returns a 2D array where pixels belonging to the ROI are marked with 1, 
    and all other pixels are marked with 0.

    Parameters
    ----------
    datafile : ``SLAP2_Utils Datafile Object``
        The datafile containing metadata and header information.
    idx : int
        Index value of the ROI in the ROI list.

    Returns
    -------
    img : ``np.array``
        A 2D array with integers 0 or 1 indicating pixels belonging to the ROI.
    """
    roi = datafile.metaData.AcquisitionContainer.ROIs[idx]
    img = np.zeros((int(datafile.header['dmdPixelsPerColumn']),
                     int(datafile.header['dmdPixelsPerRow'])), dtype=np.uint32)
    return _fill_roi_mask(img, roi)



def roiBoolean(datafile, idx):
    """Return ROI coordinates as a 2D array of booleans.

    The function returns a 2D array where pixels belonging to the ROI are marked with True,
    and all other pixels are marked with False. This format is used in the trace function.

    Parameters
    ----------
    datafile : ``SLAP2_Utils Datafile Object``
        The datafile containing metadata and header information.
    idx : int
        Index value of the ROI in the ROI list.

    Returns
    -------
    booleanPixels : ``np.array``
        A 2D array with booleans indicating pixels belonging to the ROI.
    """
    roi = datafile.metaData.AcquisitionContainer.ROIs[idx]
    booleanPixels = np.full((int(datafile.header['dmdPixelsPerColumn']),
                                int(datafile.header['dmdPixelsPerRow'])),
                                False, dtype=bool)
    return _fill_roi_mask(booleanPixels, roi)

def roiLabels(datafile, refStackPath=None):
    """Return ROI labels as a 3D array with each plane representing a Z-stack.

    The function returns a 3D array where each plane represents a slice in a Z-stack, and labels indicate different ROIs. 
    If a reference stack is provided, the function can use it for generating ROI labels.

    Parameters
    ----------
    datafile : ``SLAP2_Utils Datafile Object``
        The datafile containing metadata and ROI information.
    refstack :  str or ``Path``, ``optional``
        Reference stack to use for generating ROI labels. Default is None.

    Returns
    -------
    roiLabels : ``np.array``
        A 3D array with each plane representing a Z-stack and labels indicating different ROIs.
    """
    if type(refStackPath)==type(None):
        roiLabels = np.zeros((len(datafile.fastZs),
                            int(datafile.header['dmdPixelsPerColumn']),
                            int(datafile.header['dmdPixelsPerRow'])))

        for lbl, roi in enumerate(datafile.metaData.AcquisitionContainer.ROIs):
            roi_shape = roi.shapeData
            z = roi.z
            plane = datafile.fastZs.index(roi.z)
            roiLabels[plane, :, :][roi_shape[0].astype('int')-1,roi_shape[1].astype('int')-1]= lbl+1
        roiLabels = roiLabels.astype(int)
        return  roiLabels
    else:
        try:
            _stackData = tifffile.tiffcomment(refStackPath)
            _stackInfo = json.loads(_stackData)
            zPosition = _stackInfo['zsAbsolute']
            if isinstance(zPosition, float):
                zPosition = [zPosition] 
                        
            stack = tifffile.imread(refStackPath)
            shape = stack.shape
                        
        except:
            print('Not a SLAP2 Ref Stack')
            return None
        roiLabels = np.zeros((len(zPosition), shape[1], shape[2]) if isinstance(shape, (list, tuple)) else default_shape, dtype=int)
        for lbl, roi in enumerate(datafile.metaData.AcquisitionContainer.ROIs):
            roi_shape = roi.shapeData
            z = roi.z
            plane = zPosition.index(roi.z)
            roiLabels[plane, :, :][roi_shape[0].astype('int')-1,roi_shape[1].astype('int')-1]= lbl+1
            roiLabels = roiLabels.astype(int)
        return roiLabels
