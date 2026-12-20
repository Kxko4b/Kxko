"""Trusted Blender editor. Reads only validated operation JSON; never executes model code."""
import json
import math
import sys
from pathlib import Path

import bpy
import bmesh
from mathutils import Vector


def obj(name):
    value = bpy.data.objects.get(name)
    if value is None:
        raise ValueError("Object not found: " + name)
    return value


def selected_verts(bm, item):
    """Resolve vertices from explicit indices or a spatial near+radius selection."""
    if item.get("indices") is not None:
        return [bm.verts[index] for index in item["indices"]]
    near = Vector(item["near"])
    radius = float(item["radius"])
    return [vertex for vertex in bm.verts if (vertex.co - near).length <= radius]


def mesh_edit(item, operation):
    target = obj(item["object"])
    if target.type != "MESH":
        raise ValueError("Topology operations require a mesh object: " + target.name)
    bm = bmesh.new()
    bm.from_mesh(target.data)
    bm.verts.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    bm.verts.index_update()
    bm.edges.index_update()
    bm.faces.index_update()
    op = item["op"]
    try:
        if op == "move_vertex":
            vertex = bm.verts[item["index"]]
            if "offset" in item:
                vertex.co += Vector(item["offset"])
            else:
                vertex.co = Vector(item["position"])
        elif op == "move_vertices":
            verts = selected_verts(bm, item)
            if not verts:
                raise ValueError("No vertices matched the selection.")
            if item.get("positions"):
                if len(item["positions"]) != len(verts):
                    raise ValueError("positions must match the selected vertex count.")
                for vertex, position in zip(verts, item["positions"]):
                    vertex.co = Vector(position)
            else:
                bmesh.ops.translate(bm, verts=verts, vec=Vector(item["offset"]))
        elif op == "move_edge":
            edge = bm.edges[item["index"]]
            bmesh.ops.translate(bm, verts=list(edge.verts), vec=Vector(item["offset"]))
        elif op == "move_face":
            face = bm.faces[item["index"]]
            bmesh.ops.translate(bm, verts=list(face.verts), vec=Vector(item["offset"]))
        elif op == "merge_vertices":
            verts = [bm.verts[i] for i in item["indices"]]
            if item.get("mode", "CENTER") == "FIRST":
                merge_co = verts[0].co.copy()
            elif item.get("mode") == "LAST":
                merge_co = verts[-1].co.copy()
            else:
                merge_co = sum((v.co for v in verts), Vector((0.0, 0.0, 0.0))) / len(verts)
            bmesh.ops.pointmerge(bm, verts=verts, merge_co=merge_co)
        elif op == "create_face":
            verts = [bm.verts[i] for i in item["indices"]]
            bm.faces.new(verts)
        elif op == "extrude_vertices":
            selected = [bm.verts[i] for i in item["indices"]]
            result = bmesh.ops.extrude_vert_indiv(bm, verts=selected)
            new_verts = [g for g in result["verts"] if isinstance(g, bmesh.types.BMVert)]
            bmesh.ops.translate(bm, verts=new_verts, vec=Vector(item["offset"]))
        elif op == "extrude_edges":
            selected = [bm.edges[i] for i in item["indices"]]
            result = bmesh.ops.extrude_edge_only(bm, edges=selected)
            new_verts = [g for g in result["geom"] if isinstance(g, bmesh.types.BMVert)]
            bmesh.ops.translate(bm, verts=new_verts, vec=Vector(item["offset"]))
        elif op == "extrude_faces":
            selected = [bm.faces[i] for i in item["indices"]]
            result = bmesh.ops.extrude_face_region(bm, geom=selected)
            new_verts = [g for g in result["geom"] if isinstance(g, bmesh.types.BMVert)]
            bmesh.ops.translate(bm, verts=new_verts, vec=Vector(item["offset"]))
        elif op == "inset_faces":
            faces = [bm.faces[i] for i in item["indices"]]
            bmesh.ops.inset_individual(
                bm, faces=faces, thickness=item["thickness"], depth=item.get("depth", 0),
                use_even_offset=True,
            )
        elif op == "bevel_edges":
            edges = [bm.edges[i] for i in item["indices"]]
            bmesh.ops.bevel(
                bm, geom=edges, offset=item["width"], segments=item["segments"],
                profile=item.get("profile", 0.5), affect="EDGES", clamp_overlap=True,
            )
        elif op == "bevel_vertices":
            verts = selected_verts(bm, item)
            if not verts:
                raise ValueError("No vertices matched the selection.")
            bmesh.ops.bevel(
                bm, geom=verts, offset=item["width"], segments=item["segments"],
                profile=item.get("profile", 0.5), affect="VERTICES", clamp_overlap=True,
            )
        elif op == "subdivide_edges":
            edges = [bm.edges[i] for i in item["indices"]]
            bmesh.ops.subdivide_edges(
                bm, edges=edges, cuts=item["cuts"], smooth=item.get("smoothness", 0),
                use_grid_fill=True,
            )
        elif op == "smooth_vertices":
            verts = selected_verts(bm, item)
            if not verts:
                raise ValueError("No vertices matched the selection.")
            for _ in range(item["iterations"]):
                bmesh.ops.smooth_vert(
                    bm, verts=verts, factor=item["factor"], use_axis_x=True,
                    use_axis_y=True, use_axis_z=True,
                )
        elif op == "dissolve_vertices":
            verts = selected_verts(bm, item)
            if not verts:
                raise ValueError("No vertices matched the selection.")
            bmesh.ops.dissolve_verts(bm, verts=verts, use_face_split=False, use_boundary_tear=False)
        elif op == "delete_vertices":
            geom = selected_verts(bm, item)
            if not geom:
                raise ValueError("No vertices matched the selection.")
            bmesh.ops.delete(bm, geom=geom, context="VERTS")
        elif op == "delete_edges":
            geom = [bm.edges[i] for i in item["indices"]]
            bmesh.ops.delete(bm, geom=geom, context="EDGES")
        elif op == "delete_faces":
            geom = [bm.faces[i] for i in item["indices"]]
            bmesh.ops.delete(bm, geom=geom, context="FACES")
        elif op == "triangulate_faces":
            faces = [bm.faces[i] for i in item["indices"]]
            bmesh.ops.triangulate(bm, faces=faces, quad_method="BEAUTY", ngon_method="BEAUTY")
        elif op == "recalculate_normals":
            faces = [bm.faces[i] for i in item["indices"]]
            bmesh.ops.recalc_face_normals(bm, faces=faces)
        bm.normal_update()
        bm.to_mesh(target.data)
        target.data.update()
    finally:
        bm.free()


