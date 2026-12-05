# Kxko

Kxko is a local autonomous agent with persistent memory, desktop/phone communication and integrations for coding, research, Blender and Roblox Studio.

## Runtime architecture

- KXKO_RUNTIME_V2.md: the new architecture and staged migration plan.
- kxko_runtime/: capability-first model routing, resource policy, durable task journal and bounded multi-step execution primitives.
- kxko.py: current compatibility entry point while runtime v2 is migrated and validated.
- CONFIGURATION.md: configuration, execution limits, memory/privacy and phone bridge setup.
- tests/: regression and runtime tests.

## Main integrations

- browser_tools.py, desktop_tools.py, desktop_vision.py, vision_tools.py: browser and desktop interaction.
- blender_tools.py, blender_scene_runner.py: Blender integration.
- roblox_studio_bridge.py, roblox_visual_loop.py: live Roblox Studio integration and visual QA.
- phone_bridge.py, sync_service.py: communication with the Android app and web card.

## Privacy and safety

Secrets stay in environment variables or the secret manager, never in Git. Browser content is untrusted input. Destructive actions remain permission-gated. Task completion requires evidence, not merely a model assertion.

## GitHub updates

Run the managed sync service rather than launching multiple agent copies. It applies safe fast-forward updates and restarts the managed agent after source changes.
