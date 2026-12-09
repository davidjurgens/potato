"""EEGLAB datasets (``.set``, with the samples inline or in a ``.fdt`` file).

* MATLAB v5/v7 ``.set`` files are read with ``scipy.io.loadmat`` (SciPy is a
  core dependency). MATLAB v7.3 files are HDF5 and are read with ``h5py``,
  installed with ``pip install 'potato-annotation[signals]'``.
* The ``EEG`` structure may be one variable (``EEG``) or its fields saved as
  separate variables, as newer EEGLAB versions do.
* Samples: ``EEG.data`` holds them, or names a ``.fdt`` file (float32,
  little-endian, sample by sample) that must sit beside the ``.set``; a name
  with a directory part is refused. A ``.fdt`` file is memory-mapped.
* Channel names come from ``EEG.chanlocs.labels``; the unit is µV, EEGLAB's
  convention (the format stores none).
* Epoched datasets (``trials > 1``) are shown as one epoch after another,
  with a warning saying so; times are seconds from the first epoch's start.
* Events: ``EEG.event`` entries become pre-annotations, labelled with their
  ``type``. ``latency`` (1-based samples) gives the time; a ``duration`` of
  more than one sample makes an interval, otherwise a point event.
  ``boundary`` events (where data was removed) are point events, since their
  duration counts samples no longer in the file.
* Subject, group, session, set name, comments and the ``etc`` field are not
  read.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from potato.science.signals import Channel, SignalError, SignalRecording

DEFAULT_MAX_BYTES = 2 * 1024 ** 3
#: Largest .set read into memory (the samples inline).
MAX_INLINE_BYTES = 512 * 1024 ** 2
MAX_CHANNELS = 1024


def _h5py():
    try:
        import h5py  # noqa: F401
    except ImportError as e:
        from potato.science.converters import ConverterUnavailable
        raise ConverterUnavailable(
            "Reading MATLAB v7.3 EEGLAB files needs the h5py library, which is not installed. "
            "Install it with: pip install 'potato-annotation[signals]'") from e
    return h5py


def _is_hdf5(path: str) -> bool:
    with open(path, "rb") as f:
        head = f.read(1024)
    # MATLAB v7.3 files have a 512-byte user block before the HDF5 signature.
    return b"\x89HDF\r\n\x1a\n" in head[:8] or head[512:520] == b"\x89HDF\r\n\x1a\n"


def _scalar(value, what: str) -> float:
    import numpy as np
    try:
        arr = np.asarray(value, dtype=np.float64).reshape(-1)
        return float(arr[0])
    except (TypeError, ValueError, IndexError):
        raise SignalError(f"EEGLAB field {what} is not a number")


# ---------------------------------------------------------------------------
# MATLAB v5 (scipy)
# ---------------------------------------------------------------------------

def _load_v5(path: str) -> Dict[str, Any]:
    import scipy.io
    try:
        mat = scipy.io.loadmat(path, squeeze_me=True, struct_as_record=False,
                               chars_as_strings=True, mat_dtype=False)
    except Exception as e:      # scipy raises several types for a bad file
        raise SignalError(f"the .set file could not be read as a MATLAB file: {e}")
    eeg = mat.get("EEG")
    if eeg is not None and hasattr(eeg, "_fieldnames"):
        return {name: getattr(eeg, name) for name in eeg._fieldnames}
    return {k: v for k, v in mat.items() if not k.startswith("__")}


def _structs(value) -> List[Any]:
    """A MATLAB struct array as a Python list of structs (scipy shape)."""
    import numpy as np
    if value is None:
        return []
    if hasattr(value, "_fieldnames"):
        return [value]
    if isinstance(value, np.ndarray):
        return [v for v in value.reshape(-1) if hasattr(v, "_fieldnames")]
    return []


def _text(value) -> str:
    import numpy as np
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, np.ndarray):
        if value.size == 0:
            return ""
        if value.dtype.kind in "US":
            return " ".join(str(x) for x in value.reshape(-1)).strip()
        if value.size == 1:
            value = value.reshape(-1)[0]
        else:
            return ""
    if isinstance(value, float) and value == int(value):
        return str(int(value))
    return str(value).strip()


def _number(value) -> Optional[float]:
    import numpy as np
    try:
        arr = np.asarray(value, dtype=np.float64).reshape(-1)
    except (TypeError, ValueError):
        return None
    if arr.size == 0 or not np.isfinite(arr[0]):
        return None
    return float(arr[0])


def _fields_v5(eeg: Dict[str, Any]) -> Dict[str, Any]:
    labels = [_text(getattr(c, "labels", "")) for c in _structs(eeg.get("chanlocs"))]
    events = []
    for e in _structs(eeg.get("event")):
        events.append({"type": _text(getattr(e, "type", "")),
                       "latency": _number(getattr(e, "latency", None)),
                       "duration": _number(getattr(e, "duration", None))})
    data = eeg.get("data")
    return {"nbchan": eeg.get("nbchan"), "pnts": eeg.get("pnts"), "trials": eeg.get("trials", 1),
            "srate": eeg.get("srate"), "labels": labels, "events": events,
            "data": data if not isinstance(data, str) else None,
            "datafile": data if isinstance(data, str) else None}


# ---------------------------------------------------------------------------
# MATLAB v7.3 (HDF5)
# ---------------------------------------------------------------------------

def _h5_value(f, node):
    """A MATLAB value stored in HDF5: text, a number array, or None."""
    import numpy as np
    h5py = _h5py()
    if isinstance(node, h5py.Reference):
        node = f[node]
    if not isinstance(node, h5py.Dataset):
        return None
    attrs = node.attrs
    if attrs.get("MATLAB_empty", 0):
        return None
    cls = attrs.get("MATLAB_class", b"")
    cls = cls.decode() if isinstance(cls, bytes) else str(cls)
    arr = node[()]
    if cls == "char":
        return "".join(chr(int(c)) for c in np.asarray(arr).T.reshape(-1) if int(c)).strip()
    if node.dtype.kind == "O":
        return [_h5_value(f, r) for r in np.asarray(arr).T.reshape(-1)]
    return np.asarray(arr)


def _h5_struct_array(f, group, field: str) -> List[Any]:
    """``group[field]`` for every element of a struct array stored as a group."""
    h5py = _h5py()
    import numpy as np
    if group is None or field not in group:
        return []
    node = group[field]
    if isinstance(node, h5py.Dataset) and node.dtype.kind == "O":
        return [_h5_value(f, r) for r in np.asarray(node[()]).T.reshape(-1)]
    value = _h5_value(f, node)
    if value is None:
        return []
    if isinstance(value, np.ndarray):
        return list(value.T.reshape(-1))
    return [value]


def _fields_h5(path: str) -> Dict[str, Any]:
    h5py = _h5py()
    import numpy as np
    try:
        f = h5py.File(path, "r")
    except OSError as e:
        raise SignalError(f"the .set file could not be read as a MATLAB v7.3 file: {e}")
    with f:
        root = f["EEG"] if "EEG" in f and isinstance(f["EEG"], h5py.Group) else f

        def get(name):
            return _h5_value(f, root[name]) if name in root else None

        chanlocs = root.get("chanlocs") if "chanlocs" in root else None
        labels = [(_text(x) if not isinstance(x, str) else x)
                  for x in _h5_struct_array(f, chanlocs if isinstance(chanlocs, h5py.Group) else None,
                                            "labels")]
        ev = root.get("event") if "event" in root else None
        ev = ev if isinstance(ev, h5py.Group) else None
        types = _h5_struct_array(f, ev, "type")
        lats = _h5_struct_array(f, ev, "latency")
        durs = _h5_struct_array(f, ev, "duration")
        events = []
        for i, t in enumerate(types):
            events.append({"type": t if isinstance(t, str) else _text(t),
                           "latency": _number(lats[i]) if i < len(lats) else None,
                           "duration": _number(durs[i]) if i < len(durs) else None})
        data = get("data")
        out = {"nbchan": get("nbchan"), "pnts": get("pnts"), "trials": get("trials"),
               "srate": get("srate"), "labels": labels, "events": events,
               "data": None, "datafile": None}
        if isinstance(data, str):
            out["datafile"] = data
        elif isinstance(data, np.ndarray):
            # MATLAB is column-major: an nbchan x samples matrix reads as
            # samples x nbchan here.
            out["data"] = data.T
        return out


# ---------------------------------------------------------------------------
# The recording
# ---------------------------------------------------------------------------

class EEGLABRecording(SignalRecording):
    format = "eeglab"

    def __init__(self, path: str, max_bytes: int = DEFAULT_MAX_BYTES) -> None:
        super().__init__()
        import numpy as np
        if not path.lower().endswith(".set"):
            raise SignalError("name the EEGLAB dataset by its .set file")
        size = os.path.getsize(path)
        if size > min(max_bytes, MAX_INLINE_BYTES):
            raise SignalError(f"{os.path.basename(path)} is {size / 1e6:.0f} MB, over the "
                              f"{min(max_bytes, MAX_INLINE_BYTES) / 1e6:.0f} MB limit for .set "
                              f"files; save the samples to a .fdt file in EEGLAB")
        if _is_hdf5(path):
            fields = _fields_h5(path)
            self.format = "eeglab-v7.3"
        else:
            fields = _fields_v5(_load_v5(path))
        if fields["srate"] is None or fields["nbchan"] is None:
            raise SignalError("this .set file has no EEG.srate or EEG.nbchan; it is not an "
                              "EEGLAB dataset")
        fs = _scalar(fields["srate"], "srate")
        nch = int(_scalar(fields["nbchan"], "nbchan"))
        trials = int(_scalar(fields["trials"], "trials")) if fields["trials"] is not None else 1
        if not fs > 0:
            raise SignalError("EEGLAB srate must be positive")
        if not 1 <= nch <= MAX_CHANNELS:
            raise SignalError(f"EEGLAB nbchan is {nch}; expected 1 to {MAX_CHANNELS}")
        if fields["datafile"]:
            name = fields["datafile"].strip()
            if os.path.basename(name.replace("\\", "/")) != name or name in (".", ".."):
                raise SignalError(f"the .set file names the data file '{name}', outside its "
                                  f"directory; refused")
            fdt = os.path.join(os.path.dirname(os.path.abspath(path)), name)
            if not os.path.isfile(fdt):
                # EEGLAB renames the .fdt with the .set; fall back to the same stem.
                alt = os.path.splitext(os.path.abspath(path))[0] + ".fdt"
                if not os.path.isfile(alt):
                    raise SignalError(f"the EEGLAB data file '{name}' named by the .set "
                                      f"file is missing")
                fdt = alt
            fsize = os.path.getsize(fdt)
            if fsize > max_bytes:
                raise SignalError(f"{os.path.basename(fdt)} is {fsize / 1e6:.0f} MB, over the "
                                  f"{max_bytes / 1e6:.0f} MB limit for signal files")
            n = fsize // (4 * nch)
            if n == 0:
                raise SignalError("the EEGLAB .fdt file holds no complete sample")
            self._data = np.memmap(fdt, dtype="<f4", mode="r", shape=(n, nch))
        elif fields["data"] is not None:
            data = np.asarray(fields["data"], dtype=np.float64)
            if data.ndim == 3:          # nbchan x pnts x trials
                data = data.reshape(data.shape[0], -1, order="F")
            if data.ndim == 1:
                data = data.reshape(1, -1)
            if data.ndim != 2:
                raise SignalError("EEGLAB EEG.data must be channels x samples")
            if data.shape[0] != nch and data.shape[1] == nch:
                data = data.T
            if data.shape[0] != nch:
                raise SignalError(f"EEGLAB EEG.data has {data.shape[0]} rows but nbchan is {nch}")
            self._data = np.ascontiguousarray(data.T)     # samples x channels
            n = self._data.shape[0]
        else:
            raise SignalError("this .set file holds no samples and names no .fdt file")
        if trials > 1:
            pnts = int(_scalar(fields["pnts"], "pnts")) if fields["pnts"] is not None else n // trials
            self.warnings.append(f"This dataset has {trials} epochs of {pnts / fs:g} s, shown "
                                 f"one after another.")
        labels = fields["labels"]
        for i in range(nch):
            name = labels[i] if i < len(labels) and labels[i] else f"Ch{i + 1}"
            self.channels.append(Channel(name=name, unit="µV", sampling_rate=fs, n_samples=n))
            self.set_regular(i, [(0.0, 0, n)])
        names = [c.name for c in self.channels]
        for i, c in enumerate(self.channels):
            if names.count(c.name) > 1:
                c.name = f"{c.name} ({i + 1})"
        self.annotations = self._events(fields["events"], fs, n)

    @staticmethod
    def _events(raw, fs, n):
        intervals, events = [], []
        for e in raw:
            label = (e.get("type") or "").strip()
            lat = e.get("latency")
            if not label or lat is None:
                continue
            t = (lat - 1.0) / fs
            if t < 0 or t > n / fs:
                continue
            dur = e.get("duration") or 0.0
            if dur > 1 and label.lower() != "boundary":
                intervals.append({"start": t, "end": t + dur / fs, "label": label,
                                  "channel": None, "source": "file"})
            else:
                events.append({"time": t, "label": label, "channel": None, "source": "file"})
        intervals.sort(key=lambda x: (x["start"], x["end"]))
        events.sort(key=lambda x: x["time"])
        return {"intervals": intervals, "events": events}

    def _read(self, ch, i0, i1):
        import numpy as np
        return np.asarray(self._data[i0:i1, ch], dtype=np.float64)


def read_eeglab(path: str, max_bytes: int = DEFAULT_MAX_BYTES) -> EEGLABRecording:
    """Open an EEGLAB dataset by its ``.set`` file."""
    return EEGLABRecording(path, max_bytes=max_bytes)
