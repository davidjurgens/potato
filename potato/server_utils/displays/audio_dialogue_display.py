"""
Audio Dialogue Display Type (podcast / interview turn annotation).

Renders a spoken multi-speaker transcript as a **chat of colored speaker
bubbles** with a synced audio player.  Each turn carries a start/end time and a
per-turn ▶ button that plays *just that turn's* audio; a sticky transport bar at
the top plays the whole episode and highlights / auto-scrolls the active turn.

It combines existing Potato subsystems rather than inventing new ones:

* **Transcript ingestion** — the field value is normalized by
  :func:`potato.server_utils.transcript_ingest.normalize_transcript`, so native
  turn JSON, WhisperX / diarized JSON, plain Whisper JSON, and VTT/SRT strings
  all render.
* **Per-turn ratings** — via the turn-level framework (``turn_level: true`` +
  ``turn_binding``); this display consumes the injected ``_turn_schemes`` and
  calls :func:`render_turn_slot` per turn, exactly like ``dialogue`` /
  ``multi_agent_discussion``.
* **Span highlighting + cross-turn linking** — via the standard span-target
  contract (single ``.text-content`` wrapper); ``span`` + ``span_link`` schemes
  work unchanged.
* **Speaker assignment (undiarized transcripts)** — turns with no speaker render
  as an *unassigned* bubble with a speaker picker.  The assignment is persisted
  in a display-emitted hidden ``annotation-data-input`` (name
  ``{field_key}_speakers``) that round-trips through the standard ``_data``
  pipeline — the same mechanism dialogue ``per_turn_ratings`` uses.

**Span-offset stability contract.**  Span offsets are computed over the whole
``.text-content`` textContent (see span-core.js ``getOffsetsFromSelection``).
Speaker assignment recolors / repositions / renames a bubble, so any *mutable*
chrome text inside the container would shift offsets.  To keep offsets stable
across assignment and reload, all mutable chrome (avatar initial, speaker name,
timestamp, play glyph) is rendered as **CSS pseudo-content from data attributes**
— visuals change without mutating ``textContent`` — and repositioning is CSS
alignment only (DOM order is never changed).  The sticky audio bar (whose time
readout mutates during playback) lives *outside* ``.text-content``.

**ASR confidence.**  With ``highlight_low_confidence: <fraction>``, words whose
recogniser confidence is under the threshold are wrapped in ``<mark>`` (the
text inside is unchanged, so span offsets are too), and a turn whose own
``confidence`` is under it gets a badge drawn as pseudo-content, like the
rest of the turn chrome.

Client behavior (transport, per-turn play, auto-scroll, speaker assignment
persistence) lives in ``potato/static/audio-dialogue.js`` / ``audio-dialogue.css``.
"""

import logging
import html
import json
import re
from typing import Any, Dict, List, Optional, Tuple

from .base import BaseDisplay
from .multi_agent_discussion_display import agent_color, readable_text_on

# Neutral swatch for an unassigned (undiarized) turn before the annotator picks.
UNASSIGNED_COLOR = "#9ca3af"


logger = logging.getLogger(__name__)


def _segment_audio_sources(data: Any, options: Dict[str, Any]) -> list:
    """Every distinct audio file the raw turns name.

    Read from the raw payload rather than the normalized turns, because
    normalization has already collapsed the media source to one value -- which
    is the collapse this is checking for.
    """
    from potato.server_utils.transcripts import audio_sources_from_segments

    turns_key = options.get("turns_key", "turns")
    if isinstance(data, dict):
        segments = data.get(turns_key)
    else:
        segments = data
    if not isinstance(segments, list):
        return []
    return audio_sources_from_segments(segments)


