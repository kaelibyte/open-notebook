"""
Pytest configuration file.

This file ensures that the project root is in the Python path,
allowing tests to import from the api and open_notebook modules.
"""

import os
import sys
from pathlib import Path

# Ensure password auth is disabled for tests BEFORE any imports
# The PasswordAuthMiddleware skips auth when this env var is not set
# Set to empty string instead of deleting to prevent it from being reloaded
os.environ["OPEN_NOTEBOOK_PASSWORD"] = ""

# Load environment variables from .env file
# This must be done BEFORE any imports that depend on environment variables
from dotenv import load_dotenv

# Load .env file from project root
dotenv_path = Path(__file__).parent.parent / ".env"
if dotenv_path.exists():
    load_dotenv(dotenv_path)
    print(f"Loaded environment variables from {dotenv_path}")
else:
    print(f"Warning: .env file not found at {dotenv_path}")

# Add the project root to the Python path
project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

# `tests` is a namespace package here: an installed distribution also ships a
# top-level `tests` package, and it sits on `sys.path` with a higher priority
# than the project root inside some environments. Whichever portion of the
# namespace is first wins that package's `__path__`, so this one is extended
# with the project's directory explicitly and comes first. Without this, a
# module in this directory could be imported from the installed distribution.
_tests_dir = str(Path(__file__).parent)
import tests as _tests_package  # noqa: E402

_tests_package.__path__ = [
    _tests_dir,
    *[entry for entry in list(_tests_package.__path__) if entry != _tests_dir],
]
