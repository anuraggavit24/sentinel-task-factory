"""Evidence -> REPORT.md, report/dashboard.html and the README results block.
Every number is generated from evidence/ files; `report --check` fails when the README is stale."""

from __future__ import annotations

import html
import json
import re
from pathlib import Path

from .config import Config
from .util import read_json, write_json

START, END = "<!-- tf:results:start -->", "<!-- tf:results:end -->"


def collect(cfg: Config) -> dict:
    tasks = []
    for cert_path in sorted(cfg.tasks.glob("*/certificate.json")):
        slug = cert_path.parent.name
        cert = read_json(cert_path, {})
        cand = read_json(cfg.evidence / slug / "candidate.json", {})
        g = cand.get("gates", {}) or cert.get("gates", {})
        d = cand.get("difficulty", {})
        harbor = read_json(cfg.evidence / slug / "harbor" / "summary.json", {})
        tasks.append({
            "slug": slug, "title": cand.get("title", ""), "category": cand.get("category", ""),
            "clauses": len(cand.get("clauses", [])), "f2p": len(cand.get("f2p", [])),
            "p2p": len(cand.get("p2p", [])),
            "mutation": g.get("G4_mutation", {}).get("score"),
            "mutants": f"{g.get('G4_mutation', {}).get('killed', '-')}/{g.get('G4_mutation', {}).get('total', '-')}",
            "wrong_repair": f"{g.get('G4_wrong_patches_repair', {}).get('caught', '-')}/{g.get('G4_wrong_patches_repair', {}).get('tried', '-')}",
            "wrong_heldout": f"{g.get('G4_wrong_patches_heldout', {}).get('caught', '-')}/{g.get('G4_wrong_patches_heldout', {}).get('tried', '-')}",
            "heldout_max": g.get("G4_wrong_patches_heldout", {}).get("max_reward"),
            "tamper": f"{g.get('G4_tamper', {}).get('blocked', '-')}/{g.get('G4_tamper', {}).get('total', '-')}",
            "independence": g.get("G6_independence", {}).get("agreement"),
            "oracle": g.get("G2_oracle", {}).get("rewards"),
            "harbor_nop": harbor.get("nop"), "harbor_oracle": harbor.get("oracle"),
            "difficulty": d.get("band", "not measured"), "strong": d.get("strong_solve_rate"),
            "weak": d.get("weak_solve_rate"), "discrimination": d.get("discrimination"),
            "audit_ambiguities": len((cand.get("audit") or {}).get("ambiguities", []) or []),
            "repairs": len(cand.get("repair_log", [])),
            "removed_contradicted": sum(len(r.get("tests", [])) for r in cand.get("repair_log", [])
                                        if r.get("action") == "remove-contradicted-examples"),
            "human_edits": len(cand.get("human_edits", [])),
        })
    rejected = []
    for p in sorted(cfg.rejected.glob("*/reason.json")):
        r = read_json(p, {})
        rejected.append({"slug": p.parent.name, "gate": r.get("gate", "?")})
    run = read_json(cfg.evidence / "run_summary.json", {})
    usage = run.get("usage", {})
    tokens = usage.get("tokens_in", 0) + usage.get("tokens_out", 0)
    n = max(len(tasks), 1)
    return {
        "tasks": tasks, "rejected": rejected, "variation": read_json(cfg.evidence / "set" / "variation.json", {}),
        "run": run, "baseline": {k: v for k, v in (read_json(cfg.evidence / "baseline.json", {}) or {}).items()
                                 if k in ("base_commit", "backend")},
        "tokens_per_task": round(tokens / n) if tokens else 0,
        "cost_per_task_usd": round(usage.get("cost_usd", 0.0) / n, 4),
        "model_calls": usage.get("calls", 0),
        "selftest": read_json(cfg.evidence / "selftest.json", {}),
        "verify": read_json(cfg.evidence / "verify.json", {}),
        "replay": read_json(cfg.evidence / "replay.json", {}),
        "repo": cfg.repo,
    }


