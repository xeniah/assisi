"""Atlas CLI: init, index, query, eval, backend, cost."""
from __future__ import annotations

import json
from pathlib import Path
from typing import List, Optional

import typer

from atlas import config as config_mod
from atlas.index.store import Store

app = typer.Typer(help="Atlas: read-only reasoning agent over large multi-repo codebases.")


def _load(config_path: Optional[Path]) -> config_mod.AtlasConfig:
    path = config_path or Path("atlas.toml")
    if not path.exists():
        typer.echo(f"no config at {path}; run `atlas init` first", err=True)
        raise typer.Exit(1)
    return config_mod.load_config(path)


@app.command()
def init(path: Path = typer.Option(Path("atlas.toml"), help="Config file to create")):
    """Write a template atlas.toml."""
    if path.exists():
        typer.echo(f"{path} already exists")
        raise typer.Exit(1)
    path.write_text(config_mod.TEMPLATE)
    typer.echo(f"wrote {path}; edit backends/repos, then run `atlas index --all`")


@app.command()
def index(
    all_repos: bool = typer.Option(False, "--all", help="Index every configured repo"),
    repo: Optional[str] = typer.Option(None, help="Index one repo by id"),
    report: bool = typer.Option(False, "--report", help="Show index state, no work"),
    config: Optional[Path] = typer.Option(None, "--config"),
):
    """Tier-0 structural indexing (CPU-only, no LLM tokens)."""
    cfg = _load(config)
    store = Store(cfg.workspace)
    if report:
        rows = store.global_db.execute(
            "SELECT id, loc, tier, head_sha, last_fetch FROM repos ORDER BY id"
        ).fetchall()
        for r in rows:
            typer.echo(f"{r['id']:30s} tier {r['tier']}  {r['loc']:>9d} LOC  "
                       f"@{r['head_sha']}  fetched {r['last_fetch']}")
        typer.echo(f"{len(rows)} repos indexed")
        return
    from atlas.ingest.tier0 import index_repo

    targets = cfg.repos if all_repos else [cfg.repo(repo)] if repo else []
    if not targets:
        typer.echo("nothing to do: pass --all or --repo <id>", err=True)
        raise typer.Exit(1)
    for r in targets:
        stats = index_repo(store, r)
        typer.echo(f"{r.id}: {stats['files']} files, {stats['symbols']} symbols, "
                   f"{stats['loc']} LOC @{stats['sha']}")


