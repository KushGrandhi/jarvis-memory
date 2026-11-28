"""Moved to jarvis/core/scrub.py (hosted-design step 3). This name stays as an alias."""
import sys

from .core import scrub as _module

sys.modules[__name__] = _module
