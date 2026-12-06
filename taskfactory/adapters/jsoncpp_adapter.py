"""open-source-parsers/jsoncpp: C++, CMake + ctest. Portability adapter.

The verifier stays the same (pytest + recorder + grader + canary). A generated pytest
wrapper (`tftests/`) builds the library from /app with CMake once per session and:
  - exposes every case of the repo's own `jsoncpp_test --list-tests` (127 at 1.9.8) and the
    reader/writer ctest suites as individual regression tests (pass_to_pass)
  - provides `run_cpp(code)` so hidden feature tests compile and run small C++ programs
    against the freshly built library.
"""

from __future__ import annotations

import gzip
import io
import re
import tarfile
from pathlib import Path

from .base import Adapter

DOCKERFILE = """\
# Environment for one taskfactory task: {url} at base commit {commit} ({tag}).
FROM {image}
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PYTHONDONTWRITEBYTECODE=1
RUN apt-get update \\
 && apt-get install -y --no-install-recommends git ca-certificates patch g++ cmake make \\
 && rm -rf /var/lib/apt/lists/*
RUN pip install "pytest=={pytest}" "hypothesis=={hypothesis}"
RUN git clone --quiet {url} /tmp/src \\
 && mkdir -p /app \\
 && git -C /tmp/src archive {commit} | tar -x -C /app \\
 && rm -rf /tmp/src
WORKDIR /app
RUN git init --quiet -b base \\
 && git -c user.email=tf@local -c user.name=tf add -A \\
 && git -c user.email=tf@local -c user.name=tf commit --quiet -m "base {commit}"
# warm build so agents can compile and run the existing tests
RUN cmake -S /app -B /app/build -DJSONCPP_WITH_TESTS=ON -DJSONCPP_WITH_POST_BUILD_UNITTEST=OFF \\
      -DBUILD_SHARED_LIBS=OFF -DCMAKE_BUILD_TYPE=Release \\
 && cmake --build /app/build -j4
RUN useradd --create-home --shell /bin/bash tfrunner
"""

CONFTEST = r'''"""taskfactory wrapper: build jsoncpp from the checkout once per session."""
import os
import subprocess
from pathlib import Path

APP = Path(__file__).resolve().parent.parent
BUILD = Path(os.environ.get("TF_BUILD_DIR", "/tmp/tfbuild"))


def _build():
    marker = BUILD / ".tf_built"
    if marker.exists():
        return
    BUILD.mkdir(parents=True, exist_ok=True)
    subprocess.run(["cmake", "-S", str(APP), "-B", str(BUILD), "-DJSONCPP_WITH_TESTS=ON",
                    "-DJSONCPP_WITH_POST_BUILD_UNITTEST=OFF", "-DBUILD_SHARED_LIBS=OFF",
                    "-DCMAKE_BUILD_TYPE=Release"], check=True, capture_output=True)
    subprocess.run(["cmake", "--build", str(BUILD), "-j4"], check=True, capture_output=True)
    marker.write_text("ok")


def pytest_configure(config):
    try:
        _build()
    except subprocess.CalledProcessError as exc:  # build failure -> every test fails
        (BUILD / ".tf_build_error").write_text((exc.stderr or b"").decode("utf-8", "replace")[-4000:])
'''

HELPER = r'''"""Compile and run a C++ snippet against the freshly built jsoncpp."""
import subprocess
import tempfile
from pathlib import Path

from conftest import APP, BUILD


def run_cpp(body, includes=("json/json.h",), prelude="", timeout=60):
    err = BUILD / ".tf_build_error"
    if err.exists():
        raise AssertionError("library failed to build:\n" + err.read_text())
    src = "\n".join(f"#include <{i}>" for i in ("iostream", "sstream", "string", *includes))
    src += "\n" + prelude + "\nint main() {\n" + body + "\nreturn 0;\n}\n"
    with tempfile.TemporaryDirectory() as d:
        cpp = Path(d) / "t.cpp"
        exe = Path(d) / "t"
        cpp.write_text(src)
        lib = next(BUILD.rglob("libjsoncpp.a"))
        cc = subprocess.run(["g++", "-std=c++17", "-I", str(APP / "include"), str(cpp), str(lib),
                             "-o", str(exe)], capture_output=True, text=True, timeout=timeout)
        if cc.returncode != 0:
            raise AssertionError("compile error:\n" + cc.stderr[-3000:])
        run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=timeout)
        return run.returncode, run.stdout
'''

SUITE = r'''"""The repository's own test suite, one pytest test per jsoncpp_test case."""
import subprocess

import pytest

from conftest import APP, BUILD, _build

try:
    _build()
    _EXE = next(BUILD.rglob("jsoncpp_test"))
    _CASES = subprocess.run([str(_EXE), "--list-tests"], capture_output=True, text=True,
                            check=True).stdout.split()
except Exception:  # noqa: BLE001 - a broken build makes the parametrisation empty
    _EXE, _CASES = None, []


@pytest.mark.parametrize("case", _CASES)
def test_unit(case):
    r = subprocess.run([str(_EXE), "--test", case, "--test-auto"], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]


@pytest.mark.parametrize("suite", ["jsoncpp_readerwriter", "jsoncpp_readerwriter_json_checker"])
def test_ctest(suite):
    r = subprocess.run(["ctest", "--test-dir", str(BUILD), "-R", f"^{suite}$", "--output-on-failure"],
                       capture_output=True, text=True, timeout=900)
    assert r.returncode == 0 and "No tests were found" not in r.stdout, r.stdout[-3000:]
'''


