"""A small DICOM whole-slide image (VL Whole Slide Microscopy, TILED_FULL,
uncompressed RGB) that openslide 4 reads: red runs 0..255 left to right,
green top to bottom, so a pixel's value says where it is."""

import numpy as np

TILE, WIDTH, HEIGHT = 64, 256, 192


def write_dicom_wsi(path, patient_name="Slide^Patient"):
    from pydicom.dataset import Dataset, FileMetaDataset
    from pydicom.sequence import Sequence
    from pydicom.uid import ExplicitVRLittleEndian, generate_uid
    cols, rows = WIDTH // TILE, HEIGHT // TILE
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.77.1.6"
    meta.MediaStorageSOPInstanceUID = generate_uid()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = Dataset()
    ds.file_meta = meta
    ds.SOPClassUID, ds.SOPInstanceUID = meta.MediaStorageSOPClassUID, meta.MediaStorageSOPInstanceUID
    ds.StudyInstanceUID, ds.SeriesInstanceUID = generate_uid(), generate_uid()
    ds.FrameOfReferenceUID = generate_uid()
    ds.Modality, ds.ImageType = "SM", ["ORIGINAL", "PRIMARY", "VOLUME", "NONE"]
    ds.PatientName, ds.PatientID = patient_name, "S1"
    ds.Rows = ds.Columns = TILE
    ds.SamplesPerPixel, ds.PhotometricInterpretation, ds.PlanarConfiguration = 3, "RGB", 0
    ds.BitsAllocated, ds.BitsStored, ds.HighBit, ds.PixelRepresentation = 8, 8, 7, 0
    ds.TotalPixelMatrixColumns, ds.TotalPixelMatrixRows = WIDTH, HEIGHT
    ds.NumberOfFrames, ds.DimensionOrganizationType = cols * rows, "TILED_FULL"
    ds.TotalPixelMatrixFocalPlanes, ds.NumberOfOpticalPaths = 1, 1
    ds.ImagedVolumeWidth, ds.ImagedVolumeHeight = WIDTH * 0.00025, HEIGHT * 0.00025
    ds.ImagedVolumeDepth = 0.001
    shared, measures = Dataset(), Dataset()
    measures.PixelSpacing, measures.SliceThickness = [0.00025, 0.00025], 0.001
    shared.PixelMeasuresSequence = Sequence([measures])
    ds.SharedFunctionalGroupsSequence = Sequence([shared])
    origin = Dataset()
    origin.XOffsetInSlideCoordinateSystem = origin.YOffsetInSlideCoordinateSystem = 0
    ds.TotalPixelMatrixOriginSequence = Sequence([origin])
    optical = Dataset()
    optical.OpticalPathIdentifier, optical.IlluminationColorCodeSequence = "1", Sequence([])
    ds.OpticalPathSequence = Sequence([optical])
    image = np.zeros((HEIGHT, WIDTH, 3), np.uint8)
    image[..., 0] = np.linspace(0, 255, WIDTH)[None, :]
    image[..., 1] = np.linspace(0, 255, HEIGHT)[:, None]
    frames = [image[r * TILE:(r + 1) * TILE, c * TILE:(c + 1) * TILE]
              for r in range(rows) for c in range(cols)]
    ds.PixelData = np.stack(frames).tobytes()
    ds.save_as(str(path), enforce_file_format=True)
    return image
