# Re-locking an Image to 3D image

Each converted image (`locks/<model>/`) installs its whole Python set from hashed lock files. Re-lock when the
upstream commit, a package, the base image or a Dockerfile install moves; the build fails until you do.

Use the repository's pinned uv (`required-version` in each `pyproject.toml`) and run the commands in
`locks/<model>/`.

## Keep every version (the lock was only made or checked)

1. `uvx --from uv==0.13.8 uv lock --check` passes.
2. Regenerate the exports with the commands in their headers; `git diff` must show no change:

    ```
    uv export --frozen --no-emit-project --no-dev --no-annotate --no-group build --no-group gpl-repair -o requirements.lock
    uv export --frozen --no-emit-project --no-dev --no-annotate --only-group build -o requirements-build.lock
    uv export --frozen --no-emit-project --no-dev --no-annotate --only-group gpl-repair -o requirements-gpl.lock
    ```

    (`python .github/scripts/python_dependency_audit.py` from the repository root does the same for every project
    and also audits the exports.)

## Move something on purpose

1. Change the image: the `*_COMMIT` argument, a pinned package in `pyproject.toml`, or a Dockerfile install.
2. Build the image once from the unlocked or previous state and take its set: `docker run --rm --entrypoint
/opt/venv/bin/pip <image> freeze --all`. Remove packages built from source (`name @ file://...`) from the file
   and record them in `out-of-lock.json` with their pinned commit.
3. Write the result to `frozen-set.txt` (keep the header comment), then `python ../tools/sync_constraints.py .`.
4. Copy the new upstream requirements file to `upstream/<file>.recorded` and update the matching lines in
   `pyproject.toml` `dependencies`. A line that a later Dockerfile step replaces gets an entry in
   `override-dependencies` with a comment. A package whose dependency list uv derives differently from what pip
   installed (an sdist whose setup.py decides its requirements at build time, or a wheel whose published list
   differs) is declared in `[[tool.uv.dependency-metadata]]` with the list the image has (`locks/step1x3d` does
   this for open3d and deepspeed); the locked set must equal `frozen-set.txt`, and the tests check it.

    A dependency the image never runs is left out the same way, with the entry `"<name> ; sys_platform == 'never'"`:
    no platform matches the marker, so uv drops the package and everything only it needs. Stable3DGen's gradio is
    the case: only the upstream demo `app.py` imports it, and it holds pillow below 13. The comment names why the
    package is unused, and the Dockerfile imports the modules a job runs at build time (`Dockerfile.stable3dgen`),
    so leaving out a package the job does need fails the build rather than a job. The package's lines also come out
    of `frozen-set.txt` (step 3), whose header says what moved on purpose.

    A package that stays but whose limit on another package blocks the move is overridden instead
    (`"pillow==13.0.0"` in `locks/sam3d`, over gradio's `pillow<12`). Only do this for a package the job imports but
    never exercises through that limit; the build then allows the unmet line in `pip check` (`Dockerfile.sam3d`), and
    `infra/test/pipelines/imageTo3dLocks.test.ts` checks that line.

5. Move `exclude-newer` in `pyproject.toml` (an absolute date, not "7 days") to the day of the build you froze in
   step 2, never earlier: an earlier date or a relative window rejects versions that build installed, and
   `uv lock --check` then fails. Keep the `# nosemgrep: ...uv-missing-dependency-cooldown...` line directly above
   `exclude-newer`, with nothing between the two: the suppression covers only the line that follows it. Then
   `uv lock`, then the three exports above.
6. Build the image. The build runs both checks. Compare `pip freeze --all` of the new image with
   `frozen-set.txt`: the diff must be empty, or every difference must be one you meant.
7. Run `python ../tools/check_resolvable.py .`: the exports must resolve together with the packages' own
   requirements, as the image's `pip check` reads them (an `override-dependencies` pin can hold a version a
   locked package forbids; `uv lock` accepts it and the image build then fails). The check is a hash-checked
   dry-run install, so it also fails when a source distribution it builds, or a build backend from
   `requirements-build.lock`, does not match the lock's hash.
8. Run `python .github/scripts/python_dependency_audit.py` from the repository root. An advisory in a version that
   stays is added to `.github/python-audit-allowlist.json` with a reason and a review date.

## Two cases the steps above do not cover

-   **A prebuilt wheel** (`locks/trellis2` locks the flash-attn wheel for its torch): name it in `pyproject.toml` as
    `name @ https://github.com/Dao-AILab/flash-attention/releases/download/v<tag>/<file>.whl`. That is the only prefix
    the audit accepts (`ALLOWED_DIRECT_URL_PREFIXES`), and it reads the version from the file name. List the package
    in `frozen-set.txt` by its public version (`flash-attn==2.7.3`, what the installed metadata says). Moving the wheel
    moves the torch it was built for, the C++ ABI the Dockerfile asserts, and the hash `uv lock` records.
-   **A pinned clone with no hash of its own** (utils3d in `locks/trellis2` and `locks/blenderagent`): the entry in
    `out-of-lock.json` carries `treeSha256`, and the Dockerfile's `UTILS3D_TREE_SHA256` holds the same value. When the
    commit moves, take the new value from the checked-out clone with
    `git ls-files -z | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum`, and change both places.

## SAM 3D (`locks/sam3d`)

SAM 3D's set has no shipped baseline. Development's image stopped building on 2026-11-24, when pip's resolver gave up
on upstream's open requirements, so `frozen-set.txt` is uv's resolution of the image's inputs at the
`exclude-newer` cutoff in `pyproject.toml`, not the freeze of a build. Steps 2 and 3 above therefore change: after a
change, run `uv lock` with the constraints block emptied, write `frozen-set.txt` from the three exports (keep the
header comment), run `python ../tools/sync_constraints.py .`, `uv lock` again and export. Because a re-resolved set is
new, the PR that moves it needs a live SAM 3D run.

-   **The conda environment** is `conda-explicit.txt`: the packages of upstream's `environments/default.yml` (recorded
    as `upstream/environments/default.yml.recorded`), one URL per line with `#sha256:<hex>`. micromamba refuses a file
    whose checksum differs; a bare 64-hex value is read as an MD5 and refused too, so keep the `sha256:` prefix. A line
    with no checksum would install unchecked, so the Dockerfile fails on one. When the recorded file changes, create the
    environment from it in the Dockerfile's base image (`micromamba create -n sam3d-objects -f default.yml`), and write
    one line per package from the environment's `conda-meta/*.json` records (`url` and `sha256`), in the order
    `micromamba env export -n sam3d-objects --explicit` lists them. The jest test compares the file with the recorded
    `default.yml`, package for package.
-   **kaolin** is NVIDIA's wheel, which PyPI does not carry, so pip-audit cannot read it and it is not in the lock: the
    Dockerfile's `KAOLIN_WHEEL_URL` and `KAOLIN_WHEEL_SHA256` and the `wheelSha256` of its `out-of-lock.json` entry move
    together, and its `Requires-Dist` lines are in `pyproject.toml`.
-   **nvidia-pyindex** and **smplx** are left out through `override-dependencies`: nvidia-pyindex's only effect is to
    add NVIDIA's index to pip's configuration when it installs, and no SAM 3D code imports smplx, whose licence permits
    non-commercial research use only. The build's `pip check` allows the one line that reports each missing.

The Blender agent leaves **litellm-enterprise** out the same way: `litellm[proxy]` names it under BerriAI's
proprietary licence, and the bridge runs without it (its Dockerfile imports the proxy server with the package absent).
`imageTo3dLocks.test.ts` fails when a re-lock brings either package back.
