# Releasing

Releases are done by hand. No CI workflow publishes packages.

## One-time setup

1. Create a PyPI account with 2FA enabled.
2. Create a PyPI API token scoped to the `local-ci-act` project after the first upload (use an account-wide token for the first one), and store it in your keyring or `~/.pypirc`. Never commit it.

## Release

1. Bump `__version__` in `src/local_ci_act/__init__.py`.
2. Move the `## [Unreleased]` entries in `CHANGELOG.md` under a `## [X.Y.Z] - YYYY-MM-DD` heading.
3. Run the checks on a clean `main`:

```sh
ruff check . && ruff format --check . && mypy --strict src && python scripts/check_pii.py
pytest -q --cov=local_ci_act --cov-fail-under=85
```

4. Build and check the artifacts:

```sh
rm -rf dist && python -m build && twine check --strict dist/*
```

5. Optional dry run on TestPyPI:

```sh
twine upload --repository testpypi dist/*
uv tool install --index-url https://test.pypi.org/simple/ --extra-index-url https://pypi.org/simple/ local-ci-act
```

6. Upload, tag and create the GitHub release:

```sh
twine upload dist/*
git tag vX.Y.Z && git push origin vX.Y.Z
awk -v h="## [X.Y.Z]" 'index($0, h) == 1 { f = 1; next } f && /^## / { exit } f { print }' CHANGELOG.md > /tmp/notes.md
gh release create vX.Y.Z dist/* --title vX.Y.Z --notes-file /tmp/notes.md --verify-tag
```

7. Verify:

```sh
uv tool install local-ci-act && lci version
```
