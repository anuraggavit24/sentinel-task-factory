"""Dependency-free pytest plugin: records one outcome per test node id.

Loaded explicitly with `-p tf_recorder` while plugin autoload is disabled, so an
agent cannot replace it with an installed plugin. Writes JSON to $TF_RECORD.
"""

import json
import os

_RESULTS = {}
_COLLECT_ERRORS = []


def pytest_runtest_logreport(report):
    nid = report.nodeid
    if report.when == "call":
        if hasattr(report, "wasxfail"):
            _RESULTS[nid] = "xpassed" if report.passed else "xfailed"
        else:
            _RESULTS[nid] = report.outcome
    elif report.when == "setup":
        if report.failed:
            _RESULTS[nid] = "error"
        elif report.skipped:
            _RESULTS[nid] = "xfailed" if hasattr(report, "wasxfail") else "skipped"
    elif report.when == "teardown" and report.failed:
        _RESULTS[nid] = "error"


def pytest_collectreport(report):
    if report.failed:
        _COLLECT_ERRORS.append(report.nodeid)


def pytest_sessionfinish(session, exitstatus):
    path = os.environ.get("TF_RECORD")
    if not path:
        return
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"results": _RESULTS, "collect_errors": _COLLECT_ERRORS,
                   "exitstatus": int(exitstatus)}, fh, sort_keys=True)