class JsoncppAdapter(Adapter):
    name = "jsoncpp"
    language = "cpp"
    test_dir = "tftests"
    source_paths = ["src/", "include/"]

    def dockerfile(self) -> str:
        sb, rp = self.cfg.sandbox, self.cfg.repo
        image = sb["python_image"] + (f"@{sb['python_image_digest']}" if sb.get("python_image_digest") else "")
        return DOCKERFILE.format(url=rp["url"], commit=rp["base_commit"], tag=rp["tag"], image=image,
                                 pytest=sb["pytest_version"], hypothesis=sb["hypothesis_version"])

    def pytest_ini(self, base_src: Path) -> str:
        return ("[pytest]\ntestpaths = tftests\nmarkers =\n"
                "    tf_feature: hidden feature test generated by taskfactory\n")

    def pristine_tests_tar(self, base_src: Path, dest: Path) -> None:
        files = {"tftests/conftest.py": CONFTEST, "tftests/tf_cpp_helper.py": HELPER,
                 "tftests/test_jsoncpp_suite.py": SUITE}
        dest.parent.mkdir(parents=True, exist_ok=True)
        with open(dest, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz, \
                tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tar:
            for name, text in sorted(files.items()):
                data = text.encode("utf-8")
                info = tarfile.TarInfo(name)
                info.size, info.mtime, info.mode = len(data), 0, 0o644
                tar.addfile(info, io.BytesIO(data))
            # the repo's own test sources are restored too, so an agent cannot weaken them
            for sub in ("test", "src/test_lib_json"):
                for p in sorted((base_src / sub).rglob("*")):
                    if p.is_file():
                        data = p.read_bytes()
                        info = tarfile.TarInfo(p.relative_to(base_src).as_posix())
                        info.size, info.mtime, info.mode = len(data), 0, 0o644
                        tar.addfile(info, io.BytesIO(data))

    def constraints(self, base_src: Path) -> list[str]:
        return ["The library is built with the repository's own CMake configuration; new code must "
                "compile without warnings-as-errors failures and keep the existing public API source compatible.",
                "Keep the change inside `src/` and `include/`. Do not modify the existing tests under `test/` or `src/test_lib_json/`."]

    def taxonomy(self) -> list[dict]:
        return [
            {"id": "reader-settings", "subsystem": "src/lib_json/json_reader.cpp (CharReaderBuilder)",
             "focus": "a new CharReaderBuilder setting changing how input is parsed", "change_kind": "extension"},
            {"id": "writer-settings", "subsystem": "src/lib_json/json_writer.cpp (StreamWriterBuilder)",
             "focus": "a new StreamWriterBuilder setting changing output formatting", "change_kind": "extension"},
            {"id": "value-api", "subsystem": "include/json/value.h + json_value.cpp",
             "focus": "a new Json::Value member function (query, merge, transform)", "change_kind": "new-public-api"},
            {"id": "path-api", "subsystem": "Json::Path", "focus": "path expressions and their resolution rules",
             "change_kind": "behaviour-change"},
            {"id": "error-reporting", "subsystem": "reader errors", "focus": "structured error information from the reader",
             "change_kind": "new-public-api"},
        ]

    def api_modules(self, base_src: Path) -> list[dict]:
        out = []
        for h in sorted((base_src / "include" / "json").glob("*.h")):
            text = h.read_text(encoding="utf-8", errors="replace")
            classes = sorted(set(re.findall(r"\bclass\s+(?:JSON_API\s+)?([A-Z]\w+)", text)))
            methods = sorted(set(re.findall(r"^\s+(?:[\w:<>&*\s]+?)\s+(\w+)\s*\([^;{]*\)\s*(?:const)?\s*;", text, re.M)))[:120]
            out.append({"module": h.relative_to(base_src).as_posix(), "lines": len(text.splitlines()),
                        "classes": [{"name": c, "bases": [], "methods": [], "doc": ""} for c in classes],
                        "functions": [{"sig": m + "(...)", "doc": ""} for m in methods], "constants": []})
        return out

    def symbol_index(self, root: Path) -> set[str]:
        names: set[str] = set()
        for p in list(root.glob("include/**/*.h")) + list(root.glob("src/lib_json/*.cpp")):
            names |= set(re.findall(r"\b([A-Za-z_]\w{2,})\s*\(", p.read_text(encoding="utf-8", errors="replace")))
            names |= set(re.findall(r"\bclass\s+(?:JSON_API\s+)?(\w+)", p.read_text(encoding="utf-8", errors="replace")))
        return names

    def example_formats(self) -> str:
        return ('C++ examples: {"kind": "cpp", "body": "C++ statements inside main(); print results with std::cout",'
                ' "prelude": "optional helper functions", "expect": {"exit_code": 0, "stdout": "exact output"}'
                ' or {"stdout_contains": ["fragment"]}}')
