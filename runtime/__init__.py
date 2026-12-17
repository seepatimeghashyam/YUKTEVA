"""YUKTEVA local runtime sidecar package.

The runtime is a loopback HTTP/SSE service launched by the Tauri desktop
shell. Phase 1 ships the service skeleton only (health + auth); agent turn
wiring lands in Phases 2-4. Version constants live in ``runtime.server`` so
``python -m runtime.server`` stays warning-free.
"""
