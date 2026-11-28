"""Moved to jarvis/core/render.py (hosted-design step 3). This name stays as an alias."""
import sys

from .core import render as _module

sys.modules[__name__] = _module
