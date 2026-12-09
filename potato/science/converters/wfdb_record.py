"""PhysioNet WFDB records (``.hea`` header plus ``.dat`` signal files).

Read through the ``wfdb`` library (MIT), installed with
``pip install 'potato-annotation[signals]'``. The item names the header
file (``mitdb/100.hea``); the signal files it lists must sit in the same
directory, and a header that names a file anywhere else (a path with a
directory part) is refused before ``wfdb`` opens anything.

* Samples are read a window at a time (``wfdb.rdrecord`` with ``sampfrom`` /
  ``sampto``), so a long Holter record is never loaded whole.
* Channels with several samples per frame are read at the frame rate
  (``smooth_frames``), so every channel has the record's ``fs``.
* Multi-segment records (a header listing segments) are not supported; join
  them first, e.g. ``wfdb.rdrecord(name).wrsamp()``.
* Annotations: when ``<record>.<annotation_extension>`` exists (default
  ``atr``), each beat or event annotation becomes a point event labelled
  with its symbol (``N``, ``V``, ``A``, ...). Rhythm annotations (symbol
  ``+`` with an aux note such as ``(AFIB``) become intervals labelled with
  the rhythm (``AFIB``), from that annotation to the next rhythm change or
  the end of the record. Labelled waveform boundaries (``(`` and ``)``
  with the same aux note, as the ``wfdb_atr`` export writes them) become an
  interval with that label; a comment annotation (``"``) becomes a point
  event labelled with its text. An aux note ending ``@@<channel>`` puts the
  annotation on that channel.
* The record's base date and time are kept on the server only, and the
  header's comment lines (age, sex, diagnoses in many databases) are not read.
"""

from __future__ import annotations

import os
from typing import List, Optional

from potato.science.signals import Channel, SignalError, SignalRecording

#: Total size of a record's signal files above which it is refused.
DEFAULT_MAX_BYTES = 2 * 1024 ** 3


def _wfdb():
    try:
        import wfdb  # noqa: F401
    except ImportError as e:
        from potato.science.converters import ConverterUnavailable
        raise ConverterUnavailable(
            "Reading WFDB records needs the wfdb library, which is not installed. "
            "Install it with: pip install 'potato-annotation[signals]'") from e
    return wfdb


def _check_header_files(header_path: str) -> List[str]:
    """The signal file names a header lists, refused if any leaves its directory.

    Read from the text before ``wfdb`` is called: ``wfdb`` joins these names
    onto the directory, so ``../../x.dat`` would otherwise be opened.
    """
    names = []
    try:
        with open(header_path, "r", encoding="latin-1") as f:
            lines = [ln.strip() for ln in f.read(1_000_000).splitlines()]
    except OSError as e:
        raise SignalError(f"cannot read WFDB header: {e}")
    lines = [ln for ln in lines if ln and not ln.startswith("#")]
    if not lines:
        raise SignalError("WFDB header is empty")
    first = lines[0].split()
    if len(first) < 2:
        raise SignalError("WFDB header's record line needs a record name and a signal count")
    if "/" in first[0]:
        raise SignalError("this is a multi-segment WFDB record, which is not supported; "
                          "join the segments into one record first")
    try:
        n_sig = int(first[1])
    except ValueError:
        raise SignalError(f"WFDB header: signal count {first[1]!r} is not a number")
    if n_sig < 1 or n_sig > 1024:
        raise SignalError(f"WFDB header lists {n_sig} signals; expected 1 to 1024")
    if len(lines) < 1 + n_sig:
        raise SignalError(f"WFDB header lists {n_sig} signals but describes {len(lines) - 1}")
    for ln in lines[1:1 + n_sig]:
        fname = ln.split()[0]
        if fname in ("-", "~"):
            continue
        if os.path.basename(fname) != fname or fname in (".", ".."):
            raise SignalError(f"WFDB header names the signal file '{fname}', outside the "
                              f"record's directory; refused")
        names.append(fname)
    return names


def _split_channel(note: str, names) -> tuple:
    """``(label, channel or None)`` from an aux note ``label@@channel``."""
    if "@@" in note:
        label, channel = note.rsplit("@@", 1)
        if channel in names:
            return label, channel
    return note, None


def annotation_shape(a, fs: float, end: float, names) -> dict:
    """A ``wfdb.rdann`` annotation in the interval_label stored shape.

    *fs* converts sample numbers to seconds, *end* (seconds) closes the last
    rhythm, and *names* are the channels an ``@@channel`` suffix may name.
    """
    events, intervals = [], []
    rhythm, rhythm_start = None, None
    aux = list(a.aux_note or [""] * len(a.sample))
    #: (label, channel) -> start times of '(' boundaries still open.
    open_waves = {}
    for s, sym, note in zip(a.sample, a.symbol, aux):
        t = float(s) / fs
        note = (note or "").strip().rstrip("\x00")
        if sym == "+" and note.startswith("("):
            if rhythm is not None and t > rhythm_start:
                intervals.append({"start": rhythm_start, "end": t, "label": rhythm,
                                  "channel": None, "source": "file"})
            rhythm, rhythm_start = note[1:], t
        elif sym in ("(", ")") and note:
            # A labelled waveform onset/offset pair, as Potato's wfdb_atr
            # export writes an interval: the aux note is the label,
            # with "@@channel" when the interval is on one channel.
            label, channel = _split_channel(note, names)
            key = (label, channel)
            if sym == "(":
                open_waves.setdefault(key, []).append(t)
            elif open_waves.get(key):
                start = open_waves[key].pop()
                if t > start:
                    intervals.append({"start": start, "end": t, "label": label,
                                      "channel": channel, "source": "file"})
        elif sym == '"' and note:
            # A comment annotation: the text is the label.
            label, channel = _split_channel(note, names)
            events.append({"time": t, "label": label, "channel": channel, "source": "file"})
        else:
            label, channel = sym, None
            if note and "@@" in note:
                _l, channel = _split_channel(note, names)
            events.append({"time": t, "label": label, "channel": channel, "source": "file"})
    for (label, channel), starts in open_waves.items():
        for start in starts:
            events.append({"time": start, "label": label, "channel": channel, "source": "file"})
    if rhythm is not None and end > rhythm_start:
        intervals.append({"start": rhythm_start, "end": end, "label": rhythm,
                          "channel": None, "source": "file"})
    intervals.sort(key=lambda x: (x["start"], x["end"]))
    events.sort(key=lambda x: x["time"])
    return {"intervals": intervals, "events": events}


