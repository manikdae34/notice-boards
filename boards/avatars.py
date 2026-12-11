"""The colours used for an avatar when a person has not uploaded a photo.

The colour is worked out from the person's name, so the same person always
gets the same colour and two people rarely get the same one. The palette is
chosen to sit quietly beside the app's indigo accent: each colour is dark
enough to carry white text on top of it.
"""

import hashlib

# Each entry is a pair: the circle's colour, and the slightly darker version
# used for the ring around it.
AVATAR_COLOURS = [
    ("#0f766e", "#0d5f59"),   # teal
    ("#b45309", "#92400e"),   # amber
    ("#be123c", "#9f1239"),   # rose
    ("#6d28d9", "#5b21b6"),   # violet
    ("#1d4ed8", "#1e40af"),   # blue
    ("#4d7c0f", "#3f6212"),   # olive
    ("#c2410c", "#9a3412"),   # orange
    ("#0e7490", "#155e75"),   # cyan
]


def _index_for(name):
    """Which colour in the palette belongs to this name.

    The name is hashed rather than summed, so that people whose names differ
    only in the middle ("Rina Islam" and "Rina Akter") do not land on the
    same colour by accident.
    """
    digest = hashlib.sha256((name or "").strip().lower().encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % len(AVATAR_COLOURS)


def colour_for(name):
    """A stable colour for a name."""
    return AVATAR_COLOURS[_index_for(name)][0]


def ring_for(name):
    """The darker ring colour that goes with :func:`colour_for`."""
    return AVATAR_COLOURS[_index_for(name)][1]
