# Contributing

squeeze-or-break publishes numbers about other people's tools. A wrong number or an unsupported claim is the worst
mistake this project can make, so every change, from a typo fix to a new tool, follows the accuracy rules below.
How measurements work is in [METHODOLOGY.md](METHODOLOGY.md).

## Setup

```bash
uv sync
uv run sob privacy install-hook   # pre-commit hook: privacy check and `sob verify-all` on the staged tree
uv run sob tokens fetch           # tokenizer vocabulary (sha256-pinned), needed to recompute token counts
uv run pytest
```

Measuring and collecting need Docker (see the Quick start in [README.md](README.md)).

## Accuracy rules

These apply to README.md, METHODOLOGY.md, `docs/`, `evidence/`, code comments that describe a tool, issues and PR
descriptions.

1. **Numbers are generated, never typed.** Every measured value in the README (tables, top block, chart) comes from
   `uv run sob corpus report --readme`, which reads the committed result files. Do not edit the blocks between
   `<!-- sob:… -->` markers by hand. `sob verify-all` fails if hand-written prose in README.md or METHODOLOGY.md
   contains a number that looks measured (a percentage, a token or byte count, a fraction, a count of samples or
   facts); a number that only looks measured goes in the allow list in METHODOLOGY.md with the reason.
2. **Every factual sentence has an evidence link**: a committed result file (`results/corpus/`), a record in
   `evidence/` (the script and its output), the code that does it, or an official document or source URL with the
   tool version and the date it was read. Something you checked by hand goes into `evidence/<topic>/` (script +
   output, listed in `evidence/README.md`) before it is cited.
3. **Inferences are labeled as inferences** ("Inference:", "we believe", "likely"). Do not explain *why* a tool
   behaves a certain way unless the explanation has an evidence link. Questions to maintainers are written as
   "observation + is this intended?".
4. **No unscoped superlatives or generalizations.** "Best", "fastest", "lossless", "always" only when measured and
   scoped (for example "highest median token reduction on this corpus"). Token counts from an approximate tokenizer
   are labeled as approximations where the number appears.
5. **Nothing is excluded silently.** A tool, sample or run that is left out is listed in METHODOLOGY.md with the
   date and the reason (*Excluded tools and samples*, *Superseded runs*). A change to a measurement rule
   (matching, normalization, aggregation) gets a row in the METHODOLOGY.md change log with the date, the reason and
   what it applies to. The outputs the rule can affect are checked; if any committed sample or tool output changes,
   all tools are measured again under the new rule.
6. **`uv run sob verify-all` must pass.** It recomputes every published number from the committed outputs and the
   corpus, without caches, and the pre-commit hook runs it on the staged tree. Do not bypass the hook
   (`--no-verify`). Exit code 2 means it could not check; that blocks the commit too.
7. **Results are never adjusted to match expectations.** If a number looks wrong, open an issue with the evidence
   instead of changing, rounding away or dropping it. A result that was published and later found to be wrong is
   fixed, the affected measurements are re-run, and the correction is recorded with its date.

Also for every change:

- Everything committed is in English.
- No secrets (API keys, tokens) anywhere in code, configs, logs, results or the corpus.
- Corpus text is scrubbed: machine paths, user and host names, git person names and emails become placeholders
  (`<WORKDIR>`, `<USER>`, `<AUTHOR>`, `<EMAIL>`, …). The pre-commit privacy check fails closed.
- New code comes with tests; anything that would call a paid API is tested against a fake server.

## Adding a tool

### Criteria

A tool is added when all of these hold. If one does not, the tool goes in *Excluded tools and samples* in
METHODOLOGY.md with the date, the reason and the sources.

- **License**: the tool's license must allow running the tool and publishing the measurement results. Source-available
  licenses qualify as well as open-source ones. The license terms must be published with the tool, as a license file
  in its repository or in the released package: a license name in package metadata alone, without the license text,
  does not show the terms. A tool is ruled out when its terms forbid benchmarking or publishing results, or when it
  is unclear whether they allow publishing results (for example a confidentiality clause covering the tool).
  Redistribution terms are not a criterion: images that contain a tool are built locally from the official release
  and never published. The license texts the current decisions rest on are recorded in
  [`evidence/tool-licenses/`](evidence/tool-licenses/).
- **Pinned version**: a released version whose artifact can be verified, either a release asset checked against a
  sha256 or a package pinned by hash. The image installs exactly that version from the official source.
- **Telemetry can be switched off**: the tool has no telemetry, or a documented setting turns it off. It must also run
  with no network (`--network none`); anything it would otherwise download is fetched at image build time and pinned
  by hash.
- **Default settings**: the tool is measured with its official defaults. Only telemetry- and network-related settings
  may change, each listed in the README tool table and in METHODOLOGY.md with its source. A maintainer may propose a
  different configuration by PR; the reason is written next to it.

### Writing an adapter

1. **Image.** Add `docker/tools/<name>/Dockerfile` on top of `sob-runtime`: download the official release, verify its
   sha256, install it, and copy its license files into `/opt/sob/licenses/<name>/`. Register the image in `TOOLS` in
   `src/squeeze_or_break/containers.py`. Changing anything under `docker/` changes the image hash, so the tool is
   measured again.
2. **Adapter.** Subclass `Compressor` (`src/squeeze_or_break/corpus/compressors.py`) with `name`, `method`, `image`,
   `notes` (a short factual footnote for the report, describing how the tool is run, not results), `version()` and
   `compress(sample) -> Compressed`. Pick the method by how the tool attaches to an agent:
   - **Fixture** (the tool runs commands, for example through a hook): subclass `FixtureCompressor`. Implement
     `wrap(cmd, env)` to return the command the tool's own hook would run for the command an agent typed (call the
     hook's subcommand; do not re-implement its rules), `tool_env(state)` for the tool's state folder and telemetry
     switches, and `recover(text, env, cwd)` if the tool prints recovery pointers. See `RtkCompressor` and
     `SqueezCompressor`.
   - **Snapshot** (the tool transforms text or sits in a proxy): pass the stored sample through the tool and return
     its output. A proxy gets a fake upstream; no real API is called. See `HeadroomCompressor` in
     `src/squeeze_or_break/corpus/headroom_proxy.py`.
   - Register the class in `COMPRESSORS`.
3. **Recovery.** If the tool leaves a pointer to the full output, `recover` must actually call the tool's recovery
   mechanism at measurement time and return the recovered texts and the pointer strings; only text actually returned
   counts as recoverable. Hex IDs inside the declared pointers are masked for the repeat comparison
   (`mask_recovery_ids` in `src/squeeze_or_break/corpus/measure.py`), the same rule for every tool.
4. **Tests.** Add tests for the adapter, using fakes where the real tool is not available.
5. **Documentation.** Add the tool to the README tool table (version, how it is measured, settings changed with
   sources) and to METHODOLOGY.md (*How tools are attached*).
6. **Measure and report.** `uv run sob corpus measure --docker --tool <name>` (one tool at a time),
   then `uv run sob corpus report --readme`, commit the run with its outputs under `results/corpus/`, and run
   `uv run sob verify-all`.

Before results for a new tool are published, its maintainers are asked to review the setup.
