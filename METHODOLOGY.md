# Methodology

This document describes how squeeze-or-break measures token compression tools and records every change to the measurement rules, with dates (UTC), reasons and sources. When a rule changes, all tools are measured again under the new rule; results from different rule sets are never mixed in one table. Commit ids refer to this repository's history.

## What is measured

For every tool and every corpus sample:

- **Token reduction** (Squeeze): `1 - tokens_after / tokens_before` for that sample. Tokens are counted with an approximation that is not Claude's tokenizer (see [Token counting](#token-counting)).
- **Strict preservation** (Break): the share of the sample's *required facts* that are still present in the compressed output.
- **Recoverable preservation**: strict preservation plus facts the tool lets an agent get back through a pointer it printed in its output (for example `rtk recall <id>`). The pointer is followed at measurement time with the tool's own recovery mechanism; only text actually returned counts.
- **Determinism**: each sample is compressed 3 times; outputs must match (see [Determinism](#determinism)).

The leaderboard aggregates these per tool:

| Column | Definition |
|---|---|
| Token reduction, median per sample | median of the per-sample reductions (approximate token counts). **This is the ranking key**, so a few very large samples cannot decide the order |
| Token reduction, total | `1 - Σafter / Σbefore` over all samples (weights large samples) |
| Coverage (output changed) | share of samples whose compressed output differs from the raw output of the same run (sha256 comparison) |
| Median on changed samples | median reduction over the samples in *Coverage* only |
| Samples grown | samples with more tokens after compression than before |
| Strict / Recoverable preservation | Σ facts kept / Σ required facts (fact-weighted) |
| Samples losing a required fact | samples where strict preservation < 100% |
| Deterministic | `yes` only if every sample's 3 outputs match |

**The ranking depends on the corpus mix.** A tool that changes one output type and leaves others untouched moves when the share of that type changes. The README always includes a per-output-type table next to the overall one.

## Corpus

- Samples are verbose outputs of real commands (pytest failures, `git log/show/diff`, `ls`, `find`, `grep`, `npm`, `pip install`, `tsc`, `eslint`) run on permissively licensed public repositories at pinned commits. Recipes are in `corpus/recipes/`, snapshots in `corpus/samples/`. Each sample's `meta.json` records repository, commit, license, command and mutation; `tests/test_corpus.py` checks every license against an allowlist (MIT, Apache-2.0, BSD-3-Clause, BSD-2-Clause, ISC).
- Tests fail because the recipe injects a small, documented mutation (`mutation.why` in the recipe).
- Everything is collected inside one pinned Linux image (`sob-runtime`, `docker/runtime/`). Repositories and packages are downloaded in a separate *fetch* step; commands then run with `--network none`, and the collector stops if any network interface other than `lo` exists.
- Downloaded packages are pinned by name and sha256 in `corpus/recipes/locks/`; a different download stops the collection.
- **Reproducibility scope.** Collected twice on the same machine with the same image and recipes, all samples were byte-identical (`output.txt` and `facts.json`; [`evidence/collect-twice/`](evidence/collect-twice/)). Reproduction on a different machine has not been verified yet.

### Normalization

Machine-specific and run-varying values are replaced in the raw output, in the facts, and in every tool output with the same functions, so they never decide a result.

| Since | Rule | Why | Where |
|---|---|---|---|
| 2026-11-29 (a0f4ad2) | paths → `<WORKDIR>`, `<PYENV>`, `<TMP>`, `<HOME>`; user and host → `<USER>`, `<HOST>`; git author, committer and trailer names → `<AUTHOR>` (person fields only since 2026-11-30, next row); every email → `<EMAIL>` | personal and machine data must not be published | [`corpus/scrub.py`](src/squeeze_or_break/corpus/scrub.py) |
| 2026-11-30 | git person names are replaced only in person fields: `Author:` and `Commit:` lines, trailer lines such as `Signed-off-by:`, git's `Name <email>` form, and a bracketed `<Name>` as `rtk git log` prints it | the names were replaced as words everywhere. Names that are also ordinary words changed other text: the committer name `GitHub` turned `https://github.com/github/codeql-action` into `https://<AUTHOR>.com/<AUTHOR>/codeql-action`, and an author name `static` replaced a directory name in `ls` and `find` output | `PERSON_FIELD_RULES` in [`corpus/scrub.py`](src/squeeze_or_break/corpus/scrub.py); regression test `test_git_names_are_replaced_only_in_person_fields` |
| 2026-11-29 (6085049) | the prefetch cache path → `<CACHE>` | it contains a machine-specific absolute path | `Collector._scrubber` in [`corpus/collect.py`](src/squeeze_or_break/corpus/collect.py) |
| 2026-11-29 (8ce9ce8, 6085049) | elapsed time in pytest summary lines (`in 4.25s`, framed and `-q` forms) → `<TIME>`, framed line re-centred like pytest | changes on every run | `scrub_pytest_duration` |
| 2026-11-29 (6085049) | elapsed time in npm summary lines and the timestamp in npm debug-log file names → `<TIME>` | changes on every run | `scrub_tool_durations` |
| 2026-11-29 (6085049) | Python object addresses (`object at 0x…`, and pytest's truncated `....x…`) → `<ADDR>` | found by collecting the corpus twice: addresses change per run (ASLR) | `scrub_object_addresses` |
| 2026-11-29 (a0f4ad2; fixed 6085049) | email pattern no longer matches `name@version` or diff lines such as `+@click.command` | npm trees and decorators were being replaced by `<EMAIL>`; the pre-commit privacy check caught it | `EMAIL_RE` in [`corpus/scrub.py`](src/squeeze_or_break/corpus/scrub.py) |
| 2026-11-30 (c52921b) | elapsed time in summary lines of other formats (`… 3 passed in 0.24s`) and millisecond figures (`429ms`) → `<TIME>` | tools reprint timings in their own formats; the committed raw samples were unchanged by the rule | `scrub_pytest_duration`, `scrub_tool_durations` |
| 2026-11-30 (9c9b872) | `git` and `ls` commands run under a frozen clock (libfaketime) at the pinned commit time + 1 day | relative dates (`%ar`) and the `ls -l` date format (which switches after 6 months) depended on the day of the run | `Collector.needs_clock` / `_clocked`; libfaketime pinned in `docker/runtime/Dockerfile` |

### Facts

The collector checks that every fact appears in the raw output; otherwise the recipe is rejected. Facts come from the following sources; where the source is text, it is parsed with the regular expressions in the recipe.

| Output type | Source of the facts | Machine-readable? | Subset? |
|---|---|---|---|
| pytest | a pytest plugin in the same run ([`pytest_facts.py`](src/squeeze_or_break/corpus/pytest_facts.py)): test node id, first 80 characters of the first line of the error, the innermost `file:line` inside the repository | yes | all failures |
| git log | `git log --format=%H%x00%s` with the same arguments: hash and subject | yes | all commits shown |
| git show | `git show -s --format` and `--name-only -z`: hash, subject, changed files | yes | all |
| git diff | `git diff --name-only -z`: changed files; and **parsed from `git diff -U0` text**: the first added line of at least 8 characters per file | partly | one line per file |
| ls | **parsed from the text of** `ls -1R` (a helper command) | no | entries matching the recipe's `select` regex, up to `limit` |
| find | `find … -print0` (NUL-separated) | yes | paths matching `select`, up to `limit` |
| grep | **parsed from the text of the same `grep -rn` command**: `path:line` captured with the recipe's `capture` regex | no | lines matching `select`, up to `limit` |
| pip install | `pip install --report` JSON: installed `name-version`; failures use sentences declared in the recipe | yes / declared | all |
| npm | `npm ls --json` (top-level `name@version`), `node_modules/.package-lock.json` (count, deprecated packages); lockfile errors use declared sentences | yes / declared | all |
| tsc | `tsc --pretty false` machine lines: location, error code, start of message | yes | all |
| eslint | `eslint --format json`: rule id, start of message with a final period removed ([`extractors.py`](src/squeeze_or_break/corpus/extractors.py); the collector checks that this form appears in the raw output), file | yes | all |

`select` and `limit` keep ls, find and grep facts to a subset chosen in the recipe; a tool that drops other entries is not penalized for them. A fact is found when:

| Match | Rule |
|---|---|
| substring (default) | the fact appears in the text after normalizing path separators and whitespace |
| hash | a prefix of 7+ characters of the commit hash appears as a word |
| package | name and version match after PEP 503 name normalization |
| location (`path:line`) | substring as above, **or** grouped by file: a line that is only the path (optionally followed by `(…)` and/or `:`) followed, before the next such heading, by a line starting with the line number and a separator (`513:`, `513-`, `513 `) |

## How tools are attached

**Default settings** means each tool's official defaults with **only telemetry- and network-related settings changed**. The changes are:

| Tool | Changed | Source |
|---|---|---|
| RTK v1.2.1 | `RTK_TELEMETRY_DISABLED=1` (telemetry is already off without consent) | [TELEMETRY.md L3, L132-L134](https://github.com/rtk-ai/rtk/blob/v1.2.1/docs/TELEMETRY.md#L132-L134) |
| squeez v1.50.0 | none | **Inference, not documented by squeez:** reading the v1.50.0 source, we found network code only in `squeez update` and the OTLP export ([update.rs](https://github.com/claudioemmanuel/squeez/blob/v1.50.0/src/commands/update.rs), [export.rs](https://github.com/claudioemmanuel/squeez/blob/v1.50.0/src/commands/export.rs)); neither is run. The measurement container has no network in any case |
| Headroom 0.45.0 | `HEADROOM_OFFLINE=1`, `HEADROOM_BEACON=off`, `HEADROOM_TELEMETRY=off`, `DO_NOT_TRACK=1`, `HEADROOM_NO_SUBSCRIPTION_TRACKING=1`, `ORT_DISABLE_TELEMETRY=1` | [Security model](https://docs.headroomlabs.ai/docs/security-model) (accessed 2026-11-30) |
| Headroom 0.45.0 | `HF_HUB_OFFLINE=1`, `HF_HUB_DISABLE_PROGRESS_BARS=1`; `TRANSFORMERS_OFFLINE=1` | [huggingface_hub environment variables](https://huggingface.co/docs/huggingface_hub/package_reference/environment_variables) for the first two; all three are set in [`proxy_env`](src/squeeze_or_break/corpus/headroom_proxy.py) and the [image](docker/tools/headroom/Dockerfile) |

Also for every tool: its own local image (`docker/tools/<name>/`) built from its official release with sha256 verification, `--network none`, and a fresh home/XDG/state directory for every compression, so nothing carries over from one compression to the next. Tools are measured one at a time: `sob corpus measure --docker` refuses to start while another measurement runs ([`cli.py`](src/squeeze_or_break/cli.py)). `HF_HOME` and `TIKTOKEN_CACHE_DIR` in the Headroom image only point to the pre-fetched model and vocabulary files.

- **Fixture method** (tools that run commands): the recipe is executed twice in the same fixture, once raw and once through the tool, and the tool is compared with *that* raw output (not the stored snapshot). Hook-based tools receive the command as an agent would type it (`python -m pytest …`, `git log …`, `npm ls --all`) and the benchmark calls the subcommand their Claude Code hook script calls ([`RtkCompressor`, `SqueezCompressor`](src/squeeze_or_break/corpus/compressors.py)):
  - RTK: `rtk rewrite "<command>"`; exit 0 or 3 runs the rewritten command, exit 1 runs the original (counted as *passthrough*). The hook script documents these exit codes ([`rtk-rewrite.sh` v1.2.1](https://github.com/rtk-ai/rtk/blob/v1.2.1/hooks/claude/rtk-rewrite.sh), read 2026-11-30).
  - squeez: a PreToolUse JSON payload is passed to `squeez hook pre-tool-use`; its `updatedInput.command` is run. The hook script runs the same subcommand ([`pretooluse.sh` v1.50.0](https://github.com/claudioemmanuel/squeez/blob/v1.50.0/hooks/pretooluse.sh), read 2026-11-30).
  - **Inference:** that this gives the same command as the hook in a real Claude Code session is our reading of those scripts; we asked the maintainers to confirm it.
- **Snapshot method** (proxies): the sample is placed as the newest `tool_result` in a fake Anthropic Messages request and sent through the tool's proxy to a fake upstream inside the measurement process. No real API is called.
  - Headroom: a fresh `headroom proxy` per sample with default settings; in headroom-ai 0.45.0 these are mode `cache` and savings profile `coding` ([`evidence/headroom-source/output.txt`](evidence/headroom-source/output.txt), lines from `settings_store.py` and `cli/proxy.py`). The request is sent only after `/health` reports `checks.kompress.ready`: while Kompress is loading, Headroom logs that "requests pass through uncompressed until it is ready" (`transforms/content_router.py`, same file). If the proxy logs `Optimization failed`, the sample is recorded as an **error**, not as 0% compression. Model and tokenizer files are pinned by Hugging Face commit and sha256 (`docker/tools/headroom/models.lock.json`); the commits are the ones pinned in `headroom/onnx_runtime.py` (same file). In the image used for the headline Headroom run, the output of every corpus sample was byte-identical with network access off (`--network none` plus the offline variables, the measurement setting) and on ([`evidence/headroom-offline/`](evidence/headroom-offline/)).
- Recovery: RTK `rtk recall <id> --full`; squeez `squeez_retrieve` through `squeez mcp`; Headroom by having the fake upstream call `headroom_retrieve`, which the proxy resolves and sends back as a follow-up request. Recovered text gets the same normalization as the output.

## Determinism

The 3 outputs of a sample are compared after masking the hex ID inside each recovery pointer the tool printed (`mask_recovery_ids` in [`corpus/measure.py`](src/squeeze_or_break/corpus/measure.py)). Token counts and preservation always use the unmasked text.

**Variation between measurement runs.** The recovery IDs are part of the counted text, and they differed between measurement runs. Comparing the runs committed in 6735a93 with the runs committed in 120c3c4, which have the same corpus digest and tool versions (both listed under [Superseded runs](#superseded-runs)): every squeez and rtk row whose compressed output changed had a recovery pointer and an unchanged UTF-8 byte count, and its o200k_base token count changed by a few tokens. For example, `toolz-pytest-frequencies` with squeez printed `squeez_retrieve key="51b91ce9e5bd385e"` in the earlier run and `key="05923416870dec18"` in the later run. As a result, squeez's headline median changed in the first decimal place and rtk's per-type `eslint` figures (a small category) changed by more; Headroom's determinism flag changed from yes to no (`idna-pytest-contextj-joiner`). Preservation, coverage and samples grown did not change for any tool. The rows can be compared with `git show 6735a93:results/corpus/<run_id>.jsonl` and `git show 69b4095:results/corpus/<run_id>.jsonl`; the later runs' texts, including the differing Headroom repeat, are under `results/corpus/<run_id>/outputs/` in 69b4095. This is the reason for the rounding described under [Precision](#precision).

## Precision

- Headline figures are rounded to **whole percent** (half away from zero): in the README leaderboard the token reduction columns (median, total, median on changed samples), the UTF-8 bytes reduction and the coverage share; the token reduction in the README top block; and the reduction value in the chart labels. The ranking uses the unrounded median, and the chart places points at unrounded values.
- **Preservation keeps one decimal everywhere**, including the headline table and the chart labels. It did not change between measurement runs (see above), and rounding a value just below the maximum to a whole percent would show it as the maximum, which would read as "no fact lost".
- The per-output-type table keeps one decimal for every figure, because small categories are where a difference is easiest to see.
- Rounding hides most run-to-run variation from recovery IDs but not all of it: a median close to a half percent can still land on either neighboring whole value in a re-run.

## Token counting

The headline counter is `tiktoken-o200k_base@0.14.0`, an open tokenizer used as an **approximation; it is not Claude's tokenizer**. Anthropic's token counting API was not used for these runs; each run's `.meta.json` names its counters. UTF-8 bytes are reported alongside. Results counted in tokens and in bytes can differ, and counts with Claude's tokenizer may differ from both. Counts are cached per counter id in `token_counts/`.

## Published results and verification

- Every reported run commits its result rows (`results/corpus/<run_id>.jsonl`), metadata (`.meta.json`: image, tool versions, network mode and observed interfaces, real start time `started_at`, clock rule) and the texts needed to recompute them (`results/corpus/<run_id>/outputs/<sample_id>/`): `compressed.txt`, `recovered-<n>.txt`, `repeat-<k>.txt` only for repeats that differ, and `baseline.txt` + `baseline-facts.json` only when a fixture baseline differs from the snapshot.
- `uv run sob verify-all` recomputes, without caches, every token count, preservation figure, the determinism flags, the README tables and `docs/tradeoff.svg` from those files and the corpus, and fails if anything differs, if a run is not used by the report, or if it cannot check (exit 2). The pre-commit hook runs it on the staged tree.
- Maintainer-review drafts (`outreach/`, local and gitignored, posted by hand) are rendered by `sob outreach render` from templates in `outreach/templates/`, in which every number is a placeholder filled from the headline runs. `sob verify-all` renders each template again and fails if a draft differs, if a draft has no template, or if a template has a measured-looking number outside a placeholder (no allow list for templates). The pre-commit hook checks the drafts in the working tree; where there is no `outreach/` directory (for example in a fresh clone) this step is skipped, and the result line says so.

### Numbers in hand-written prose

README.md and METHODOLOGY.md contain generated blocks (the README leaderboard and top block, between `sob:` markers) and hand-written prose. `sob verify-all` fails if the prose contains a number that looks like a measured value (`squeeze_or_break/numbers.py`): a percentage, a token or byte count, a before/after pair with an arrow, a fraction or "N of M", or a count of samples, facts, rows or repeats. Dates, versions, hashes, exit codes and similar numbers do not match these patterns. Measured values belong in generated blocks; a number that matches a pattern without being a measured value is listed below with the exact text it appears in and the reason. An entry that no longer covers any number also fails the check.

<!-- sob:number-allowlist:start -->
| File | Exact text | Why it is not a measured value |
|---|---|---|
| `METHODOLOGY.md` | `strict preservation < 100%` | definition of the column *Samples losing a required fact* |
| `METHODOLOGY.md` | `not as 0% compression` | rule: a failed optimization is recorded as an error |
| `METHODOLOGY.md` | `must not count as 0%` | change-log reason for the same rule |
<!-- sob:number-allowlist:end -->

## Excluded tools and samples

| Since | Excluded | Why | Sources |
|---|---|---|---|
| 2026-11-30 | JFrog Boost | The repository LICENSE is "All Rights Reserved"; the Preview Agreement says "The Preview Service is strictly confidential until the Preview Service is officially launched" and forbids copying it or creating derivative works; its documentation states that it sends product telemetry to JFrog under that agreement. Reconsidered if JFrog permits publishing benchmark results or releases it under general terms | [LICENSE](https://github.com/jfrog/boost/blob/main/LICENSE), [Preview Agreement](https://boost.jfrog.com/preview-agreement), [llms-full.txt](https://boost.jfrog.com/llms-full.txt) (telemetry Q&A), accessed 2026-11-30 |
| 2026-11-30 | Tamp | no LICENSE file in the repository; the GitHub API reports no license, only `package.json` says MIT. Reconsidered when the repository has a license file | [repository](https://github.com/sliday/tamp), [package.json](https://github.com/sliday/tamp/blob/main/package.json), accessed 2026-11-30 |
| 2026-11-30 | tokenjuice | not measured yet | [repository](https://github.com/vincentkoc/tokenjuice) |
| 2026-11-29 | `docker logs` samples | the collection container has no Docker daemon, and collecting on the host would break the single-platform rule | `docker/runtime/Dockerfile` |

## Superseded runs

Runs that are no longer used by the report are deleted from the tree (they stay in the git history). `sob verify-all` fails if an unused run is present.

| Runs | Tool(s) | Committed in | Why superseded |
|---|---|---|---|
| `20261129T152305Z-corpus-0034ee` | identity | 29b149d (removed in 8ce9ce8) | measured on the first corpus (corpus digest `3158557a3e35`), before elapsed times in pytest summary lines were normalized; the pytest samples changed by that rule were re-collected in 8ce9ce8 |
| `20261129T153358Z-corpus-eb67bf` | identity | 8ce9ce8 (removed in 6085049) | measured on the first corpus after that fix (corpus digest `f042cc808189`); the corpus was expanded in 6085049 |
| `20261129T174331Z-corpus-944828` | identity | 6085049 | measured on the corpus before the pip samples were re-collected in c52921b (corpus digest `205d6e87675d`) |
| `20261130T020029Z-corpus-e65708`, `20261130T022321Z-corpus-078485`, `20261130T022321Z-corpus-f5a73d`, `20261130T030556Z-corpus-e09d64` | identity, headroom, squeez, rtk | 428e14d | measured before the fixed clock for `git` and `ls` (9c9b872), on images that no longer match their definitions |
| `20261130T050347Z-corpus-880f37`, `20261130T050347Z-corpus-b2da8b`, `20261130T050347Z-corpus-0083d4`, `20261130T050350Z-corpus-4e9095` | identity, headroom, squeez, rtk | 6735a93 | images rebuilt after their definitions changed (74f06a0), and the compressed and recovered texts were not stored, so the numbers could not be recomputed |
| `20261130T063147Z-corpus-58e2df`, `20261130T063147Z-corpus-585b9b`, `20261130T063147Z-corpus-87b8a9`, `20261130T063151Z-corpus-70f6d1` | identity, headroom, squeez, rtk | 120c3c4 (removed after 69b4095) | measured on the corpus before git person names were limited to person fields (corpus digest `8a684e166856`) |

## Change log

| Date | Change | Why | Applies to |
|---|---|---|---|
| 2026-11-29 (29b149d) | Initial rules: substring / hash / package matching, strict and recoverable preservation, identity baseline | first measurement code | all tools |
| 2026-11-29 (8ce9ce8) | Fixture tools are compared with the raw output of the same run, not the stored snapshot | a re-run can legitimately differ from the snapshot | all fixture tools |
| 2026-11-30 (428e14d) | Headline token reduction is the median per sample; total kept as a secondary column; *Samples grown* column | a few very large samples dominated the total | report |
| 2026-11-30 (428e14d) | **Recovery IDs are masked for the determinism check** | RTK repeats whose text differed only in the hex ID of the `rtk recall <id>` pointer were flagged as nondeterministic. Only hex IDs inside pointers the tool itself printed are masked, never content | all tools (RTK, squeez, Headroom), all re-measured; token counts and preservation unaffected |
| 2026-11-30 (428e14d) | **Location facts accept the grouped-by-file form** (path heading, then `513: …`) | Headroom regroups `grep` output by file; the information was intact but scored 0 under substring-only matching. Plain substring matching is unchanged; the grouped form is only added | all tools, all re-measured |
| 2026-11-30 (c52921b) | The collector clears the scratch area outside the repository between samples; the affected pip samples re-collected | `pip --target {tmp}/site` was not reset, so some pip samples carried warnings left by the previous sample (diff of the pip samples in c52921b) | corpus |
| 2026-11-30 (428e14d) | Headroom: wait for Kompress readiness; `Optimization failed` recorded as an error | see [How tools are attached](#how-tools-are-attached); a failed optimization must not count as 0% | Headroom |
| 2026-11-30 (6735a93) | *Coverage* and *Median on changed samples* columns; README chart of median reduction vs strict preservation | separate "changes few outputs" from "changes them a little" | report |
| 2026-11-30 (9c9b872) | `git` and `ls` commands run under a frozen clock; `started_at` and the clock rule in run metadata | see [Normalization](#normalization). The clock is limited to `git` and `ls`; [`evidence/clock-scope/`](evidence/clock-scope/) shows what happens to the more-itertools pytest samples when it is applied to pytest too | corpus and all fixture tools, all re-measured |
| 2026-11-30 (6735a93) | Per-tool footnotes in the report come from the current tool definitions; measured values only from stored runs | footnotes describe how a tool is run, not results | report |
| 2026-11-30 (74f06a0) | Comments in image definitions translated to English; all images rebuilt, corpus re-collected, all tools re-measured | image recipe hashes changed; in that commit only the samples' `meta.json` (image record) changed, not `output.txt` or `facts.json` | all tools |
| 2026-11-30 | Compressed and recovered texts of reported runs are committed; `sob verify-all` recomputes all published numbers; unused runs removed; README and report wording limited to what the results and cited sources show; every token figure labeled as an approximation | independent audit: traceability and wording | report, results |
| 2026-11-30 | Report footnotes no longer explain why recovery IDs change or describe squeez's session features (no cited source); run-to-run token variation from recovery IDs recorded under [Determinism](#determinism) | second audit pass: unsourced statements removed, measured variation disclosed | report wording only; no rule or number changed |
| 2026-11-30 | Headline reduction and coverage figures rounded to whole percent (README leaderboard, top block, chart labels); preservation and the per-output-type table keep one decimal | recovery IDs are counted text and differ between runs, which moved headline medians in the first decimal (see [Determinism](#determinism)); preservation did not vary, and rounding it could show a value just below the maximum as the maximum ([Precision](#precision)) | report presentation only; no measured value changed |
| 2026-11-30 | `sob verify-all` also fails on measured-looking numbers in hand-written README and METHODOLOGY prose (allow list above), and on outreach drafts that differ from their templates rendered by `sob outreach render` | measured numbers must come from result files, including in drafts sent to maintainers | README, METHODOLOGY, outreach drafts |
| 2026-11-30 | git person names replaced only in person fields ([Normalization](#normalization)); the samples whose text changed were re-collected (`click-git-diff-release`, `flask-find-files`, `flask-ls-recursive`, `more-itertools-git-show-numeric-range`, `requests-git-log-patch`, `tomli-git-log`, `tomli-git-show-tomllib-compat`); the other samples were byte-identical when collected again | second audit: the scrubber changed URLs, commit messages and directory names | corpus and all tools, all re-measured |
| 2026-11-30 | Leaderboard: *Samples grown* shown per counter (tokens and UTF-8 bytes); chart title says the vertical axis pools all facts (it is not a median); prose limited to statements with an evidence link ([`evidence/`](evidence/)); unverifiable explanations removed | second audit | report wording and columns; no measured value changed by this |
| 2026-11-30 | Tools are measured one at a time (lock in `sob corpus measure --docker`) | in a re-measurement with all tools in parallel, a squeez repeat of `more-itertools-pytest-chunked-strict` printed `squeez: command timed out after 120s`, which made squeez nondeterministic in that run; the run was replaced by a sequential re-measurement of all tools and is kept, not used, in [`evidence/parallel-load/`](evidence/parallel-load/) | all tools, all re-measured |
