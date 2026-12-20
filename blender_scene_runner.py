"""Trusted Blender runner. Accepts constrained JSON data only."""
import json
import math
import sys
from pathlib import Path
import bpy
import bmesh


def add_item(item):
    kind = item["type"]
    location = item["location"]

    if kind == "cube":
        bpy.ops.mesh.primitive_cube_add(size=1, location=location)
        obj = bpy.context.object
    elif kind == "uv_sphere":
        bpy.ops.mesh.primitive_uv_sphere_add(segments=32, ring_count=16, radius=0.5, location=location)
        obj = bpy.context.object
    elif kind == "ico_sphere":
        bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=2, radius=0.5, location=location)
        obj = bpy.context.object
    elif kind == "cylinder":
        bpy.ops.mesh.primitive_cylinder_add(vertices=32, radius=0.5, depth=1, location=location)
        obj = bpy.context.object
    elif kind == "cone":
        bpy.ops.mesh.primitive_cone_add(vertices=32, radius1=0.5, depth=1, location=location)
        obj = bpy.context.object
    elif kind == "torus":
        bpy.ops.mesh.primitive_torus_add(major_segments=48, minor_segments=12, location=location)
        obj = bpy.context.object
    elif kind == "plane":
        bpy.ops.mesh.primitive_plane_add(size=1, location=location)
        obj = bpy.context.object
    elif kind == "mesh":
        mesh_data = bpy.data.meshes.new((item["name"] + " Mesh")[:80])
        mesh_data.from_pydata(item["vertices"], [], item["faces"])
        mesh_data.update()
        # Custom mesh data arrives as raw vertices/faces, so recalculate
        # outward normals and validate topology. Without this, hand-built
        # shapes can render inside-out or with black faces even when the
        # coordinates are correct.
        bm = bmesh.new()
        bm.from_mesh(mesh_data)
        bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-5)
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
        bm.to_mesh(mesh_data)
        bm.free()
        mesh_data.update()
        mesh_data.validate(verbose=False)
        obj = bpy.data.objects.new(item["name"][:80], mesh_data)
        bpy.context.scene.collection.objects.link(obj)
        obj.location = location
    elif kind == "curve":
        curve_data = bpy.data.curves.new((item["name"] + " Curve")[:80], type="CURVE")
        curve_data.dimensions = "3D"
        curve_data.resolution_u = item["curve_resolution"]
        curve_data.bevel_depth = item["bevel_depth"]
        curve_data.bevel_resolution = item["bevel_resolution"]
        spline = curve_data.splines.new(item["curve_type"])
        points = item["points"]
        if item["curve_type"] == "BEZIER":
            spline.bezier_points.add(len(points) - 1)
            for point, coordinate in zip(spline.bezier_points, points):
                point.co = coordinate
                point.handle_left_type = "AUTO"
                point.handle_right_type = "AUTO"
        else:
            spline.points.add(len(points) - 1)
            for point, coordinate in zip(spline.points, points):
                point.co = (*coordinate, 1.0)
        spline.use_cyclic_u = item["cyclic"]
        obj = bpy.data.objects.new(item["name"][:80], curve_data)
        bpy.context.scene.collection.objects.link(obj)
        obj.location = location
    elif kind == "text":
        text_data = bpy.data.curves.new((item["name"] + " Text")[:80], type="FONT")
        text_data.body = item["text_body"]
        text_data.extrude = item["extrude"]
        text_data.bevel_depth = item["text_bevel_depth"]
        text_data.align_x = item["align_x"]
        text_data.align_y = item["align_y"]
        obj = bpy.data.objects.new(item["name"][:80], text_data)
        bpy.context.scene.collection.objects.link(obj)
        obj.location = location
    else:
        raise RuntimeError("Unsupported geometry type reached trusted runner.")

    obj.name = item["name"][:80]
    if kind not in {"curve", "text"}:
        obj.dimensions = item["dimensions"]
    obj.rotation_euler = [math.radians(v) for v in item["rotation"]]

    material = bpy.data.materials.new(name=(obj.name + " Material")[:80])
    material.diffuse_color = item["color"]
    material.use_nodes = True
    principled = material.node_tree.nodes.get("Principled BSDF")
    if principled:
        principled.inputs["Base Color"].default_value = item["color"]
        principled.inputs["Metallic"].default_value = item["metallic"]
        principled.inputs["Roughness"].default_value = item["roughness"]
    obj.data.materials.append(material)

    # Quality controls: smooth curved surfaces, soften hard edges and add
    # controlled surface detail instead of leaving blocky primitives.
    if item.get("smooth"):
        for polygon in getattr(obj.data, "polygons", []):
            polygon.use_smooth = True

    bevel = float(item.get("bevel") or 0)
    if bevel > 0:
        modifier = obj.modifiers.new(name="Bevel", type="BEVEL")
        modifier.width = bevel
        modifier.segments = int(item.get("bevel_segments") or 2)
        modifier.limit_method = "ANGLE"

    subdivision = int(item.get("subdivision") or 0)
    if subdivision > 0:
        modifier = obj.modifiers.new(name="Subdivision", type="SUBSURF")
        modifier.levels = subdivision
        modifier.render_levels = subdivision

    # Optional organisation: place the part in a named collection and parent it
    # to an existing part so a train can move as a unit.
    collection_name = item.get("collection")
    if collection_name:
        collection = bpy.data.collections.get(collection_name)
        if collection is None:
            collection = bpy.data.collections.new(collection_name)
            bpy.context.scene.collection.children.link(collection)
        for owner in list(obj.users_collection):
            owner.objects.unlink(obj)
        collection.objects.link(obj)

    parent_name = item.get("parent")
    if parent_name:
        parent = bpy.data.objects.get(parent_name)
        if parent is not None and parent is not obj:
            # Keep the part where it was placed in world space while linking it
            # to its parent.
            obj.parent = parent
            obj.matrix_parent_inverse = parent.matrix_world.inverted()


