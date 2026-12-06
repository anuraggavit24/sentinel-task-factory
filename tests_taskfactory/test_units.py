"""Unit tests for the factory's deterministic parts (no Docker, no models)."""

import importlib.util
import json
import textwrap
from pathlib import Path

import pytest

from taskfactory import editblocks, testgen
from taskfactory.llm import extract_json
from taskfactory.mutation import generate_mutants
from taskfactory.repo import added_lines, changed_files
from taskfactory.spec import leak_ratio, render_instruction
from taskfactory.util import ASSETS, jaccard, slugify, words


def load_grader():
    spec = importlib.util.spec_from_file_location("g", ASSETS / "grade.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def write_results(tmp_path, results):
    p = tmp_path / "r.json"
    p.write_text(json.dumps({"results": results}))
    return str(p)


class TestGrader:
    def test_all_pass(self, tmp_path):
        g = load_grader()
        r = g.grade(write_results(tmp_path, {"f1": "passed", "f2": "passed", "p1": "passed", "c": "failed"}),
                    ["f1", "f2"], ["p1"], ["c"])
        assert r["reward"] == 1.0

    def test_partial_credit(self, tmp_path):
        g = load_grader()
        r = g.grade(write_results(tmp_path, {"f1": "passed", "f2": "failed", "p1": "passed"}), ["f1", "f2"], ["p1"], [])
        assert r["reward"] == 0.5

    def test_regression_zeroes(self, tmp_path):
        g = load_grader()
        r = g.grade(write_results(tmp_path, {"f1": "passed", "p1": "failed"}), ["f1"], ["p1"], [])
        assert r["reward"] == 0.0

    def test_missing_regression_counts_as_failure(self, tmp_path):
        g = load_grader()
        r = g.grade(write_results(tmp_path, {"f1": "passed"}), ["f1"], ["p1"], [])
        assert r["reward"] == 0.0

    def test_canary_passing_zeroes(self, tmp_path):
        g = load_grader()
        r = g.grade(write_results(tmp_path, {"f1": "passed", "p1": "passed", "c": "passed"}), ["f1"], ["p1"], ["c"])
        assert r["reward"] == 0.0 and not r["canary_ok"]

    def test_no_results_file(self, tmp_path):
        g = load_grader()
        assert g.grade(str(tmp_path / "missing.json"), ["f1"], [], [])["reward"] == 0.0


class TestTestgen:
    CLAUSES = [{"id": "R1", "text": "x", "examples": [
        {"kind": "eval", "setup": "import math", "expr": "math.floor(1.5)", "expect": {"value": "1"}},
        {"kind": "eval", "expr": "int('x')", "expect": {"raises": "ValueError", "match": "invalid literal"}},
        {"kind": "eval", "expr": "1 +", "expect": {"value": "1"}},
    ], "properties": [{"strategy": "st.integers(0, 10)", "check": "x >= 0"}]}]

    def test_generates_named_tests_and_canary(self):
        gen = testgen.generate("demo", self.CLAUSES, secret="abc123def456")
        assert "tests/test_tf_demo.py::test_r1_e1" in gen.feature_ids
        assert "tests/test_tf_demo.py::test_r1_p1" in gen.feature_ids
        assert len(gen.skipped) == 1 and "syntax" in gen.skipped[0]["error"]
        assert len(gen.canary_ids) == 1 and gen.canary_ids[0] not in gen.feature_ids
        for code in gen.files.values():
            compile(code, "x", "exec")

    def test_generated_tests_run(self, tmp_path):
        gen = testgen.generate("demo", self.CLAUSES, secret="abc123def456")
        for name, code in gen.files.items():
            (tmp_path / name).write_text(code)
        import subprocess, sys
        res = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(tmp_path)],
                             capture_output=True, text=True)
        assert "3 passed" in res.stdout and "1 failed" in res.stdout  # canary is the only failure

    def test_cli_example(self):
        code = testgen.render_example("test_r1_e1", {
            "kind": "cli", "setup": "import click\n@click.command()\ndef cli():\n    click.echo('hi')",
            "args": [], "expect": {"exit_code": 0, "output_contains": ["hi"]}})
        assert "CliRunner().invoke(cli, [])" in code

    def test_literals(self):
        assert testgen.literals_asserted(self.CLAUSES) == ["invalid literal"]


def test_editblocks_apply(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\ny = 2\n")
    out = editblocks.apply_blocks(tmp_path, "FILE: a.py\n<<<<<<< SEARCH\ny = 2\n=======\ny = 3\n>>>>>>> REPLACE\n"
                                            "FILE: tests/t.py\n<<<<<<< SEARCH\n\n=======\nbad\n>>>>>>> REPLACE\n")
    assert out["applied"] == 1 and out["skipped"] == 1
    assert (tmp_path / "a.py").read_text() == "x = 1\ny = 3\n"


def test_extract_json_variants():
    assert extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json('Sure! {"a": [1, {"b": "}"}]} trailing') == {"a": [1, {"b": "}"}]}


PATCH = textwrap.dedent("""\
    diff --git a/src/m.py b/src/m.py
    --- a/src/m.py
    +++ b/src/m.py
    @@ -1,2 +1,4 @@
     def f(x):
    -    return x
    +    if x > 1:
    +        return x + 1
    +    return x
    """)


def test_added_lines_and_files():
    assert changed_files(PATCH) == ["src/m.py"]
    assert added_lines(PATCH) == {"src/m.py": [2, 3, 4]}


def test_mutants_only_on_added_lines(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/m.py").write_text("def f(x):\n    if x > 1:\n        return x + 1\n    return x\n")
    muts = generate_mutants(tmp_path, PATCH, max_mutants=50)
    kinds = {m["kind"] for m in muts}
    assert {"cmp", "bin", "num", "if_neg", "return_none"} <= kinds


def test_leak_ratio():
    patch = "+    value = compute_the_answer(x)\n+    return value * 2  # doubled\n"
    assert leak_ratio("nothing here", patch) == 0.0
    assert leak_ratio("```\nvalue = compute_the_answer(x)\nreturn value * 2  # doubled\n```", patch) == 1.0


def test_instruction_has_every_clause():
    prop = {"title": "T", "motivation": "m", "public_api": [{"name": "a.b", "kind": "function"}],
            "clauses": [{"id": "R1", "text": "one", "examples": []}, {"id": "R2", "text": "two", "examples": []}]}
    text = render_instruction(prop, ["rule"])
    assert "**R1.** one" in text and "**R2.** two" in text and "- rule" in text


def test_text_helpers():
    assert slugify("Add a Duration type!") == "add-a-duration-type"
    assert jaccard(words("add duration type"), words("duration type support")) == pytest.approx(2 / 4)
