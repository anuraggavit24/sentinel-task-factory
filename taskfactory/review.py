"""Human-in-the-loop review: a person approves or rejects each task with its evidence
side by side. Optional (factory.toml [review] require_human_approval)."""

from __future__ import annotations

import html
import shutil
import time
from pathlib import Path

from .config import Config
from .util import read_json, write_json


def _gate_rows(gates: dict) -> str:
    rows = []
    for name, g in sorted(gates.items()):
        ok = g.get("pass")
        mark = "PASS" if ok else ("FAIL" if ok is False else "-")
        detail = {k: v for k, v in g.items() if k not in ("pass", "results", "rows", "log_tail")}
        rows.append(f"<tr><td>{html.escape(name)}</td><td class='{mark.lower()}'>{mark}</td>"
                    f"<td><code>{html.escape(str(detail)[:600])}</code></td></tr>")
    return "\n".join(rows)


def render(cfg: Config, slug: str, pkg_dir: Path) -> Path:
    cand = read_json(cfg.evidence / slug / "candidate.json", {})
    clause_rows = []
    for c in cand.get("clauses", []):
        tests = [t.split("::")[-1] for t, cid in cand.get("clause_of", {}).items()
                 if cid == c["id"] and t in cand.get("f2p", [])]
        clause_rows.append(f"<tr><td>{c['id']}</td><td>{html.escape(c['text'])}</td>"
                           f"<td>{len(tests)}</td></tr>")
    d = cand.get("difficulty", {})
    page = f"""<!doctype html><html><head><meta charset="utf-8"><title>Review {slug}</title>
<style>body{{font-family:system-ui,sans-serif;max-width:1100px;margin:2rem auto;line-height:1.45}}
table{{border-collapse:collapse;width:100%}}td,th{{border:1px solid #ccc;padding:6px;vertical-align:top}}
.pass{{color:#0a7a2f;font-weight:700}}.fail{{color:#b00020;font-weight:700}}pre{{background:#f6f6f6;padding:1rem;overflow:auto}}</style></head>
<body><h1>Review: {html.escape(cand.get('title', slug))}</h1>
<p>Category <b>{cand.get('category')}</b> · difficulty <b>{d.get('band', 'n/a')}</b>
(strong {d.get('strong_solve_rate', '-')}, weak {d.get('weak_solve_rate', '-')}) ·
{len(cand.get('f2p', []))} feature tests · {len(cand.get('p2p', []))} regression tests</p>
<h2>Instruction (what the solver sees)</h2><pre>{html.escape(cand.get('instruction', ''))}</pre>
<h2>Requirement coverage</h2><table><tr><th>Clause</th><th>Text</th><th>Tests</th></tr>{''.join(clause_rows)}</table>
<h2>Gates</h2><table><tr><th>Gate</th><th>Verdict</th><th>Detail</th></tr>{_gate_rows(cand.get('gates', {}))}</table>
<h2>Auditor notes</h2><pre>{html.escape(str(cand.get('audit', {}))[:3000])}</pre>
<h2>Reference implementation</h2><pre>{html.escape(cand.get('reference_patch', '')[:20000])}</pre>
<p>Approve: <code>python -m taskfactory approve {slug}</code> · Reject: <code>python -m taskfactory reject {slug} --reason "..."</code></p>
</body></html>"""
    out = cfg.root / "review" / f"{slug}.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8")
    return out


def decide(cfg: Config, slug: str, approved: bool, reason: str = "", reviewer: str = "") -> None:
    write_json(cfg.evidence / slug / "review.json",
               {"approved": approved, "reason": reason, "reviewer": reviewer,
                "at": time.strftime("%Y-%m-%dT%H:%M:%S")})


def ship(cfg: Config) -> list[str]:
    """Move approved packages from review/ to tasks/."""
    shipped = []
    for pkg in sorted((cfg.root / "review").glob("*/task.toml")):
        slug = pkg.parent.name
        rev = read_json(cfg.evidence / slug / "review.json", {})
        if rev.get("approved"):
            dest = cfg.tasks / slug
            if dest.exists():
                shutil.rmtree(dest)
            shutil.move(str(pkg.parent), str(dest))
            shipped.append(slug)
    return shipped
