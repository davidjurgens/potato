"""Theme colour tokens are whole colours, so `hsl(var(--token))` is invalid.

`--border`, `--muted`, `--card` and the rest are defined as hex values in
styles.css (light and dark). The trajectory_eval rules were written for a
theme whose tokens were bare HSL triplets: `hsl(var(--border, 214 32% 91%))`
became `hsl(#e4e4e7)`, which the browser discards, so every step card, note
box and score chip lost its border and background in both themes.
"""

import re
from pathlib import Path

STATIC = Path(__file__).resolve().parents[2] / "potato" / "static"
TOKEN_DEF = re.compile(r"^\s*(--[a-z-]+)\s*:\s*(#[0-9a-fA-F]{3,8}|rgb)", re.M)


def test_colour_tokens_are_whole_colours():
    tokens = set(TOKEN_DEF.findall((STATIC / "styles.css").read_text(encoding="utf-8")))
    names = {name for name, _ in tokens}
    assert {"--border", "--muted", "--card", "--muted-foreground"} <= names


def test_no_stylesheet_wraps_a_colour_token_in_hsl():
    offenders = []
    for css in sorted(STATIC.rglob("*.css")):
        if "vendor" in css.parts:
            continue
        for n, line in enumerate(css.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"hsla?\(\s*var\(--", line):
                offenders.append(f"{css.relative_to(STATIC)}:{n}: {line.strip()}")
    assert not offenders, "hsl(var(--token)) is invalid with hex tokens:\n" + "\n".join(offenders)
