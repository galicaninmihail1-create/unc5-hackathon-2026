"""Generate a vector source sheet for Inkscape/Figma, directly from UI paths (no network)."""

import json
import xml.etree.ElementTree as ET
from pathlib import Path

root = Path(__file__).resolve().parents[1]
paths = json.loads((root / "frontend/src/atlas-icons.json").read_text())
s = ET.Element(
    "svg", xmlns="http://www.w3.org/2000/svg", width="800", height="490", viewBox="0 0 800 490"
)


def node(tag, attrs=None, parent=s):
    if attrs is None:
        attrs = {}
    return ET.SubElement(parent, tag, attrs)


def label(x, y, t, size, fill="#30493f"):
    n = node(
        "text",
        dict(
            x=str(x),
            y=str(y),
            fill=fill,
            **{"font-family": "DejaVu Sans, sans-serif", "font-size": str(size)},
        ),
    )
    n.text = t


node("rect", dict(width="800", height="490", fill="#f8f6ed"))
label(26, 38, "HAKAI / FIELD ATLAS", 22)
label(26, 61, "Interface glyphs  /  24 × 24  /  R07", 12)
for i, (k, lines) in enumerate(paths.items()):
    x = 28 + i % 6 * 129
    y = 87 + i // 6 * 124
    node("rect", dict(x=str(x), y=str(y), width="104", height="94", rx="12", fill="#eeeee1"))
    g = node(
        "g",
        dict(
            id=k,
            transform=f"translate({x + 32} {y + 11}) scale(1.7)",
            fill="none",
            stroke="#30493f",
            **{"stroke-width": "1.65", "stroke-linecap": "round", "stroke-linejoin": "round"},
        ),
    )
    for d in lines:
        node("path", dict(d=d), g)
    label(x + 11, y + 77, k, 13)
ET.ElementTree(s).write(
    root / "design" / "HAKAI_Atlas_Icons.svg", encoding="utf-8", xml_declaration=True
)
