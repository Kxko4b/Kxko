"""Blender inspection-derived geometry helpers."""

from __future__ import annotations

import json
import math
import blender_tools



def blender_wheel_objects_from_inspection(inspection):
    """Build a conservative wheel-and-hub set from the inspected train body's bounds."""
    if not isinstance(inspection, dict):
        return []
    raw = inspection.get("result")
    try:
        report = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return []
    if not isinstance(report, dict) or not isinstance(report.get("objects"), list):
        return []

    objects = report["objects"]
    if any(
        any(token in str(item.get("name", "")).casefold()
            for token in ("wheel", "bogie", "axle", "wheelset"))
        for item in objects if isinstance(item, dict)
    ):
        return []

    candidates = []
    for item in objects:
        if not isinstance(item, dict) or item.get("type") != "MESH":
            continue
        dimensions = item.get("dimensions")
        location = item.get("location")
        if (
            not isinstance(dimensions, list) or len(dimensions) != 3
            or not isinstance(location, list) or len(location) != 3
        ):
            continue
        try:
            dims = [float(value) for value in dimensions]
            loc = [float(value) for value in location]
        except (TypeError, ValueError):
            continue
        if any(not math.isfinite(value) for value in dims + loc):
            continue
        if any(value <= 0.08 or value > 90 for value in dims):
            continue
        if any(abs(value) > 90 for value in loc):
            continue
        horizontal_axis = 0 if dims[0] >= dims[1] else 1
        width_axis = 1 - horizontal_axis
        length_value = dims[horizontal_axis]
        width_value = dims[width_axis]
        height_value = dims[2]
        if length_value < max(width_value, height_value) * 1.25:
            continue
        name = str(item.get("name", "")).casefold()
        name_score = 1 if any(
            token in name for token in ("kop", "train", "car", "body", "coach", "icm")
        ) else 0
        volume = dims[0] * dims[1] * dims[2]
        candidates.append((
            name_score, length_value, volume,
            item, dims, loc, horizontal_axis, width_axis,
        ))

    if not candidates:
        return []
    candidates.sort(key=lambda candidate: (
        candidate[0], candidate[1], candidate[2]
    ), reverse=True)
    _, length_value, _, body, dims, loc, length_axis, width_axis = candidates[0]
    width_value = dims[width_axis]
    height_value = dims[2]

    radius = min(height_value * 0.15, width_value * 0.17)
    thickness = min(width_value * 0.075, height_value * 0.09)
    if radius < 0.025 or thickness < 0.02:
        return []

    diameter = radius * 2
    centre_z = loc[2] - height_value / 2 - radius * 0.70
    side_offset = width_value / 2 + thickness * 0.42
    axle_offsets = (
        -length_value * 0.32,
        -length_value * 0.23,
        length_value * 0.23,
        length_value * 0.32,
    )
    wheel_rotation = [0, 0, 0]
    if width_axis == 0:
        wheel_rotation = [0, 90, 0]
    elif width_axis == 1:
        wheel_rotation = [90, 0, 0]

    result = []
    wheel_color = [0.035, 0.04, 0.045, 1]
    hub_color = [0.36, 0.39, 0.42, 1]
    for axle_index, offset in enumerate(axle_offsets, start=1):
        for side_name, side_sign in (("left", -1), ("right", 1)):
            position = list(loc)
            position[length_axis] += offset
            position[width_axis] += side_sign * side_offset
            position[2] = centre_z
            wheel_dimensions = [diameter, diameter, diameter]
            wheel_dimensions[width_axis] = thickness
            wheel_name = f"Kxko {side_name} wheel {axle_index}"
            result.append({
                "name": wheel_name,
                "type": "cylinder",
                "location": position,
                "rotation": wheel_rotation,
                "dimensions": wheel_dimensions,
                "color": wheel_color,
                "metallic": 0.35,
                "roughness": 0.62,
            })

            hub_position = list(position)
            hub_position[width_axis] += side_sign * (thickness * 0.55)
            hub_dimensions = [diameter * 0.38, diameter * 0.38, diameter * 0.38]
            hub_dimensions[width_axis] = max(thickness * 0.22, 0.025)
            result.append({
                "name": f"Kxko {side_name} wheel hub {axle_index}",
                "type": "cylinder",
                "location": hub_position,
                "rotation": wheel_rotation,
                "dimensions": hub_dimensions,
                "color": hub_color,
                "metallic": 0.78,
                "roughness": 0.28,
            })

    try:
        return blender_tools.validate_scene({
            "name": "Koploper wheel assemblies",
            "objects": result,
            "camera": {},
            "lights": [],
            "render": {},
        })["objects"]
    except (TypeError, ValueError):
        return []
