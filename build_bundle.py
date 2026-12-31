"""Build the vms.chutes.ai program client bundle, chutes-vms-program-cli.zip.

The bundle holds four wheels: the Chutes SDK (``chutes``), chutes-attest,
dcap-qvl and the site marker ``chutes-site-vms``, which this script makes. Beside
them are README.md, requirements.txt (every package the client runs, pinned by
the SHA-256 of its wheel), BUILD.json and SHA256SUMS. release.json pins every
downloaded input. The archive has a fixed member order, timestamp and mode and
stores its members uncompressed, so the same inputs always give the same bytes.

    python3 build_bundle.py --write-site-wheel DIR
    python3 build_bundle.py --sdk-wheel W --sdk-source DIR --attest-wheel W \\
        --attest-source DIR --dcap-wheel W --runtime-wheels DIR \\
        --runtime-python PY --out-dir DIR

``--runtime-python`` is a CPython 3.12 environment with exactly the bundle's
wheels installed (offline, from the pinned wheels, the site marker too, which
``--write-site-wheel`` writes first). requirements.txt pins its installed
distributions, and the SDK and chutes-attest files it runs are compared with
the wheels and with their source trees. ``--runtime-wheels`` holds exactly the
pinned runtime wheels. recipe.py runs the whole build. Every check is an
explicit ``require``, so ``python -O`` skips none.
"""

import argparse
import base64
import hashlib
import io
import json
import re
import subprocess
import sys
import zipfile
from email.parser import HeaderParser
from pathlib import Path

RELEASE = Path(__file__).resolve().with_name("release.json")
RELEASE_SCHEMA = "chutes.vm-client-release.v1"
# The archive's download name and the descriptor written beside it.
FILENAME = "chutes-vms-program-cli.zip"
DESCRIPTOR = "chutes-vms-program-cli.json"
DATE_TIME = (2026, 10, 13, 0, 0, 0)
VENV = "$HOME/.venvs/chutes-vms-program"
SITE = "https://vms.chutes.ai"
PROFILE = "vms"
MAX_BUNDLE = 10 * 1024 * 1024
# The site marker: a distribution with no code whose one entry point, in the
# SDK's DEFAULT_PROFILE_GROUP, names the profile the client uses when a command
# names no --profile.
SITE_PROFILE_GROUP = "chutes.website_profile"
SITE_WHEEL = {"name": "chutes-site-vms", "version": "1.0.0", "profile": PROFILE}
# The distributions in the program environment that are not runtime wheels: the
# bundle's own four wheels and pip.
NOT_RUNTIME_WHEELS = {"chutes", "chutes-attest", "dcap-qvl", "chutes-site-vms", "pip"}
# What the README says about the SDK's vms profile, each stated exactly once in
# the SDK wheel's source (check_vms_sdk).
SDK_STATEMENTS = {
    # The profile's fixed origin and publisher key file; requests ignore proxy
    # and CA environment variables; the SDK reads the site marker's group.
    "chutes/entrypoint/website_auth.py": (
        'SITES = {"vms": "https://vms.chutes.ai"}',
        'PUBLISHERS = {"vms": "vms-publisher.pem"}',
        "session.trust_env = False",
        f'DEFAULT_PROFILE_GROUP = "{SITE_PROFILE_GROUP}"',
    ),
    # vms is its own network, which accepts no development statement flag.
    "chutes/entrypoint/receipt_anchors.py": ('PROFILE_NETWORKS = {"vms": "vms"}',),
    "chutes/entrypoint/runtime_statement_check.py": (
        "on_network = receipt_anchors.network(profile) == DEV_STATEMENT_FLAGS_PROFILE",
    ),
}
REQUIREMENTS_HEADER = (
    "# Every package of the vms.chutes.ai program client (Linux x86-64, CPython\n"
    "# 3.12), each pinned by the SHA-256 of its wheel: this bundle's four wheels\n"
    "# and their runtime dependencies from PyPI. Install with README.md's command:\n"
    "# pip install --require-hashes --only-binary=:all: --no-deps -r requirements.txt\n"
)
HEX64 = re.compile(r"[0-9a-f]{64}")
COMMIT = re.compile(r"[0-9a-f]{40}")
WHEEL_NAME = re.compile(r"[A-Za-z0-9._+-]+\.whl")
PYPI_FILES = "https://files.pythonhosted.org/packages/"


def require(condition, problem):
    """An explicit check, never ``assert`` (``python -O`` drops those): stop the
    build with ``problem`` before anything is written."""
    if not condition:
        raise SystemExit(f"build_bundle.py refused: {problem}")


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def normalized(name):
    """A distribution name as pip compares it (PEP 503)."""
    return re.sub(r"[-_.]+", "-", name).lower()


def pypi_file(entry, where):
    """Check one pinned PyPI download: ``{"filename", "url", "sha256"}``."""
    require(
        isinstance(entry, dict) and set(entry) == {"filename", "url", "sha256"},
        f"{where} is not a filename, url and sha256",
    )
    require(
        isinstance(entry["filename"], str)
        and WHEEL_NAME.fullmatch(entry["filename"]) is not None,
        f"{where} names no wheel",
    )
    require(
        isinstance(entry["url"], str)
        and entry["url"].startswith(PYPI_FILES)
        and entry["url"].endswith("/" + entry["filename"]),
        f"{where} is not a PyPI download of {entry['filename']}",
    )
    require(
        isinstance(entry["sha256"], str) and HEX64.fullmatch(entry["sha256"]) is not None,
        f"{where} has no SHA-256",
    )


