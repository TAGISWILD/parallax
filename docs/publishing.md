# Publishing parallaxio

The distribution name is `parallaxio`. The Python import and executable remain
`parallax`. Python 3.10 or later is required.

## One-time configuration

On PyPI, configure a pending GitHub trusted publisher with:

- Project: `parallaxio`
- Owner: `TAGISWILD`
- Repository: `parallax`
- Workflow: `publish.yml`
- Environment: leave blank (the workflow does not select an environment)

The GitHub repository may remain private. Uploaded distributions are public and
contain the package's Python source. No PyPI API token is required.

## Release

1. Merge the package metadata and publishing workflow into `main`.
2. Ensure GitHub Actions can run. Account billing or spending restrictions block
   trusted publishing too.
3. Optionally run **Publish to PyPI** manually from Actions. A manual run builds,
   checks and smoke-tests the artifacts but never uploads them to PyPI.
4. Publish a GitHub release tagged `v0.0.1`, targeting the reviewed commit on
   `main`. The tag must match `pyproject.toml`'s version.
5. The workflow builds the wheel and source archive, checks their metadata,
   installs the wheel into a fresh environment and verifies the CLI and store
   migrations. A separate job uploads the artifacts through PyPI OIDC.
6. Verify the project on PyPI, then test in a fresh Python environment:

   ```sh
   python -m pip install parallaxio==0.0.1
   parallax --version
   parallax --help
   ```

The first upload creates the PyPI project and activates the pending publisher.
The pending entry does not reserve the name before that upload. PyPI release
files cannot be replaced; fix a bad release with a new version. Do not publish
a GitHub release until the reviewed artifacts are ready to become public.

For later releases, update both `pyproject.toml` and `parallax/__init__.py` before
creating the matching tag. Keep runtime configuration and store migration
separate from package publication.

References: [PyPI trusted publishing](https://docs.pypi.org/trusted-publishers/using-a-publisher/)
and [creating a project through OIDC](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/).
