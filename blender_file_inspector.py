"""Read-only inspection and render preview for an existing Blender file.

The report deliberately includes bounded mesh topology and material node data so
Kxko can request precise edits (move a named vertex, bevel specific edges, wire a
texture node) instead of guessing indices. Everything is capped to keep the JSON
small enough for a model context.
"""
import json
import sys

import bpy
from mathutils import Vector

MAX_OBJECTS = 3000
MAX_MESH_OBJECTS = 300
MAX_VERTICES_PER_MESH = 500_00
MAX_FACES_PER_MESH = 500_00
MAX_EDGES_PER_MESH = 500_00
MAX_MATERIALS = 100
MAX_NODES_PER_MATERIAL = 100
MAX_LINKS_PER_MATERIAL = 80


def _rounded(values):
    return [round(float(value), 4) for value in values]


def _mesh_inventory(mesh):
    vertices = list(mesh.vertices)
    polygons = list(mesh.polygons)
    edges = list(mesh.edges)
    report = {
        "vertex_count": len(vertices),
        "edge_count": len(edges),
        "face_count": len(polygons),
        "vertices": [
            [vertex.index, *_rounded(vertex.co)] for vertex in vertices[:MAX_VERTICES_PER_MESH]
        ],
        "faces": [
            [polygon.index, *list(polygon.vertices)] for polygon in polygons[:MAX_FACES_PER_MESH]
        ],
        "edges": [
            [edge.index, edge.vertices[0], edge.vertices[1]] for edge in edges[:MAX_EDGES_PER_MESH]
        ],
        "vertices_truncated": len(vertices) > MAX_VERTICES_PER_MESH,
        "faces_truncated": len(polygons) > MAX_FACES_PER_MESH,
        "edges_truncated": len(edges) > MAX_EDGES_PER_MESH,
    }
    if vertices:
        xs = [float(vertex.co[0]) for vertex in vertices]
        ys = [float(vertex.co[1]) for vertex in vertices]
        zs = [float(vertex.co[2]) for vertex in vertices]
        report["bounds_min"] = [round(min(xs), 4), round(min(ys), 4), round(min(zs), 4)]
        report["bounds_max"] = [round(max(xs), 4), round(max(ys), 4), round(max(zs), 4)]
    return report


def _material_inventory(material, seen):
    if material is None or material.name in seen or len(seen) >= MAX_MATERIALS:
        return None
    seen.add(material.name)
    report = {
        "name": material.name[:100],
        "use_nodes": bool(material.use_nodes),
        "diffuse_color": _rounded(material.diffuse_color),
        "nodes": [],
        "links": [],
    }
    if material.use_nodes and material.node_tree is not None:
        for node in list(material.node_tree.nodes)[:MAX_NODES_PER_MATERIAL]:
            report["nodes"].append({
                "name": node.name[:100],
                "type": node.bl_idname,
                "label": (node.label or "")[:100],
                "inputs": [
                    socket.name[:80] for socket in list(getattr(node, "inputs", []))[:20]
                ],
                "outputs": [
                    socket.name[:80] for socket in list(getattr(node, "outputs", []))[:20]
                ],
            })
        for link in list(material.node_tree.links)[:MAX_LINKS_PER_MATERIAL]:
            report["links"].append({
                "from_node": link.from_node.name[:100],
                "from_socket": link.from_socket.name[:80],
                "to_node": link.to_node.name[:100],
                "to_socket": link.to_socket.name[:80],
            })
    return report


def _render_preview(scene, render_path):
    """Render from a useful angle, adding a temporary camera when none exists.

    A camera-less .blend previously produced no picture, which left Kxko
    inspecting geometry blind. Frame the scene bounds instead so every
    inspection returns visual evidence of the current model.
    """
    for engine_name in ("BLENDER_EEVEE_NEXT", "BLENDER_EEVEE", "BLENDER_WORKBENCH"):
        try:
            scene.render.engine = engine_name
            break
        except (TypeError, ValueError):
            continue
    if scene.camera is None:
        visible = [
            item for item in scene.objects
            if item.type in {"MESH", "CURVE", "SURFACE", "FONT", "META"}
        ]
        points = [
            item.matrix_world @ Vector(corner)
            for item in visible
            for corner in item.bound_box
        ]
        if points:
            center = sum(points, Vector((0.0, 0.0, 0.0))) / len(points)
            radius = max((point - center).length for point in points) or 1.0
        else:
            center = Vector((0.0, 0.0, 0.0))
            radius = 2.0
        camera_data = bpy.data.cameras.new("Kxko Inspection Camera")
        camera = bpy.data.objects.new("Kxko Inspection Camera", camera_data)
        scene.collection.objects.link(camera)
        direction = Vector((1.0, -1.4, 0.9)).normalized()
        camera.location = center + direction * (radius * 2.8 + 1.0)
        look = (center - camera.location).normalized()
        camera.rotation_euler = look.to_track_quat("-Z", "Y").to_euler()
        camera_data.lens = 50
        scene.camera = camera
    scene.render.image_settings.file_format = "PNG"
    scene.render.filepath = str(render_path)
    scene.render.resolution_percentage = 100
    bpy.ops.render.render(write_still=True)


