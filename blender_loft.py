"""Build a closed body shell from a few cross-sections along the X axis."""

from __future__ import annotations

import math

EXAMPLE = (
    '{"name":"Body","type":"mesh","sections":[[-9.5,1.1,1.2,3.0],[-8.3,1.5,1.0,4.0],'
    '[8.3,1.5,1.0,4.0],[9.5,1.1,1.2,3.0]]}'
)


def loft_sections(sections, max_sections: int = 200):
    """Return (vertices, faces) for [x, half_width, z_bottom, z_top] rows.

    Each ring is an eight-sided profile, so roof and lower edges are angled.
    """
    if not isinstance(sections, list) or not 2 <= len(sections) <= max_sections:
        raise ValueError(
            f"sections must be 2 to {max_sections} rows of [x, half_width, z_bottom, z_top], "
            "for example " + EXAMPLE
        )
    vertices, previous_x = [], None
    for number, row in enumerate(sections):
        if not (
            isinstance(row, list) and len(row) == 4
            and all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in row)
        ):
            raise ValueError(f"sections[{number}] must be [x, half_width, z_bottom, z_top] numbers.")
        x, w, bottom, top = (float(v) for v in row)
        if w <= 0 or top <= bottom:
            raise ValueError(f"sections[{number}] needs half_width > 0 and z_top > z_bottom.")
        if previous_x is not None and x <= previous_x:
            raise ValueError("sections must be ordered by increasing x.")
        previous_x = x
        low = min(w, top - bottom) * 0.12
        roof = min(w, top - bottom) * 0.3
        profile = (
            (-w + low, bottom), (w - low, bottom), (w, bottom + low), (w, top - roof),
            (w - roof, top), (-w + roof, top), (-w, top - roof), (-w, bottom + low),
        )
        vertices.extend([x, y, z] for y, z in profile)

    faces = [list(range(7, -1, -1))]
    for ring in range(len(sections) - 1):
        start = ring * 8
        for side in range(8):
            following = (side + 1) % 8
            faces.append([start + side, start + following, start + 8 + following, start + 8 + side])
    last = (len(sections) - 1) * 8
    faces.append(list(range(last, last + 8)))
    return vertices, faces
