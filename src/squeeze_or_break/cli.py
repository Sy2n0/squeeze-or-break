"""`sob` CLI: run / list / report."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Optional

import typer

from . import __version__
from .adapters import ADAPTERS
from .agents import AGENTS
from .config import DEFAULT_BUDGET_USD, load_config
from .report import summarize
from .results import load_results
from .runner import execute, make_plan
from .suites import list_suites, load_suite

app = typer.Typer(help="squeeze-or-break: neutral benchmark for token compression tools.")


@app.command()
def run(
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="YAML run config."),
    tool: Optional[str] = typer.Option(None, help="Compression tool adapter."),
    agent: Optional[str] = typer.Option(None, help="Agent runner."),
    model: Optional[str] = typer.Option(None, help="Model name passed to the agent."),
    suite: Optional[str] = typer.Option(None, help="Suite name or directory."),
    task: Optional[list[str]] = typer.Option(None, "--task", help="Run only these task ids."),
    repeats: Optional[int] = typer.Option(None, help="Repeats per task."),
    seed: Optional[int] = typer.Option(None, help="Base seed (repeat i uses seed+i)."),
    budget_usd: Optional[float] = typer.Option(
        None, "--budget-usd", help=f"Hard spending cap in USD. [default: {DEFAULT_BUDGET_USD}]"
    ),
    output_dir: Optional[str] = typer.Option(None, help="Where results are written."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show the plan and cost, run nothing."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip the cost confirmation prompt."),
) -> None:
    """Run a suite with one tool and record results."""
    try:
        cfg = load_config(
            config,
            dict(
                tool=tool,
                agent=agent,
                model=model,
                suite=suite,
                tasks=task or None,
                repeats=repeats,
                seed=seed,
                budget_usd=budget_usd,
                output_dir=output_dir,
            ),
        )
        plan = make_plan(cfg)
    except ValueError as e:
        typer.secho(f"error: {e}", fg="red", err=True)
        raise typer.Exit(2)

    typer.echo(plan.describe())
    if dry_run:
        typer.echo("dry run: nothing executed.")
        return
    if plan.estimated_cost_usd > 0 and not yes:
        if plan.estimated_cost_usd > cfg.budget_usd:
            typer.secho(
                "warning: estimate exceeds budget cap; the run will stop at the cap.", fg="yellow"
            )
        typer.confirm("This run calls a paid API. Continue?", abort=True)

    # argv[0] is a local absolute path, so it is not kept in public results.
    summary = execute(cfg, config_path=config, argv=["sob", *sys.argv[1:]])
    passed = sum(r.passed for r in summary.results)
    typer.echo(
        f"run_id={summary.run_id} passed={passed}/{len(summary.results)} "
        f"spent=${summary.spent_usd:.4f}"
    )
    typer.echo(f"results: {summary.results_path}")
    typer.echo(f"meta:    {summary.meta_path}")
    if summary.stopped_reason:
        typer.secho(
            f"stopped: {summary.stopped_reason}; skipped {len(summary.skipped)} runs", fg="yellow"
        )


@app.command("list")
def list_cmd() -> None:
    """List available tools, agents and suites."""
    typer.echo("tools:  " + ", ".join(sorted(ADAPTERS)))
    typer.echo("agents: " + ", ".join(sorted(AGENTS)))
    typer.echo("suites:")
    for name in list_suites():
        ids = [t.id for t in load_suite(name)]
        typer.echo(f"  {name} ({len(ids)}): " + ", ".join(ids))


@app.command()
def report(
    results_dir: Path = typer.Option(Path("results"), help="Results file or directory."),
    model: Optional[str] = typer.Option(None, help="Only results for this model."),
) -> None:
    """Print a markdown summary table from result JSONL files."""
    if not results_dir.exists():
        typer.secho(f"error: not found: {results_dir}", fg="red", err=True)
        raise typer.Exit(2)
    results = load_results(results_dir)
    if model:
        results = [r for r in results if r.model == model]
    models = sorted({r.model for r in results})
    if len(models) > 1:
        # Models after 4.7 use a different tokenizer, so token counts cannot be compared across models.
        typer.secho(
            f"error: results mix models {models}; pick one with --model", fg="red", err=True
        )
        raise typer.Exit(2)
    typer.echo(summarize(results))


@app.command("verify-all")
def verify_all_cmd(
    outreach: Optional[Path] = typer.Option(None, help="Local outreach directory (default: ./outreach; skipped if absent)."),
) -> None:
    """Recompute every published number from committed inputs and compare (exit 0 ok, 1 mismatch, 2 cannot verify)."""
    from .verify_all import main as verify_all_main

    raise typer.Exit(verify_all_main(["--outreach", str(outreach)] if outreach else []))


outreach_app = typer.Typer(help="Maintainer-review drafts generated from the result files (local, gitignored).")
app.add_typer(outreach_app, name="outreach")


@outreach_app.command("render")
def outreach_render(
    dir: Path = typer.Option(Path("outreach"), help="Directory with templates/<name>.md; drafts are written next to it."),
    out: Path = typer.Option(Path("results/corpus"), help="Results directory."),
) -> None:
    """Render outreach/templates/*.md into outreach/*.md with numbers from the headline runs (never by hand)."""
    from .corpus.measure import latest_runs_per_tool, merge_runs
    from .outreach import TemplateError, render_all, template_numbers, templates

    tpls = templates(dir)
    if not tpls:
        typer.secho(f"error: no templates in {dir / 'templates'}", fg="red", err=True)
        raise typer.Exit(2)
    hand = [p for t in tpls for p in template_numbers(t.name, t.read_text(encoding="utf-8"))]
    if hand:
        for p in hand:
            typer.secho(p, fg="red", err=True)
        raise typer.Exit(1)
    keep = latest_runs_per_tool(out)
    rows, meta = merge_runs(list(keep), keep)
    try:
        rendered = render_all(dir, rows, meta, out)
    except TemplateError as e:
        typer.secho(f"error: {e}", fg="red", err=True)
        raise typer.Exit(2)
    for path, text in rendered.items():
        path.write_bytes(text.encode("utf-8"))
        typer.echo(f"wrote {path.as_posix()}")


@outreach_app.command("package")
def outreach_package(
    dir: Path = typer.Option(Path("outreach"), help="Directory with templates/<tool>-details.md; zips are written there."),
    out: Path = typer.Option(Path("results/corpus"), help="Results directory."),
) -> None:
    """Write outreach/<tool>-review.zip for every <tool>-details.md template (DETAILS.md, results, evidence, samples)."""
    from .corpus.measure import latest_runs_per_tool, merge_runs
    from .outreach import TemplateError, build_packages, details_paths, write_package

    keep = latest_runs_per_tool(out)
    rows, meta = merge_runs(list(keep), keep)
    try:
        packages = build_packages(Path("."), dir, rows, meta, out)
    except TemplateError as e:
        typer.secho(f"error: {e}", fg="red", err=True)
        raise typer.Exit(2)
    if not packages:
        typer.secho(f"error: no <tool>-details.md templates in {dir / 'templates'}", fg="red", err=True)
        raise typer.Exit(2)
    bad = [(z, p) for z, files in packages.items() for p in details_paths(files["DETAILS.md"].decode("utf-8"), files)]
    for z, p in bad:
        typer.secho(f"error: {z.name}: DETAILS.md names `{p}`, which is not in the package", fg="red", err=True)
    if bad:
        raise typer.Exit(1)
    for path, files in packages.items():
        write_package(path, files)
        typer.echo(f"wrote {path.as_posix()} ({len(files)} files)")


@app.command("install")
def install_cmd(
    agent: str = typer.Argument(..., help="Agent to install (claude-code)."),
    config: Path = typer.Option(Path("configs/agents/claude-code.yaml"), help="Agent config."),
) -> None:
    """Install the pinned agent version into .sob/tools/."""
    if agent != "claude-code":
        typer.secho(f"error: unknown agent {agent!r}", fg="red", err=True)
        raise typer.Exit(2)
    from .agents.claude_code import ClaudeCodeAgent, install, load_agent_config

    version = load_agent_config(config)["version"]
    path = install(version)
    typer.echo(f"installed Claude Code {ClaudeCodeAgent({'config': str(config)}).version()} at {path}")


corpus_app = typer.Typer(help="Corpus mode: verbose command outputs + facts that must survive.")
app.add_typer(corpus_app, name="corpus")


@corpus_app.command("collect")
def corpus_collect(
    recipes: Optional[list[Path]] = typer.Argument(None, help="Recipe files (default: all)."),
    out: Path = typer.Option(Path("corpus/samples"), help="Where samples are written."),
    sample: Optional[list[str]] = typer.Option(None, help="Only these sample ids."),
    docker: bool = typer.Option(False, "--docker", help="Collect inside the pinned Linux image."),
    repo_cache: Optional[Path] = typer.Option(
        None, help="Use bare clones from `sob corpus fetch` instead of the network."),
) -> None:
    """Run recipes on public repos and save scrubbed samples with their facts."""
    from .corpus import Collector, RecipeError, load_recipe

    paths = recipes or sorted(Path("corpus/recipes").glob("*.yaml"))
    if docker:
        from .corpus.docker_runner import collect_in_docker

        try:
            raise typer.Exit(collect_in_docker(list(paths), out, sample))
        except RecipeError as e:
            typer.secho(f"error: {e}", fg="red", err=True)
            raise typer.Exit(2)
    for p in paths:
        try:
            got = Collector(load_recipe(p), recipe_path=p).collect(
                set(sample) if sample else None, repo_cache=repo_cache)
        except RecipeError as e:
            typer.secho(f"error: {p}: {e}", fg="red", err=True)
            raise typer.Exit(2)
        for s in got:
            d = s.save(out)
            typer.echo(f"{s.sample_id}: {s.meta['output_bytes']} bytes, "
                       f"{s.meta['facts_required']} required facts -> {d.as_posix()}")


@corpus_app.command("fetch")
def corpus_fetch(
    recipes: Optional[list[Path]] = typer.Argument(None, help="Recipe files (default: all)."),
    cache: Path = typer.Option(Path(".sob/cache/repos"), help="Where bare clones are kept."),
) -> None:
    """Download recipe repositories (the only step that needs the network)."""
    from .corpus import Collector, RecipeError, load_recipe

    for p in recipes or sorted(Path("corpus/recipes").glob("*.yaml")):
        try:
            dest = Collector(load_recipe(p), recipe_path=p).fetch(cache)
        except RecipeError as e:
            typer.secho(f"error: {p}: {e}", fg="red", err=True)
            raise typer.Exit(2)
        typer.echo(f"{p.name}: {dest.as_posix()}")


@corpus_app.command("measure")
def corpus_measure(
    tool: Optional[list[str]] = typer.Option(None, "--tool", help="Compressors (default: identity)."),
    repeats: int = typer.Option(3, help="Runs per sample for the determinism check."),
    root: Path = typer.Option(Path("corpus/samples"), help="Corpus directory."),
    out: Path = typer.Option(Path("results/corpus"), help="Where results are written."),
    docker: bool = typer.Option(False, "--docker", help="Measure inside sob-runtime with --network none."),
) -> None:
    """Compress every sample with each tool; record token reduction and fact preservation."""
    tools = tool or ["identity"]
    if docker:
        from .corpus.compressors import COMPRESSORS

        groups: dict[str | None, list[str]] = {}
        for t in tools:
            if t not in COMPRESSORS:
                typer.secho(f"error: unknown compressor {t!r} (available: {sorted(COMPRESSORS)})", fg="red", err=True)
                raise typer.Exit(2)
            groups.setdefault(COMPRESSORS[t].image, []).append(t)
        # Each tool is measured in its own image (sob-tool-<name>). Different images give separate runs (run_id),
        # and `sob corpus report` combines the latest run per tool. Measurement containers always use --network none.
        # One measurement at a time: a parallel run slowed fixture commands enough to hit a tool's own command
        # timeout (METHODOLOGY.md, change log 2026-11-30), so a second `measure --docker` is refused.
        lock = Path(".sob/measure.lock")
        lock.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            typer.secho(f"error: another measurement is running ({lock} exists; delete it if that run is gone)",
                        fg="red", err=True)
            raise typer.Exit(2)
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        try:
            _measure_groups(groups, repeats, root, out)
        finally:
            lock.unlink(missing_ok=True)
        raise typer.Exit(0)
    _measure_local(tools, repeats, root, out)


def _measure_groups(groups: dict, repeats: int, root: Path, out: Path) -> None:
    import subprocess

    from . import containers as C

    for image, names in groups.items():
        try:
            d = C.docker_bin()
            spec = C.RUNTIME if image is None else C.TOOLS[image]
            ref, info = C.ensure_image(d, spec, Path(".").resolve())
        except (C.ContainerError, KeyError) as e:
            typer.secho(f"error: {e}", fg="red", err=True)
            raise typer.Exit(2)
        cmd = ["python", "-m", "squeeze_or_break.cli", "corpus", "measure", "--repeats", str(repeats),
               "--root", root.as_posix(), "--out", out.as_posix()]
        for t in names:
            cmd += ["--tool", t]
        args = C.run_args(d, ref, Path(".").resolve(), cmd, image_info=info, network="none",
                          env={"SOB_COLLECTOR_RUNTIME": "docker", "SOB_REQUIRE_NO_NETWORK": "1"})
        code = subprocess.run(args).returncode
        if code != 0:
            raise typer.Exit(code)


def _measure_local(tools: list[str], repeats: int, root: Path, out: Path) -> None:
    import sys

    from .corpus import load_corpus
    from .corpus.compressors import get_compressor
    from .corpus.measure import run_measure
    from .counters import CounterError, load_counters

    try:
        comps = [get_compressor(t) for t in tools]
        run_id, path = run_measure(load_corpus(root), comps, load_counters(), out, repeats=repeats,
                                   argv=["sob", *sys.argv[1:]])
    except (CounterError, ValueError) as e:
        typer.secho(f"error: {e}", fg="red", err=True)
        raise typer.Exit(2)
    typer.echo(f"run_id={run_id}\nresults: {path.as_posix()}")


@corpus_app.command("report")
def corpus_report(
    run: Optional[list[Path]] = typer.Argument(
        None, help="Run JSONL files to combine (default: the latest run of each tool in results/corpus)."),
    out: Path = typer.Option(Path("results/corpus"), help="Results directory."),
    categories: bool = typer.Option(False, help="Also show the per-category table."),
    readme: bool = typer.Option(False, help="Write the table into README.md between the markers."),
) -> None:
    """Render the leaderboard from corpus runs (never write numbers by hand)."""
    from .corpus.measure import latest_runs_per_tool, merge_runs
    from .corpus.report import render, render_categories, render_full, update_readme

    try:
        if run:
            rows, meta = merge_runs(list(run))
        else:
            keep = latest_runs_per_tool(out)
            rows, meta = merge_runs(list(keep), keep)
    except (ValueError, FileNotFoundError) as e:
        typer.secho(f"error: {e}", fg="red", err=True)
        raise typer.Exit(2)
    typer.echo(render(rows, meta))
    if categories:
        typer.echo("\n" + render_categories(rows, meta))
    table = render_full(rows, meta)  # the README also gets the per-output-type table
    if readme:
        from .corpus.chart import render_svg, render_types_svg
        from .corpus.report import CHART_PATH, TYPES_CHART_PATH, render_tradeoff

        for path, svg_text in ((CHART_PATH, render_svg(rows, meta)), (TYPES_CHART_PATH, render_types_svg(rows, meta))):
            svg = Path(path)
            svg.parent.mkdir(parents=True, exist_ok=True)
            svg.write_text(svg_text, encoding="utf-8", newline="\n")
        p = Path("README.md")
        p.write_text(update_readme(p.read_text(encoding="utf-8"), table, render_tradeoff(rows, meta)),
                     encoding="utf-8", newline="\n")
        typer.echo(f"\nREADME.md leaderboard updated from {meta['run_id']}")


@corpus_app.command("list")
def corpus_list(root: Path = typer.Option(Path("corpus/samples"), help="Corpus directory.")) -> None:
    """List samples."""
    from .corpus import load_corpus

    typer.echo("| sample | category | bytes | required facts | repo license | collected on |")
    typer.echo("|---|---|---|---|---|---|")
    for s in load_corpus(root):
        m = s.meta
        c = m.get("collector", {})
        typer.echo(f"| {s.sample_id} | {m['category']} | {m['output_bytes']} | "
                   f"{m['facts_required']} | {m['license']} | "
                   f"{c.get('platform', '?')}/{c.get('runtime', 'host')} |")


@corpus_app.command("verify")
def corpus_verify(root: Path = typer.Option(Path("corpus/samples"), help="Corpus directory.")) -> None:
    """Check scrubbing (no names/emails/user paths), hashes and that facts exist in outputs."""
    from .corpus.verify import platforms, verify_corpus
    from .privacy import PrivacyCheckError

    try:
        bad = verify_corpus(root)
    except PrivacyCheckError as e:  # if it cannot check, it is not a pass
        typer.secho(f"error: {e}", fg="red", err=True)
        raise typer.Exit(2)
    for sid, probs in bad.items():
        for p in probs:
            typer.secho(f"{sid}: {p}", fg="red")
    if bad:
        raise typer.Exit(1)
    plats = platforms(root)
    if len(plats) > 1:
        typer.secho(f"warning: corpus mixes collection platforms: "
                    f"{ {k: len(v) for k, v in plats.items()} }", fg="yellow")
    typer.secho("corpus OK", fg="green")


privacy_app = typer.Typer(help="Fail-closed privacy check (also used by the pre-commit hook).")
app.add_typer(privacy_app, name="privacy")


@privacy_app.command("check")
def privacy_check(
    staged: bool = typer.Option(False, "--staged", help="Check staged files (default)."),
    all_files: bool = typer.Option(False, "--all", help="Check all tracked files."),
    zip_path: Optional[Path] = typer.Option(None, "--zip", help="Check every file in a zip (emails in all files)."),
) -> None:
    """Exit 0 clean, 1 findings, 2 cannot check. Never prints the matched values."""
    from .privacy import main as privacy_main

    if zip_path is not None:
        raise typer.Exit(privacy_main(["--zip", str(zip_path)]))
    raise typer.Exit(privacy_main(["--all" if all_files else "--staged", "--repo", "."]))


@privacy_app.command("install-hook")
def privacy_install_hook() -> None:
    """Point git at .githooks/ so the privacy check runs before every commit."""
    import subprocess

    hook = Path(".githooks/pre-commit")
    if not hook.is_file():
        typer.secho("error: .githooks/pre-commit not found", fg="red", err=True)
        raise typer.Exit(2)
    subprocess.run(["git", "config", "core.hooksPath", ".githooks"], check=True)
    typer.echo("installed: git config core.hooksPath .githooks")


docker_app = typer.Typer(help="Pinned images: sob-runtime (publishable) and local tool layers.")
app.add_typer(docker_app, name="docker")


@docker_app.command("build")
def docker_build(
    image: str = typer.Argument("runtime", help="runtime, or a tool name (e.g. rtk)."),
) -> None:
    """Build an image (and its parent) if it is not built yet; print its identity."""
    import json

    from . import containers as C

    spec = C.RUNTIME if image == "runtime" else C.TOOLS.get(image)
    if spec is None:
        typer.secho(f"error: unknown image {image!r} (runtime, {', '.join(C.TOOLS)})", fg="red", err=True)
        raise typer.Exit(2)
    try:
        _, info = C.ensure_image(C.docker_bin(), spec, Path(".").resolve())
    except C.ContainerError as e:
        typer.secho(f"error: {e}", fg="red", err=True)
        raise typer.Exit(2)
    typer.echo(json.dumps(info, indent=2))


@docker_app.command("info")
def docker_info(image: str = typer.Argument("runtime")) -> None:
    """Show the recipe hash and tag of an image definition (no Docker needed)."""
    from . import containers as C

    spec = C.RUNTIME if image == "runtime" else C.TOOLS[image]
    root = Path(".").resolve()
    typer.echo(f"name:        {spec.name}")
    typer.echo(f"recipe_hash: {C.recipe_hash(spec, root)}")
    typer.echo(f"local tag:   {C.local_tag(spec, root)}")
    typer.echo(f"base:        {C.base_digest(root)}")
    typer.echo(f"publishable: {spec.publishable}")


@docker_app.command("requirements")
def docker_requirements() -> None:
    """Regenerate docker/runtime/requirements.txt (hash-pinned) from uv.lock."""
    import shutil
    import subprocess

    uv = shutil.which("uv")
    if uv is None:
        typer.secho("error: uv not found", fg="red", err=True)
        raise typer.Exit(2)
    out = subprocess.run([uv, "export", "--frozen", "--group", "dev", "--no-emit-project",
                          "--format", "requirements-txt", "--no-header"],
                         capture_output=True, text=True, check=True).stdout
    header = ("# Generated from uv.lock: uv export --frozen --group dev --no-emit-project "
              "--format requirements-txt\n"
              "# Regenerate after dependency changes: uv run sob docker requirements\n")
    Path("docker/runtime/requirements.txt").write_text(header + out, encoding="utf-8", newline="\n")
    typer.echo("wrote docker/runtime/requirements.txt")


tokens_app = typer.Typer(help="Anthropic token counting API (free) helpers.")
app.add_typer(tokens_app, name="tokens")


@tokens_app.command("check")
def tokens_check(
    model: str = typer.Option("claude-sonnet-5-5", help="Model whose tokenizer is used."),
    base_url: str = typer.Option("https://api.anthropic.com", help="API base URL."),
) -> None:
    """Check whether token counting works with ANTHROPIC_API_KEY (e.g. at a $0 balance).

    Sends one tiny count_tokens request. Never prints the key.
    """
    from .tokens import count_tokens, explain

    r = count_tokens([{"role": "user", "content": "Hello, world"}], model=model, base_url=base_url)
    typer.echo(f"model:        {model}")
    typer.echo(f"http status:  {r.status}")
    if r.ok:
        typer.echo(f"input_tokens: {r.input_tokens}")
    else:
        typer.echo(f"error type:   {r.error_type}")
        typer.echo(f"error:        {r.error_message}")
    if r.request_id:
        typer.echo(f"request-id:   {r.request_id}")
    typer.secho(explain(r), fg="green" if r.ok else "red")
    raise typer.Exit(0 if r.ok else 1)


@tokens_app.command("fetch")
def tokens_fetch() -> None:
    """Download tokenizer vocab files (sha256-pinned). The only token step that needs the network."""
    from .counters import CounterError, TiktokenCounter, build_counter
    import yaml

    cfg = yaml.safe_load(Path("configs/tokens.yaml").read_text(encoding="utf-8"))
    for name, spec in cfg["counters"].items():
        c = build_counter(name, spec, Path(cfg["vocab_dir"]))
        if isinstance(c, TiktokenCounter):
            try:
                typer.echo(f"{name}: {c.fetch().as_posix()} (sha256 verified)")
            except CounterError as e:
                typer.secho(f"error: {e}", fg="red", err=True)
                raise typer.Exit(2)


@tokens_app.command("count")
def tokens_count(files: list[Path] = typer.Argument(..., help="Text files to count.")) -> None:
    """Count a file with the headline and secondary counters."""
    from .counters import CounterError, load_counters

    try:
        cs = load_counters()
        for f in files:
            counts = cs.counts(f.read_text(encoding="utf-8"))
            typer.echo(f"{f}: " + ", ".join(f"{k}={v}" for k, v in counts.items()))
    except CounterError as e:
        typer.secho(f"error: {e}", fg="red", err=True)
        raise typer.Exit(2)


@tokens_app.command("verify")
def tokens_verify() -> None:
    """Recount corpus samples with offline counters and compare with the committed cache."""
    from .corpus import load_corpus
    from .counters import CounterError, TokenCache, load_counters, sha256_text

    try:
        cs = load_counters()
        bad = 0
        for c in cs.all:
            if not c.cacheable or c.kind == "estimate":
                continue  # API values cannot be recounted (cost, network)
            cache = TokenCache(cs.cache_dir, c.id)
            for s in load_corpus(Path("corpus/samples")):
                key = sha256_text(s.output)
                if key in cache.data and cache.data[key] != c.count(s.output):
                    bad += 1
                    typer.secho(f"{c.id}: {s.sample_id} cached {cache.data[key]} != recount", fg="red")
    except CounterError as e:
        typer.secho(f"error: {e}", fg="red", err=True)
        raise typer.Exit(2)
    if bad:
        raise typer.Exit(1)
    typer.secho("token cache OK", fg="green")


meter_app = typer.Typer(help="Metering proxy (records API usage, passes bytes through).")
app.add_typer(meter_app, name="meter")


@meter_app.command("serve")
def meter_serve(
    upstream: str = typer.Option("https://api.anthropic.com", help="Upstream API base URL."),
    port: int = typer.Option(8787, help="Local port."),
    pricing_file: Path = typer.Option(Path("configs/pricing/anthropic.yaml"), help="Price table."),
    output_dir: Path = typer.Option(Path("results"), help="Where meter.jsonl is written."),
    save_bodies: bool = typer.Option(True, help="Save masked, gzipped bodies to <output>/_bodies."),
) -> None:
    """Run the meter in the foreground for manual debugging. Ctrl+C to stop."""
    import time

    from .meter import Meter, MeterServer, load_price_table

    meter = Meter(
        upstream=upstream,
        price_table=load_price_table(pricing_file),
        results_dir=output_dir,
        bodies_dir=output_dir / "_bodies" if save_bodies else None,
    )
    with MeterServer(meter, port=port) as srv:
        typer.echo(f"meter listening on {srv.base_url()} -> {upstream}")
        typer.echo("tag requests with: <base>/_sob/<run_id>/<task_id>/<repeat>/v1/messages")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            typer.echo("stopping")


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    version: bool = typer.Option(False, "--version", help="Show version and exit."),
) -> None:
    if version:
        typer.echo(__version__)
        raise typer.Exit()
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())


if __name__ == "__main__":
    app()
