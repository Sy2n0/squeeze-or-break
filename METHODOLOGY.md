# Methodology

This document describes how squeeze-or-break measures token compression tools, and records every change to the measurement rules. If a rule changes, all tools are measured again under the new rule; results from different rule sets are never mixed in one table.

## What is measured

For every tool and every corpus sample:

- **Token reduction** (Squeeze): `1 - tokens_after / tokens_before` for that sample.
- **Strict preservation** (Break): the share of the sample's *required facts* that are still present in the compressed output.
- **Recoverable preservation**: strict preservation plus facts the tool lets an agent get back through a pointer it printed in its output (for example `rtk recall <id>`). The pointer is followed at measurement time with the tool's own recovery mechanism; only text actually returned counts.
- **Determinism**: each sample is compressed 3 times; outputs must match (see [Determinism](#determinism)).

The leaderboard aggregates these per tool:

| Column | Definition |
|---|---|
| Token reduction, median per sample | median of the per-sample reductions. **This is the ranking key**, so a few very large samples cannot decide the order |
| Token reduction, total | `1 - Σafter / Σbefore` over all samples (weights large samples) |
| Coverage (output changed) | share of samples whose compressed output differs from the raw output of the same run |
| Median on changed samples | median reduction over the samples in *Coverage* only |
| Samples grown | samples with more tokens after compression than before |
| Strict / Recoverable preservation | Σfacts kept / Σrequired facts (fact-weighted) |
| Samples losing a required fact | samples where strict preservation < 100% |
| Deterministic | `yes` only if every sample's 3 outputs match |

**The ranking depends on the corpus mix.** A tool that is strong on one output type and leaves others untouched moves when the share of that type changes. The README always includes a per-output-type table next to the overall one.

## Corpus

- Samples are verbose outputs of real commands (pytest failures, `git log/show/diff`, `ls`, `find`, `grep`, `npm`, `pip install`, `tsc`, `eslint`) run on permissively licensed public repositories at pinned commits. Recipes are in `corpus/recipes/`, snapshots in `corpus/samples/`.
- Tests fail because the recipe injects a small, documented mutation (`mutation.why` in the recipe).
- Everything is collected inside one pinned Linux image (`sob-runtime`). Repositories and packages are downloaded in a separate *fetch* step; commands then run with `--network none`, and the collector stops if any network interface other than `lo` exists.
- Downloaded packages are pinned by name and sha256 in `corpus/recipes/locks/`; a different download stops the collection.
- Machine and personal details are replaced with placeholders (`<WORKDIR>`, `<TMP>`, `<HOME>`, `<USER>`, `<HOST>`, `<AUTHOR>`, `<EMAIL>`, `<CACHE>`).
- Values that change from run to run are normalized in the same way for raw and compressed text: elapsed times (`in 4.25s`, `429ms`) become `<TIME>`, Python object addresses become `<ADDR>`, npm debug-log timestamps become `<TIME>`.
- Commands whose output depends on the current date, **`git` and `ls`**, run under a **fixed, frozen clock** (libfaketime): the pinned commit time + 1 day. This covers the raw run and the tool run alike (for example `rtk git log`, whose relative dates come from the `git` it calls). Relative dates (`%ar`) and `ls -l` date formats therefore do not depend on the day of the run. Other commands (pytest, npm, pip, tsc, eslint, find, grep) run on the real clock: their only time-dependent output is elapsed time, which is normalized, and some of their tests use sleeps and time limits that a faked clock breaks.

## Facts

Facts are taken from a **structured side channel of the same command**, never by parsing the verbose text: a pytest plugin (test ids, first line of each error, `file:line`), git machine formats (`--format`, `--name-only`), `pip --report`, `eslint --format json`, `tsc --pretty false`, `npm ls --json`, and statements declared in the recipe. The collector checks that every fact appears in the raw output; otherwise the recipe is rejected.

A fact is found when:

| Match | Rule |
|---|---|
| substring (default) | the fact appears in the text after normalizing path separators and whitespace |
| hash | a prefix of 7+ characters of the commit hash appears as a word |
| package | name and version match after PEP 503 name normalization |
| location (`path:line`) | substring as above, **or** grouped by file: a line that is only the path (optionally followed by `(…)` and/or `:`) followed, before the next such heading, by a line starting with the line number and a separator (`513:`, `513-`, `513 `) |

Error facts use only the first 80 characters of the first line, so tools that shorten long lines can still keep them.

## How tools are attached

Every tool runs with its **official default settings**, in its own local image (`docker/tools/<name>/`) built from its official release with sha256 verification, with networking disabled. Tool state (home and XDG directories, stores) is a fresh temporary directory for every compression, so cross-call memory features are not measured.

- **Fixture method** (tools that run commands): the recipe is executed twice in the same fixture, once raw and once through the tool, and the tool is compared with *that* raw output (not the stored snapshot). Hook-based tools receive the command as an agent would type it (`python -m pytest …`, `git log …`, `npm ls --all`) and run exactly what their Claude Code hook produces:
  - RTK: `rtk rewrite "<command>"`; exit 0 or 3 runs the rewritten command, exit 1 runs the original (counted as *passthrough*).
  - squeez: a PreToolUse JSON payload is passed to `squeez hook pre-tool-use`; its `updatedInput.command` is run.
- **Snapshot method** (proxies): the sample is placed as the newest `tool_result` in a fake Anthropic Messages request and sent through the tool's proxy to a fake upstream inside the measurement process. No real API is called.
  - Headroom: a fresh `headroom proxy` per sample, default `coding` profile (`cache` mode). The request is sent only after `/health` reports Kompress ready, because requests that arrive earlier pass through uncompressed. If the proxy logs `Optimization failed`, the sample is recorded as an **error**, not as 0% compression. Models and tokenizer files are pinned by Hugging Face commit and sha256 (`docker/tools/headroom/models.lock.json`); measurement runs with `HEADROOM_OFFLINE=1`. Offline output was checked to be byte-identical to online output on 5 samples of different types (pytest, grep, git diff, npm ls, pip install).
- Recovery: RTK `rtk recall <id> --full`; squeez `squeez_retrieve` through `squeez mcp`; Headroom by having the fake upstream call `headroom_retrieve`, which the proxy resolves and sends back as a follow-up request. Recovered text gets the same placeholder scrubbing as the output.

## Determinism

The 3 outputs of a sample are compared after masking the hex ID inside each recovery pointer the tool printed. Token counts and preservation always use the unmasked text.

## Token counting

The headline counter is currently `tiktoken-o200k_base@0.14.0`, an open tokenizer used as an **approximation; it is not Claude's tokenizer** (Anthropic's token counting API needs a credit balance). UTF-8 bytes are reported alongside. Counts are cached per counter id in `token_counts/`.

## Reproducibility

Each run records the image (recipe hash, base digest, local image id), tool versions, network mode and observed interfaces, the real start time (`started_at`) and the fixed-clock rule. Sample metadata records the source repository, commit, license, command, mutation and clock.

## Change log

All dates are UTC. "All tools" means every tool in the table at that date, measured again after the change.

| Date | Change | Why | Applies to |
|---|---|---|---|
| 2026-11-29 | Initial rules: substring / hash / package matching, strict and recoverable preservation, identity baseline | first release of the measurement code | all tools |
| 2026-11-29 | Fixture tools are compared with the raw output of the same run, not the stored snapshot | a re-run can legitimately differ from the snapshot | all fixture tools |
| 2026-11-29 | Email scrubbing no longer matches `name@version` or diff lines such as `+@click.command`; corpus re-collected | npm trees and decorators were being replaced by `<EMAIL>` (caught by the pre-commit privacy check) | corpus |
| 2026-11-30 | Headline token reduction is the median per sample; total kept as a secondary column; *Samples grown* column added | a few very large samples dominated the total | report |
| 2026-11-30 | Elapsed-time normalization extended to summary lines in other formats (`… 3 passed in 0.24s`) and millisecond figures (`429ms`) | tools reprint timings in their own formats; the committed samples were unchanged by the new rule | raw and compressed text, all tools |
| 2026-11-30 | **Recovery IDs are masked for the determinism check** | RTK's recovery ID is a hash of the raw output, which contains a per-run temp path, so identical outputs were flagged as nondeterministic. The rule masks only hex IDs inside pointers the tool itself printed, never the content | all tools (RTK, squeez, Headroom); token counts and preservation unaffected |
| 2026-11-30 | **Location facts accept the grouped-by-file form** (path heading, then `513: …`) | Headroom regroups `grep` output by file; the information was intact but scored 0 under substring-only matching. Plain substring matching is unchanged, the grouped form is only added | all tools, all re-measured |
| 2026-11-30 | The collector clears the scratch area outside the repository between samples; 2 pip samples re-collected | `pip --target {tmp}/site` was not reset, so two pip samples carried warnings left by the previous sample | corpus |
| 2026-11-30 | Headroom: wait for Kompress readiness; `Optimization failed` recorded as an error | early requests pass through uncompressed; a failed optimization must not count as 0% | Headroom (proxy method) |
| 2026-11-30 | *Coverage* and *Median on changed samples* columns added; README chart of median reduction vs strict preservation | separate "does little" from "does a lot on few outputs"; show the trade-off rather than a single winner | report |
| 2026-11-30 | Per-tool footnotes in the report come from the current tool definitions; measured values still come only from the stored runs | footnotes describe tool behavior, not results; a wording fix should not require a re-run | report |
| 2026-11-30 | `git` and `ls` commands run under a frozen clock (libfaketime, pinned commit time + 1 day); `started_at` and the clock rule recorded in run metadata | `rtk git log` prints relative dates, and `ls -l` switches date format after 6 months, so results depended on the day of the run. A first attempt applied the clock to every command; it made time-dependent tests in one pytest sample fail (frozen clock) or spin (running clock), so the clock was limited to `git` and `ls`. The committed corpus is byte-identical under the final rule | corpus and all fixture tools, all re-measured |
