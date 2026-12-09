"""BrainVision recordings (``.vhdr`` header, ``.vmrk`` markers, binary data file).

Read natively; no third-party library. The item names the ``.vhdr`` header;
the data and marker files it lists must sit in the same directory, and a
header naming a file anywhere else (a path with a directory part) is refused
before anything is opened.

* Binary data only (``DataFormat=BINARY``), as ``INT_16``, ``UINT_16``,
  ``INT_32`` or ``IEEE_FLOAT_32``, little- or big-endian, in multiplexed
  (sample by sample) or vectorized (channel by channel) orientation. The
  file is memory-mapped, so a long recording is never loaded whole.
* Each channel line ``Ch1=Fp1,ref,0.1,µV`` gives the name, reference,
  resolution (physical value per digital step, default 1) and unit
  (default µV). ``\\1`` in a name or description stands for a comma.
* Markers: each marker in the ``.vmrk`` file becomes a pre-annotation. A
  marker longer than one sample becomes an interval, a one-sample marker a
  point event. The label is the marker's description (``S  1``,
  ``eyes closed``), else its type. A marker on one channel keeps that
  channel; channel 0 means all channels. ``New Segment`` markers start a
  recording segment and are not labels.
* The header's ``[Comment]`` section and the date in a ``New Segment``
  marker are never passed on. The recording's start time is kept on the
  server (:attr:`SignalRecording.start_time`) and never sent as a date.
"""

from __future__ import annotations

import os
import re
from typing import Dict, List, Optional, Tuple

from potato.science.signals import Channel, SignalError, SignalRecording

DEFAULT_MAX_BYTES = 2 * 1024 ** 3
MAX_CHANNELS = 1024
_HEADER_BYTES = 4 * 1024 * 1024

_FORMATS = {
    "INT_16": ("i2", 2),
    "UINT_16": ("u2", 2),
    "INT_32": ("i4", 4),
    "IEEE_FLOAT_32": ("f4", 4),
}


def _read_ini(path: str, what: str) -> Tuple[str, Dict[str, Dict[str, str]]]:
    """``(first line, {section: {key: value}})`` of a BrainVision text file.

    Keys keep their case (``Ch1``, ``Mk1``); comment lines start with ``;``.
    The file is UTF-8 when it says ``Codepage=UTF-8`` (Core Data Format 1.0),
    else Latin-1 (older Recorder exports).
    """
    try:
        with open(path, "rb") as f:
            raw = f.read(_HEADER_BYTES + 1)
    except OSError as e:
        raise SignalError(f"cannot read the BrainVision {what}: {e}")
    if len(raw) > _HEADER_BYTES:
        raise SignalError(f"the BrainVision {what} is larger than {_HEADER_BYTES // 1024 ** 2} MB")
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    lines = text.splitlines()
    first = lines[0].strip() if lines else ""
    sections: Dict[str, Dict[str, str]] = {}
    current = None
    for line in lines[1:]:
        s = line.strip()
        if not s or s.startswith(";"):
            continue
        if s.startswith("[") and s.endswith("]"):
            current = s[1:-1].strip()
            sections.setdefault(current, {})
            continue
        if current is None or "=" not in s:
            continue
        key, value = s.split("=", 1)
        sections[current][key.strip()] = value.strip()
    return first, sections


def _sibling(header_path: str, name: str, what: str) -> str:
    """The file ``name`` next to the header, refused if it leaves the directory."""
    name = name.strip()
    base = os.path.splitext(os.path.basename(header_path))[0]
    name = name.replace("$b", base)
    if not name or os.path.basename(name.replace("\\", "/")) != name or name in (".", ".."):
        raise SignalError(f"the BrainVision header names the {what} '{name}', outside the "
                          f"header's directory; refused")
    return os.path.join(os.path.dirname(os.path.abspath(header_path)), name)


def _unescape(text: str) -> str:
    return text.replace("\\1", ",")


def _numbered(section: Dict[str, str], prefix: str) -> List[Tuple[int, str]]:
    out = []
    for key, value in section.items():
        m = re.fullmatch(prefix + r"(\d+)", key, flags=re.IGNORECASE)
        if m:
            out.append((int(m.group(1)), value))
    return sorted(out)


