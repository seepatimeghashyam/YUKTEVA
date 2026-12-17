"""YUKTEVA local runtime sidecar package.

The runtime is a loopback HTTP/SSE service launched by the Tauri desktop
shell. Phase 2 ships the frozen v1 protocol (conversations, SSE replay/live
events, approvals, cancellation, delta-batched turn journal). Real PARTH/NALA
backend drivers are wired in Phase 4; until then the default backend reports
itself honestly unwired. Version constants live in ``runtime.server`` so
``python -m runtime.server`` stays warning-free.
"""