class AudioDialogueDisplay(BaseDisplay):
    """Display type for audio dialogue / podcast turn annotation."""

    name = "audio_dialogue"
    required_fields = ["key"]
    optional_fields = {
        "audio_key": "audio",
        "turns_key": "turns",
        "speaker_key": "speaker",
        "text_key": "text",
        "speakers": [],            # roster: [{id, name, color, side}]
        "allow_speaker_assignment": "auto",  # "auto" | True | False
        # Sidecar transcripts: "auto" reads the field as a file path when it
        # looks like one (a short single line ending in .srt/.vtt/.json/...),
        # otherwise treats it as inline content. "true"/"false" force either.
        "transcript_is_path": "auto",
        "scroll_height": "480px",
        "show_timestamps": True,
        "playback_rates": [1, 1.25, 1.5, 2],
        # Mark words (and turns) whose ASR confidence is under this fraction.
        # None, the default, marks nothing.
        "highlight_low_confidence": None,
    }
    description = "Podcast / interview dialogue: speaker bubbles, per-turn audio playback, ratings, spans"
    supports_span_target = True

    # -- helpers ------------------------------------------------------------

    @staticmethod
    def _transcript_base_dir() -> Optional[str]:
        """Directory that sidecar transcript paths resolve against.

        This is the task dir, which config loading has already resolved to an
        absolute path. Returning ``None`` (no config loaded, e.g. a unit test
        rendering the display directly) disables sidecar loading entirely, so
        field values are always treated as inline content.
        """
        try:
            from ..config_module import config

            task_dir = config.get("task_dir")
        except Exception:
            return None
        return task_dir if isinstance(task_dir, str) and task_dir else None

    # -- render -------------------------------------------------------------

    def render(self, field_config: Dict[str, Any], data: Any) -> str:
        options = self.get_display_options(field_config)
        from ..transcripts import normalize_transcript

        norm = normalize_transcript(
            data,
            audio_key=options.get("audio_key", "audio"),
            turns_key=options.get("turns_key", "turns"),
            speaker_key=options.get("speaker_key", "speaker"),
            text_key=options.get("text_key", "text"),
            base_dir=self._transcript_base_dir(),
            is_path=str(options.get("transcript_is_path", "auto")),
        )
        audio = norm.get("audio")
        turns = norm.get("turns") or []

        field_key = str(field_config.get("key", ""))
        esc_field = html.escape(field_key, quote=True)
        is_span_target = bool(field_config.get("span_target"))
        turn_schemes = field_config.get("_turn_schemes") or []
        show_timestamps = options.get("show_timestamps", True)

        if not turns:
            return '<div class="ad-placeholder">No dialogue turns provided</div>'

        # Config validation refuses a bad value under display_options; a flat
        # key is not validated there, so an unusable one is ignored here
        # rather than marking every word (a threshold of 5 would).
        threshold = options.get("highlight_low_confidence")
        if (isinstance(threshold, bool) or not isinstance(threshold, (int, float))
                or not 0 < threshold <= 1):
            threshold = None

        roster = self._resolve_roster(options.get("speakers") or [], turns)
        allow_assignment = self._resolve_allow_assignment(
            options.get("allow_speaker_assignment", "auto"), turns, roster
        )

        # Root config + roster for the client (colors/sides/names per speaker id).
        roster_json = html.escape(json.dumps({
            k: {"name": v["name"], "color": v["color"], "side": v["side"], "on": v["on"]}
            for k, v in roster.items()
        }), quote=True)
        config_json = html.escape(json.dumps({
            "field_key": field_key,
            "allow_assignment": allow_assignment,
            "unassigned_color": UNASSIGNED_COLOR,
        }), quote=True)

        # One recording per utterance has no shared timeline for the
        # timestamps to index. The player used to load the FIRST file and the
        # per-turn buttons seeked global offsets into it -- on a four-turn call
        # with a file per turn, two turns landed past the end of a five-second
        # recording that was not theirs, and the other files were never loaded.
        # Nothing said so: all turns rendered, `--strict` passed, the log was
        # silent.
        #
        # The turns still render, because reading them is useful. What goes is
        # the transport bar and the per-turn buttons, which is the part that
        # was lying.
        per_turn_notice = ""
        if len(_segment_audio_sources(data, options)) > 1:
            logger.warning(
                "audio_dialogue field %r: the turns name %d different audio "
                "files, so there is no shared timeline for their timestamps. "
                "Playback is disabled for this item. Use `speech_transcript` "
                "for one recording per utterance, or give each turn its own "
                "audio field.",
                field_key, len(_segment_audio_sources(data, options)))
            audio_bar = ""
            audio = None
            per_turn_notice = (
                '<p class="ad-per-turn-notice" role="status">'
                'These turns each name a different recording, so there is no '
                'shared timeline to play against and playback is turned off. '
                'The transcript below is unchanged. For one recording per '
                'utterance use the <code>speech_transcript</code> display.'
                '</p>'
            )
        else:
            audio_bar = self._render_audio_bar(esc_field, audio, options)
        legend = self._render_legend(roster)

        low_words = low_turns = 0
        bubbles = []
        for i, turn in enumerate(turns):
            bubble, n_words, low_turn = self._render_turn(
                turn, i, esc_field, roster, is_span_target,
                turn_schemes, field_key, show_timestamps, allow_assignment,
                playable=not per_turn_notice, threshold=threshold,
            )
            bubbles.append(bubble)
            low_words += n_words
            low_turns += int(low_turn)
        turns_html = "\n".join(bubbles)
        confidence_note = self._render_confidence_note(threshold, low_words, low_turns)

        # Span-target contract: one .text-content wrapper, NO container-level
        # data-original-text (offsets fall back to normalized textContent, which
        # agrees with selection). Mirrors dialogue / multi_agent_discussion.
        if is_span_target:
            turns_html = (
                f'<div class="text-content ad-text-content" id="text-content-{esc_field}"'
                f' style="position: relative; padding-top: 24px;">{turns_html}</div>'
            )

        scroll_style = f"max-height: {html.escape(str(options.get('scroll_height', '480px')), quote=True)};"

        # Hidden speaker-assignment store + the click-to-assign popover menu.
        # Both live OUTSIDE .text-content so neither their value nor the menu's
        # (runtime-growing) option text ever pollutes span offsets.
        speaker_input = ""
        speaker_menu = ""
        if allow_assignment:
            speaker_input = (
                f'<input type="hidden" class="annotation-data-input ad-speaker-input"'
                f' name="{esc_field}_speakers" id="ad-speakers-{esc_field}"'
                f' data-schema-name="{esc_field}_speakers" value="">'
            )
            speaker_menu = (
                f'<div class="ad-speaker-menu" id="ad-menu-{esc_field}" role="menu" hidden></div>'
            )

        return f'''
        <div class="audio-dialogue" data-field-key="{esc_field}"
             data-ad-config="{config_json}" data-ad-roster="{roster_json}">
            {audio_bar}
            {per_turn_notice}
            {speaker_input}
            {speaker_menu}
            {legend}
            {confidence_note}
            <div class="ad-scroll" id="ad-scroll-{esc_field}" style="{scroll_style}">
                {turns_html}
            </div>
        </div>
        '''

    # -- pieces -------------------------------------------------------------

    def _render_audio_bar(self, esc_field: str, audio: Optional[str], options: Dict[str, Any]) -> str:
        rates = options.get("playback_rates") or [1]
        rate_opts = "".join(
            f'<option value="{float(r)}"{" selected" if float(r) == 1.0 else ""}>{self._fmt_rate(r)}</option>'
            for r in rates
        )
        src = ""
        if audio:
            src = f' src="{html.escape(str(audio), quote=True)}"'
        # aria-hidden decorative glyphs are CSS pseudo-content (see CSS); the bar
        # is intentionally OUTSIDE .text-content.
        return f'''
        <div class="ad-audiobar" data-field-key="{esc_field}">
            <audio id="ad-audio-{esc_field}" class="ad-audio" preload="metadata"{src}></audio>
            <button type="button" class="ad-transport ad-playpause" data-field-key="{esc_field}"
                    aria-label="Play or pause"></button>
            <button type="button" class="ad-transport ad-stop" data-field-key="{esc_field}"
                    aria-label="Stop"></button>
            <div class="ad-scrubwrap">
                <input type="range" class="ad-scrub" data-field-key="{esc_field}"
                       min="0" max="1000" value="0" step="1" aria-label="Seek">
            </div>
            <span class="ad-clock" data-field-key="{esc_field}"><span class="ad-cur">0:00</span> / <span class="ad-dur">0:00</span></span>
            <label class="ad-rate-wrap">Speed
                <select class="ad-rate" data-field-key="{esc_field}" aria-label="Playback speed">{rate_opts}</select>
            </label>
        </div>
        '''

    def _render_legend(self, roster: Dict[str, Dict[str, Any]]) -> str:
        if len(roster) < 2:
            return ""
        chips = []
        for sid, info in roster.items():
            color = info["color"]
            chips.append(
                f'<span class="ad-legend-chip" style="--ad-color:{color};">'
                f'<span class="ad-legend-dot" style="background:{color};"></span>'
                f'{html.escape(info["name"])}</span>'
            )
        return f'<div class="ad-legend">{"".join(chips)}</div>'

    def _render_turn(
        self,
        turn: Dict[str, Any],
        index: int,
        esc_field: str,
        roster: Dict[str, Dict[str, Any]],
        is_span_target: bool,
        turn_schemes: List[Dict[str, Any]],
        field_key: str,
        show_timestamps: bool,
        allow_assignment: bool,
        playable: bool = True,
        threshold: Optional[float] = None,
    ) -> Tuple[str, int, bool]:
        """The bubble's HTML, how many of its words were marked, and whether
        the turn itself is under the confidence threshold."""
        from ..turn_annotations import turn_id_for

        tid = turn_id_for(turn, index)
        esc_tid = html.escape(str(tid), quote=True)
        speaker = turn.get("speaker")
        text = str(turn.get("text", ""))
        start = float(turn.get("start", 0) or 0)
        end = float(turn.get("end", start) or start)

        assigned = speaker is not None and str(speaker) != ""
        if assigned:
            info = roster.get(str(speaker)) or self._auto_info(str(speaker), 0)
            color = info["color"]
            name = info["name"]
            side = info["side"]
            on_color = info["on"]
        else:
            color = UNASSIGNED_COLOR
            name = "Unassigned"
            side = "left"
            on_color = readable_text_on(UNASSIGNED_COLOR)

        initial = (name[:1].upper() if name else "?")
        time_label = f"{self._fmt_time(start)}–{self._fmt_time(end)}" if show_timestamps else ""
        # Speaker/time are shown via CSS pseudo-content (offset-stability), so
        # fold them into the play button's aria-label for screen readers.
        play_aria = f"Play this turn by {name}" + (f", {time_label}" if time_label else "")

        classes = ["ad-turn", f"ad-side-{side}"]
        if not assigned:
            classes.append("ad-unassigned")

        esc_text, n_low = mark_low_confidence_words(text, turn.get("words"), threshold)
        turn_conf = _confidence(turn)
        low_turn = threshold is not None and turn_conf is not None and turn_conf < threshold
        conf_badge = ""
        if low_turn:
            classes.append("ad-lowconf-turn")
            pct = f"{turn_conf:.0%}"
            # Pseudo-content, not a text node: the header is inside
            # .text-content when the field is a span target.
            conf_badge = (
                f'<span class="ad-conf-badge" data-label="ASR {pct}" role="img"'
                f' aria-label="Low recogniser confidence for this turn: {pct}"'
                f' title="Recogniser confidence for this turn: {pct}"></span>'
            )
        text_attrs = ""
        if is_span_target:
            text_attrs = (
                f' id="ad-text-{esc_field}-{index}"'
                f' data-original-text="{html.escape(text, quote=True)}"'
                f' data-turn-index="{index}"'
            )

        slot_html = ""
        if turn_schemes:
            from ..turn_annotations import render_turn_slot
            slot_html = render_turn_slot(turn_schemes, turn, index, field_key)

        # Avatar + name. When assignment is enabled the pair becomes a button
        # that opens the speaker menu (click the speaker to change it — works on
        # any turn, diarized or not). The button has no text node of its own
        # (avatar/name are pseudo-content), so it never affects span offsets.
        avatar_html = f'<span class="ad-avatar" data-initial="{html.escape(initial, quote=True)}" aria-hidden="true"></span>'
        name_html = f'<span class="ad-speaker-name" data-name="{html.escape(name, quote=True)}"></span>'
        if allow_assignment:
            change_aria = f"Speaker: {name}. Click to change."
            speaker_control = (
                f'<button type="button" class="ad-speaker-btn" data-turn-id="{esc_tid}"'
                f' data-field-key="{esc_field}" aria-haspopup="menu" aria-expanded="false"'
                f' aria-label="{html.escape(change_aria, quote=True)}">'
                f'{avatar_html}{name_html}'
                f'<span class="ad-speaker-caret" aria-hidden="true"></span></button>'
            )
        else:
            speaker_control = f'{avatar_html}{name_html}'

        # No shared timeline means the offsets this button seeks to are
        # meaningless, so the control goes rather than misleading.
        play_button = (
            f'<button type="button" class="ad-play" data-start="{start:.3f}" '
            f'data-end="{end:.3f}" data-field-key="{esc_field}" '
            f'aria-label="{html.escape(play_aria, quote=True)}"></button>'
        ) if playable else ""

        return f'''
        <div class="{' '.join(classes)}" data-turn-id="{esc_tid}" data-turn-index="{index}"
             data-speaker="{html.escape(str(speaker) if assigned else '', quote=True)}"
             data-assigned="{'true' if assigned else 'false'}"
             style="--ad-color:{color}; --ad-on:{on_color};">
            <div class="ad-turn-header">
                {play_button}
                {speaker_control}
                <span class="ad-time" data-time="{html.escape(time_label, quote=True)}" aria-hidden="true"></span>
                {conf_badge}
            </div>
            <span class="ad-text"{text_attrs}>{esc_text}</span>
            {slot_html}
        </div>
        ''', n_low, low_turn

    @staticmethod
    def _render_confidence_note(threshold: Optional[float], low_words: int,
                                low_turns: int) -> str:
        """One line above the transcript saying what the marks mean. Outside
        .text-content, so it is free to be ordinary text."""
        if threshold is None or not (low_words or low_turns):
            return ""
        parts = []
        if low_words:
            parts.append(f"{low_words} word{'s' if low_words != 1 else ''}")
        if low_turns:
            parts.append(f"{low_turns} turn{'s' if low_turns != 1 else ''}")
        what = " and ".join(parts)
        verb = "is" if (low_words + low_turns) == 1 and not (low_words and low_turns) else "are"
        return (
            '<p class="ad-confidence-note" role="note">'
            '<mark class="ad-lowconf ad-confidence-sample" aria-hidden="true">word</mark>'
            f'<span>{what} below {threshold:.0%} recogniser confidence {verb} '
            'marked. Hover one for its score.</span></p>'
        )

    # -- roster / speakers --------------------------------------------------

    def _resolve_roster(
        self, config_speakers: List[Any], turns: List[Dict[str, Any]]
    ) -> Dict[str, Dict[str, Any]]:
        """Ordered map ``speaker_id -> {name, color, side}`` for every speaker
        known from config or appearing in the data. Config entries win; unlisted
        speakers get a deterministic color and alternating side."""
        roster: Dict[str, Dict[str, Any]] = {}

        for entry in config_speakers:
            if not isinstance(entry, dict):
                continue
            sid = str(entry.get("id") or entry.get("name") or "").strip()
            if not sid:
                continue
            side = str(entry.get("side", "")).lower()
            if side not in ("left", "right"):
                side = "left" if len(roster) % 2 == 0 else "right"
            color = str(entry.get("color") or agent_color(sid))
            roster[sid] = {
                "name": str(entry.get("name") or sid),
                "color": color,
                "side": side,
                "on": readable_text_on(color),
            }

        # Fold in speakers that appear in the data but aren't rostered.
        unlisted_index = sum(1 for v in roster.values())
        for turn in turns:
            sp = turn.get("speaker")
            if sp in (None, ""):
                continue
            sid = str(sp)
            if sid in roster:
                continue
            roster[sid] = self._auto_info(sid, unlisted_index)
            unlisted_index += 1
        return roster

    def _auto_info(self, sid: str, order_index: int) -> Dict[str, Any]:
        color = agent_color(sid)
        return {
            "name": sid,
            "color": color,
            "side": "left" if order_index % 2 == 0 else "right",
            "on": readable_text_on(color),
        }

    def _resolve_allow_assignment(
        self, setting: Any, turns: List[Dict[str, Any]], roster: Dict[str, Dict[str, Any]]
    ) -> bool:
        if setting is True:
            return True
        if setting is False:
            return False
        # "auto": enable click-to-assign whenever there is anything to do —
        # undiarized turns to label, or a roster whose diarized labels the
        # annotator may want to correct. Annotators can always add new speakers.
        has_unassigned = any(t.get("speaker") in (None, "") for t in turns)
        return has_unassigned or bool(roster)

    # -- formatting ---------------------------------------------------------

    @staticmethod
    def _fmt_time(seconds: float) -> str:
        seconds = max(0, int(round(seconds)))
        m, s = divmod(seconds, 60)
        h, m = divmod(m, 60)
        if h:
            return f"{h}:{m:02d}:{s:02d}"
        return f"{m}:{s:02d}"

    @staticmethod
    def _fmt_rate(r: Any) -> str:
        f = float(r)
        return (f"{f:g}×")

    # -- container hooks ----------------------------------------------------

    def get_css_classes(self, field_config: Dict[str, Any]) -> List[str]:
        classes = super().get_css_classes(field_config)
        if field_config.get("span_target"):
            classes.append("span-target-field")
        return classes

    def get_data_attributes(self, field_config: Dict[str, Any], data: Any) -> Dict[str, str]:
        attrs = super().get_data_attributes(field_config, data)
        if field_config.get("span_target"):
            attrs["span-target"] = "true"
        return attrs


