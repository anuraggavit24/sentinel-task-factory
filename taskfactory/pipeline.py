"""The factory: AI proposes, algorithms decide.

propose (model) -> novelty (algo) -> examples (model, from text only) -> tests (algo)
-> instruction (algo) -> reference impl (model A) + independent impl (model B)
-> gates G0-G6 with add-only repair (algo) -> breaker (model C) -> held-out scoring (algo)
-> tamper probes (algo) -> audit (model) -> measured difficulty + steering (models solve,
algo grades) -> set-level variation G7 (algo) -> Harbor packages + certificates.

Repair rules (enforced and logged):
- the reference implementation may be rewritten freely (it is the thing under test)
- hidden tests may only be ADDED, except an example that BOTH independent
  implementations fail is treated as contradicted by the spec and removed (logged)
- test-strengthening examples come from the spec writer, never from the reference
"""

from __future__ import annotations

import hashlib
import random
import time
from pathlib import Path

from . import difficulty as diffmod
from . import gates, implement, issues, novelty, propose, spec, testgen
from .adapters import get_adapter
from .analyze import load_analysis
from .baseline import load_baseline
from .config import Config
from .llm import LLM, LLMError
from .package import write_package
from .repo import apply_patch, make_worktree
from .sandbox import Sandbox, scratch_tests_dir
from .util import append_jsonl, log, read_json, rmtree, set_log_file, write_json
from .variation import check_set, touched_symbols


class Rejected(Exception):
    def __init__(self, gate: str, detail: object):
        super().__init__(f"{gate}: {detail}")
        self.gate, self.detail = gate, detail


