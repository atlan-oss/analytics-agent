"""Guided build tests also run under discovery from the repository test folder."""
import sys
from pathlib import Path

import tests  # Initialize the shared environment for discovery from tests/.

sys.path.insert(0, str(Path(__file__).resolve().parent))