def load_release(path=RELEASE):
    """release.json, checked: every pin it holds is well formed."""
    try:
        release = json.loads(Path(path).read_text())
    except (OSError, ValueError) as error:
        raise SystemExit(f"build_bundle.py refused: {path} is unreadable: {error}") from None
    require(isinstance(release, dict), f"{path} is not an object")
    require(release.get("schema") == RELEASE_SCHEMA, f"{path} is not {RELEASE_SCHEMA}")
    require(
        release.get("python") == "3.12" and release.get("platform") == "linux-x86_64",
        "the release is not for CPython 3.12 on linux-x86_64",
    )
    sdk, attest, dcap = (release.get(key) for key in ("sdk", "chutes_attest", "dcap_qvl"))
    for name, part, keys in (
        (
            "sdk",
            sdk,
            {"repository", "commit", "version", "wheel", "sha256", "capabilities", "build_tool"},
        ),
        (
            "chutes_attest",
            attest,
            {
                "repository",
                "commit",
                "version",
                "source_date_epoch",
                "wheel",
                "sha256",
                "build_tool",
            },
        ),
    ):
        require(isinstance(part, dict) and set(part) == keys, f"the release's {name} is incomplete")
        require(
            isinstance(part["repository"], str)
            and re.fullmatch(r"https://github\.com/chutesai/[a-z0-9-]+", part["repository"])
            is not None,
            f"the release's {name} repository is not a chutesai GitHub repository",
        )
        require(
            isinstance(part["commit"], str) and COMMIT.fullmatch(part["commit"]) is not None,
            f"the release's {name} commit is not a full commit id",
        )
        require(
            isinstance(part["sha256"], str) and HEX64.fullmatch(part["sha256"]) is not None,
            f"the release's {name} wheel has no SHA-256",
        )
        require(
            isinstance(part["version"], str)
            and isinstance(part["wheel"], str)
            and WHEEL_NAME.fullmatch(part["wheel"]) is not None
            and part["wheel"].split("-")[1] == part["version"],
            f"the release's {name} wheel is not version {part['version']}",
        )
        pypi_file(part["build_tool"], f"the release's {name} build tool")
    require(
        type(attest["source_date_epoch"]) is int and attest["source_date_epoch"] > 0,
        "the release's chutes-attest epoch is not a positive integer",
    )
    capabilities = sdk["capabilities"]
    require(
        isinstance(capabilities, list)
        and capabilities
        and all(isinstance(item, str) and item for item in capabilities)
        and len(set(capabilities)) == len(capabilities),
        "the release's SDK capabilities are not a list of distinct names",
    )
    require(
        isinstance(dcap, dict) and set(dcap) == {"version", "filename", "url", "sha256"},
        "the release's dcap_qvl is incomplete",
    )
    pypi_file({key: dcap[key] for key in ("filename", "url", "sha256")}, "dcap_qvl")
    require(
        dcap["filename"].split("-")[1] == dcap["version"],
        f"the release's dcap_qvl wheel is not version {dcap['version']}",
    )
    vms = release.get("vms")
    require(
        isinstance(vms, dict)
        and set(vms)
        == {
            "publisher_sha256",
            "anchors_sha256",
            "receipt_key_id",
            "provenance_pem_sha256",
            "l0_key_id",
            "policy",
        }
        and isinstance(vms["policy"], dict),
        "the release's vms pins are incomplete",
    )
    wheels = release.get("runtime_wheels")
    require(isinstance(wheels, list) and wheels, "the release pins no runtime wheels")
    for index, entry in enumerate(wheels):
        pypi_file(entry, f"runtime wheel {index}")
    names = [entry["filename"] for entry in wheels]
    require(names == sorted(set(names)), "the runtime wheels are not sorted and distinct")
    return release


