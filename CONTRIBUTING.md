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

## Releasing tape-drive

The PyPI distribution is `tape-drive`. The Python import and main command
are both `tape`. The wheel installs a single executable. Keep the `tape-memory` citation
format and Hermes plugin identifiers stable.

1. Choose a new stable `X.Y.Z` version in `pyproject.toml`, run `uv lock`
   and review both files. Check the public package description in `PYPI.md`.
2. After merging, select **Actions → Publish to PyPI → Run workflow** on
   `main`. This builds and tests without publishing. Inspect both archives
   in the `distributions` artifact, including the source archive's tests.
3. To publish, create a **GitHub release** on the reviewed commit with
   the matching tag (for example, `v0.1.0`). Publishing a stable release
   rebuilds and tests that commit, then uploads the distributions to
   public PyPI. Drafts, prereleases, pushes and tags alone do not publish.
4. Verify the [PyPI files](https://pypi.org/project/tape-drive/#files) and
   test the released version in a fresh environment. PyPI filenames cannot
   be reused. Ship corrections under a new version.

### One-time publisher setup

On [PyPI](https://pypi.org/manage/account/publishing/), add a pending
GitHub publisher for project `tape-drive`, owner `SoFriendly`, repository
`tape`, workflow `publish.yml`, environment `pypi`. For an existing project,
use its publishing settings instead. Restrict the GitHub environment to
tags matching `v*`. Limit who can create release tags and publish releases.

Only the upload job can request an OIDC token. It downloads the tested
build artifact without checking out or executing project code. No PyPI
API token is required. Never attach package credentials to a pull request.