def main():
    args = sys.argv[sys.argv.index("--") + 1:]
    if len(args) < 4:
        raise RuntimeError("Expected scene, blend, render and result paths.")

    scene_path, blend_path, render_path, result_path = map(Path, args[:4])
    remaining = args[4:]

    mode = "create"
    progress_path = None

    if remaining and remaining[0] in ("create", "append"):
        mode = remaining.pop(0)

    if remaining:
        if len(remaining) == 2 and remaining[0] == "--progress-file":
            progress_path = Path(remaining[1])
        else:
            raise RuntimeError("Invalid optional Blender runner arguments.")

    def report_progress(message):
        if progress_path is None:
            return

        progress_path.write_text(
            json.dumps({"message": message}),
            encoding="utf-8"
        )

    data = json.loads(scene_path.read_text(encoding="utf-8"))
    scene = bpy.context.scene

    report_progress("Blender started.")

    if mode == "create":
        scene.name = data["name"][:80]
        bpy.ops.object.select_all(action="SELECT")
        bpy.ops.object.delete(use_global=False)

        for item in data["objects"]:
            report_progress(f"Processing object: {item['name']}")
            add_item(item)

        for index, item in enumerate(data["lights"]):
            light_data = bpy.data.lights.new(
                name=f"Kxko Light {index + 1}", type=item["type"]
            )
            light_data.energy = item["energy"]
            light_data.color = item["color"][:3]
            if item["type"] == "AREA":
                light_data.shape = "DISK"
                light_data.size = item["size"]
            elif item["type"] in {"POINT", "SPOT"}:
                light_data.shadow_soft_size = item["size"]

            light_obj = bpy.data.objects.new(light_data.name, light_data)
            scene.collection.objects.link(light_obj)
            light_obj.location = item["location"]

        world = bpy.data.worlds.new("Kxko World") if not bpy.data.worlds else bpy.data.worlds[0]
        scene.world = world
        world.color = data["world_color"][:3]
        world.use_nodes = True
        background = world.node_tree.nodes.get("Background") if world.node_tree else None
        if background:
            background.inputs["Color"].default_value = data["world_color"]

    elif mode == "append":
        # Existing objects, lights, camera and world are deliberately preserved.
        for item in data["objects"]:
            report_progress(f"Processing object: {item['name']}")
            add_item(item)
    else:
        raise RuntimeError("Unsupported Blender runner mode.")

    if not scene.camera:
        camera_data = bpy.data.cameras.new("Kxko Camera")
        camera = bpy.data.objects.new("Kxko Camera", camera_data)
        scene.collection.objects.link(camera)
        camera.location = data["camera"]["location"]
        camera.rotation_euler = [math.radians(v) for v in data["camera"]["rotation"]]
        camera_data.lens = data["camera"]["lens"]
        scene.camera = camera

    # Blender 4.2+ renamed EEVEE to BLENDER_EEVEE_NEXT and removed the old
    # identifier. Pick the first engine this Blender build actually supports so
    # a modelling render never fails just because of a version rename.
    for engine_name in ("BLENDER_EEVEE_NEXT", "BLENDER_EEVEE", "BLENDER_WORKBENCH"):
        try:
            scene.render.engine = engine_name
            break
        except (TypeError, ValueError):
            continue
    scene.render.resolution_x = data["render"]["resolution_x"]
    scene.render.resolution_y = data["render"]["resolution_y"]
    scene.render.resolution_percentage = 100
    if hasattr(scene, "eevee") and hasattr(scene.eevee, "taa_render_samples"):
        scene.eevee.taa_render_samples = data["render"]["samples"]

    scene.render.image_settings.file_format = "PNG"
    scene.render.filepath = str(render_path)
    scene.render.film_transparent = False
    scene.render.image_settings.color_mode = "RGBA"

    report_progress("Saving Blender project.")
    bpy.ops.wm.save_as_mainfile(filepath=str(blend_path))
    report_progress("Rendering scene.")
    bpy.ops.render.render(write_still=True)

    report_progress("Blender finished successfully.")
    result_path.write_text(
        json.dumps({
            "details": "Scene saved and rendered successfully.",
            "object_count": len(scene.objects)
        }),
        encoding="utf-8"
    )


if __name__ == "__main__":
    main()
