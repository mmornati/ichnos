# Feasibility spike (throwaway code)

These scripts produced the measurements in [the plan](../docs/feasibility-and-plan.md). They are a starting point for Phase 1, not production code.

| File | Purpose |
|---|---|
| `Dockerfile` | Linux image with `strace` and `shellcheck` |
| `harness.py` | Runs each test class, optionally traced, and writes its footprint |
| `mutate.py` | Breaks one file at a time and compares failures with the selection |
| `replay.py` | First version of the replay against git history |
| `results/mutations.jsonl` | Raw mutation results |

## Running it

The scripts expect the testbed at `/src` (read-only), this folder at `/spike`, and an output folder at `/out`:

```bash
docker build -t spoor-spike spike
```

```bash
docker run --rm --cap-add SYS_PTRACE -v "$TESTBED:/src:ro" -v "$PWD/spike:/spike:ro" -v "$PWD/out:/out" spoor-spike bash -c 'cp -a /src /repo && cd /repo && git config --global --add safe.directory /repo && python3 /spike/harness.py traced 8'
```

## Known gaps

- `mutate.py` and `replay.py` still use the **direct parent** rule for added files. The plan's corrected figures use the nearest-existing-ancestor rule, which was applied in one-off analysis scripts and isn't in these files. Fix this before reusing them.
- `harness.py` imports `tests.lib.sandbox` in every run, so it inflates the reach of that module and of `tests/__init__.py`.
- The copy window is specific to `ai-running-coach`'s `Sandbox` class, and it ignores all processes while that window is open.
- `harness.py` only knows `unittest` and this repo's tier layout.
