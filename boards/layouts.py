"""Screen layouts a board can use.

Each layout is a CSS grid. ``areas`` uses grid-template-area names; every
distinct letter is one zone, and zones are numbered in the order of ``zones``.
The same definition drives the display screen, the layout picker and the
mini previews in the dashboard, so adding a layout here is all it takes.
"""

from django.utils.translation import gettext_lazy as _

LAYOUTS = {
    "full": {
        "label": _("Full screen"),
        "areas": ["a"],
        "columns": "1fr",
        "rows": "1fr",
    },
    "cols2": {
        "label": _("Two columns"),
        "areas": ["a b"],
        "columns": "1fr 1fr",
        "rows": "1fr",
    },
    "rows2": {
        "label": _("Two rows"),
        "areas": ["a", "b"],
        "columns": "1fr",
        "rows": "1fr 1fr",
    },
    "main_side": {
        "label": _("Main + sidebar"),
        "areas": ["a b"],
        "columns": "2fr 1fr",
        "rows": "1fr",
    },
    "main_side2": {
        "label": _("Main + two side panels"),
        "areas": ["a b", "a c"],
        "columns": "2fr 1fr",
        "rows": "1fr 1fr",
    },
    "top_bottom2": {
        "label": _("Top + two bottom panels"),
        "areas": ["a a", "b c"],
        "columns": "1fr 1fr",
        "rows": "3fr 2fr",
    },
    "cols3": {
        "label": _("Three columns"),
        "areas": ["a b c"],
        "columns": "1fr 1fr 1fr",
        "rows": "1fr",
    },
    "grid4": {
        "label": _("Four panels"),
        "areas": ["a b", "c d"],
        "columns": "1fr 1fr",
        "rows": "1fr 1fr",
    },
}

LAYOUT_CHOICES = [(key, spec["label"]) for key, spec in LAYOUTS.items()]


def zone_names(layout_key):
    """Distinct area letters of a layout, in reading order: ['a', 'b', ...]."""
    seen = []
    for row in LAYOUTS[layout_key]["areas"]:
        for name in row.split():
            if name not in seen:
                seen.append(name)
    return seen


def zone_count(layout_key):
    return len(zone_names(layout_key))


def grid_style(layout_key):
    """Inline CSS for a grid container using this layout."""
    spec = LAYOUTS[layout_key]
    areas = " ".join(f'"{row}"' for row in spec["areas"])
    return f"grid-template-areas:{areas};grid-template-columns:{spec['columns']};grid-template-rows:{spec['rows']};"


def layouts_for_picker():
    return [
        {"key": key, "label": spec["label"], "style": grid_style(key), "zones": zone_names(key)}
        for key, spec in LAYOUTS.items()
    ]