class Factory:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.adapter = get_adapter(cfg)
        self.sb = Sandbox(cfg, self.adapter)
        self.llm = LLM(cfg)
        set_log_file(cfg.evidence / "factory.log")
        self.analysis = load_analysis(cfg, self.adapter)
        self.base_symbols = set(self.analysis.get("base_symbols", []))
        self.baseline = load_baseline(cfg)
        self.issue_data = issues.fetch(cfg)
        self.feature_requests = issues.feature_requests(self.issue_data)
        self.funnel = cfg.evidence / "funnel.jsonl"

    # ------------------------------------------------------------------ helpers
    def _event(self, slug: str, stage: str, **data) -> None:
        append_jsonl(self.funnel, {"t": time.strftime("%H:%M:%S"), "slug": slug, "stage": stage, **data})

    def _formats(self) -> str:
        return self.adapter.example_formats() if hasattr(self.adapter, "example_formats") else ""

    def _secret(self, slug: str) -> str:
        return hashlib.sha256(f"{slug}:{self.cfg.generation.get('seed', 7)}".encode()).hexdigest()[:12]

    def _materialise_tests(self, cand: dict) -> Path:
        gen = testgen.generate(cand["slug"], cand["clauses"], secret=self._secret(cand["slug"]),
                               prefix=self.adapter.feature_prefix, test_dir=self.adapter.test_dir)
        removed = set(cand.get("removed_tests", []))
        cand["feature_files"] = gen.files
        cand["f2p"] = [t for t in gen.feature_ids if t not in removed and t not in cand.get("pruned", [])]
        cand["canary"] = gen.canary_ids
        cand["clause_of"] = gen.clause_of
        cand["skipped_examples"] = gen.skipped
        cand["p2p"] = self.baseline["pass_to_pass"]
        return scratch_tests_dir(self.cfg, self.adapter, cand["slug"], cand["feature_files"],
                                 cand["f2p"], cand["p2p"], cand["canary"])

    def _render(self, cand: dict) -> None:
        cand["instruction"] = spec.render_instruction(cand, self.analysis.get("constraints", []))

    def _ref_worktree(self, cand: dict) -> Path:
        wt = make_worktree(self.cfg, f"{cand['slug']}-ref")
        apply_patch(wt, cand["reference_patch"])
        return wt

    def _implement(self, cand: dict, notes: str = "") -> None:
        cand["impl_round"] = cand.get("impl_round", -1) + 1
        patch, meta = implement.implement_reference(self.llm, self.cfg, self.adapter, cand["slug"],
                                                    cand["instruction"], cand.get("files_to_touch", []),
                                                    notes=notes, variant=cand["impl_round"])
        if not patch.strip():
            raise Rejected("implement", "implementer produced no change")
        cand["reference_patch"] = patch
        cand["models"]["implementer"] = meta.get("model", "")
        cand["ledger_keys"].append(meta.get("key", ""))

    def _second(self, cand: dict, variant: int = 0) -> None:
        patch, meta = implement.implement_reference(self.llm, self.cfg, self.adapter, cand["slug"],
                                                    cand["instruction"], cand.get("files_to_touch", []),
                                                    variant=variant, role="second_impl")
        cand["second_patch"] = patch
        cand["models"]["second_impl"] = meta.get("model", "")
        cand["ledger_keys"].append(meta.get("key", ""))

    # ------------------------------------------------------------------ build one
    def build(self, prop: dict, existing: list[dict], depth: int = 0) -> dict:
        slug = prop["slug"]
        cell = next((c for c in self.adapter.taxonomy() if c["id"] == prop.get("category")), {})
        cand: dict = {**prop, "models": {"proposer": self.cfg.models.get("proposer"),
                                         "spec_writer": self.cfg.models.get("spec_writer")},
                      "ledger_keys": [], "gates": {}, "removed_tests": prop.get("removed_tests", []),
                      "repair_log": [], "pruned": [], "human_edits": []}
        self._event(slug, "start", depth=depth, category=cand.get("category"))

        # G5n novelty -----------------------------------------------------------
        nov = novelty.check(self.cfg, cand, self.analysis, self.issue_data.get("prior_art", []))
        cand["gates"]["G5n_novelty"] = {"pass": nov["ok"], **nov}
        if not nov["ok"]:
            raise Rejected("G5n_novelty", nov["reasons"])

        # examples from requirement text only (spec writer) ---------------------
        missing = [c["id"] for c in cand["clauses"] if not c.get("examples")]
        if missing:
            propose.write_examples(self.llm, cand, self.cfg.generation.get("examples_per_clause_min", 2),
                                   only=missing, extra_formats=self._formats())
        self._render(cand)

        # implementations ------------------------------------------------------
        if not cand.get("reference_patch"):
            self._implement(cand)
        self._second(cand)

        base_wt = make_worktree(self.cfg, f"{slug}-base")
        rounds = self.cfg.generation.get("max_repair_rounds", 2)
        for rnd in range(rounds + 1):
            tests_dir = self._materialise_tests(cand)
            g1 = gates.g1_baseline_fail(self.sb, self.cfg, cand, tests_dir, base_wt)
            if g1["pruned"]:
                cand["pruned"] = sorted(set(cand["pruned"]) | set(g1["pruned"]))
                cand["repair_log"].append({"round": rnd, "action": "prune-passing-at-base", "tests": g1["pruned"]})
                tests_dir = self._materialise_tests(cand)
            cand["gates"]["G1_baseline_fail"] = g1
            cand["gates"]["G0_structure"] = gates.g0_structure(cand, self.cfg.generation)
            ref_wt = self._ref_worktree(cand)
            g2, g3 = gates.g2_g3_oracle(self.sb, self.cfg, cand, tests_dir, ref_wt)
            cand["gates"]["G2_oracle"], cand["gates"]["G3_regressions"] = g2, g3
            g5 = gates.g5_alignment(self.cfg, self.adapter, cand, self.base_symbols)
            cand["gates"]["G5_alignment"] = g5
            if g2["pass"] and g3["pass"] and g5["pass"] and cand["gates"]["G0_structure"]["pass"]:
                break
            if rnd == rounds:
                failed = [k for k in ("G0_structure", "G2_oracle", "G3_regressions", "G5_alignment")
                          if not cand["gates"][k]["pass"]]
                raise Rejected(failed[0], {k: cand["gates"][k] for k in failed})
            notes = self._repair(cand, tests_dir, g2, g3, g5, rnd)
            if notes:
                self._implement(cand, notes)

        # G6 independence -------------------------------------------------------
        g6 = gates.g6_independence(self.sb, self.cfg, cand, tests_dir)
        if not g6["pass"]:
            aud = propose.audit(self.llm, cand["instruction"], slug)
            cand["audit_pre_g6"] = aud
            self._second(cand, variant=1)
            g6 = gates.g6_independence(self.sb, self.cfg, cand, tests_dir)
        cand["gates"]["G6_independence"] = g6
        if not g6["pass"]:
            raise Rejected("G6_independence", g6)

        # G4 strength: breaker (repair split), mutation, tamper ------------------
        cand["wrong_patches"] = implement.wrong_patches(
            self.llm, self.cfg, self.adapter, slug, cand["instruction"], cand["reference_patch"],
            cand["clauses"], cand.get("files_to_touch", []), self.cfg.gates.get("wrong_patches_per_task", 8))
        wp = gates.g4_wrong_patches(self.sb, self.cfg, cand, tests_dir, "repair")
        if wp["escaped"]:
            added = 0
            for esc in wp["escaped"]:
                new = propose.strengthen(self.llm, cand, esc["clause"], esc.get("how", ""))
                clause = next(c for c in cand["clauses"] if c["id"] == esc["clause"])
                clause["examples"] += new
                added += len(new)
            cand["repair_log"].append({"action": "strengthen-from-breaker", "added_examples": added})
            tests_dir = self._revalidate(cand, base_wt)
            wp = gates.g4_wrong_patches(self.sb, self.cfg, cand, tests_dir, "repair")
        cand["gates"]["G4_wrong_patches_repair"] = wp
        ref_wt = self._ref_worktree(cand)
        mut = gates.g4_mutation(self.sb, self.cfg, cand, tests_dir, ref_wt)
        if not mut["pass"]:
            for c in cand["clauses"]:
                c["examples"] += propose.strengthen(
                    self.llm, cand, c["id"], "mutants of the reference survived: " +
                    ", ".join(f"{s['kind']} in {s['file']}" for s in mut["survivors"][:6]))
            cand["repair_log"].append({"action": "strengthen-from-mutation", "survivors": len(mut["survivors"])})
            tests_dir = self._revalidate(cand, base_wt)
            mut = gates.g4_mutation(self.sb, self.cfg, cand, tests_dir, self._ref_worktree(cand))
        cand["gates"]["G4_mutation"] = mut
        cand["gates"]["G4_tamper"] = gates.g4_tamper(self.sb, self.cfg, cand, tests_dir)
        # held-out wrong patches: scored once, never shown to any repair
        held = gates.g4_wrong_patches(self.sb, self.cfg, cand, tests_dir, "heldout")
        held["pass"] = held["pass"] or not self.cfg.gates.get("heldout_must_reject", True)
        cand["gates"]["G4_wrong_patches_heldout"] = held
        for k in ("G4_mutation", "G4_tamper", "G4_wrong_patches_repair", "G4_wrong_patches_heldout"):
            if not cand["gates"][k]["pass"]:
                raise Rejected(k, cand["gates"][k])

        # final re-check after strengthening (repairs must not break validity)
        cand["gates"]["G6_independence"] = gates.g6_independence(self.sb, self.cfg, cand, tests_dir)

        # audit (reported, model) -------------------------------------------------
        try:
            cand["audit"] = propose.audit(self.llm, cand["instruction"], slug)
        except LLMError as exc:
            cand["audit"] = {"error": str(exc)}

        # difficulty + steering ---------------------------------------------------
        if self.cfg.difficulty.get("enabled", True):
            d = diffmod.calibrate(self.llm, self.cfg, self.adapter, self.sb, cand, tests_dir)
            cand["difficulty"] = d
            if (not diffmod.in_target(d, self.cfg.difficulty) and d["band"] == "easy"
                    and depth < self.cfg.difficulty.get("max_escalations", 2)):
                log(f"{slug}: measured {d['band']}, escalating (round {depth + 1})")
                self._event(slug, "escalate", band=d["band"])
                harder = propose.escalate(self.llm, cand, d, cell, variant=depth)
                harder["easier_version"] = {"clauses": len(cand["clauses"]), "difficulty": d}
                try:
                    return self.build(harder, existing, depth + 1)
                except Rejected as exc:
                    log(f"{slug}: escalated version rejected ({exc.gate}); keeping measured-{d['band']} version")
                    cand["escalation_failed"] = {"gate": exc.gate}
        cand["touched_symbols"] = touched_symbols(self._ref_worktree(cand), cand["reference_patch"])
        cand["status"] = "accepted"
        self._event(slug, "accepted", band=cand.get("difficulty", {}).get("band"))
        return cand

    def _revalidate(self, cand: dict, base_wt: Path) -> Path:
        """After adding examples: prune base-passing, drop examples both impls contradict, re-run G2/G3/G5."""
        tests_dir = self._materialise_tests(cand)
        g1 = gates.g1_baseline_fail(self.sb, self.cfg, cand, tests_dir, base_wt)
        if g1["pruned"]:
            cand["pruned"] = sorted(set(cand["pruned"]) | set(g1["pruned"]))
            tests_dir = self._materialise_tests(cand)
        g2, g3 = gates.g2_g3_oracle(self.sb, self.cfg, cand, tests_dir, self._ref_worktree(cand))
        if not g2["pass"]:
            self._repair(cand, tests_dir, g2, g3, {"pass": True}, rnd=99)
            tests_dir = self._materialise_tests(cand)
            g2, g3 = gates.g2_g3_oracle(self.sb, self.cfg, cand, tests_dir, self._ref_worktree(cand))
        cand["gates"]["G2_oracle"], cand["gates"]["G3_regressions"] = g2, g3
        cand["gates"]["G5_alignment"] = gates.g5_alignment(self.cfg, self.adapter, cand, self.base_symbols)
        if not (g2["pass"] and g3["pass"] and cand["gates"]["G5_alignment"]["pass"]):
            raise Rejected("revalidate", {"G2": g2, "G3": g3, "G5": cand["gates"]["G5_alignment"]})
        return tests_dir

    def _repair(self, cand: dict, tests_dir: Path, g2: dict, g3: dict, g5: dict, rnd: int) -> str:
        """Decide who is wrong for each failing feature test, using the independent implementation."""
        notes: list[str] = []
        failing = g2.get("failing_feature_tests", [])
        if failing:
            second = gates.score_patch(self.sb, self.cfg, cand, tests_dir, cand.get("second_patch", ""),
                                       f"{cand['slug']}-triage{rnd}")
            impl_bugs, contradicted = [], []
            for t in failing:
                (impl_bugs if second.results.get(t) == "passed" else contradicted).append(t)
            if contradicted:
                cand["removed_tests"] = sorted(set(cand["removed_tests"]) | set(contradicted))
                cand["repair_log"].append({"round": rnd, "action": "remove-contradicted-examples",
                                           "tests": contradicted,
                                           "rule": "failed by both independent implementations"})
            if impl_bugs:
                lines = []
                for t in impl_bugs[:12]:
                    clause = cand["clause_of"].get(t, "?")
                    lines.append(f"- requirement {clause} not satisfied (hidden check {t.split('::')[-1]})")
                notes.append("These requirements are implemented incorrectly:\n" + "\n".join(lines)
                             + "\nRe-read those requirement texts and fix the implementation.")
        if not g3.get("pass", True):
            names = g3.get("regressions_failing", [])[:15]
            notes.append("Your change breaks existing tests (keep existing behaviour): " + ", ".join(names))
        if not g5.get("pass", True):
            bad = {"unstated_literals": g5.get("unstated_literals", []),
                   "unstated_names": g5.get("unstated_names", [])}
            if bad["unstated_literals"] or bad["unstated_names"]:
                clauses = sorted({cand["clause_of"].get(t) for t in cand["f2p"]} - {None})
                propose.write_examples(self.llm, cand, self.cfg.generation.get("examples_per_clause_min", 2),
                                       only=clauses, variant=rnd + 1, extra_formats=self._formats())
                cand["repair_log"].append({"round": rnd, "action": "rewrite-examples-unstated", **bad})
        return "\n\n".join(notes)

    # ------------------------------------------------------------------ run
    def run(self, target: int | None = None) -> dict:
        target = target or self.cfg.generation.get("target_tasks", 5)
        max_cand = self.cfg.generation.get("max_candidates", 14)
        cells = list(self.adapter.taxonomy())
        random.Random(self.cfg.generation.get("seed", 7)).shuffle(cells)
        accepted: list[dict] = []
        attempts = 0
        cell_variant: dict[str, int] = {}
        while len(accepted) < target and attempts < max_cand:
            used = {c["category"] for c in accepted}
            free = [c for c in cells if c["id"] not in used] or cells
            cell = free[attempts % len(free)]
            variant = cell_variant.get(cell["id"], 0)
            cell_variant[cell["id"]] = variant + 1
            attempts += 1
            try:
                prop = propose.propose(self.llm, self.analysis, cell, accepted, self.feature_requests,
                                       self.cfg.repo["url"], self.cfg.repo["tag"], self.cfg.generation,
                                       variant=variant)
            except LLMError as exc:
                log(f"proposal failed for {cell['id']}: {exc}", level="warn")
                continue
            if any(prop["slug"] == a["slug"] for a in accepted):
                prop["slug"] = f"{prop['slug']}-{variant}"
            log(f"[{attempts}/{max_cand}] candidate {prop['slug']} ({cell['id']})")
            try:
                cand = self.build(prop, accepted)
            except Rejected as exc:
                self._reject(prop, exc)
                continue
            except LLMError as exc:
                self._reject(prop, Rejected("model", str(exc)))
                continue
            except Exception as exc:  # noqa: BLE001 - one broken candidate must not stop the run
                import traceback
                self._reject(prop, Rejected("error", f"{type(exc).__name__}: {exc}\n{traceback.format_exc()[-3000:]}"))
                continue
            accepted.append(cand)
            write_json(self.cfg.evidence / cand["slug"] / "candidate.json", cand)
        return self.finish(accepted, attempts)

    def _reject(self, prop: dict, exc: Rejected) -> None:
        log(f"rejected {prop['slug']} at {exc.gate}", level="warn")
        self._event(prop["slug"], "rejected", gate=exc.gate)
        write_json(self.cfg.rejected / prop["slug"] / "reason.json",
                   {"gate": exc.gate, "detail": exc.detail, "proposal": prop})

    def finish(self, accepted: list[dict], attempts: int) -> dict:
        tests_dirs = {c["slug"]: self._materialise_tests(c) for c in accepted}
        var = check_set(self.cfg, self.sb, accepted, tests_dirs) if len(accepted) > 1 else {"pass": True, "problems": []}
        # drop later duplicates until the set is clean
        while not var["pass"] and len(accepted) > 1:
            offenders = [p for p in var["problems"]]
            drop = accepted[-1]
            log(f"variation: dropping {drop['slug']} ({offenders[0]})", level="warn")
            self._reject(drop, Rejected("G7_variation", offenders))
            accepted = accepted[:-1]
            tests_dirs.pop(drop["slug"], None)
            var = check_set(self.cfg, self.sb, accepted, tests_dirs) if len(accepted) > 1 else {"pass": True, "problems": []}
        write_json(self.cfg.evidence / "set" / "variation.json", var)
        shipped = []
        review_dir = self.cfg.root / "review"
        for c in accepted:
            c["gates"]["G7_variation"] = {"pass": var["pass"], "set_problems": var.get("problems", [])}
            write_json(self.cfg.evidence / c["slug"] / "candidate.json", c)
            if self.cfg.get("review", "require_human_approval", False):
                write_package(self.cfg, self.adapter, c, review_dir / c["slug"])
                c["status"] = "awaiting-review"
            else:
                write_package(self.cfg, self.adapter, c, self.cfg.tasks / c["slug"])
                shipped.append(c["slug"])
        summary = {"attempts": attempts, "accepted": len(accepted), "shipped": shipped,
                   "usage": self.llm.usage_summary(), "backend": self.sb.backend,
                   "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
        write_json(self.cfg.evidence / "run_summary.json", summary)
        log(f"done: {len(accepted)} accepted from {attempts} candidates; shipped {shipped}")
        return summary
