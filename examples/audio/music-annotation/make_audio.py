"""Synthesise the example's two short tracks (CC0: generated here, no samples).

    python examples/audio/music-annotation/make_audio.py

Each track is a click on every beat (higher on the downbeat) under a strummed
sine-tone chord per bar, so the beats, chords, key and sections the data file
gives as the reference are exactly what is heard.
"""

import math
import os
import struct
import wave

RATE = 16000
HERE = os.path.dirname(os.path.abspath(__file__))
NOTE = {"C": 0, "C#": 1, "D": 2, "Eb": 3, "E": 4, "F": 5, "F#": 6, "G": 7, "Ab": 8,
        "A": 9, "Bb": 10, "B": 11}
SHAPE = {"maj": (0, 4, 7), "min": (0, 3, 7), "7": (0, 4, 7, 10)}
TRACKS = {
    "groove_120": {"bpm": 120, "meter": 4, "bars": ["C:maj", "A:min", "F:maj", "G:7"] * 2},
    "waltz_90": {"bpm": 90, "meter": 3, "bars": ["D:maj", "B:min", "G:maj", "A:7"] * 2},
}


def freq(semitone, octave=4):
    return 440.0 * 2 ** ((semitone - 9) / 12 + (octave - 4))


def render(spec):
    beat = 60.0 / spec["bpm"]
    total = beat * spec["meter"] * len(spec["bars"])
    samples = [0.0] * int(total * RATE)
    for bar, chord in enumerate(spec["bars"]):
        root, quality = chord.split(":")
        tones = [freq(NOTE[root] + step) for step in SHAPE[quality]]
        start = bar * spec["meter"] * beat
        for i in range(int(spec["meter"] * beat * RATE)):
            t = i / RATE
            env = 0.18 * math.exp(-t * 1.2)
            v = sum(math.sin(2 * math.pi * f * t) for f in tones) / len(tones)
            samples[int(start * RATE) + i] += env * v
        for b in range(spec["meter"]):
            onset = start + b * beat
            pitch = 1600.0 if b == 0 else 1000.0
            for i in range(int(0.03 * RATE)):
                t = i / RATE
                samples[int(onset * RATE) + i] += 0.5 * math.exp(-t * 120) * math.sin(2 * math.pi * pitch * t)
    return samples


for name, spec in TRACKS.items():
    data = render(spec)
    peak = max(abs(s) for s in data) or 1.0
    with wave.open(os.path.join(HERE, "media", f"{name}.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(b"".join(struct.pack("<h", int(32000 * s / peak)) for s in data))
    print(name, f"{len(data) / RATE:.1f} s")
