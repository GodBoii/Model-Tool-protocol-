# Publishing MTPX To PyPI

Use this guide for new MTPX releases. The commands below use 0.1.41 as an
example. Substitute the version you are releasing in the directory and
filenames. Do not upload a version that is already on PyPI.

## Prepare the release

1. Update the version in `pyproject.toml` and `src/mtp/__init__.py`.
2. Update `CHANGELOG.md` and review the optional dependency extras.
3. Install the build tools: `python -m pip install --upgrade build twine`.

## Build and validate the two distributions

Run these commands from the repository root:

```bash
python -m build --outdir dist/release-0.1.41
python -m twine check --strict dist/release-0.1.41/mtpx-0.1.41-py3-none-any.whl dist/release-0.1.41/mtpx-0.1.41.tar.gz
```

Use the same two files for testing and upload. Keep older artifacts in their
own directories and avoid an upload glob such as `dist/*`.

Activate a fresh virtual environment without installing the source checkout,
then install the wheel and check the CLI:

```bash
python -m pip install dist/release-0.1.41/mtpx-0.1.41-py3-none-any.whl
python -m pip check
python -I -c "import mtp; print(mtp.__version__)"
mtp --help
```

The [release-validation workflow](../.github/workflows/release-validation.yml)
builds, checks, and installs distributions. Its GitHub Actions artifacts
are not published to PyPI.

## Upload as a maintainer

Leave the wheel-test environment and return to the environment where you ran
the build and installed Twine. Run the upload from the repository root.

For a manual upload, use a terminal that accepts input. Leave
`TWINE_NON_INTERACTIVE` unset so that Twine can prompt. Provide the project's
PyPI API token at the hidden password prompt if requested.

```bash
python -m twine upload --repository pypi dist/release-0.1.41/mtpx-0.1.41-py3-none-any.whl dist/release-0.1.41/mtpx-0.1.41.tar.gz
```

For an optional TestPyPI trial, use `--repository testpypi` instead and use
a separate TestPyPI token. Do not put tokens in source code or on the command line.

For automation, add `--non-interactive` only when the publishing environment
already supplies `TWINE_USERNAME` and `TWINE_PASSWORD` as secrets. For a
token-free workflow, follow [PyPI's Trusted Publishing guide](https://docs.pypi.org/trusted-publishers/using-a-publisher/);
the validation workflow does not configure a publisher.

## Verify the published package

In another fresh virtual environment, install the pinned version from PyPI
and check that it imports and provides the CLI. The distribution is named
`mtpx`, while the Python import and CLI are both named `mtp`.

```bash
python -m pip install --index-url https://pypi.org/simple "mtpx==0.1.41"
python -m pip check
python -I -c "import mtp; print(mtp.__version__)"
mtp --help
```

## Troubleshooting

- **File already exists:** PyPI does not allow reusing a distribution filename.
  Check whether the release is already complete; intentionally changed
  distributions need a new version.
- **403 Forbidden:** Check that the token matches the target index and has
  permission to publish this project.
- **Invalid distribution:** Rebuild and run the strict check again before
  uploading either file.
