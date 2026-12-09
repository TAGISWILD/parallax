# Publishing parallaxio

> Public release: install `parallaxio` (command: `parallax`). See [getting started](getting-started.md) and [release status](release-status.md). This document retains its own design, operational or evidence scope; historical results do not imply current qualification.

The distribution name is `parallaxio`. The Python import and executable remain
`parallax`. Python 3.10 or later is required.

## Published release

`parallaxio` 0.0.1 is live on [PyPI](https://pypi.org/project/parallaxio/).
The first release was built from the reviewed `v0.0.1` tag and uploaded locally
with Twine because GitHub Actions was blocked by billing. A fresh installation
from public PyPI and a fresh v15 store were verified. This is package publication,
not a runtime cutover or a completed qualification gate. Do not upload 0.0.1 again.

The current PyPI description is the README embedded in the published artifacts.
Changing the GitHub README does not change that immutable release's metadata;
the next version's artifacts will include the updated README.

## Trusted publisher configuration

For the existing PyPI project, verify its GitHub trusted publisher configuration:

- Project: `parallaxio`
- Owner: `TAGISWILD`
- Repository: `parallax`
- Workflow: `publish.yml`
- Environment: leave blank (the workflow does not select an environment)

The GitHub repository may remain private. Uploaded distributions are public and
contain the package's Python source. OIDC publishing does not require a PyPI API token.
The initial manual token upload does not prove the GitHub publisher is active;
check the project's publishing settings before the next automated release.

## Later releases

1. Merge the package metadata and publishing workflow into `main`.
2. Ensure GitHub Actions can run. Account billing or spending restrictions block
   trusted publishing too.
3. Optionally run **Publish to PyPI** manually from Actions. A manual run builds,
   checks and smoke-tests the artifacts but never uploads them to PyPI.
4. Publish a GitHub release tagged `v<VERSION>`, targeting the reviewed commit on
   `main`. The tag must match `pyproject.toml`'s version.
5. The workflow builds the wheel and source archive, checks their metadata,
   installs the wheel into a fresh environment and verifies the CLI and store
   migrations. A separate job uploads the artifacts through PyPI OIDC.
6. Verify the project on PyPI, then test in a fresh Python environment. Replace
   `<VERSION>` with the new numeric version:

   ```sh
   python -m pip install "parallaxio==<VERSION>"
   parallax --version
   parallax --help
   ```

For a new project, the first successful upload through its pending OIDC publisher
creates the project and activates that publisher. A manual API-token upload is
a different path. A pending publisher does not reserve an uncreated project name. PyPI release
files cannot be replaced; fix a bad release with a new version. Do not publish
a GitHub release until the reviewed artifacts are ready to become public.

For later releases, update both `pyproject.toml` and `parallax/__init__.py` before
creating the matching tag. Keep runtime configuration and store migration
separate from package publication.

References: [PyPI trusted publishing](https://docs.pypi.org/trusted-publishers/using-a-publisher/)
and [creating a project through OIDC](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/).

## Manual fallback when Actions is unavailable

Use a clean checkout of the exact reviewed release tag, not a dirty or stale
working directory. Use a supported Python environment with `build` and `twine`:

```sh
python -m build --outdir /absolute/private/path/new-release-dist
python -m twine check --strict /absolute/private/path/new-release-dist/*
```

Use a new empty output directory for each build. Inspect archive contents and
metadata; install the exact wheel into a fresh environment and verify the CLI
and disposable store migrations before uploading. Check the package name and
version against the tag. Keep credentials and local app data out of artifacts.

Upload only the two reviewed artifact paths with `python -m twine upload`, using
username `__token__` and the token at Twine's hidden password prompt. Never place
a token in a command, Git, chat or a screenshot. For this now-existing project,
prefer a project-scoped token; revoke temporary credentials after verification.
Verify the published hashes and install the new version from public PyPI into
another fresh environment. Record the local validation honestly; it does not
stand in for a hosted CI run.