def results_markdown(data: dict) -> str:
    t = data["tasks"]
    lines = [f"Generated from `evidence/` by `python -m taskfactory report`. Base: "
             f"`{data['repo']['url'].split('github.com/')[-1].removesuffix('.git')}` @ `{data['repo']['tag']}` "
             f"(`{data['repo']['base_commit']}`).", ""]
    lines.append(f"- Tasks shipped: **{len(t)}** · candidates rejected: **{len(data['rejected'])}** · "
                 f"manual edits: **{sum(x['human_edits'] for x in t)}**")
    if data["model_calls"]:
        lines.append(f"- Model calls: {data['model_calls']} · tokens per shipped task: {data['tokens_per_task']:,} · "
                     f"model cost per task: ${data['cost_per_task_usd']}")
    st = data.get("selftest") or {}
    if st:
        lines.append(f"- Gate self-test: {st.get('caught', 0)}/{st.get('total', 0)} deliberate corruptions caught by the intended gate")
    lines += ["", "| Task | Category | Clauses | F2P | P2P | Mutants killed | Wrong patches (repair / held-out) | Tamper blocked | Independent impl agreement | Harbor nop / oracle | Difficulty (strong / weak) |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
    for x in t:
        hb = f"{x['harbor_nop']} / {x['harbor_oracle']}" if x["harbor_nop"] is not None else "not run"
        diff = x["difficulty"] if x["strong"] is None else f"{x['difficulty']} ({x['strong']:.0%} / {x['weak']:.0%})"
        ind = f"{x['independence']:.0%}" if isinstance(x["independence"], (int, float)) else "-"
        lines.append(f"| `{x['slug']}` | {x['category']} | {x['clauses']} | {x['f2p']} | {x['p2p']} | {x['mutants']} | "
                     f"{x['wrong_repair']} / {x['wrong_heldout']} | {x['tamper']} | {ind} | {hb} | {diff} |")
    if data["rejected"]:
        by_gate: dict[str, int] = {}
        for r in data["rejected"]:
            by_gate[r["gate"]] = by_gate.get(r["gate"], 0) + 1
        lines += ["", "Rejections by gate: " + ", ".join(f"{g} ({n})" for g, n in sorted(by_gate.items()))]
    return "\n".join(lines)


def write_report(cfg: Config) -> dict:
    data = collect(cfg)
    md = ["# Validation report", "", results_markdown(data), ""]
    var = data["variation"]
    if var.get("cross_task_matrix"):
        slugs = list(var["cross_task_matrix"])
        md += ["## Cross-task matrix (row task's tests vs column task's reference)", "",
               "| | " + " | ".join(slugs) + " |", "|---" * (len(slugs) + 1) + "|"]
        for s in slugs:
            md.append(f"| {s} | " + " | ".join(str(var["cross_task_matrix"][s][o]) for o in slugs) + " |")
        md.append("")
    for x in data["tasks"]:
        cand = read_json(cfg.evidence / x["slug"] / "candidate.json", {})
        md += [f"## {x['slug']}", "", f"**{x['title']}** — {x['category']}", ""]
        for name, g in sorted((cand.get("gates") or {}).items()):
            md.append(f"- {name}: {'PASS' if g.get('pass') else 'FAIL'}")
        if cand.get("repair_log"):
            md += ["", "Repair log:"] + [f"- {json.dumps(r)[:300]}" for r in cand["repair_log"]]
        md.append("")
    (cfg.root / "REPORT.md").write_text("\n".join(md), encoding="utf-8")
    write_json(cfg.evidence / "summary.json", data)
    dash = cfg.root / "report" / "dashboard.html"
    dash.parent.mkdir(exist_ok=True)
    dash.write_text(dashboard_html(data), encoding="utf-8")
    return data


def dashboard_html(data: dict) -> str:
    payload = html.escape(json.dumps(data, default=str))
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>Task factory dashboard</title>
<style>body{{font-family:system-ui,sans-serif;margin:2rem;background:#0f1115;color:#e8e8e8}}
h1{{margin:0 0 .3rem}}.kpis{{display:flex;gap:1rem;flex-wrap:wrap;margin:1rem 0}}
.kpi{{background:#1a1d24;border-radius:10px;padding:1rem 1.3rem;min-width:150px}}.kpi b{{font-size:1.6rem;display:block}}
table{{border-collapse:collapse;width:100%;margin:1rem 0;background:#1a1d24}}td,th{{padding:7px 9px;border-bottom:1px solid #2a2e38;text-align:left}}
th{{color:#9aa3b2;font-weight:600}}.easy{{color:#f0b429}}.medium{{color:#4cc38a}}.hard{{color:#e5484d}}code{{color:#8ab4ff}}</style></head>
<body><h1>Coding task factory</h1><div id="sub"></div><div class="kpis" id="kpis"></div>
<h2>Shipped tasks</h2><table id="tasks"></table><h2>Cross-task matrix</h2><table id="matrix"></table>
<h2>Rejected candidates</h2><table id="rej"></table>
<script id="data" type="application/json">{payload}</script>
<script>
const d = JSON.parse(document.getElementById('data').textContent);
const T = d.tasks;
document.getElementById('sub').innerHTML = `Base <code>${{d.repo.url}}</code> @ <code>${{d.repo.tag}}</code>`;
const k = [["Tasks shipped", T.length], ["Rejected", d.rejected.length],
  ["Tokens / task", (d.tokens_per_task||0).toLocaleString()], ["Model calls", d.model_calls||0],
  ["Self-test", d.selftest && d.selftest.total ? `${{d.selftest.caught}}/${{d.selftest.total}}` : "-"]];
document.getElementById('kpis').innerHTML = k.map(([a,b])=>`<div class="kpi">${{a}}<b>${{b}}</b></div>`).join('');
const head = ["Task","Category","F2P","Mutants","Wrong (repair/held-out)","Tamper","Independence","Difficulty"];
document.getElementById('tasks').innerHTML = `<tr>${{head.map(h=>`<th>${{h}}</th>`).join('')}}</tr>` + T.map(t=>
 `<tr><td><code>${{t.slug}}</code></td><td>${{t.category}}</td><td>${{t.f2p}}</td><td>${{t.mutants}}</td>
  <td>${{t.wrong_repair}} / ${{t.wrong_heldout}}</td><td>${{t.tamper}}</td>
  <td>${{t.independence==null?'-':Math.round(t.independence*100)+'%'}}</td>
  <td class="${{t.difficulty}}">${{t.difficulty}}</td></tr>`).join('');
const m = (d.variation||{{}}).cross_task_matrix||{{}}; const s = Object.keys(m);
document.getElementById('matrix').innerHTML = s.length ? `<tr><th></th>${{s.map(x=>`<th>${{x}}</th>`).join('')}}</tr>` +
 s.map(r=>`<tr><th>${{r}}</th>${{s.map(c=>`<td>${{m[r][c]}}</td>`).join('')}}</tr>`).join('') : '<tr><td>not computed</td></tr>';
document.getElementById('rej').innerHTML = `<tr><th>Candidate</th><th>Gate</th></tr>` +
 d.rejected.map(r=>`<tr><td><code>${{r.slug}}</code></td><td>${{r.gate}}</td></tr>`).join('');
</script></body></html>"""


def sync_readme(cfg: Config, check: bool = False) -> bool:
    readme = cfg.root / "README.md"
    text = readme.read_text(encoding="utf-8")
    if START not in text or END not in text:
        return True
    block = f"{START}\n{results_markdown(collect(cfg))}\n{END}"
    new = re.sub(re.escape(START) + r".*?" + re.escape(END), lambda _m: block, text, flags=re.S)
    if check:
        return new == text
    readme.write_text(new, encoding="utf-8")
    return True