@app.command()
def query(
    question: str = typer.Argument(...),
    backend: Optional[str] = typer.Option(None, help="Backend name from config"),
    cap: Optional[float] = typer.Option(None, help="Budget cap in USD"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip the estimate confirmation"),
    resume: Optional[str] = typer.Option(None, help="Resume a halted query by id"),
    max_steps: int = typer.Option(15),
    config: Optional[Path] = typer.Option(None, "--config"),
):
    """Ask a grounded question across the indexed corpus."""
    cfg = _load(config)
    store = Store(cfg.workspace)
    from atlas.model.backends import build_backend
    from atlas.query import estimator, planner
    from atlas.query.loop import run_query

    backend_name = backend or cfg.default_backend
    be = build_backend(backend_name, cfg.backends[backend_name])
    cap_usd = cap if cap is not None else cfg.default_cap_usd

    qclass = planner.classify(question)
    est = estimator.estimate(store, qclass, be.caps().model_id)
    typer.echo(f"Estimate: ${est.low:.2f} - ${est.high:.2f}  "
               f"({qclass}, strategy=auto, {be.caps().model_id}, basis={est.basis})")
    typer.echo(f"Budget cap: ${cap_usd:.2f}")
    if not yes and est.high > 0.25:
        typer.confirm("Proceed?", abort=True)

    outcome = run_query(
        question, config=cfg, store=store, backend=be, cap_usd=cap_usd,
        query_id=resume, max_steps=max_steps,
    )
    typer.echo("\n" + outcome.answer)
    if outcome.citations:
        typer.echo("\nCitations (verified):")
        for c in outcome.citations:
            typer.echo(f"  {c}")
    if outcome.stripped:
        typer.echo(f"\n({len(outcome.stripped)} unverifiable claim(s) removed: "
                   f"{outcome.stripped})")
    typer.echo(f"\n[{outcome.status}] {outcome.calls} model calls, "
               f"{outcome.steps} steps, ${outcome.cost_usd:.4f} "
               f"(query id {outcome.query_id})")
    if outcome.status != "ok":
        raise typer.Exit(2)


@app.command("eval")
def eval_cmd(
    suite: Optional[Path] = typer.Option(None, help="Golden-query directory"),
    backend: Optional[str] = typer.Option(None),
    only: Optional[List[str]] = typer.Option(None, help="Run only these golden ids"),
    config: Optional[Path] = typer.Option(None, "--config"),
):
    """Run the golden-query suite and write a metrics report."""
    cfg = _load(config)
    store = Store(cfg.workspace)
    from atlas.eval.harness import load_goldens, run_suite
    from atlas.model.backends import build_backend

    golden_dir = suite or cfg.golden_dir
    if golden_dir is None or not Path(golden_dir).is_dir():
        typer.echo("no golden dir (set golden_dir in atlas.toml or pass --suite)", err=True)
        raise typer.Exit(1)
    backend_name = backend or cfg.default_backend
    be = build_backend(backend_name, cfg.backends[backend_name])
    goldens = load_goldens(Path(golden_dir))
    report = run_suite(cfg, store, be, goldens, cfg.workspace / "eval-reports",
                       only=list(only) if only else None)
    typer.echo(json.dumps({k: v for k, v in report.items() if k != "results"}, indent=2))
    for r in report["results"]:
        mark = "PASS" if r["passed"] else "FAIL"
        typer.echo(f"  [{mark}] {r['id']:32s} recall={r['recall']} "
                   f"precision={r['precision']} ${r['cost_usd']}")


backend_app = typer.Typer(help="Backend management")
app.add_typer(backend_app, name="backend")


@backend_app.command("list")
def backend_list(config: Optional[Path] = typer.Option(None, "--config")):
    cfg = _load(config)
    for name, b in cfg.backends.items():
        default = " (default)" if name == cfg.default_backend else ""
        typer.echo(f"{name}: {b.kind}/{b.model}, {b.context_tokens} ctx{default}")


@backend_app.command("probe")
def backend_probe(
    name: Optional[str] = typer.Argument(None),
    config: Optional[Path] = typer.Option(None, "--config"),
):
    """Run the judgment probe against a backend (costs a few hundred tokens)."""
    cfg = _load(config)
    from atlas.model.backends import build_backend
    from atlas.model.probe import run_judgment_probe

    backend_name = name or cfg.default_backend
    be = build_backend(backend_name, cfg.backends[backend_name])
    report = run_judgment_probe(be)
    typer.echo(f"{backend_name}: judgment_score={report.judgment_score:.2f} "
               f"({report.cases_run} cases)")


@app.command("cost")
def cost_report(config: Optional[Path] = typer.Option(None, "--config")):
    """Spend summary by day and query."""
    cfg = _load(config)
    store = Store(cfg.workspace)
    rows = store.global_db.execute(
        "SELECT substr(ts,1,10) AS day, kind, COUNT(*) AS calls, SUM(in_tok) AS in_tok,"
        " SUM(out_tok) AS out_tok, SUM(usd) AS usd FROM cost_events"
        " GROUP BY day, kind ORDER BY day DESC LIMIT 30"
    ).fetchall()
    for r in rows:
        typer.echo(f"{r['day']}  {r['kind']:10s} {r['calls']:>4d} calls  "
                   f"{r['in_tok'] or 0:>9d} in / {r['out_tok'] or 0:>7d} out  "
                   f"${r['usd'] or 0:.4f}")
    total = store.global_db.execute("SELECT SUM(usd) AS t FROM cost_events").fetchone()
    typer.echo(f"total spend: ${total['t'] or 0:.4f}")


def main():
    app()


if __name__ == "__main__":
    main()