def parse_markers(path: str, fs: float, channel_names: List[str]):
    """``(annotations, first New Segment date or None)`` from a ``.vmrk`` file."""
    first, sections = _read_ini(path, "marker file")
    if "Brain Vision Data Exchange Marker File" not in first and \
            "BrainVision Data Exchange Marker File" not in first:
        raise SignalError("the marker file does not start with the BrainVision marker "
                          "file identification line")
    intervals, events = [], []
    start = None
    for _n, value in _numbered(sections.get("Marker Infos", {}), "Mk"):
        parts = value.split(",")
        if len(parts) < 3:
            continue
        mtype = _unescape(parts[0]).strip()
        desc = _unescape(parts[1]).strip()
        try:
            position = int(parts[2])
            size = int(parts[3]) if len(parts) > 3 and parts[3].strip() else 1
            chan = int(parts[4]) if len(parts) > 4 and parts[4].strip() else 0
        except ValueError:
            continue
        if mtype.lower() == "new segment":
            if start is None and len(parts) > 5 and re.fullmatch(r"\d{14,20}", parts[5].strip()):
                d = parts[5].strip()
                start = f"{d[0:4]}-{d[4:6]}-{d[6:8]}T{d[8:10]}:{d[10:12]}:{d[12:14]}"
            continue
        label = desc or mtype
        if not label:
            continue
        channel = channel_names[chan - 1] if 1 <= chan <= len(channel_names) else None
        t = (position - 1) / fs
        if size > 1:
            intervals.append({"start": t, "end": t + size / fs, "label": label,
                              "channel": channel, "source": "file"})
        else:
            events.append({"time": t, "label": label, "channel": channel, "source": "file"})
    intervals.sort(key=lambda x: (x["start"], x["end"]))
    events.sort(key=lambda x: x["time"])
    return {"intervals": intervals, "events": events}, start


class BrainVisionRecording(SignalRecording):
    format = "brainvision"

    def __init__(self, path: str, max_bytes: int = DEFAULT_MAX_BYTES) -> None:
        super().__init__()
        import numpy as np
        if not path.lower().endswith(".vhdr"):
            raise SignalError("name the BrainVision recording by its .vhdr header file")
        first, s = _read_ini(path, "header")
        if "Data Exchange Header File" not in first:
            raise SignalError("not a BrainVision header: the first line must be "
                              "'Brain Vision Data Exchange Header File Version ...'")
        common = s.get("Common Infos", {})
        binary = s.get("Binary Infos", {})
        fmt = common.get("DataFormat", "BINARY").upper()
        if fmt != "BINARY":
            raise SignalError(f"BrainVision DataFormat={fmt} is not supported; only BINARY data "
                              f"files are read (convert ASCII exports to binary first)")
        try:
            nch = int(common.get("NumberOfChannels", ""))
            interval_us = float(common.get("SamplingInterval", ""))
        except ValueError:
            raise SignalError("the BrainVision header needs NumberOfChannels and "
                              "SamplingInterval (microseconds) in [Common Infos]")
        if not 1 <= nch <= MAX_CHANNELS:
            raise SignalError(f"the BrainVision header says {nch} channels; expected 1 to {MAX_CHANNELS}")
        if not interval_us > 0:
            raise SignalError("the BrainVision SamplingInterval must be positive")
        fs = 1e6 / interval_us
        bformat = binary.get("BinaryFormat", "INT_16").upper()
        if bformat not in _FORMATS:
            raise SignalError(f"BrainVision BinaryFormat={bformat} is not supported; "
                              f"expected one of {', '.join(_FORMATS)}")
        code, width = _FORMATS[bformat]
        big = binary.get("UseBigEndianOrder", "NO").upper() == "YES"
        orientation = common.get("DataOrientation", "MULTIPLEXED").upper()
        if orientation not in ("MULTIPLEXED", "VECTORIZED"):
            raise SignalError(f"BrainVision DataOrientation={orientation} is not supported")
        if "DataFile" not in common:
            raise SignalError("the BrainVision header names no DataFile")
        data_path = _sibling(path, common["DataFile"], "data file")
        if not os.path.isfile(data_path):
            raise SignalError(f"the BrainVision data file '{os.path.basename(data_path)}' "
                              f"named by the header is missing")
        size = os.path.getsize(data_path)
        if size > max_bytes:
            raise SignalError(f"{os.path.basename(data_path)} is {size / 1e6:.0f} MB, over the "
                              f"{max_bytes / 1e6:.0f} MB limit for signal files")
        n = size // (nch * width)
        if n == 0:
            raise SignalError("the BrainVision data file holds no complete sample")
        if size % (nch * width):
            self.warnings.append("The data file does not end on a whole sample; "
                                 "the incomplete sample at the end is not read.")
        chan_lines = dict(_numbered(s.get("Channel Infos", {}), "Ch"))
        self._gain: List[float] = []
        for i in range(nch):
            parts = chan_lines.get(i + 1, "").split(",")
            name = _unescape(parts[0]).strip() if parts and parts[0].strip() else f"Ch{i + 1}"
            resolution = 1.0
            if len(parts) > 2 and parts[2].strip():
                try:
                    resolution = float(parts[2])
                except ValueError:
                    raise SignalError(f"BrainVision channel {name}: resolution {parts[2]!r} "
                                      f"is not a number")
            unit = parts[3].strip() if len(parts) > 3 and parts[3].strip() else "µV"
            self.channels.append(Channel(name=name, unit=unit, sampling_rate=fs, n_samples=n))
            self._gain.append(resolution)
            self.set_regular(i, [(0.0, 0, n)])
        names = [c.name for c in self.channels]
        for i, c in enumerate(self.channels):
            if names.count(c.name) > 1:
                c.name = f"{c.name} ({i + 1})"
        dtype = np.dtype(code).newbyteorder(">" if big else "<")
        shape = (n, nch) if orientation == "MULTIPLEXED" else (nch, n)
        self._data = np.memmap(data_path, dtype=dtype, mode="r", shape=shape)
        self._multiplexed = orientation == "MULTIPLEXED"
        marker = common.get("MarkerFile")
        if marker:
            marker_path = _sibling(path, marker, "marker file")
            if os.path.isfile(marker_path):
                try:
                    self.annotations, self.start_time = parse_markers(
                        marker_path, fs, [c.name for c in self.channels])
                except SignalError as e:
                    self.warnings.append(f"The marker file could not be read ({e}); "
                                         f"no pre-annotations from it.")
            else:
                self.warnings.append(f"The marker file '{os.path.basename(marker_path)}' named "
                                     f"by the header is missing; no pre-annotations from it.")

    def _read(self, ch, i0, i1):
        import numpy as np
        if self._multiplexed:
            raw = self._data[i0:i1, ch]
        else:
            raw = self._data[ch, i0:i1]
        return np.asarray(raw, dtype=np.float64) * self._gain[ch]


