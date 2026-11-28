"""Moved to jarvis/core/notes.py (hosted-design step 3). This name stays as an alias."""
import sys

from .core import notes as _module

sys.modules[__name__] = _module
