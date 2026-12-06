"""Sentinel Task Factory: validated Harbor feature-development tasks from a pinned repository."""

import os as _os
import pathlib as _pathlib

__version__ = "0.1.0"

if _os.name == "nt":
    # Every generated file (test.sh, solve.sh, Dockerfile, patches) runs inside Linux
    # containers: write LF line endings on Windows too.
    _orig_write_text = _pathlib.Path.write_text

    def _write_text_lf(self, data, encoding=None, errors=None, newline="\n"):
        return _orig_write_text(self, data, encoding=encoding, errors=errors, newline=newline)

    _pathlib.Path.write_text = _write_text_lf
