# Contributing

Open an issue before a large change.

## Setup

You need [uv](https://docs.astral.sh/uv/). It installs Python 3.14 and the tools.

```bash
make help       # list the targets
make setup      # install
make check      # Ruff, Pyrefly, Skylos and the tests: what CI runs
make format     # let Ruff fix the format
make reports    # rebuild the reports of the saved campaigns
```

Write the test first. The Python and the commands in the documents are tested too. When a rule of
the loop changes, run `make simulate` and update the table in `docs/guide.md`.

## Release

`heldfixed` must be on PyPI first, in the version that `pyproject.toml` asks for.

Once, before the first release:

1. Sign in to [PyPI](https://pypi.org) and open *Your account, Publishing*.
2. Under *Add a new pending publisher*, choose GitHub and enter: project `heldfixed-loop`, owner
   `slavadubrov`, repository `heldfixed-loop`, workflow `publish.yml`, environment `pypi`.
3. In the GitHub repository, open *Settings, Environments*, create `pypi`, and add yourself as a
   required reviewer. No password or token is stored anywhere.

For every release:

1. Set the version in `pyproject.toml`, run `uv lock`, and put the date in `CHANGELOG.md`.
2. Merge that to `main`, and wait until CI passes.
3. Create the release: `gh release create vX.Y.Z --title vX.Y.Z --notes "See CHANGELOG.md"`.
4. Approve the `pypi` job in *Actions*. It builds the package, checks that the tag is the version,
   and uploads it.

PyPI never accepts the same version twice. After a mistake, raise the version.
