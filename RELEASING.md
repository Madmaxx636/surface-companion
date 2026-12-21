# Releasing

Two channels, one apt repository (`https://madmaxx636.github.io/surface-companion/apt`, suites `stable` and `beta`).

| | Stable | Beta |
|---|---|---|
| What goes in | Milestones: tested, checked, nothing known broken | Every build, hotfixes first |
| Version | `X.Y.0` (a patch only for a severe problem in a milestone) | `X.Y.Z~beta.N` (the next version plus a tag) |
| Git tag | `vX.Y.0` | `vX.Y.Z-beta.N` |
| GitHub release | normal release, becomes "latest" | `--prerelease` |
| apt suite | `stable` (newest non-beta deb) | `beta` (newest deb of all) |
| `CHANGELOG.md` | one section per milestone | stays under "Unreleased"; the notes go on the pre-release page |

## A beta build

1. Set `__version__` to `X.Y.Z~beta.N` in `src/surface_companion/__init__.py`. Keep the top changelog heading "Unreleased".
2. Run the full suite: `python3 -m pytest -q -x`.
3. `git commit`, `git tag vX.Y.Z-beta.N`, push both.
4. `./packaging/build-deb.sh`, then the `.sha256` file for the `.deb` inside `dist/`.
5. `gh release create vX.Y.Z-beta.N dist/<deb> dist/<deb>.sha256 --prerelease --title "X.Y.Z beta N" --notes-file …`
6. `./packaging/publish-repo.sh` (signs and publishes both suites).

## A milestone

1. Set `__version__` to `X.Y.0`, and rename "Unreleased" in `CHANGELOG.md` to `X.Y.0`, folding in what the betas shipped.
2. Full suite, commit, tag `vX.Y.0`, push.
3. Build the `.deb` and its `.sha256`; `gh release create vX.Y.0 … --notes-file …` with the SHA-256 and key fingerprint.
4. `./packaging/publish-repo.sh`, then check the live `Packages` files for both suites.

A milestone is only cut from a beta that has been in use for a while without new problems.
