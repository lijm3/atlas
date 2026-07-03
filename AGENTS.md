# Repository Guidelines

## Project Structure & Module Organization

Atlas is a Python desktop agent platform with a Svelte frontend. Python entry points live in `main.py` for the REPL and `atlas/desktop.py` for the desktop shell. Core backend packages are grouped by responsibility: `agents/` for agent loops, `core/` for LLM and role registry logic, `managers/` for persistent task/team/hook state, `tools/` for tool handlers, `utils/` for shared helpers, and `config/` for settings. Role definitions live under `roles/<name>/`. Tests are in `tests/` and mirror backend behavior with `test_*.py` files. Frontend code is under `frontend/src/`, with reusable Svelte components in `frontend/src/lib/`. Design docs and implementation notes belong in `docs/`; images and screenshots belong in `images/` or `docs/images/`.

## Build, Test, and Development Commands

Install Python dependencies with:

```bash
pip install -r requirements.txt
pip install -r requirements-dev.txt
```

Run the backend REPL with `python main.py`. Run the desktop app with `python -m atlas.desktop`. Build the Windows executable with `python scripts/build.py`, which writes to `dist/atlas/`. Run backend tests with `pytest tests/`.

For the frontend, run commands from `frontend/`: `npm run dev` starts Vite, `npm run build` creates the production bundle, `npm run preview` serves the bundle, and `npm run check` runs Svelte and TypeScript checks.

## Coding Style & Naming Conventions

Use Python 3.10+ syntax, four-space indentation, `snake_case` for functions/modules, and `PascalCase` for classes. Keep tool registrations in sync between dispatcher metadata and handlers. Prefer returning structured tool result objects where existing code does so. For Svelte, use TypeScript, component filenames in `PascalCase.svelte`, and shared API/helper code in `frontend/src/lib/`.

## Testing Guidelines

Use pytest for backend coverage. Name files `test_<feature>.py` and tests `test_<behavior>`. Add focused tests when changing managers, tools, role loading, path safety, loop guards, or persistence. Run `pytest tests/` before submitting backend changes and `npm run check` before submitting frontend changes.

## Commit & Pull Request Guidelines

This repository currently has no commit history, so no local convention is established. Use short, imperative commit subjects such as `Add role registry tests` or `Fix SSH tool timeout handling`. Pull requests should include a clear description, test results, linked issues or task IDs, and screenshots or short recordings for UI changes.

## Security & Configuration Tips

Copy `config/.env.example` to `config/.env` for local secrets. Do not commit tokens, generated databases (`.gena.db*`), logs, `node_modules/`, `build/`, or `dist/` artifacts unless a release workflow explicitly requires them.