def read_wfdb_annotations(path: str, fs: Optional[float] = None, end: Optional[float] = None,
                          names=(), max_bytes: int = 64 * 1024 ** 2) -> dict:
    """A WFDB annotation file on its own (``100.atr``, ``100.potato``), in the
    stored shape, as ``preannotation_field`` reads it.

    The sampling rate is the one the file records (the ``wfdb_atr`` export
    writes it), else *fs*, the recording's.
    """
    wfdb = _wfdb()
    record, ext = os.path.splitext(path)
    if not ext[1:]:
        raise SignalError(f"{os.path.basename(path)}: a WFDB annotation file is named "
                          f"<record>.<annotator>, such as 100.atr")
    size = os.path.getsize(path)
    if size > max_bytes:
        raise SignalError(f"{os.path.basename(path)} is {size / 1e6:.0f} MB, over the "
                          f"{max_bytes / 1e6:.0f} MB limit for an annotation file")
    try:
        a = wfdb.rdann(record, ext[1:])
    except Exception as e:
        raise SignalError(f"{os.path.basename(path)} could not be read as a WFDB "
                          f"annotation file ({e})")
    rate = float(a.fs) if getattr(a, "fs", None) else (float(fs) if fs else None)
    if not rate:
        raise SignalError(f"{os.path.basename(path)} does not record its sampling rate "
                          f"and the recording has none")
    last = float(max(a.sample)) / rate if len(a.sample) else 0.0
    return annotation_shape(a, rate, end if end is not None else last, set(names))


class WFDBRecording(SignalRecording):
    format = "wfdb"

    def __init__(self, header_path: str, annotation_extension: Optional[str] = "atr",
                 max_bytes: int = DEFAULT_MAX_BYTES) -> None:
        super().__init__()
        wfdb = _wfdb()
        if not header_path.lower().endswith(".hea"):
            raise SignalError("name the WFDB record by its .hea header file")
        directory = os.path.dirname(os.path.abspath(header_path))
        files = _check_header_files(header_path)
        total = 0
        for name in set(files):
            p = os.path.join(directory, name)
            if not os.path.isfile(p):
                raise SignalError(f"WFDB signal file '{name}' named by the header is missing")
            total += os.path.getsize(p)
        if total > max_bytes:
            raise SignalError(f"WFDB record is {total / 1e6:.0f} MB, over the "
                              f"{max_bytes / 1e6:.0f} MB limit for signal files")
        self._record = header_path[:-4]
        try:
            h = wfdb.rdheader(self._record)
        except Exception as e:     # wfdb raises many types for a bad header
            raise SignalError(f"WFDB header could not be read: {e}")
        if getattr(h, "seg_name", None):
            raise SignalError("multi-segment WFDB records are not supported")
        if not h.fs or h.fs <= 0:
            raise SignalError("WFDB header gives no sampling frequency")
        n = int(h.sig_len or 0)
        if n <= 0:
            raise SignalError("WFDB header gives no signal length")
        for i, name in enumerate(h.sig_name or []):
            unit = (h.units or [""] * h.n_sig)[i] if h.units else ""
            self.channels.append(Channel(name=name or f"signal {i + 1}", unit=unit or "",
                                         sampling_rate=float(h.fs), n_samples=n))
            self.set_regular(i, [(0.0, 0, n)])
        names = [c.name for c in self.channels]
        for i, c in enumerate(self.channels):
            if names.count(c.name) > 1:
                c.name = f"{c.name} ({i + 1})"
        if getattr(h, "base_date", None) and getattr(h, "base_time", None):
            self.start_time = f"{h.base_date.isoformat()}T{h.base_time.isoformat()}"
        if annotation_extension:
            ann = f"{self._record}.{annotation_extension}"
            if os.path.isfile(ann):
                self.annotations = self._annotations(wfdb, annotation_extension, float(h.fs), n)

    def _annotations(self, wfdb, ext, fs, n):
        try:
            a = wfdb.rdann(self._record, ext)
        except Exception as e:
            self.warnings.append(f"The .{ext} annotation file could not be read ({e}); "
                                 f"no pre-annotations from it.")
            return {"intervals": [], "events": []}
        return annotation_shape(a, fs, n / fs, {c.name for c in self.channels})

    def _read(self, ch, i0, i1):
        wfdb = _wfdb()
        try:
            r = wfdb.rdrecord(self._record, sampfrom=int(i0), sampto=int(i1), channels=[ch],
                              physical=True, smooth_frames=True)
        except Exception as e:
            raise SignalError(f"WFDB samples could not be read: {e}")
        return r.p_signal[:, 0]


def read_wfdb(path: str, annotation_extension: Optional[str] = "atr",
              max_bytes: int = DEFAULT_MAX_BYTES) -> WFDBRecording:
    """Open a WFDB record by its ``.hea`` header."""
    return WFDBRecording(path, annotation_extension=annotation_extension, max_bytes=max_bytes)
