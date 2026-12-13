# chutes-vm-client

This repository builds the vms.chutes.ai client from public sources: the
program bundle the site serves, `chutes-vms-program-cli.zip` (the `chutes` CLI
with the verifier), and the self-contained archives `install.sh` installs,
which carry the same client with its own Python. Anyone can run the build and
compare its output with a download byte for byte.

The bundle holds four wheels, the requirements file that installs them, its
own README, the build record and the checksums:

| File | What it is |
|---|---|
| `chutes-<version>-py3-none-any.whl` | The Chutes SDK and its `chutes` command, built from [chutesai/chutes-vm-sdk](https://github.com/chutesai/chutes-vm-sdk) |
| `chutes_attest-<version>-py3-none-any.whl` | The attestation verifier, built from [chutesai/chutes-attest](https://github.com/chutesai/chutes-attest) |
| `dcap_qvl-<version>-...whl` | The Intel DCAP quote verification library chutes-attest uses, from PyPI |
| `chutes_site_vms-1.0.0-py3-none-any.whl` | The site marker: no code, one entry point that makes `vms` the client's default profile |
| `requirements.txt` | Every package the client runs, each pinned by the SHA-256 of its wheel |
| `README.md` | Installation and use |
| `BUILD.json` | The source commits, versions and wheel hashes |
| `SHA256SUMS` | The SHA-256 of every other file in the bundle |

The SDK and chutes-attest sources are git submodules of this repository, so
each is a link to its own repository at one commit:

| Submodule | Why it is here |
|---|---|
| `external/chutes-vm-sdk` | [chutesai/chutes-vm-sdk](https://github.com/chutesai/chutes-vm-sdk) at the SDK commit the bundle ships: the source of the SDK wheel |
| `external/chutes-attest` | [chutesai/chutes-attest](https://github.com/chutesai/chutes-attest) at the verifier commit the bundle ships: the source of the chutes-attest wheel |

[release.json](release.json) names those two commits (they must be the
commits the submodules are at) and the SHA-256 of the wheels built from them,
and pins every downloaded input: dcap-qvl, the two build tools and the runtime
wheels from PyPI, each with its download URL and SHA-256.

## Install

```sh
curl -fsSL https://vms.chutes.ai/install.sh | sh
```

This installs the `vms` command on Linux x86-64 or arm64 with glibc 2.34 or
later (Ubuntu 22.04, Debian 12, Fedora 36, RHEL 9 and later) and on macOS on
Apple silicon, with no system packages and no sudo. `vms exec`, `vms cp`,
`vms logs` and `chutes ssh` also run OpenSSH's `ssh` client (Debian and Ubuntu:
`openssh-client`); they reach the machine through the archive's own tunnel in
user space, without root. [install.sh](install.sh) is the file the site
serves. It:

1. picks this platform's archive from this repository's GitHub release,
   `chutes-vms-<version>-<target>.tar.gz`;
2. checks its SHA-256 against the value install.sh pins for that release, and
   stops before anything in it runs when they differ;
3. unpacks it into `~/.chutes-vms` and links `~/.local/bin/vms`, and
   `~/.local/bin/chutes` (the client's earlier name, which the site's pages
   use in commands) unless another program has that name, adding that
   directory to PATH in the shell's startup file when it is missing (unless
   `--no-modify-path`);
4. runs `vms doctor`.

Run again, it keeps an installed release and repairs the link (`--force`
downloads it again). `sh -s -- --uninstall` removes the archive, the link and
the PATH line, and keeps `~/.chutes` (trust files, keys and sign-in).
`CHUTES_VMS_INSTALL_DIR` and `CHUTES_VMS_BIN_DIR` move the two directories,
and `CHUTES_VMS_DOWNLOAD` takes the archive from another https:// URL or a
local directory; the pinned SHA-256 is checked all the same. install.sh never
replaces a `vms` or `chutes` file it did not link: it stops for `vms`, and
leaves another program's `chutes` in place (the client is then
`~/.chutes-vms/current/bin/chutes`, or `vms`).

### From the program bundle

Download `chutes-vms-program-cli.zip` from your Account page on vms.chutes.ai.
On Ubuntu 24.04 (x86-64):

```sh
sudo apt-get update
sudo apt-get install python3.12 python3.12-venv ca-certificates unzip \
  wireguard-tools wireguard-go iproute2 openresolv openssh-client sudo
unzip chutes-vms-program-cli.zip -d chutes-vms-program-cli
cd chutes-vms-program-cli
sha256sum --check SHA256SUMS
python3.12 -m venv "$HOME/.venvs/chutes-vms-program"
"$HOME/.venvs/chutes-vms-program/bin/python" -m pip install \
  --require-hashes --only-binary=:all: --no-deps -r requirements.txt
```

Other Linux x86-64 systems need CPython 3.12 with its venv module and the same
tools from their own packages. pip installs only the listed files, each only if
its SHA-256 matches. Use the pip that comes with Python 3.12, without upgrading
it. The client's command is `$HOME/.venvs/chutes-vms-program/bin/chutes`, also
installed as `vms`. The bundle's own README.md covers sign-in (a vms API key
by device login, or `CHUTES_VMS_API_KEY`), `chutes run` (a verified container
in one command), trust files, `chutes connect`, `chutes ssh` and the contract
for scripts and agents (every command takes `--json`, exit codes name the kind
of failure, and no prompt waits when a flag gives its answer), which
[chutesai/chutes-vm-sdk's docs/agents.md](https://github.com/chutesai/chutes-vm-sdk/blob/main/docs/agents.md)
describes in full. `chutes doctor` checks the computer first. For coding agents,
`chutes mcp` serves the commands as MCP tools on standard input and output,
`chutes skill install` writes the vms skill for Claude Code and Codex, and
`chutes docs` prints the documentation offline
([docs/mcp.md](https://github.com/chutesai/chutes-vm-sdk/blob/main/docs/mcp.md)).

## Verify the download

The site publishes authenticated metadata for the bundle it serves. Open
https://vms.chutes.ai/api/compute/cli/installation?client=program in a browser
where you are signed in to vms.chutes.ai; the answer names `filename`,
`size_bytes`, `sha256`, `sdk_version` and `chutes_attest_version`. Compare
them with the download:

```sh
sha256sum chutes-vms-program-cli.zip
stat -c %s chutes-vms-program-cli.zip
```

Inside the bundle, `sha256sum --check SHA256SUMS` checks every file, and
BUILD.json names the SDK and chutes-attest commits.

### Releases

A release is a GitHub release of this repository, tagged `v<version>`
(standalone.json's `version`). It holds the program bundle and its
descriptor, the self-contained archive of each platform, install.sh and
SHA256SUMS. `.github/workflows/release.yml` makes it from the tag:

1. `make release-repro`: the whole release built twice in new directories,
   every file compared byte for byte;
2. install.sh's pins checked against those archives;
3. on a runner of each platform (Linux x86-64, Linux arm64, macOS on Apple
   silicon), install.sh installs that platform's archive from the built
   files, the archive's client is run (`standalone.py check`, `vms doctor`)
   and install.sh uninstalls it;
4. a GitHub build provenance attestation for every file: an in-toto SLSA
   statement naming this repository, the commit, the tag and the workflow,
   signed with a Sigstore certificate for the workflow run and logged in the
   public Rekor transparency log;
5. a draft release with the files and their SHA-256. A draft is not public;
   a maintainer publishes it.

Check a download against SHA256SUMS, or against its attestation (with the
GitHub CLI):

```sh
sha256sum --check --ignore-missing SHA256SUMS
gh attestation verify chutes-vms-0.7.1-vms.3-linux-x86_64.tar.gz --repo chutesai/chutes-vm-client \
  --signer-workflow chutesai/chutes-vm-client/.github/workflows/release.yml
```

`--source-ref refs/tags/v0.7.1-vms.3` also requires the tag. The build is
byte for byte, so `make release` at the tag's commit gives the same files.

## Rebuild and compare

You need Linux x86-64, CPython 3.12 with its `venv` module, git, make, and
HTTPS access to github.com (the clone and its submodules) and
files.pythonhosted.org (the pinned inputs).
The rebuild is byte for byte with CPython 3.12 on stock zlib 1.3.x, such as
Ubuntu 24.04's python3.12 or python-build-standalone 3.12.14: the SDK and
chutes-attest wheels it builds are deflate output, and zlib-ng gives other
bytes.

```sh
git clone --recursive https://github.com/chutesai/chutes-vm-client
cd chutes-vm-client
make verify ZIP=/path/to/chutes-vms-program-cli.zip
```

In a clone made without `--recursive`, `git submodule update --init` fetches
the two submodules first.

`make verify` rebuilds the bundle and prints the SHA-256 and size of both
files, then `equal`, or the members that differ (when every member is equal,
the zip fields that differ). Other targets:

- `make bundle` writes `out/chutes-vms-program-cli.zip` and its descriptor
  `out/chutes-vms-program-cli.json`, the metadata the site serves with it.
- `make repro` builds twice in new directories and compares the results.
- `make release` writes a release's files into `out/release`: the bundle and
  its descriptor, every platform's self-contained archive, install.sh and
  SHA256SUMS.
- `make release-repro` makes the release twice in new directories and
  compares every file.
- `make test` runs the unit tests.

Set `PYTHON=/path/to/python3.12` to choose the interpreter.

`make bundle` runs [recipe.py](recipe.py), which:

1. downloads the pinned files into `cache/` and checks each SHA-256;
2. exports the SDK and chutes-attest sources from their submodules with
   `git archive`: the commit this checkout's HEAD records for each submodule
   must be the commit release.json names, and the chutes-attest commit's date
   must be its pinned `SOURCE_DATE_EPOCH`;
3. builds the SDK wheel with the SDK's own `scripts/build_wheel.py` and the
   chutes-attest wheel with poetry-core and the pinned `SOURCE_DATE_EPOCH`,
   each in a virtual environment holding only its pinned build tool; each
   wheel must match its pinned SHA-256;
4. installs the four wheels offline into a new CPython 3.12 virtual
   environment, from the pinned runtime wheels only, and runs `pip check`;
5. runs [build_bundle.py](build_bundle.py), which checks that environment and
   writes the bundle.

build_bundle.py writes nothing unless:

- the installed SDK and chutes-attest files are the wheels' files, and those
  are the source commits' files, byte for byte;
- the environment's distributions are exactly the bundle's wheels and the
  pinned runtime wheels, at the pinned versions;
- the SDK wheel holds the vms.chutes.ai keys release.json pins (the site
  catalog's publisher key and the release-receipt anchors with their keys and
  policy) and the source lines behind the bundle README's statements about the
  `vms` profile;
- the installed SDK uses https://vms.chutes.ai for the `vms` profile, accepts
  no development flag in a runtime statement there, and sends the site exactly
  the capabilities the descriptor lists.

The archive has a fixed member order, timestamp and file mode and stores its
members uncompressed, so the same inputs give the same bytes. pip never reads
an index, the Python build steps run with a cleared environment, and git runs
without the user's or the system's configuration. The host's CPython 3.12 and
the pip it ships are not pinned.

## Update the pins

To move to a new SDK or chutes-attest commit:

1. Check it out in its submodule, for example
   `git -C external/chutes-attest fetch origin` and
   `git -C external/chutes-attest checkout <commit>`.
2. Set its `commit` in release.json; for chutes-attest also
   `source_date_epoch`, the commit's time
   (`git -C external/chutes-attest log -1 --format=%ct`). When its version
   changes, also set `version` and `wheel`.
3. Commit the submodule and release.json together: the recipe reads the
   commits HEAD records.
4. Run `make bundle`. It stops at a wheel whose name or SHA-256 differs from
   the pin and prints the one it built; check the change and pin that value.

When the new commits need other dependency versions, the offline install stops
with pip naming the missing requirement, or build_bundle.py names the
distributions that differ from the pins: pin their PyPI wheels, with URL and
SHA-256, in `runtime_wheels`.

## Self-contained archives

`make release` runs [standalone.py](standalone.py) after the bundle. For each
target [standalone.json](standalone.json) names, it writes
`chutes-vms-<version>-<target>.tar.gz`, one directory holding:

| Path | Contents |
|---|---|
| `bin/vms`, `bin/chutes` | POSIX sh launchers: the client's command (`chutes.cli`), run with the archive's Python and `-I`, so no Python variable or user site-packages from the environment applies |
| `bin/vms-tunnel` | The client's WireGuard tunnel in user space (wireguard-go with its gVisor network stack: no root, no tun device), which `vms exec`, `vms cp`, `vms logs` and `chutes ssh` run as ssh's ProxyCommand; built from the SDK's `tunnel/` |
| `python/` | CPython 3.12 from [python-build-standalone](https://github.com/astral-sh/python-build-standalone) (`install_only_stripped`), without its pip; its site-packages holds the client |
| `BUILD.json` | The Python build, the program bundle's SHA-256, the SDK and chutes-attest commits, `vms-tunnel`'s SHA-256 and Go toolchain, and every package with the SHA-256 of its wheel |
| `README.md` | What the archive is |

standalone.py:

- reads the program bundle's four wheels, checked against its SHA256SUMS,
  requirements.txt and release.json;
- takes the runtime wheels release.json pins; for Linux arm64 and macOS on
  Apple silicon, standalone.json pins a wheel of the same distribution and
  version for each x86-64 binary wheel, and the Python build of that platform;
  every download is checked against its SHA-256;
- unpacks each wheel into site-packages itself (no pip runs): every file is
  checked against the wheel's RECORD, a `.data` directory may hold only
  purelib and platlib files, and no two wheels may write the same path;
- checks, for that platform's environment markers, that every requirement of
  every package is installed at an allowed version (what `pip check` checks);
- builds `bin/vms-tunnel` for each platform from the `tunnel/` directory of
  the SDK commit release.json pins, with the Go toolchain standalone.json pins
  (`go`: go.dev's Linux x86-64 archive and its SHA-256): `go build -trimpath
  -buildvcs=false -ldflags="-s -w -buildid="`, cgo off, `GOTOOLCHAIN=local`,
  `GOFLAGS=-mod=readonly`, modules from proxy.golang.org checked against the
  SDK's `tunnel/go.sum` and the Go checksum database;
- writes a gzip-compressed POSIX tar: members in name order, owner 0, modes
  0755 or 0644, the time standalone.json pins, and a gzip header with no name
  and time 0. The same inputs give the same bytes for every platform, built
  on Linux x86-64;
- runs the archive of the host's platform: `bin/vms --help`, `bin/chutes
  --help`, `bin/vms-tunnel version`, the distributions against BUILD.json, the vms profile as
  build_bundle.py checks it, and the binary modules' imports
  (`standalone.py check`).

The archives need glibc 2.34 or later on Linux (the newest manylinux tag of a
pinned wheel); install.sh pins that floor too.

To move to a new Go release, set `go` in standalone.json (file name, URL and
SHA-256 from https://go.dev/dl/). To move to a new Python build, set each target's `python` in standalone.json
(file name, URL and SHA-256 from its python-build-standalone release). When
release.json's runtime wheels change, pin the matching platform wheels:
standalone.py names the distributions that are missing or at other versions.
Then `make release` and `make install-pins`, which writes the new version,
glibc floor and SHA-256 values into install.sh, and commit install.sh with the
pins.

## What the client checks

Before `vms exec`, `vms cp`, `vms logs`, `chutes connect` or `chutes ssh`
sends a key or opens a WireGuard tunnel, the client verifies the machine with chutes-attest against the trust
file `chutes trust save` wrote at review. The bundle's README.md and
[chutesai/chutes-vm-sdk](https://github.com/chutesai/chutes-vm-sdk#verification)
describe the checks and what a pass relies on.

## Check the runtime bundle pin

The Chutes validator adds one layer, the Chutes runtime bundle, to every
container image it runs. For encrypted images the client pins that layer in
`chutes/entrypoint/runtime_bundle_pins.json` inside the SDK wheel:
`chutes image upload` and `chutes image unlock` refuse an image whose final
manifest or configuration adds anything else. The pin the client carries is
the `vms` entry of that file:

```sh
unzip -p chutes-vms-program-cli/chutes-*-py3-none-any.whl \
  chutes/entrypoint/runtime_bundle_pins.json | jq -S .profiles.vms
```

To rebuild the layer, check out the SDK commit BUILD.json names and build its
runtime bundle with buildah, podman or docker (that repository's
`runtime-bundle/README.md` lists what the build needs), then print the pin of
the bundle you built:

```sh
git clone https://github.com/chutesai/chutes-vm-sdk
cd chutes-vm-sdk
git checkout <sdk_commit from BUILD.json>
make runtime-bundle BUILDER=buildah
make -s runtime-pin | jq -S .
```

`make runtime-bundle` builds the runtime wheel into `out/runtime-wheel/`, then
the bundle twice into `out/runtime-bundle/`. The printed pin must equal the
client's `vms` entry.

## Layout

| Path | Contents |
|---|---|
| `release.json` | Every pinned input of the bundle |
| `standalone.json` | The release version, and each platform's Python build and platform wheels |
| `external/` | The SDK and chutes-attest submodules (`.gitmodules`) |
| `build_bundle.py` | Checks the inputs and writes the bundle and its descriptor |
| `recipe.py` | Fetches and builds the inputs, then runs build_bundle.py; compares two bundles |
| `standalone.py` | Writes and checks the self-contained archives, SHA256SUMS and install.sh's pins |
| `install.sh` | The installer vms.chutes.ai serves |
| `Makefile` | `bundle`, `repro`, `verify`, `release`, `release-repro`, `install-pins`, `test` |
| `requirements-test.txt` | The test runner, pinned by URL and SHA-256 |
| `tests/` | Unit tests; offline |
| `.github/workflows/ci.yml` | Runs `make test` |
| `.github/workflows/release.yml` | Builds, checks and attests a release from its tag and makes it a draft |

## Licence

[PolyForm Shield 1.0.0](https://polyformproject.org/licenses/shield/1.0.0) ([LICENSE](LICENSE)):
any use, including commercial, except providing a product that competes with Chutes. Copies must
keep the licence's Required Notice:

```
Required Notice: Copyright Chutes Global Corp (https://chutes.ai)
```