def wheel_metadata(filename, data):
    """The Name and Version in a wheel's own METADATA, which its file name
    must repeat."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            found = [
                name
                for name in archive.namelist()
                if name.count("/") == 1 and name.endswith(".dist-info/METADATA")
            ]
            require(len(found) == 1, f"{filename} has no single METADATA")
            text = archive.read(found[0]).decode()
    except zipfile.BadZipFile:
        raise SystemExit(f"build_bundle.py refused: {filename} is not a wheel") from None
    message = HeaderParser().parsestr(text)
    name, version = message["Name"], message["Version"]
    require(bool(name) and bool(version), f"{filename} names no Name or Version")
    parts = filename.removesuffix(".whl").split("-")
    require(
        filename.endswith(".whl")
        and len(parts) in (5, 6)
        and normalized(parts[0]) == normalized(name)
        and parts[1] == version,
        f"{filename} is not {name} {version}",
    )
    return name, version


def runtime_wheels(directory, lock, versions):
    """The pinned runtime wheels, checked: the directory holds exactly the
    lock's files with their SHA-256s, one wheel per distribution, and the
    distributions and versions are exactly the program environment's
    (``versions``) apart from the bundle's own wheels and pip. Returns
    ``{normalized name: (name, version, sha256)}``."""
    listed = {entry["filename"]: entry["sha256"] for entry in lock}
    present = {path.name for path in Path(directory).iterdir()}
    require(
        present == set(listed),
        f"{directory} differs from the pinned runtime wheels: "
        f"missing {sorted(set(listed) - present)}, extra {sorted(present - set(listed))}",
    )
    pinned = {}
    for filename, digest in sorted(listed.items()):
        data = (Path(directory) / filename).read_bytes()
        require(sha256(data) == digest, f"{filename} does not match its SHA-256")
        name, version = wheel_metadata(filename, data)
        require(normalized(name) not in pinned, f"two wheels for {name}")
        pinned[normalized(name)] = (name, version, digest)
    expected = {
        normalized(name): version
        for name, version in versions.items()
        if normalized(name) not in NOT_RUNTIME_WHEELS
    }
    require(
        set(pinned) == set(expected),
        "the runtime wheels are not the program environment's distributions: "
        f"missing {sorted(set(expected) - set(pinned))}, "
        f"extra {sorted(set(pinned) - set(expected))}",
    )
    for key, (name, version, _) in pinned.items():
        require(
            version == expected[key],
            f"{name} {version} is not the program environment's {expected[key]}",
        )
    return pinned


def _record_hash(data):
    """A wheel RECORD's hash of ``data`` (PEP 376/427: urlsafe base64, no padding)."""
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=")
    return "sha256=" + digest.decode()


def site_wheel():
    """The site marker wheel, ``(filename, bytes)``: METADATA, WHEEL,
    entry_points.txt (one entry point in SITE_PROFILE_GROUP, named for the
    profile) and RECORD, and no code. Fixed members, order, timestamp and mode,
    stored."""
    dist = SITE_WHEEL["name"].replace("-", "_")
    info = f"{dist}-{SITE_WHEEL['version']}.dist-info"
    files = {
        f"{info}/METADATA": (
            "Metadata-Version: 2.1\n"
            f"Name: {SITE_WHEEL['name']}\n"
            f"Version: {SITE_WHEEL['version']}\n"
            "Summary: The chutes program client's default website profile "
            f"({SITE_WHEEL['profile']}) for this site\n"
        ).encode(),
        f"{info}/WHEEL": (
            b"Wheel-Version: 1.0\n"
            b"Generator: build_bundle.py\n"
            b"Root-Is-Purelib: true\n"
            b"Tag: py3-none-any\n"
        ),
        f"{info}/entry_points.txt": (
            f"[{SITE_PROFILE_GROUP}]\n"
            f"{SITE_WHEEL['profile']} = chutes.entrypoint.website_auth\n"
        ).encode(),
    }
    files[f"{info}/RECORD"] = (
        "".join(f"{name},{_record_hash(data)},{len(data)}\n" for name, data in files.items())
        + f"{info}/RECORD,,\n"
    ).encode()
    return f"{dist}-{SITE_WHEEL['version']}-py3-none-any.whl", stored_zip(files)


def stored_zip(files):
    """A zip of ``files`` in the given order, every member stored, dated
    DATE_TIME and mode 0644."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, data in files.items():
            member = zipfile.ZipInfo(name, date_time=DATE_TIME)
            member.compress_type = zipfile.ZIP_STORED
            member.create_system = 3
            member.external_attr = 0o100644 << 16
            archive.writestr(member, data)
    return buffer.getvalue()


def inputs(release):
    """The bundle's own wheels, each ``(filename, sha256)``: the SDK,
    chutes-attest and dcap-qvl as release.json pins them, and the site marker."""
    filename, data = site_wheel()
    return {
        "sdk": (release["sdk"]["wheel"], release["sdk"]["sha256"]),
        "attest": (release["chutes_attest"]["wheel"], release["chutes_attest"]["sha256"]),
        "dcap": (release["dcap_qvl"]["filename"], release["dcap_qvl"]["sha256"]),
        "site": (filename, sha256(data)),
    }


def requirements_text(pinned, wheels):
    """requirements.txt: the bundle's own wheels (``inputs``), then every
    runtime dependency as ``name==version``, each with its wheel's SHA-256."""
    return (
        REQUIREMENTS_HEADER
        + "".join(
            f"./{wheels[key][0]} --hash=sha256:{wheels[key][1]}\n"
            for key in ("sdk", "attest", "dcap", "site")
        )
        + "".join(
            f"{name}=={version} --hash=sha256:{digest}\n"
            for _, (name, version, digest) in sorted(pinned.items())
        )
    )


