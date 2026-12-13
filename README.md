# chutes-vm-client

This repository rebuilds the program client (the `chutes` CLI bundle
vms.chutes.ai serves, with the verifier), `chutes-vms-program-cli.zip`, from
public sources. Anyone can run the build and compare its output with the
download byte for byte.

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
installed as `vms`. The bundle's own README.md covers sign-in, trust files,
`chutes connect`, `chutes ssh` and the contract for scripts and agents (every
command takes `--json`, exit codes name the kind of failure, and no prompt
waits when a flag gives its answer), which
[chutesai/chutes-vm-sdk's docs/agents.md](https://github.com/chutesai/chutes-vm-sdk/blob/main/docs/agents.md)
describes in full. `chutes doctor` checks the computer first.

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

## What the client checks

Before `chutes connect` or `chutes ssh` sends a key or opens a WireGuard
tunnel, the client verifies the machine with chutes-attest against the trust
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
| `release.json` | Every pinned input |
| `external/` | The SDK and chutes-attest submodules (`.gitmodules`) |
| `build_bundle.py` | Checks the inputs and writes the bundle and its descriptor |
| `recipe.py` | Fetches and builds the inputs, then runs build_bundle.py; compares two bundles |
| `Makefile` | `bundle`, `repro`, `verify`, `test` |
| `requirements-test.txt` | The test runner, pinned by URL and SHA-256 |
| `tests/` | Unit tests; offline |
| `.github/workflows/ci.yml` | Runs `make test` |

## Licence

[PolyForm Shield 1.0.0](https://polyformproject.org/licenses/shield/1.0.0) ([LICENSE](LICENSE)):
any use, including commercial, except providing a product that competes with Chutes. Copies must
keep the licence's Required Notice:

```
Required Notice: Copyright Chutes Global Corp (https://chutes.ai)
```
