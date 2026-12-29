"""Small text needs 4.5 to 1 against what is behind it. This reads the stylesheet, so a new colour that is too weak fails here."""

import re
from pathlib import Path

import pytest

CSS = re.sub(r"/\*.*?\*/", "", (Path(__file__).resolve().parent.parent / "static/css/style.css").read_text(encoding="utf-8"), flags=re.S)
RULES = [(selector.strip(), dict(re.findall(r"([\w-]+)\s*:\s*([^;]+)", body)))
         for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", CSS) for selector in selectors.split(",")]
DARK = {name: value for selector, body in RULES if selector == ":root" for name, value in body.items()}
THEMES = {"dark": DARK, "light": {**DARK, **{name: value for selector, body in RULES if selector == "body.light" for name, value in body.items()}}}
BLACK, WHITE = (0, 0, 0), (255, 255, 255)   # the darkest and the lightest map that can be behind a panel


def colours(value, theme):
    """Every colour a value stands for, with how solid it is. A gradient has more than one."""
    value = re.sub(r"var\((--[\w-]+)\)", lambda m: THEMES[theme][m[1]], value).replace("!important", "")
    found = []
    for hexed, parts in re.findall(r"#([0-9a-fA-F]{3,6})\b|rgba?\(([^)]*)\)", value):
        if hexed:
            hexed = hexed if len(hexed) == 6 else "".join(c * 2 for c in hexed)
            found.append((*(int(hexed[i:i + 2], 16) for i in (0, 2, 4)), 1))
        else:
            r, g, b, *solid = (float(part) for part in parts.split(","))
            found.append((r, g, b, *(solid or [1])))
    return found


def over(colour, behind):
    return tuple(c * colour[3] + b * (1 - colour[3]) for c, b in zip(colour, behind))


def ratio(a, b):
    def light(colour):
        r, g, b = (c / 255 / 12.92 if c / 255 <= 0.03928 else ((c / 255 + 0.055) / 1.055) ** 2.4 for c in colour)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    low, high = sorted((light(a), light(b)))
    return (high + 0.05) / (low + 0.05)


def pairs():
    """Each rule with a text colour, on its own background and on that of the same thing at rest."""
    plain = {}
    for selector, body in RULES:
        plain.setdefault(re.sub(r"^body\.light ", "", selector), {}).update({k: v for k, v in body.items() if k in ("color", "background")})
    for selector, own in plain.items():
        at_rest = plain.get(re.sub(r"(:hover|:active|\.active|\.highlighted|:not\([^)]*\)+)+$", "", selector), {})
        text, behind = own.get("color", at_rest.get("color")), own.get("background", at_rest.get("background", "none"))
        if text and own and "scrollbar" not in selector:
            yield selector, text, behind


@pytest.mark.parametrize("theme", THEMES)
def test_every_text_can_be_read_on_what_is_behind_it(theme):
    weak, seen = [], 0
    for selector, text, behind in pairs():
        for the_map in (BLACK, WHITE):
            panel = over(colours("var(--surface)", theme)[0], the_map)
            for fill in colours(behind, theme) or [(0, 0, 0, 0)]:
                back = over(fill, panel)
                for colour in colours(text, theme):
                    seen += 1
                    if ratio(over(colour, back), back) < 4.5:
                        weak.append(f"{selector}: {ratio(over(colour, back), back):.2f}")
    assert seen > 150, "too few pairs found, so this test is checking nothing"
    assert weak == []