def readme(release, pinned_count):
    """The bundle's README.md."""
    sdk, attest, dcap, vms = (
        release[key] for key in ("sdk", "chutes_attest", "dcap_qvl", "vms")
    )
    marker, marker_data = site_wheel()
    return f"""# Chutes program client for vms.chutes.ai

Download this bundle from your Account page on vms.chutes.ai. It connects to
the containers and VMs you deploy there, on Traditional Cloud and Chutes bare
metal, and checks each machine first. It is installed for vms.chutes.ai: its
commands use the client's `vms` profile without a flag, and it installs into
its own environment. Install the wheels in this bundle, not packages of the
same names from PyPI.

## Install (Linux x86-64, Python 3.12)

Run these commands as your regular user; sudo is needed only for system
packages and WireGuard operations. The apt commands are for Ubuntu 24.04,
whose python3.12 package is CPython 3.12; other systems need CPython 3.12
with its venv module and the same tools from their own packages.

```sh
sudo apt-get update
sudo apt-get install python3.12 python3.12-venv ca-certificates unzip \\
  wireguard-tools wireguard-go iproute2 openresolv openssh-client sudo
unzip {FILENAME} -d chutes-vms-program-cli
cd chutes-vms-program-cli
sha256sum --check SHA256SUMS
python3.12 -m venv "{VENV}"
"{VENV}/bin/python" -m pip install \\
  --require-hashes --only-binary=:all: --no-deps -r requirements.txt
```

requirements.txt names every package the client runs, each with its version
and the SHA-256 of its wheel: the four wheels in this bundle (the SDK,
chutes-attest, dcap-qvl and the site marker) and their {pinned_count}
dependencies, which pip downloads from PyPI (network access is needed). pip
installs a file only if its SHA-256 matches, takes wheels only, and installs
nothing that is not listed. Use the pip that comes with Python 3.12, without
upgrading it.

Before you install, check the archive's SHA-256 against the authenticated
metadata at {SITE}/api/compute/cli/installation?client=program,
then check its contents with SHA256SUMS. Get each update from Account on this
site and install it the same way.

## Use

This client's command is `{VENV}/bin/chutes`.
Run it by that path, or activate its environment first in each new terminal
(`. "{VENV}/bin/activate"`,
as the site's pages show), so that no other `chutes` command is used. No
environment variable or extra flag is needed to reach vms.chutes.ai:

```sh
"{VENV}/bin/chutes" auth login
"{VENV}/bin/chutes" run ubuntu-24.04
"{VENV}/bin/chutes" ps
"{VENV}/bin/chutes" trust save --review REVIEW_ID
"{VENV}/bin/chutes" connect --job JOB_UUID \\
  --trust-file ~/.chutes/trust/JOB_UUID.json
"{VENV}/bin/chutes" ssh --job JOB_UUID \\
  --trust-file ~/.chutes/trust/JOB_UUID.json
"{VENV}/bin/chutes" connect --iface chutes0 --down
"{VENV}/bin/chutes" rm CONTAINER_ID --yes
"{VENV}/bin/chutes" auth logout
```

The `vms` profile's address, {SITE}, is built into the client;
no website answer or local file changes it. The bundle's site marker,
{SITE_WHEEL["name"]}, makes `vms` this client's default profile: a command
that names no `--profile` uses it, and `--profile vms` still works on
every command. The marker holds no code, no address and no key: it only names
one of the profiles built into the client. Trust files and owner-VM state
record the profile they were saved under and are used only under it.

`auth login` makes a vms API key for this computer: it prints a short code
and the site's approval page; compare the code with your terminal and approve
it there, signed in with your Chutes account (`--scope`, `--expires-days` and
`--label` choose the key's scopes, lifetime and name; the default is the
compute scope for 30 days). Add `--no-browser` for a terminal without a
browser. The key is kept in ~/.chutes/profiles/vms.api-key.json (mode 0700
directory, mode 0600 file) and printed nowhere, and `auth logout` revokes and
removes it. A key made on the Account page works the same from the
`CHUTES_VMS_API_KEY` environment variable, which is used first. `auth login
--pairing` makes the earlier connection-only credential instead, which
expires with the approving browser session and serves `trust save`, `connect`
and `ssh` only. Run the CLI as your regular user, never
with sudo; it invokes sudo itself for wg-quick, and if your account needs a
password for sudo, sudo asks for it in the terminal at the tunnel step. Use one
tunnel at a time.

This bundle has no `vms-tunnel`, the client's WireGuard tunnel in user space,
so `chutes ssh` brings the tunnel up with wg-quick as above, and `chutes exec`,
`chutes cp` and `chutes logs` need the self-contained client (`curl -fsSL
{SITE}/install.sh | sh`), which ships it and needs no root.

`chutes run IMAGE|OS` makes a container in one command: it reviews the
configuration on the cheapest offer (or the one `--where`, `--tee`,
`--region` or `--offer` names; `chutes offers` lists them), saves the review's
trust file, launches, waits until the container runs and verifies it once.
It accepts the reviewed price and base-image policy without asking and names
both in its result; `--policy-sha256` pins a Traditional Cloud offer's policy.
The container has internet access unless you pass `--no-egress`, and root where
the site says so unless you pass `--no-root`; the command prints both before it
orders, and neither can be changed later. An isolated endpoint has neither.
`chutes ps`, `get`, `wait`, `stop`, `start`, `rm` and `verify` manage what it
made, and `chutes vm create` makes and unlocks an owner VM.

`chutes offers --kind gpu` lists GPUs by the hour with their price and whether
they are free. `chutes run pytorch --gpu h200 --ttl 3h` takes one for a container
and, while the list has a size for a VM, `chutes vm create --gpu h200 --ttl 3h
--backup-dir DIR` for a VM. Without `--gpu` neither takes a GPU; `chutes vm start` takes a stopped
VM's GPUs again. Before it orders, the command shows the site's notice, if there is
one, and the most the chosen time can cost. The rental ends by itself after `--ttl`,
or after 24 hours without it. A VM's disk costs on its own after the stop, and a day
later the VM and everything on it are deleted. The client asks NVIDIA's attestation
service about the machine's GPUs, so this computer needs HTTPS to
nras.attestation.nvidia.com.

For a deployment
you review on the site, run `chutes trust save` before you deploy it (the
review shows its id); it prints the trust file it wrote, named after the
job's id. With this profile, `chutes connect` and `chutes ssh` use the
profile's own SSH key, ~/.chutes/profiles/vms.ssh-ed25519, created on first
use: the first of them adds its public key to the job over the attested
channel, and a job keeps the first key it is given. To give the job your own
key instead, run `chutes ssh` with `--identity /path/to/private-key` (its .pub
file beside it) before any other connection to the job. After `chutes
connect`, plain SSH reaches the job at the tunnel address it printed, as root
in a container that runs as root and as chutes otherwise:

```sh
ssh -i ~/.chutes/profiles/vms.ssh-ed25519 -o IdentitiesOnly=yes -p 2202 \\
  chutes@TUNNEL_IP
```

## Scripts and agents

The same command is also installed as `{VENV}/bin/vms`. Every command
takes `--json`: standard output then carries one JSON result document, text
for people goes to standard error, and a failure's error object (its `code`,
`message`, `retryable`, `http_status`, `exit_code`, `request_id` and
`details`) is the last line of standard error. Exit codes name the kind of
failure: 2 usage, 3 no usable key,
4 not permitted, 5 not found, 6 conflict, 7 funds, 8 wait timed out, 9 no
capacity, 10 verification failed, 11 rate limited, 12 platform or network
error, 1 any other. No prompt waits when a flag gives its answer: `--yes` (or
`CHUTES_VMS_YES=1`) for confirmations, `--passphrase-file` or
`--passphrase-fd` for passphrases, `--phrase-file` or `--phrase-out` for
phrases; without a terminal and without the flag a command exits 2 at once.
Creates and changes take `--idempotency-key` (a new one is made otherwise and
named in the result): the same command with the same key returns the first
result. A rate-limited read is sent again after the site's Retry-After, within
`CHUTES_VMS_RETRY_WAIT` seconds (300 by default). `chutes doctor` checks
this computer first; verification stays on for every container it makes and
every connection:

```sh
"{VENV}/bin/chutes" doctor --json
"{VENV}/bin/chutes" run alpine-3.24 --json
"{VENV}/bin/chutes" volume list --json
```

The SDK's docs/agents.md describes the result and error objects and every
code.

For coding agents, `chutes mcp` serves these commands as MCP tools on standard
input and output (for Claude Code: `claude mcp add vms -- "{VENV}/bin/vms"
mcp`): each tool runs on this computer with its key and trust files and
answers what the command prints with `--json`, and a tool that stops or
deletes, or that orders GPUs, sends nothing without `confirm: true`; an order
of GPUs is answered with its price first. `chutes skill install` writes
the vms skill (SKILL.md) for Claude Code and Codex, and `chutes docs` prints
the documentation without a network. The SDK's docs/mcp.md describes them.

## What it checks

Under the `vms` profile the client uses the site keys built into it: the site
catalog's publisher key (chutes/entrypoint/vms-publisher.pem in the SDK wheel,
SHA-256 {vms["publisher_sha256"]})
and the site's release-receipt anchors (below).

`chutes trust save` reads the review's launch record and the signed site
catalog from the website. It checks the catalog under that publisher key (for
environment vms and audience {SITE}, current, valid for at
most seven days and not revoked), takes the one signed base-image reference
for the record's machine offer and checks its signature, and requires the
record to name your paired account, the job id the client computes itself
from your account and the review id, and the platform of that reference. For a
bare-metal job, in place of the offer's reference, it verifies the job's
release receipt under the release-receipt anchors and keeps the catalog's base
images whose measurements that receipt signs. Only then does it write the trust
file, once, in ~/.chutes/trust/ (a mode 0600 file in a mode 0700 directory) and
confirm it to the website, which refuses the launch until then.

A container with a public image on a GPU machine has no trust file: the client
verifies its machine against the reference Chutes signs and publishes for the
machine's image, with fresh evidence from the processor and from NVIDIA for the
GPUs, and the reference has to name the GPUs you ordered, by type and number. Which
machine runs the container comes from the website, and the evidence does not name the
container's image.

Connecting to any other job needs that trust file: the signed base-image reference
and the launch record (job, container image digest, code hash, owner, and the
machine offer's confidential-computing type and zone) as Chutes showed them at
that review, and for a bare-metal job the release receipt and the anchors; the
offer's name and policy hash are recorded but not compared. Connect verifies
the machine and the runtime statement against that file only, and refuses when
the website's record no longer matches the file. A later catalog can only
narrow the firmware builds Connect accepts (below); nothing else in it changes
what Connect checks. Keep the file on the computer you connect from: there, the
client refuses to connect to the job, or to open a shell in it, without the
file. On a computer without the file, Connect refuses (`trust_file_required`)
when the website names a launch record for the job. Only when the website
names none does Connect check the machine without the file, against the base
image the site names alone; its summary then says the workload is not
verified.

A trust file records the profile it was saved under, `vms`, and that
profile's website. Connect uses it only under that profile: under any other it
refuses (`trust_file_other_profile`) before any request, and `chutes trust
save` never confirms to this website a file saved under another profile.

Before opening WireGuard the client verifies the machine: the signature of the
trust file's base-image reference, and fresh hardware evidence, bound to the
attested TLS key the website's connection names, against that base image's
reference values. A Google Cloud reference may set a firmware floor: the
firmware may then be any build Google endorses (checked under Google's pinned
root) at or above it, and the reference values for that firmware must then
match: on AMD SEV-SNP the firmware measurement and PCR0, on Intel TDX MRTD and
RTMR0. The site's current catalog can raise that floor, or remove it so that
the reference's exact values apply, but never lower it; Connect refuses when it
cannot read that catalog.

On Google Cloud AMD SEV-SNP the website also names the job's instance
(project, zone and numeric instance id); the client checks that the vTPM quote
is signed by a key Google certifies for that instance and that the instance is
in the zone you reviewed. A `--gcp-identity FILE` you pass must name the same
instance.

On Google Cloud Intel TDX the website forwards the Chutes validator's signed
identity statement for the instance. The client verifies it under the key ids
the base-image reference names, requires it to name the attested key and the
zone you reviewed, and requires the machine's MR_OWNER to be the one it binds.
Google must then vouch for that instance: the MR_OWNER, which Google's host
sets, must be the SHA-384 of the instance's PZID, and Google's host registry
must list the quote's PCK PPID as a Google host in the zone's region. The
validator only names the instance; without Google's evidence the check fails.

It then fetches a fresh runtime statement through the website, signed by the
agent key it just attested, and requires its owner, job, placement, container
image digest and code hash to equal the launch record in the trust file, and
the provisioning token and every placement answer to name that placement. On
bare metal it also verifies the trust file's release receipt under the anchors
saved with it, requires the relayed evidence to name that receipt, and requires
the receipt to sign this release, image and measurement. The statement must
report no development flag and the debug attribute off. Any failure refuses
before a key is sent. Add `--details` for the verification transcript.

What a pass relies on: the site keys are the ones in the bundle you installed
(check its SHA-256 against the installation metadata); at review the website
chooses the launch record and which signed base-image reference it names (it
cannot forge the reference), and the client trusts that choice from the save
on; after the save Connect refuses any other base image or record; a
base-image reference needs only the catalog signing key, and references are
not recorded in a transparency log; and the hardware check relies on AMD's or
Intel's attestation roots and, on Google Cloud, on Google's keys and host
registry.

The site's release-receipt anchors
(chutes/entrypoint/vms-receipt-anchors.json in the SDK wheel, SHA-256
{vms["anchors_sha256"]})
name the site validator's receipt key, key id
{vms["receipt_key_id"]},
its provenance key, PEM SHA-256
{vms["provenance_pem_sha256"]},
and its L0 publisher key, {vms["l0_key_id"]} (the L0 is the host image that
launches the guest VMs, signed by its publisher), with a policy that requires a
transparency log and receipts stating hardware-captured measurements and an
independent reproduction (both checked under the provenance key), and accepts
no development build. They check the release receipt of a bare-metal job;
Google Cloud jobs do not use them.

The bundle carries no transport CA file of its own (BUILD.json's
`bundled_transport_ca` is false). The SDK wheel pins the site catalog's public
signing key, a signing root and not a transport CA, and holds one transport
CA, chutes/entrypoint/vms-validator-ca.pem: the site validator's, which the
client uses only for calls to your endpoints (`chutes endpoint`).
vms.chutes.ai, the object store and the hardware-vendor collateral services
use normal HTTPS certificate validation.

## Object store

VM image imports (`chutes vm image import`) send their parts through the
presigned Google Cloud Storage URLs the website relays; the client trusts
public certificate authorities for them, and no CA file or variable is needed:

```sh
"{VENV}/bin/chutes" vm image import ./disk.img --name my-image
```

## Build identity

- SDK {sdk["version"]}: {sdk["repository"]},
  commit {sdk["commit"]}
- chutes-attest {attest["version"]}: {attest["repository"]},
  commit {attest["commit"]}
- dcap-qvl {dcap["version"]}: PyPI wheel SHA-256
  {dcap["sha256"]}
- {SITE_WHEEL["name"]} {SITE_WHEEL["version"]} (default profile vms), made by
  build_bundle.py: wheel SHA-256
  {sha256(marker_data)}

The SDK and chutes-attest wheels are built from those commits unchanged;
https://github.com/chutesai/chutes-vm-client rebuilds this bundle from them.
"""


