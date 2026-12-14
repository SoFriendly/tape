# Contributing

Run the tests from a checkout with Python 3.11 or newer and uv.

```sh
uv run --extra team --extra related --extra iroh --with pytest python -m pytest -q
```

Use temporary directories and generated sessions for tests. Some benchmarks
read local agent histories or connect to a second device. Review the runner
and get consent from participants before using it.

Keep private reports, project archives, model weights and machine-specific
configuration outside Git. Check the staged diff, including untracked files
you intend to add. Share only reviewed aggregates or synthetic fixtures.
Describe the baseline and limitations of any performance claim.

See [security reporting](SECURITY.md) for sensitive problems.