def read_brainvision(path: str, max_bytes: int = DEFAULT_MAX_BYTES) -> BrainVisionRecording:
    """Open a BrainVision recording by its ``.vhdr`` header."""
    return BrainVisionRecording(path, max_bytes=max_bytes)


# ---------------------------------------------------------------------------
# Writing (test fixtures only; not used by the server)
# ---------------------------------------------------------------------------

def write_brainvision(header_path: str, channels: List[Dict], fs: float,
                      binary_format: str = "INT_16", orientation: str = "MULTIPLEXED",
                      markers: Optional[List[Tuple]] = None, comment: str = "",
                      big_endian: bool = False) -> None:
    """Write a small BrainVision recording.

    ``channels``: ``[{"name", "unit", "resolution", "data"}]`` (``data`` in
    physical units). ``markers``: ``[(type, description, position, size,
    channel)]`` with 1-based positions; a ``New Segment`` marker with a date
    is written first.
    """
    import numpy as np
    base = os.path.splitext(os.path.basename(header_path))[0]
    directory = os.path.dirname(os.path.abspath(header_path))
    code, _w = _FORMATS[binary_format]
    dtype = np.dtype(code).newbyteorder(">" if big_endian else "<")
    cols = []
    for c in channels:
        digital = np.asarray(c["data"], dtype=np.float64) / c.get("resolution", 1.0)
        if dtype.kind in "iu":
            digital = np.round(digital)
        cols.append(digital.astype(dtype))
    # np.stack returns native byte order; cast back for big-endian files.
    arr = np.stack(cols, axis=1 if orientation == "MULTIPLEXED" else 0).astype(dtype)
    with open(os.path.join(directory, base + ".eeg"), "wb") as f:
        f.write(np.ascontiguousarray(arr).tobytes())
    lines = ["Brain Vision Data Exchange Header File Version 1.0",
             "; Data created for a test", "", "[Common Infos]", "Codepage=UTF-8",
             f"DataFile={base}.eeg", f"MarkerFile={base}.vmrk", "DataFormat=BINARY",
             f"DataOrientation={orientation}", f"NumberOfChannels={len(channels)}",
             f"SamplingInterval={1e6 / fs:g}", "", "[Binary Infos]",
             f"BinaryFormat={binary_format}",
             f"UseBigEndianOrder={'YES' if big_endian else 'NO'}", "", "[Channel Infos]"]
    for i, c in enumerate(channels, start=1):
        lines.append(f"Ch{i}={c['name'].replace(',', chr(92) + '1')},,"
                     f"{c.get('resolution', 1.0):g},{c.get('unit', 'µV')}")
    if comment:
        lines += ["", "[Comment]", comment]
    with open(header_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    mk = ["Brain Vision Data Exchange Marker File, Version 1.0", "", "[Common Infos]",
          "Codepage=UTF-8", f"DataFile={base}.eeg", "", "[Marker Infos]",
          "Mk1=New Segment,,1,1,0,20240315083000000000"]
    for n, (mtype, desc, pos, size, chan) in enumerate(markers or [], start=2):
        mk.append(f"Mk{n}={mtype},{desc.replace(',', chr(92) + '1')},{pos},{size},{chan}")
    with open(os.path.join(directory, base + ".vmrk"), "w", encoding="utf-8") as f:
        f.write("\n".join(mk) + "\n")