def runtime(python, code):
    return json.loads(subprocess.check_output([str(python), "-I", "-c", code], text=True))


def wheel_files(data, package):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return {
            name: archive.read(name)
            for name in archive.namelist()
            if name.startswith(package) and not name.endswith("/")
        }


def check_vms_sdk(sdk_wheel, vms):
    """What the README says about the SDK's vms profile, checked in the wheel:
    the publisher key's and anchors' bytes, the anchors' keys and policy, and
    the source statements behind the profile's fixed origin and network."""
    files = wheel_files(sdk_wheel, "chutes/entrypoint/")
    needed = [
        "chutes/entrypoint/vms-publisher.pem",
        "chutes/entrypoint/vms-receipt-anchors.json",
        *SDK_STATEMENTS,
    ]
    require(all(name in files for name in needed), "the SDK wheel lacks a vms file")
    require(
        sha256(files["chutes/entrypoint/vms-publisher.pem"]) == vms["publisher_sha256"],
        "the SDK's vms-publisher.pem is not the site catalog publisher key",
    )
    raw = files["chutes/entrypoint/vms-receipt-anchors.json"]
    require(
        sha256(raw) == vms["anchors_sha256"],
        "the SDK's vms-receipt-anchors.json is not the pinned one",
    )
    anchors = json.loads(raw)
    require(anchors["environment"] == "vms", "the anchors are not vms's")
    require(
        [key["key_id"] for key in anchors["receipt_public_keys"]] == [vms["receipt_key_id"]],
        "the anchors' receipt key is not the site's",
    )
    require(
        anchors["provenance_public_key"]["pem_sha256"] == vms["provenance_pem_sha256"],
        "the anchors' provenance key is not the site's",
    )
    require(
        [key["key_id"] for key in anchors["l0_publisher_registry"]["keys"]]
        == [vms["l0_key_id"]],
        "the anchors' L0 publisher key is not the site's",
    )
    require(anchors["policy"] == vms["policy"], "the anchors' policy is not the pinned one")
    for name, statements in SDK_STATEMENTS.items():
        source = files[name].decode()
        for statement in statements:
            require(
                source.count(statement) == 1,
                f"{name} does not state {statement!r} once",
            )