def _world_bounds(obj):
    """Return world-space AABB bounds using explicit coordinate iteration."""
    points = [obj.matrix_world @ Vector(corner) for corner in obj.bound_box]
    if not points:
        return ([0.0, 0.0, 0.0], [0.0, 0.0, 0.0])

    low = [float(points[0][axis]) for axis in range(3)]
    high = list(low)
    for point in points[1:]:
        for axis in range(3):
            coordinate = float(point[axis])
            if coordinate < low[axis]:
                low[axis] = coordinate
            if coordinate > high[axis]:
                high[axis] = coordinate
    return low, high
def _mesh_components(mesh):
    """Count connected vertex components using mesh edges (not object count)."""
    count = len(mesh.vertices)
    if count == 0:
        return 0
    parent = list(range(count))
    rank = [0] * count

    def find(value):
        while parent[value] != value:
            parent[value] = parent[parent[value]]
            value = parent[value]
        return value

    for edge in mesh.edges:
        a, b = edge.vertices
        ra, rb = find(a), find(b)
        if ra == rb:
            continue
        if rank[ra] < rank[rb]:
            ra, rb = rb, ra
        parent[rb] = ra
        if rank[ra] == rank[rb]:
            rank[ra] += 1
    return len({find(index) for index in range(count)})


def _geometry_quality(scene):
    """Deterministic structural heuristics; deliberately not a visual verdict."""
    objects = [
        obj for obj in scene.objects
        if obj.type == "MESH" and not obj.hide_render
    ]
    mesh_stats = []
    primitive_like = 0
    total_vertices = total_faces = 0
    disconnected_meshes = []
    component_vertex_budget = 1_000_000
    component_vertices_checked = 0
    for obj in objects:
        mesh = obj.data
        vertices, faces = len(mesh.vertices), len(mesh.polygons)
        total_vertices += vertices
        total_faces += faces
        # Low polygon counts are only a weak primitive-like hint, never a hard rule.
        if vertices <= 32 and faces <= 32:
            primitive_like += 1
        can_check_components = component_vertices_checked + vertices <= component_vertex_budget
        components = _mesh_components(mesh) if can_check_components else None
        if can_check_components:
            component_vertices_checked += vertices
        if components is not None and components > 1:
            disconnected_meshes.append({
                "object": obj.name[:100],
                "components": components,
            })
        mesh_stats.append({
            "name": obj.name[:100],
            "vertices": vertices,
            "faces": faces,
            "components": components,
            "dimensions": [round(float(v), 4) for v in obj.dimensions],
        })

    # Axis-aligned world-space bounds give a conservative overlap warning.
    # This intentionally reports candidates, not proven collisions: real
    # mechanical assemblies often contain intersecting or nested parts.
    bounded = []
    for obj in objects[:1500]:
        low, high = _world_bounds(obj)
        dims = [max(0.0, high[i] - low[i]) for i in range(3)]
        volume = dims[0] * dims[1] * dims[2]
        if volume > 1e-8:
            bounded.append((obj, low, high, volume))
    overlaps = []
    comparisons = 0
    bounded.sort(key=lambda item: item[1][0])
    for i, (a, alo, ahi, avol) in enumerate(bounded):
        for b, blo, bhi, bvol in bounded[i + 1:]:
            if blo[0] >= ahi[0]:
                break
            if b.parent == a or a.parent == b:
                continue
            if blo[0] >= ahi[0] or alo[0] >= bhi[0]:
                continue
            comparisons += 1
            if comparisons > 150000:
                break
            extents = [
                max(0.0, min(ahi[k], bhi[k]) - max(alo[k], blo[k]))
                for k in range(3)
            ]
            intersection = extents[0] * extents[1] * extents[2]
            smaller = min(avol, bvol)
            ratio = intersection / smaller if smaller > 1e-8 else 0.0
            if ratio >= 0.65:
                overlaps.append({
                    "objects": [a.name[:80], b.name[:80]],
                    "smaller_volume_overlap_ratio": round(ratio, 3),
                })
                if len(overlaps) >= 40:
                    break
        if comparisons > 150000 or len(overlaps) >= 40:
            break

    warnings = []
    if len(objects) >= 12 and primitive_like / max(1, len(objects)) >= 0.75:
        warnings.append(
            "Most mesh objects have very low polygon counts; inspect whether the model relies on primitives."
        )
    if disconnected_meshes:
        warnings.append(
            "Some individual mesh objects contain multiple disconnected vertex components."
        )
    if overlaps:
        warnings.append(
            "Several object bounding boxes overlap substantially; this is a candidate list, not proof of bad intersections."
        )
    if not objects:
        warnings.append("The scene contains no visible mesh objects.")

    return {
        "scope": "visible mesh objects; heuristic structural checks",
        "mesh_object_count": len(objects),
        "primitive_like_object_count": primitive_like,
        "primitive_like_ratio": round(primitive_like / max(1, len(objects)), 3),
        "total_vertices": total_vertices,
        "total_faces": total_faces,
        "disconnected_meshes": disconnected_meshes[:30],
        "substantial_bbox_overlap_candidates": overlaps[:40],
        "overlap_scan_truncated": comparisons > 150000 or len(overlaps) >= 40,
        "mesh_inventory": mesh_stats[:300],
        "mesh_inventory_truncated": len(mesh_stats) > 300,
        "component_analysis_truncated": component_vertices_checked >= component_vertex_budget,
        "warnings": warnings,
        "limitations": [
            "Low polygon count does not prove an object is a primitive.",
            "Bounding-box overlap does not prove mesh intersection or a modeling defect.",
            "Visual proportions and resemblance require independent image review.",
        ],
    }