#: The keys vendors put a word's score under; transcripts.core reads the same
#: ones, so a caller that skips normalize_transcript still gets marks.
_CONFIDENCE_KEYS = ("confidence", "score", "probability", "conf")


def _confidence(entry: Any) -> Optional[float]:
    """A word's or turn's recogniser confidence, or None.

    Only a number in [0, 1] is a confidence. Anything else -- a sentinel -1,
    a percentage, NaN, a string -- would be marked as certainly wrong (and
    shown as "-100%"), so it is treated as no score at all.
    """
    if not isinstance(entry, dict):
        return None
    for key in _CONFIDENCE_KEYS:
        value = entry.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value) if 0.0 <= value <= 1.0 else None
    return None


def mark_low_confidence_words(text: str, words: Any,
                              threshold: Optional[float]) -> Tuple[str, int]:
    """Escape ``text``, wrapping each word under ``threshold`` in ``<mark>``.

    Words are found in ``text`` in order, case-insensitively, from just past
    the previous match. ASR word lists often differ from the display text
    (Deepgram's ``word`` has no punctuation; Whisper's has a leading space),
    so a word that cannot be found is skipped rather than guessed at. The
    characters inside the marks are exactly the characters of ``text``, so
    ``textContent`` -- what span offsets count -- does not change.

    Returns the HTML and the number of words marked.
    """
    if threshold is None or not isinstance(words, list) or not text:
        return html.escape(text), 0
    pieces: List[str] = []
    cursor = 0
    marked = 0
    for w in words:
        if not isinstance(w, dict):
            continue
        token = str(w.get("word", "")).strip()
        if not token:
            continue
        # Whole words only, so "I" does not match inside "think".
        pattern = (("(?<!\\w)" if re.match(r"\w", token) else "")
                   + re.escape(token)
                   + ("(?!\\w)" if re.search(r"\w$", token) else ""))
        match = re.compile(pattern, re.IGNORECASE).search(text, cursor)
        if match is None:
            continue
        conf = _confidence(w)
        low = conf is not None and conf < threshold
        if low:
            pieces.append(html.escape(text[cursor:match.start()]))
            pct = f"{conf:.0%}"
            pieces.append(
                f'<mark class="ad-lowconf" data-confidence="{conf:.3f}"'
                f' title="Recogniser confidence {pct}">'
                f'{html.escape(match.group(0))}</mark>')
            marked += 1
        else:
            pieces.append(html.escape(text[cursor:match.end()]))
        cursor = match.end()
    pieces.append(html.escape(text[cursor:]))
    return "".join(pieces), marked
