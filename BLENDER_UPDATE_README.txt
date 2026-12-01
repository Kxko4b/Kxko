KXKO BLENDER SCENE CREATION - UPDATE PACKAGE

Contents
- kxko.py: updated action schema, validation, execution dispatch and model instructions.
- blender_tools.py: trusted scene validator and bounded Blender launcher.
- blender_scene_runner.py: fixed Blender-side builder; it accepts scene JSON only.
- tests/test_blender_tools.py: Blender scene validation/execution tests.
- tests/test_permissions.py: updated action registry and dispatch tests.

Install
1. Close Kxko if it is running.
2. In PowerShell, back up the files that will be replaced:

   cd "$env:USERPROFILE\Kxko"
   $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
   Copy-Item .\kxko.py ".\kxko.py.before-blender-$stamp.bak"
   Copy-Item .\tests\test_permissions.py ".\tests\test_permissions.py.before-blender-$stamp.bak"

3. Extract this ZIP into C:\Users\halea\Kxko, preserving the folder structure and allowing the two existing files to be replaced.
4. Run:

   py -m py_compile .\kxko.py .\blender_tools.py .\blender_scene_runner.py
   py -m unittest -v tests.test_permissions tests.test_blender_tools

5. Then run the full project suite:

   py -m unittest discover -s tests -v

Blender executable
The launcher uses the fixed path:
C:\Program Files\Blender Foundation\Blender 5.1\blender.exe

Safety boundaries
- The model supplies only a constrained JSON scene description.
- No model-provided Python, shell command, executable path, input path, or output path is executed.
- The trusted runner is fixed code in the project root.
- Output folders are uniquely created under workspace\blender.
- Output-root symlink escapes are rejected.
- The process uses shell=False and a maximum 180-second timeout (also clamped to Kxko's remaining cycle budget).
- Scene size, object count, light count, geometry types, transforms, colors and render limits are validated.
- Existing files are not intentionally reused or overwritten.

Important testing note
The package's focused tests use a mocked Blender process; they do not prove that Blender itself can render on this machine. After installing, we still need to run one real headless Blender scene test on the user's Windows PC. The supplied source ZIP did not contain browser_tools.py or phone_bridge.py, so a complete end-to-end project test cannot be performed from this package alone.