def main():
    args = sys.argv[sys.argv.index("--") + 1:]
    if len(args) != 2:
        raise RuntimeError("Expected render output and result JSON paths.")
    render_path, result_path = args
    scene = bpy.context.scene

    objects = []
    materials = []
    seen_materials = set()
    mesh_objects = 0
    for obj in list(scene.objects)[:MAX_OBJECTS]:
        item = {
            "name": obj.name[:120],
            "type": obj.type,
            "location": _rounded(obj.location),
            "dimensions": _rounded(obj.dimensions),
            "rotation_degrees": [round(float(v) * 57.295779513, 2) for v in obj.rotation_euler],
        }
        if getattr(obj, "parent", None) is not None:
            item["parent"] = obj.parent.name[:120]
        # Modelling decisions need to know which non-destructive modifiers are
        # already stacked on a part (bevel, subsurf, mirror, array, boolean...).
        if getattr(obj, "modifiers", None):
            item["modifiers"] = [
                {
                    "name": modifier.name[:120],
                    "type": modifier.type,
                    "show_render": bool(getattr(modifier, "show_render", True)),
                }
                for modifier in list(obj.modifiers)[:12]
            ]
        collections = list(getattr(obj, "users_collection", []) or [])
        if collections:
            item["collections"] = [collection.name[:120] for collection in collections[:6]]
        if obj.type == "MESH":
            if mesh_objects < MAX_MESH_OBJECTS:
                item["mesh"] = _mesh_inventory(obj.data)
                mesh_objects += 1
            else:
                item["mesh"] = {
                    "vertex_count": len(obj.data.vertices),
                    "edge_count": len(obj.data.edges),
                    "face_count": len(obj.data.polygons),
                    "detail_omitted": True,
                }
        if obj.data and hasattr(obj.data, "materials"):
            names = [material.name[:100] for material in obj.data.materials if material]
            item["materials"] = names[:12]
            for material in obj.data.materials:
                inventory = _material_inventory(material, seen_materials)
                if inventory is not None:
                    materials.append(inventory)
        objects.append(item)

    output = {
        "scene": scene.name,
        "object_count": len(scene.objects),
        "objects": objects,
        "objects_truncated": len(scene.objects) > len(objects),
        "materials": materials,
        "materials_truncated": len(seen_materials) >= MAX_MATERIALS,
        "inspection_notes": (
            "Mesh vertices are [index,x,y,z], faces are [index,vertex...], edges are "
            "[index,vertexA,vertexB]. Use these exact indices in blender_edit operations. "
            "If a list is truncated, use a near+radius vertex selection instead of indices."
        ),
        "camera": scene.camera.name if scene.camera else None,
        "geometry_quality": _geometry_quality(scene),
        "render_file": None,
        "render_error": None,
    }

    try:
        _render_preview(scene, render_path)
        output["render_file"] = render_path
        output["camera"] = scene.camera.name if scene.camera else None
    except Exception as error:
        output["render_error"] = type(error).__name__ + ": " + str(error)[:300]

    with open(result_path, "w", encoding="utf-8") as file:
        json.dump(output, file, ensure_ascii=False)


if __name__ == "__main__":
    main()