def material_named(name):
    material = bpy.data.materials.get(name)
    if material is None:
        raise ValueError("Material not found: " + name)
    if not material.use_nodes:
        material.use_nodes = True
    return material


def run(item):
    op = item["op"]
    if op in {"smart_uv_project", "unwrap_uv", "pack_uv"}:
        target = obj(item["object"])
        if target.type != "MESH":
            raise ValueError("UV operations require a mesh object.")
        bpy.ops.object.mode_set(mode="OBJECT") if target.mode != "OBJECT" else None
        bpy.ops.object.select_all(action="DESELECT")
        target.select_set(True)
        bpy.context.view_layer.objects.active = target
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="SELECT")
        if op == "smart_uv_project":
            bpy.ops.uv.smart_project(
                angle_limit=item.get("angle_limit", math.radians(66)),
                island_margin=item.get("island_margin", 0.02),
            )
        elif op == "unwrap_uv":
            bpy.ops.uv.unwrap(method=item.get("method", "ANGLE_BASED"), margin=item.get("margin", 0.02))
        else:
            bpy.ops.uv.pack_islands(margin=item.get("margin", 0.02))
        bpy.ops.object.mode_set(mode="OBJECT")
        return {"op": op, "object": target.name, "success": True}

    if op in {
        "move_vertex", "move_vertices", "move_edge", "move_face", "merge_vertices", "create_face", "extrude_vertices",
        "extrude_edges", "extrude_faces", "inset_faces", "bevel_edges",
        "bevel_vertices", "subdivide_edges", "smooth_vertices", "dissolve_vertices", "delete_vertices",
        "delete_edges", "delete_faces", "triangulate_faces", "recalculate_normals",
    }:
        mesh_edit(item, op)
        return {"op": op, "object": item["object"], "success": True}

    if op == "move_object":
        obj(item["object"]).location = item["location"]
    elif op == "rotate_object":
        obj(item["object"]).rotation_euler = [math.radians(v) for v in item["rotation"]]
    elif op == "scale_object":
        obj(item["object"]).scale = item["scale"]
    elif op == "duplicate_object":
        source = obj(item["object"])
        copy = source.copy()
        if source.data:
            copy.data = source.data.copy()
        copy.name = item["new_name"]
        bpy.context.scene.collection.objects.link(copy)
        copy.matrix_world = source.matrix_world.copy()
        copy.location += Vector(item.get("offset", [0, 0, 0]))
    elif op == "rename_object":
        obj(item["object"]).name = item["new_name"]
    elif op == "delete_object":
        target = obj(item["object"])
        bpy.data.objects.remove(target, do_unlink=True)
    elif op == "join_objects":
        targets = [obj(name) for name in item["objects"]]
        if any(o.type != targets[0].type for o in targets):
            raise ValueError("Joined objects must have the same object type.")
        bpy.ops.object.select_all(action="DESELECT")
        for target in targets:
            target.select_set(True)
        bpy.context.view_layer.objects.active = targets[0]
        bpy.ops.object.join()
        if item.get("name"):
            bpy.context.object.name = item["name"]
    elif op == "shade_smooth":
        target = obj(item["object"])
        for polygon in getattr(target.data, "polygons", []):
            polygon.use_smooth = item.get("smooth", True)
    elif op == "set_origin":
        target = obj(item["object"])
        bpy.ops.object.select_all(action="DESELECT")
        target.select_set(True)
        bpy.context.view_layer.objects.active = target
        bpy.ops.object.origin_set(type=item.get("mode", "ORIGIN_GEOMETRY"))
    elif op == "add_bevel_modifier":
        target = obj(item["object"])
        mod = target.modifiers.new("Kxko Bevel", "BEVEL")
        mod.width = item["width"]
        mod.segments = item.get("segments", 3)
        mod.limit_method = item.get("limit_method", "ANGLE")
        mod.angle_limit = item.get("angle", math.radians(30))
    elif op == "add_subdivision_modifier":
        target = obj(item["object"])
        mod = target.modifiers.new("Kxko Subdivision", "SUBSURF")
        mod.subdivision_type = item.get("method", "CATMULL_CLARK")
        mod.levels = item.get("levels", 2)
        mod.render_levels = item.get("render_levels", mod.levels)
    elif op == "add_modifier":
        target = obj(item["object"])
        kind = item["type"]
        modifier = target.modifiers.new(item.get("name") or ("Kxko " + kind.title()), kind)
        for key, value in (item.get("settings") or {}).items():
            if key == "target_object":
                other = bpy.data.objects.get(value)
                if other is None:
                    raise ValueError("Modifier target object not found: " + value)
                setattr(modifier, "object", other)
                continue
            if not hasattr(modifier, key):
                continue
            if key == "axis" and isinstance(value, str):
                value = {"X": 0, "Y": 1, "Z": 2}.get(value.upper(), value)
            setattr(modifier, key, tuple(value) if isinstance(value, list) else value)
        if item.get("apply"):
            bpy.ops.object.select_all(action="DESELECT")
            target.select_set(True)
            bpy.context.view_layer.objects.active = target
            bpy.ops.object.modifier_apply(modifier=modifier.name)
    elif op == "apply_modifier":
        target = obj(item["object"])
        modifier = target.modifiers.get(item["modifier"])
        if modifier is None:
            raise ValueError("Modifier not found: " + item["modifier"])
        bpy.ops.object.select_all(action="DESELECT")
        target.select_set(True)
        bpy.context.view_layer.objects.active = target
        bpy.ops.object.modifier_apply(modifier=modifier.name)
    elif op == "apply_transform":
        target = obj(item["object"])
        bpy.ops.object.select_all(action="DESELECT")
        target.select_set(True)
        bpy.context.view_layer.objects.active = target
        bpy.ops.object.transform_apply(
            location=item.get("location", True),
            rotation=item.get("rotation", True),
            scale=item.get("scale", True),
        )
    elif op == "set_object_dimensions":
        target = obj(item["object"])
        target.dimensions = item["dimensions"]
    elif op == "create_material":
        if bpy.data.materials.get(item["name"]):
            raise ValueError("Material already exists: " + item["name"])
        material = bpy.data.materials.new(item["name"])
        material.use_nodes = True
        material.diffuse_color = item["color"]
        bsdf = material.node_tree.nodes.get("Principled BSDF")
        if bsdf:
            bsdf.inputs["Base Color"].default_value = item["color"]
            bsdf.inputs["Metallic"].default_value = item["metallic"]
            bsdf.inputs["Roughness"].default_value = item["roughness"]
            if "emission_color" in item and "Emission Color" in bsdf.inputs:
                bsdf.inputs["Emission Color"].default_value = item["emission_color"]
            if "emission_strength" in item and "Emission Strength" in bsdf.inputs:
                bsdf.inputs["Emission Strength"].default_value = item["emission_strength"]
    elif op == "assign_material":
        target = obj(item["object"])
        material = material_named(item["material"])
        if target.data and hasattr(target.data, "materials"):
            target.data.materials.append(material)
        else:
            raise ValueError("Target object cannot hold materials.")
    elif op == "set_material_faces":
        target = obj(item["object"])
        material = material_named(item["material"])
        if not target.data or not hasattr(target.data, "materials"):
            raise ValueError("Target object cannot hold materials.")
        material_index = None
        for index, existing in enumerate(target.data.materials):
            if existing is not None and existing.name == material.name:
                material_index = index
                break
        if material_index is None:
            target.data.materials.append(material)
            material_index = len(target.data.materials) - 1
        for face_index in item["faces"]:
            if face_index >= len(target.data.polygons):
                raise ValueError("Face index out of range: " + str(face_index))
            target.data.polygons[face_index].material_index = material_index
    elif op == "set_material_properties":
        material = material_named(item["material"])
        bsdf = material.node_tree.nodes.get("Principled BSDF")
        if bsdf is None:
            raise ValueError("Material has no Principled BSDF node.")
        if "color" in item:
            bsdf.inputs["Base Color"].default_value = item["color"]
            material.diffuse_color = item["color"]
        if "metallic" in item: bsdf.inputs["Metallic"].default_value = item["metallic"]
        if "roughness" in item: bsdf.inputs["Roughness"].default_value = item["roughness"]
        if "alpha" in item: bsdf.inputs["Alpha"].default_value = item["alpha"]
        if "emission_color" in item and "Emission Color" in bsdf.inputs:
            bsdf.inputs["Emission Color"].default_value = item["emission_color"]
        if "emission_strength" in item and "Emission Strength" in bsdf.inputs:
            bsdf.inputs["Emission Strength"].default_value = item["emission_strength"]
    elif op == "add_node":
        material = material_named(item["material"])
        node = material.node_tree.nodes.new(item["node_type"])
        node.name = item.get("node_name", node.name)
        node.label = item.get("label", "")
        if "location" in item:
            node.location = item["location"]
    elif op == "set_node_input":
        material = material_named(item["material"])
        node = material.node_tree.nodes.get(item["node"])
        if node is None:
            raise ValueError("Node not found: " + item["node"])
        socket = node.inputs.get(item["socket"])
        if socket is None:
            raise ValueError("Input socket not found: " + item["socket"])
        value = item["value"]
        if isinstance(value, list):
            value = tuple(value)
        socket.default_value = value
    elif op == "connect_nodes":
        material = material_named(item["material"])
        nodes = material.node_tree.nodes
        source = nodes.get(item["from_node"])
        target = nodes.get(item["to_node"])
        if source is None or target is None:
            raise ValueError("Source or destination node not found.")
        output = source.outputs.get(item["from_socket"])
        input_socket = target.inputs.get(item["to_socket"])
        if output is None or input_socket is None:
            raise ValueError("Requested node socket was not found.")
        material.node_tree.links.new(output, input_socket)
    elif op == "remove_node":
        material = material_named(item["material"])
        node = material.node_tree.nodes.get(item["node"])
        if node is None:
            raise ValueError("Node not found: " + item["node"])
        material.node_tree.nodes.remove(node)
    elif op == "load_image_texture":
        material = material_named(item["material"])
        image_path = Path(item["image_path"]).resolve()
        image = bpy.data.images.load(str(image_path), check_existing=True)
        node = material.node_tree.nodes.get(item["node"])
        if node is None:
            node = material.node_tree.nodes.new("ShaderNodeTexImage")
            node.name = item["node"]
        if node.bl_idname != "ShaderNodeTexImage":
            raise ValueError("The target node is not an Image Texture node.")
        node.image = image
        image.colorspace_settings.name = item.get("color_space", "sRGB")
    else:
        raise ValueError("Unsupported Blender edit operation: " + op)
    return {"op": op, "success": True}


