# Toolchain check

Proves that the pinned languages, libraries and images work together. Run it after changing `pyproject.toml`, `uv.lock`, `infrastructure/docker/images.env` or the web packages. It needs only Docker and uses no host ports.

Set this once per terminal (PowerShell):

```powershell
$env:COMPOSE_FILE = "tools/toolchain-check/compose.yaml"; $env:COMPOSE_ENV_FILES = "infrastructure/docker/images.env"
```

| Check | Command |
|---|---|
| Platform libraries and specifications | `docker compose run --rm --build check` |
| Lint, format, types | `docker compose run --rm --no-deps lint` |
| Web packages and diagrams | `docker compose run --rm --no-deps web` |
| ML libraries (large download) | `docker compose run --rm --build ml` |
| Remove everything | `docker compose --profile "*" down -v` |

**Changing a Python dependency:** edit `pyproject.toml`, run `uv lock`, then run the checks.

**Why containers?** Windows application control can block the Python program inside a virtual environment. The container works on every computer and is the same as CI. Do not weaken Windows security to avoid it.
