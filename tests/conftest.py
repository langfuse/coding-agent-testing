import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATASETS_DIR = ROOT / "datasets"

# The sidecar, fixture, plugin and scripts are plain modules that run inside
# their own containers; make them importable for the tests.
for path in ("sidecars/langfuse-proxy", "fixtures/langfuse", "harbor_plugins", "scripts", "verifiers"):
    sys.path.insert(0, str(ROOT / path))


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