def render_preview(render_path):
    """Render the edited scene from a useful angle, adding a camera if needed.

    Modelling work needs visual feedback after every pass. Older code skipped the
    preview whenever the .blend had no camera, so Kxko edited blind. Frame the
    scene bounds with a temporary camera instead, and choose an EEVEE engine this
    Blender build actually supports (4.2+ renamed it to BLENDER_EEVEE_NEXT).
    """
    scene = bpy.context.scene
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
        camera_data = bpy.data.cameras.new("Kxko Preview Camera")
        camera = bpy.data.objects.new("Kxko Preview Camera", camera_data)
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
    return render_path.is_file()


def main():
    args = sys.argv[sys.argv.index("--") + 1:]
    if len(args) != 4:
        raise RuntimeError("Expected operations, blend, preview and result paths.")
    operations_path, blend_path, render_path, result_path = map(Path, args)
    operations = json.loads(operations_path.read_text(encoding="utf-8"))
    if bpy.context.object and bpy.context.object.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    results = []
    errors = []
    for index, item in enumerate(operations):
        try:
            results.append(run(item))
        except Exception as error:
            # Best-effort batches: one bad index must not discard the valid
            # modelling work before it. Report the failure and keep going so
            # the model can inspect the scene and retry only what failed.
            errors.append({
                "index": index,
                "op": str(item.get("op", "unknown")),
                "error": type(error).__name__ + ": " + str(error),
            })

    bpy.ops.wm.save_as_mainfile(filepath=str(blend_path))
    preview_created = False
    try:
        preview_created = render_preview(render_path)
    except Exception:
        preview_created = False
    result_path.write_text(json.dumps({
        "operations_completed": len(results),
        "operations_failed": len(errors),
        "results": results,
        "errors": errors,
        "object_count": len(bpy.context.scene.objects),
        "preview_created": preview_created,
    }), encoding="utf-8")


if __name__ == "__main__":
    main()
