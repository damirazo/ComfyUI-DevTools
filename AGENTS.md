# ComfyUI-DevTools

Keep ComfyUI integration in devtools/nodes.py and the package entry point. Services and providers must run without importing ComfyUI. Keep socket names stable and regenerate the four workflows with `python -m examples.workflows` after changing inputs.

Use Python 3.12 and an isolated environment. Run `python -m pytest -q`, `ruff check .`, `ruff format --check .` and `node --check web/devtools.js`. With a ComfyUI installation, run `python -B tests/smoke_comfy.py /path/to/ComfyUI`. The deliberately faulty demo sources are test data.

Keep Git operations read-only. Never import reviewed files. Preserve endpoint and repository allowlists, credential binding, redaction, explicit remote model consent and output confinement. Keep real credentials out of fixtures. Mock external services in tests. Never treat a verified code reference as proof of a model claim.