# What the installed SDK does under the vms profile (check_profile).
PROFILE_FACTS = (
    "import json; "
    "from chutes.entrypoint import runtime_statement_check as r, website_auth as w; "
    f"print(json.dumps({{'origin': w.SITES[{PROFILE!r}], "
    f"'capabilities': list(w.client_capabilities({PROFILE!r})), "
    f"'dev_flags': r.allowed_dev_flags({PROFILE!r})}}))"
)


def check_profile(listed, facts):
    """The installed SDK under the vms profile (``PROFILE_FACTS``): its origin
    is the site's, it accepts no development statement flag, and the
    descriptor's capabilities are exactly the ones it sends to the site."""
    require(facts["origin"] == SITE, f"the SDK's vms origin is {facts['origin']}, not {SITE}")
    require(
        facts["dev_flags"] == [],
        f"the SDK accepts development statement flags under vms: {facts['dev_flags']}",
    )
    declared = facts["capabilities"]
    require(
        len(set(declared)) == len(declared) and set(listed) == set(declared),
        f"the release's capabilities {sorted(listed)} are not the SDK's {sorted(declared)}",
    )


def check_source(files, source, package, exact):
    """Each wheel file under ``package`` is the source tree's file, byte for
    byte; with ``exact``, the wheel also holds every file of the source's
    package."""
    require(bool(files), f"the wheel has no {package}")
    source = Path(source)
    if exact:
        expected = {
            str(path.relative_to(source))
            for path in (source / package).rglob("*")
            if path.is_file()
        }
        require(
            set(files) == expected,
            f"the wheel's {package} files differ from {source}: {sorted(set(files) ^ expected)}",
        )
    require(
        all(
            (source / name).is_file() and (source / name).read_bytes() == data
            for name, data in files.items()
        ),
        f"the wheel's {package} files differ from {source}",
    )


