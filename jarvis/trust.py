"""Moved to jarvis/core/trust.py (hosted-design step 3). This name stays as an alias."""
import sys

from .core import trust as _module

sys.modules[__name__] = _module
