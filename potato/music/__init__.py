"""
Music annotation support: chord and key syntax, MIR file formats, and the
agreement and model-scoring measures music annotation uses.

Music annotation in Potato is a ``tiered_annotation`` whose tiers carry a
``music_role``:

- ``beat``: a point tier of beats, labelled ``beat`` or ``downbeat``
- ``chord``: a text tier of chord symbols in Harte syntax (``G:maj7/5``)
- ``key``: a text tier of keys (``A:minor``)
- ``segment``: an interval tier of section labels (``verse``, ``chorus``)

The role decides how a tier's values are checked (:mod:`potato.music.harte`),
which JAMS namespace and lab file it exports to (:mod:`potato.music.formats`),
and how agreement and a model's score are measured on it
(:mod:`potato.music.metrics`).
"""

MUSIC_ROLES = ("beat", "chord", "key", "segment")
