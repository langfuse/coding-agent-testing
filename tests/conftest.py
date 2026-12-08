import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

DATASETS = ROOT / "datasets"
# Every task carries its own copy of the sidecars and the verifier (test_datasets.py
# checks the copies are identical); the unit tests import them from this task.
REFERENCE_TASK = DATASETS / "usage/orient-project-overview"

# The sidecar, seed fixture, verifier, plugin and scripts are plain modules that run
# inside their own containers; make them importable for the tests.
for path in (REFERENCE_TASK / "environment/langfuse-proxy", REFERENCE_TASK / "tests",
             ROOT / "harbor_plugins", ROOT / "scripts"):
    sys.path.insert(0, str(path))


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
