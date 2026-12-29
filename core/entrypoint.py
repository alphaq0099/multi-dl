"""Console-script entry point for MULTI_DOWNLOADER (`multi-dl`)."""

import importlib.util
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    """Load and run the repository CLI script (`multi-dl.py`)."""
    cli_path = PROJECT_ROOT / "multi-dl.py"
    if not cli_path.exists():
        raise RuntimeError(
            f"Could not find {cli_path}. Install MULTI_DOWNLOADER in editable mode "
            "from the repository root (e.g. `pip install -e .` or `uv tool install -e .`)."
        )
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    spec = importlib.util.spec_from_file_location("multi_dl_cli", cli_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Failed to load entry point from {cli_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules["multi_dl_cli"] = module
    spec.loader.exec_module(module)
    module.main()
