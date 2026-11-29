# squeeze-or-break

**Your token compressor saves 60%. But does your agent still pass?**

`squeeze-or-break` is a neutral benchmark for token compression tools used with coding agents.
It runs every tool under the same conditions and measures two things together:

- **Squeeze**: how many tokens and how much money the tool saves
- **Break**: whether the agent still solves the task

> 🚧 **Work in progress.** The first results are coming soon. Star or watch the repo to get notified.

## Why

There are now dozens of tools that compress tool output before it reaches the model, such as RTK, Headroom, Tamp and JFrog Boost.
Each one reports its own token savings, usually measured its own way.

Token savings alone don't tell you whether a tool is worth using.
If compression drops the one line of a stack trace the agent needed, you save tokens and the task still fails.

This project measures both numbers, on the same tasks, with the same agent and model.

## Leaderboard

| Tool | Tokens saved | Cost saved | Pass rate | Δ pass rate vs baseline |
|---|---|---|---|---|
| *(baseline, no compression)* | 0% | 0% | — | — |
| *coming soon* | | | | |

## Tools under test

- [ ] RTK
- [ ] Headroom
- [ ] Tamp
- [ ] JFrog Boost
- [ ] squeez

Want your tool added? [Open an issue](../../issues).

## How it works

1. Pick tasks from public benchmarks (Terminal-Bench, SWE-bench Lite) that produce a lot of tool output.
2. Run the same agent and model on each task, once without compression and once with each tool.
3. Record input and output tokens, cost, pass/fail and wall-clock time.
4. Publish every result, config and log, so anyone can reproduce them.

## Quick start

```bash
pip install squeeze-or-break   # not published yet

sob run --tool rtk --suite terminal-bench-mini
sob report
```

## Fairness rules

- Every tool runs with its **default settings**, unless its maintainer submits a better config by PR.
- All configs, raw logs and scripts are public.
- Maintainers can challenge results by opening an issue.
- This project doesn't ship a compressor of its own.

## Contributing

Issues and PRs are welcome, especially:

- New tools to benchmark
- New task suites
- Corrections to how a tool is set up

## License

MIT