def write_site_wheel(argv):
    """``--write-site-wheel DIR``: write the site marker wheel into DIR, to
    install it in the program environment before the build, and print its
    SHA-256 and name."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--write-site-wheel", required=True, type=Path)
    arguments = parser.parse_args(argv)
    filename, data = site_wheel()
    arguments.write_site_wheel.mkdir(parents=True, exist_ok=True)
    (arguments.write_site_wheel / filename).write_bytes(data)
    print(f"{sha256(data)}  {filename}")


def bundle_archive(members):
    """The archive of ``members`` (name to bytes) and SHA256SUMS, in name
    order, read back and compared."""
    members = dict(members)
    members["SHA256SUMS"] = "".join(
        f"{sha256(data)}  {name}\n" for name, data in sorted(members.items())
    ).encode()
    bundle = stored_zip(dict(sorted(members.items())))
    with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
        require(archive.testzip() is None, "the archive does not read back")
        require(
            {name: archive.read(name) for name in archive.namelist()} == members,
            "the archive's members differ from the built ones",
        )
    require(len(bundle) <= MAX_BUNDLE, "the bundle exceeds 10 MiB")
    return bundle


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if "--write-site-wheel" in argv:
        write_site_wheel(argv)
        return
    parser = argparse.ArgumentParser()
    for name in ("sdk-wheel", "sdk-source", "attest-wheel", "attest-source", "dcap-wheel"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    parser.add_argument("--runtime-wheels", required=True, type=Path)
    parser.add_argument("--runtime-python", required=True, type=Path)
    parser.add_argument("--out-dir", required=True, type=Path)
    parser.add_argument("--release", default=RELEASE, type=Path)
    arguments = parser.parse_args(argv)
    release = load_release(arguments.release)
    sdk, attest, dcap = release["sdk"], release["chutes_attest"], release["dcap_qvl"]
    wanted = inputs(release)
    wheels = {}
    for key, path in (
        ("sdk", arguments.sdk_wheel),
        ("attest", arguments.attest_wheel),
        ("dcap", arguments.dcap_wheel),
    ):
        filename, digest = wanted[key]
        data = path.read_bytes()
        require(
            path.name == filename and sha256(data) == digest,
            f"{path} is not {filename} with SHA-256 {digest}",
        )
        wheels[key] = data
    wheels["site"] = site_wheel()[1]
    check_vms_sdk(wheels["sdk"], release["vms"])
    purelib = Path(
        runtime(
            arguments.runtime_python,
            "import json, sysconfig; print(json.dumps(sysconfig.get_paths()['purelib']))",
        )
    )
    versions = dict(
        runtime(
            arguments.runtime_python,
            "import importlib.metadata as m, json; print(json.dumps(sorted("
            "(d.metadata['Name'], d.version) for d in m.distributions())))",
        )
    )
    for name, version in (
        ("chutes", sdk["version"]),
        ("chutes-attest", attest["version"]),
        ("dcap-qvl", dcap["version"]),
        (SITE_WHEEL["name"], SITE_WHEEL["version"]),
    ):
        require(
            versions.get(name) == version,
            f"the program environment has {name} {versions.get(name)}, not {version}",
        )
    verified = {}
    for key, package, source, exact in (
        ("sdk", "chutes/", arguments.sdk_source, False),
        ("attest", "chutes_attest/", arguments.attest_source, True),
    ):
        files = wheel_files(wheels[key], package)
        # The environment runs exactly the wheel's files, which are the
        # source commit's files.
        require(
            bool(files)
            and all(
                (purelib / name).is_file() and (purelib / name).read_bytes() == data
                for name, data in files.items()
            ),
            f"the program environment's {package} differs from the {key} wheel",
        )
        check_source(files, source, package, exact)
        verified[wanted[key][0]] = {
            "sha256": wanted[key][1],
            "size_bytes": len(wheels[key]),
            "runtime_files_verified": len(files),
        }
    verified[wanted["dcap"][0]] = {"sha256": wanted["dcap"][1], "size_bytes": len(wheels["dcap"])}
    # The environment holds the marker and finds exactly its entry point in the
    # SDK's group, which is what the installed client reads.
    found = runtime(
        arguments.runtime_python,
        "import importlib.metadata as m, json; print(json.dumps(sorted("
        f"e.name for e in m.entry_points(group={SITE_PROFILE_GROUP!r}))))",
    )
    require(found == [PROFILE], f"the environment's default profiles are {found}, not [{PROFILE!r}]")
    verified[wanted["site"][0]] = {
        "sha256": wanted["site"][1],
        "size_bytes": len(wheels["site"]),
        "default_profile": PROFILE,
    }
    check_profile(sdk["capabilities"], runtime(arguments.runtime_python, PROFILE_FACTS))
    pinned = runtime_wheels(arguments.runtime_wheels, release["runtime_wheels"], versions)
    build = {
        "schema": "chutes.cli-bundle.v1",
        "environment": PROFILE,
        "client": "program",
        "sdk_commit": sdk["commit"],
        "sdk_version": sdk["version"],
        "verifier_commit": attest["commit"],
        "chutes_attest_version": attest["version"],
        "dcap_qvl_version": dcap["version"],
        "python": release["python"],
        "platform": release["platform"],
        "wheels": verified,
        "bundled_transport_ca": False,
        "default_profile": PROFILE,
    }
    bundle = bundle_archive(
        {
            "BUILD.json": (json.dumps(build, indent=2) + "\n").encode(),
            "README.md": readme(release, len(pinned)).encode(),
            "requirements.txt": requirements_text(pinned, wanted).encode(),
            **{wanted[key][0]: data for key, data in wheels.items()},
        }
    )
    descriptor = {
        "environment": PROFILE,
        "client": "program",
        "filename": FILENAME,
        "size_bytes": len(bundle),
        "sha256": sha256(bundle),
        "sdk_commit": sdk["commit"],
        "sdk_version": sdk["version"],
        "verifier_commit": attest["commit"],
        "chutes_attest_version": attest["version"],
        "dcap_qvl_version": dcap["version"],
        "platform": release["platform"],
        "python": release["python"],
        "capabilities": sdk["capabilities"],
        "default_profile": PROFILE,
    }
    arguments.out_dir.mkdir(parents=True, exist_ok=True)
    (arguments.out_dir / FILENAME).write_bytes(bundle)
    (arguments.out_dir / DESCRIPTOR).write_text(json.dumps(descriptor, indent=2) + "\n")
    print(json.dumps(descriptor, indent=2))


if __name__ == "__main__":
    main()
