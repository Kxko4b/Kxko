"""Read-only inspection and render preview for an existing Blender file."""
import json
import sys
import bpy


def main():
    args = sys.argv[sys.argv.index("--") + 1:]
    if len(args) != 2:
        raise RuntimeError("Expected render output and result JSON paths.")
    render_path, result_path = args
    scene = bpy.context.scene

    objects = []
    for obj in list(scene.objects)[:150]:
        item = {
            "name": obj.name[:120],
            "type": obj.type,
            "location": [round(float(v), 4) for v in obj.location],
            "dimensions": [round(float(v), 4) for v in obj.dimensions],
            "rotation_degrees": [round(float(v) * 57.295779513, 2) for v in obj.rotation_euler],
        }
        if obj.type == "MESH":
            item["vertices"] = len(obj.data.vertices)
            item["polygons"] = len(obj.data.polygons)
        if obj.data and hasattr(obj.data, "materials"):
            item["materials"] = [
                material.name[:100] for material in obj.data.materials if material
            ][:12]
        objects.append(item)

    output = {
        "scene": scene.name,
        "object_count": len(scene.objects),
        "objects": objects,
        "objects_truncated": len(scene.objects) > len(objects),
        "camera": scene.camera.name if scene.camera else None,
        "render_file": None,
        "render_error": None,
    }

    if scene.camera:
        try:
            scene.render.image_settings.file_format = "PNG"
            scene.render.filepath = render_path
            bpy.ops.render.render(write_still=True)
            output["render_file"] = render_path
        except Exception as error:
            output["render_error"] = type(error).__name__ + ": " + str(error)[:300]

    with open(result_path, "w", encoding="utf-8") as file:
        json.dump(output, file, ensure_ascii=False)


if __name__ == "__main__":
    main()
