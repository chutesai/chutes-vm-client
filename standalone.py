"""Build the self-contained client archives: the program bundle's client with its own Python.

    python3.12 standalone.py build --bundle ZIP --out DIR [--cache DIR] [--work DIR] [--target T]
    python3.12 standalone.py check --archive FILE --work DIR
    python3.12 standalone.py sums DIR
    python3.12 standalone.py pins --install-sh FILE DIR (--check | --write)

``build`` writes ``chutes-vms-<version>-<target>.tar.gz`` for each target standalone.json names
(or the ``--target`` ones) into DIR. Each archive holds CPython 3.12 from python-build-standalone
and, in its site-packages, the program bundle's four wheels and the runtime wheels release.json
pins; for a target other than Linux x86-64, standalone.json's platform wheels take the place of the
x86-64 wheels, at the same versions. Every input is pinned by SHA-256. The wheels are unpacked
here, not by pip, and the archive has a fixed member order, owner, mode and time, so the same
inputs always give the same bytes, for every target, on any Linux x86-64 host. ``build`` runs
``check`` on the archive for this host's platform.

Each archive also holds ``bin/vms-tunnel``, the client's WireGuard tunnel in user space, built
here from the ``tunnel/`` directory of the SDK commit release.json pins, with the Go toolchain
standalone.json pins (its SHA-256) and the Go modules the SDK's ``tunnel/go.sum`` pins (Go checks
every module against it): ``go build -trimpath`` without cgo, the same bytes on any Linux x86-64
host.

``check`` unpacks one archive for this host's platform and runs its client: the commands, the
distributions it holds and the vms profile, as build_bundle.py checks the program environment.
``sums`` writes DIR/SHA256SUMS. ``pins`` checks or rewrites the version and SHA-256 values
install.sh pins against the archives in DIR.
"""

import argparse
import base64
import csv
import gzip
import hashlib
import importlib.util
import io
import json
import os
import platform
import posixpath
import re
import subprocess
import sys
import tarfile
import zipfile
from email.parser import HeaderParser
from pathlib import Path

HERE = Path(__file__).resolve().parent
STANDALONE = HERE / "standalone.json"
SCHEMA = "chutes.vm-client-standalone.v1"
BUILD_SCHEMA = "chutes.vm-client-standalone-build.v1"
NAME = "chutes-vms"
SITE_PACKAGES = "python/lib/python3.12/site-packages/"
# The targets and how each is told apart: python-build-standalone's triple, the platform tags a
# wheel for it may carry, and the environment markers its Python reports.
TARGETS = {
    "linux-x86_64": {
        "triple": "x86_64-unknown-linux-gnu",
        "platform": re.compile(r"(manylinux1|manylinux2010|manylinux2014|manylinux_2_\d+)_x86_64"),
        "markers": {"sys_platform": "linux", "platform_system": "Linux", "platform_machine": "x86_64"},
        "host": ("linux", "x86_64"),
    },
    "linux-aarch64": {
        "triple": "aarch64-unknown-linux-gnu",
        "platform": re.compile(r"(manylinux2014|manylinux_2_\d+)_aarch64"),
        "markers": {"sys_platform": "linux", "platform_system": "Linux", "platform_machine": "aarch64"},
        "host": ("linux", "aarch64"),
    },
    "macos-arm64": {
        "triple": "aarch64-apple-darwin",
        "platform": re.compile(r"macosx_(10|11)_\d+_(arm64|universal2)"),
        "markers": {"sys_platform": "darwin", "platform_system": "Darwin", "platform_machine": "arm64"},
        "host": ("darwin", "arm64"),
    },
}
PYTHON_FILE = re.compile(
    r"cpython-(3\.12\.\d+)\+(\d{8})-([a-z0-9_]+-[a-z]+-[a-z]+(?:-gnu)?)-install_only_stripped\.tar\.gz"
)
PYTHON_RELEASES = "https://github.com/astral-sh/python-build-standalone/releases/download/"
# python-build-standalone's own pip: left out, so the archive's distributions are exactly the
# pinned ones.
PIP = re.compile(r"python/(bin/pip(3(\.12)?)?|lib/python3\.12/site-packages/pip(-[^/]+\.dist-info)?/.*)")
# What a wheel's .data directory may hold: only files for site-packages.
DATA_SCHEMES = ("purelib", "platlib")
COMMANDS = ("vms", "chutes")
LAUNCHER = """#!/bin/sh
# {command}: the vms.chutes.ai client, run with this archive's own Python (python/), isolated (-I)
# from the environment's Python settings and the user's site-packages.
self=$0
while [ -h "$self" ]; do
  link=$(readlink "$self") || break
  case $link in
    /*) self=$link ;;
    *) self=$(dirname "$self")/$link ;;
  esac
done
root=$(cd "$(dirname "$self")/.." && pwd -P) || exit 1
exec "$root/python/bin/python3.12" -I -c 'import sys; sys.argv[0] = "{command}"; from chutes.cli import app; sys.exit(app())' "$@"
"""
# The Go toolchain: go.dev's Linux x86-64 archive of one release, and each target's GOOS/GOARCH.
GO_FILE = re.compile(r"go1\.\d+(?:\.\d+)?\.linux-amd64\.tar\.gz")
GO_DOWNLOADS = "https://go.dev/dl/"
GO_TARGETS = {"linux-x86_64": ("linux", "amd64"), "linux-aarch64": ("linux", "arm64"), "macos-arm64": ("darwin", "arm64")}
GO_PROXY = "https://proxy.golang.org"
TUNNEL = "vms-tunnel"
TUNNEL_SOURCES = ("go.mod", "go.sum", "main.go")
INSTALL_PIN = re.compile(r"^(VERSION|GLIBC_MIN|SHA256_[a-z0-9_]+)=([^\n]*)$", re.MULTILINE)
# python-build-standalone's Linux builds run on glibc 2.17 and later.
PYTHON_GLIBC = (2, 17)
LEGACY_MANYLINUX = {"manylinux1": (2, 5), "manylinux2010": (2, 12), "manylinux2014": (2, 17)}


def _load(name):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


recipe = _load("recipe")
builder = recipe.builder


def require(condition, problem):
    if not condition:
        raise SystemExit(f"standalone.py refused: {problem}")


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def archive_name(version, target):
    return f"{NAME}-{version}-{target}.tar.gz"


def wheel_tags(filename):
    """``(name, version, python tag, abi tag, platform tag)`` of a wheel's file name."""
    parts = filename.removesuffix(".whl").split("-")
    require(filename.endswith(".whl") and len(parts) in (5, 6), f"{filename} is not a wheel name")
    return parts[0], parts[1], parts[-3], parts[-2], parts[-1]


def pure(filename):
    return wheel_tags(filename)[4] == "any"


def fits(target, filename):
    """Whether a binary wheel runs on ``target`` with CPython 3.12."""
    _, _, python, abi, plat = wheel_tags(filename)
    runs = python == "cp312" and abi == "cp312" or abi == "abi3" and re.fullmatch(r"cp3\d+", python)
    return bool(runs) and any(TARGETS[target]["platform"].fullmatch(tag) for tag in plat.split("."))


def load_standalone(path=STANDALONE, release=None):
    """standalone.json, checked: the version names the SDK it ships, each target pins its Python
    and, other than Linux x86-64, one wheel for each binary wheel of the x86-64 set."""
    try:
        doc = json.loads(Path(path).read_text())
    except (OSError, ValueError) as error:
        raise SystemExit(f"standalone.py refused: {path} is unreadable: {error}") from None
    require(isinstance(doc, dict) and doc.get("schema") == SCHEMA, f"{path} is not {SCHEMA}")
    require(set(doc) == {"schema", "version", "source_date_epoch", "go", "targets"}, f"{path} has other keys")
    go = doc["go"]
    require(
        isinstance(go, dict) and set(go) == {"filename", "url", "sha256"}
        and isinstance(go["filename"], str) and GO_FILE.fullmatch(go["filename"]) is not None
        and go["url"] == GO_DOWNLOADS + go["filename"]
        and isinstance(go["sha256"], str) and re.fullmatch(r"[0-9a-f]{64}", go["sha256"]) is not None,
        "the Go toolchain is not go.dev's Linux x86-64 archive with its SHA-256",
    )
    release = builder.load_release() if release is None else release
    sdk_version = release["sdk"]["version"].replace("+", "-")
    version = doc["version"]
    require(
        isinstance(version, str)
        and re.fullmatch(r"[0-9A-Za-z.-]+", version) is not None
        and (version == sdk_version or version.startswith(sdk_version + ".")),
        f"the version {version!r} does not name the SDK {sdk_version}",
    )
    require(
        type(doc["source_date_epoch"]) is int and doc["source_date_epoch"] > 0,
        "source_date_epoch is not a positive integer",
    )
    targets = doc["targets"]
    require(
        isinstance(targets, dict) and targets and set(targets) <= set(TARGETS),
        f"the targets are not among {sorted(TARGETS)}",
    )
    binary = {
        wheel_tags(name)[0].lower(): wheel_tags(name)[1]
        for name in (*[entry["filename"] for entry in release["runtime_wheels"]], release["dcap_qvl"]["filename"])
        if not pure(name)
    }
    for target, entry in targets.items():
        keys = {"python"} if target == "linux-x86_64" else {"python", "platform_wheels"}
        require(isinstance(entry, dict) and set(entry) == keys, f"the target {target} is not {sorted(keys)}")
        python = entry["python"]
        require(
            isinstance(python, dict) and set(python) == {"filename", "url", "sha256"},
            f"the {target} Python is not a filename, url and sha256",
        )
        match = PYTHON_FILE.fullmatch(python["filename"])
        require(
            match is not None and match[3] == TARGETS[target]["triple"],
            f"the {target} Python is not python-build-standalone's 3.12 for {TARGETS[target]['triple']}",
        )
        require(
            python["url"] == f"{PYTHON_RELEASES}{match[2]}/{python['filename'].replace('+', '%2B')}",
            f"the {target} Python is not downloaded from its python-build-standalone release",
        )
        require(re.fullmatch(r"[0-9a-f]{64}", python["sha256"]) is not None, f"the {target} Python has no SHA-256")
        if target == "linux-x86_64":
            continue
        wheels = entry["platform_wheels"]
        require(isinstance(wheels, list) and wheels, f"the {target} platform wheels are not a list")
        for index, wheel in enumerate(wheels):
            builder.pypi_file(wheel, f"{target} platform wheel {index}")
            require(fits(target, wheel["filename"]), f"{wheel['filename']} is not a CPython 3.12 wheel for {target}")
        names = [wheel["filename"] for wheel in wheels]
        require(names == sorted(set(names)), f"the {target} platform wheels are not sorted and distinct")
        found = {wheel_tags(name)[0].lower(): wheel_tags(name)[1] for name in names}
        require(len(found) == len(names), f"two {target} platform wheels for one distribution")
        require(
            found == binary,
            f"the {target} platform wheels are not the x86-64 set's binary wheels at their versions: "
            f"missing {sorted(set(binary) - set(found))}, extra {sorted(set(found) - set(binary))}, "
            f"other versions {sorted(n for n in set(found) & set(binary) if found[n] != binary[n])}",
        )
    return doc


def read_bundle(path, release):
    """The program bundle: its SHA-256 and its four wheels, ``{filename: bytes}``, each matching
    SHA256SUMS, requirements.txt and release.json."""
    data = Path(path).read_bytes()
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    require("SHA256SUMS" in members and "requirements.txt" in members, f"{path} is not the program bundle")
    listed = {}
    for line in members["SHA256SUMS"].decode().splitlines():
        digest, name = line.split("  ", 1)
        listed[name] = digest
    require(
        set(listed) == set(members) - {"SHA256SUMS"}
        and all(sha256(members[name]) == digest for name, digest in listed.items()),
        f"{path} does not match its SHA256SUMS",
    )
    wanted = builder.inputs(release)
    wheels = {}
    for key in ("sdk", "attest", "dcap", "site"):
        filename, digest = wanted[key]
        require(
            filename in members and sha256(members[filename]) == digest,
            f"{path} does not hold {filename} with SHA-256 {digest}",
        )
        require(f"./{filename} --hash=sha256:{digest}" in members["requirements.txt"].decode(),
                f"{path}'s requirements.txt does not pin {filename}")
        wheels[filename] = members[filename]
    return sha256(data), wheels


def downloads(release, doc, target):
    """The PyPI wheels of ``target`` (each ``{filename, url, sha256}``): the runtime wheels, and
    for a target other than Linux x86-64 its dcap-qvl, with its platform wheels in place of the
    x86-64 binary ones."""
    if target == "linux-x86_64":
        return list(release["runtime_wheels"])
    swap = {wheel_tags(w["filename"])[0].lower(): w for w in doc["targets"][target]["platform_wheels"]}
    return [swap.get(wheel_tags(e["filename"])[0].lower(), e) for e in release["runtime_wheels"]] + [swap["dcap_qvl"]]


def glibc_min(release, doc):
    """The oldest glibc every Linux archive runs on, ``"2.N"``: its Python's floor or the newest
    glibc a binary wheel's manylinux tags need, whichever is later."""
    floor = PYTHON_GLIBC
    for target in doc["targets"]:
        if not target.startswith("linux-"):
            continue
        names = [entry["filename"] for entry in downloads(release, doc, target)]
        if target == "linux-x86_64":
            names.append(release["dcap_qvl"]["filename"])
        for name in names:
            if pure(name):
                continue
            needs = []
            for tag in wheel_tags(name)[4].split("."):
                match = re.fullmatch(r"manylinux_(\d+)_(\d+)_\w+", tag)
                needs.append((int(match[1]), int(match[2])) if match else LEGACY_MANYLINUX.get(tag.split("_")[0]))
            needs = [need for need in needs if need]
            require(needs, f"{name} names no manylinux glibc")
            floor = max(floor, min(needs))
    return f"{floor[0]}.{floor[1]}"


def wheel_set(release, doc, target, bundle_wheels, cache):
    """The wheels of ``target``, ``[(filename, bytes)]`` in name order: the bundle's four (the
    target's dcap-qvl in place of x86-64's) and the runtime wheels, with the target's platform
    wheels in place of the x86-64 binary ones."""
    pypi = Path(cache) / "pypi"
    wheels = [
        (filename, data)
        for filename, data in bundle_wheels.items()
        if target == "linux-x86_64" or filename != release["dcap_qvl"]["filename"]
    ]
    for entry in downloads(release, doc, target):
        path = recipe.fetch(entry["url"], entry["sha256"], pypi / entry["filename"])
        wheels.append((entry["filename"], path.read_bytes()))
    for filename, _ in wheels:
        require(pure(filename) or fits(target, filename), f"{filename} does not run on {target}")
    return sorted(wheels)


def record_hash(data):
    return "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()


def safe_path(name, where):
    require(
        name
        and not name.startswith("/")
        and "\\" not in name
        and all(part not in ("", ".", "..") for part in name.split("/")),
        f"{where} has the path {name!r}",
    )
    return name


def unpack_wheel(filename, data):
    """A wheel's files as installed in site-packages, ``{path: (bytes, mode)}``: every file
    checked against the wheel's RECORD, a ``.data`` directory's purelib and platlib moved to
    site-packages (and RECORD naming them there), anything else in ``.data`` refused."""
    name, version = builder.wheel_metadata(filename, data)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        infos = [info for info in archive.infolist() if not info.filename.endswith("/")]
        files = {info.filename: (archive.read(info), info.external_attr >> 16) for info in infos}
    require(len(files) == len(infos), f"{filename} names a file twice")
    infos_dirs = {path.split("/")[0] for path in files if path.split("/")[0].endswith(".dist-info")}
    require(len(infos_dirs) == 1, f"{filename} has no single .dist-info directory")
    dist_info = infos_dirs.pop()
    record_name = f"{dist_info}/RECORD"
    require(record_name in files, f"{filename} has no RECORD")
    rows = list(csv.reader(io.StringIO(files[record_name][0].decode())))
    recorded = {}
    for row in rows:
        require(len(row) == 3, f"{filename}'s RECORD has a malformed row")
        recorded[row[0]] = row
    signatures = {f"{dist_info}/RECORD.jws", f"{dist_info}/RECORD.p7s"}
    for path, (content, _) in files.items():
        safe_path(path, filename)
        if path == record_name or path in signatures:
            continue
        row = recorded.get(path)
        require(
            row is not None and row[1] == record_hash(content) and row[2] == str(len(content)),
            f"{filename}: {path} does not match its RECORD",
        )
    require(
        all(path in files for path, row in recorded.items() if row[1]),
        f"{filename}'s RECORD names a file the wheel lacks",
    )
    data_dir = dist_info.removesuffix(".dist-info") + ".data/"

    def installed(path):
        if not path.startswith(data_dir):
            return path
        scheme, _, rest = path[len(data_dir):].partition("/")
        require(scheme in DATA_SCHEMES and rest, f"{filename} installs {path} outside site-packages")
        return rest

    out = {}
    for path, (content, mode) in files.items():
        target = installed(path)
        require(target not in out, f"{filename} installs {target} twice")
        out[target] = (content, 0o755 if mode & 0o111 else 0o644)
    if any(path.startswith(data_dir) for path in files):
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        for row in rows:
            writer.writerow([installed(row[0]), row[1], row[2]])
        out[record_name] = (buffer.getvalue().encode(), 0o644)
    return name, version, out


def python_members(data, filename):
    """python-build-standalone's install, ``{path: (kind, bytes or link, mode)}`` under python/,
    without its pip. Files and symbolic links only, each link to a path inside python/."""
    out = {}
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        for member in archive.getmembers():
            name = member.name.rstrip("/")
            safe_path(name, filename)
            require(name == "python" or name.startswith("python/"), f"{filename} has {name} outside python/")
            if member.isdir():
                continue
            if PIP.fullmatch(name):
                continue
            require(name not in out, f"{filename} has {name} twice")
            if member.issym():
                link = member.linkname
                resolved = posixpath.normpath(posixpath.join(posixpath.dirname(name), link))
                require(
                    not link.startswith("/") and resolved.startswith("python/"),
                    f"{filename}: {name} links outside python/",
                )
                out[name] = ("symlink", link, 0o777)
            else:
                require(member.isfile(), f"{filename}: {name} is not a file or a link")
                content = archive.extractfile(member).read()
                out[name] = ("file", content, 0o755 if member.mode & 0o111 else 0o644)
    leftover = sorted(n for n in out if n.startswith(SITE_PACKAGES))
    require(leftover == [SITE_PACKAGES + "README.txt"], f"{filename}'s site-packages holds {leftover}")
    return out


def packaging_module(release, cache):
    """The pinned ``packaging`` (a runtime wheel), imported from its wheel."""
    entry = next(e for e in release["runtime_wheels"] if e["filename"].startswith("packaging-"))
    path = recipe.fetch(entry["url"], entry["sha256"], Path(cache) / "pypi" / entry["filename"])
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))
    import packaging.markers
    import packaging.requirements
    import packaging.utils

    return packaging


def check_requirements(packaging, distributions, target, python_version):
    """What ``pip check`` checks, for ``target``'s environment: every requirement of every
    distribution (and of every extra another one asks for) whose marker holds there is installed
    at a version its specifier allows. ``distributions`` is ``{name: (version, METADATA text)}``."""
    canonical = packaging.utils.canonicalize_name
    installed = {canonical(name): (version, text) for name, (version, text) in distributions.items()}
    env = {
        "python_version": "3.12",
        "python_full_version": python_version,
        "implementation_name": "cpython",
        "implementation_version": python_version,
        "platform_python_implementation": "CPython",
        "os_name": "posix",
        "platform_release": "",
        "platform_version": "",
        **TARGETS[target]["markers"],
    }
    pending, seen, problems = [(name, "") for name in installed], set(), []
    while pending:
        name, extra = pending.pop()
        if (name, extra) in seen:
            continue
        seen.add((name, extra))
        message = HeaderParser().parsestr(installed[name][1])
        for line in message.get_all("Requires-Dist") or []:
            requirement = packaging.requirements.Requirement(line)
            if requirement.marker is not None and not requirement.marker.evaluate({**env, "extra": extra}):
                continue
            wanted = canonical(requirement.name)
            if wanted not in installed:
                problems.append(f"{name}{'[' + extra + ']' if extra else ''} requires {line}, not installed")
                continue
            if not requirement.specifier.contains(installed[wanted][0], prereleases=True):
                problems.append(f"{name} requires {line}, {wanted} {installed[wanted][0]} is installed")
            pending.extend((wanted, canonical(e)) for e in requirement.extras)
    require(not problems, f"the {target} distributions do not satisfy their requirements: {problems}")


def readme(doc, target, python_version, python_tag):
    return f"""# {NAME} {doc["version"]} ({target})

The vms.chutes.ai client with its own Python: the `vms` command, also
installed as `chutes`. https://vms.chutes.ai/install.sh installs this archive
after checking its SHA-256; or unpack it anywhere and run `bin/vms`.

| Path | Contents |
|---|---|
| `bin/vms`, `bin/chutes` | The client's command, run with `python/` and `-I` (no Python settings or user site-packages from the environment) |
| `bin/vms-tunnel` | The client's WireGuard tunnel in user space (no root), built from the SDK's `tunnel/` with Go |
| `python/` | CPython {python_version} (python-build-standalone {python_tag}) with the client's packages in its site-packages |
| `BUILD.json` | The Python build, the program bundle and every package with the SHA-256 of its wheel |

The client keeps its trust files, keys and sign-in in `~/.chutes`, outside this
directory. https://github.com/chutesai/chutes-vm-client rebuilds this archive
byte for byte.
"""


def tar_gz(entries, epoch):
    """A gzip-compressed POSIX (pax) tar of ``entries`` (path to (kind, bytes or link, mode)) and
    every directory above them: name order, owner 0, the given modes, time ``epoch``; gzip with no
    name and time 0."""
    directories = set()
    for path in entries:
        parts = path.split("/")
        directories.update("/".join(parts[:i]) for i in range(1, len(parts)))
    require(not directories & set(entries), "a path is both a file and a directory")
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as archive:
        for path in sorted(set(entries) | directories):
            info = tarfile.TarInfo(path)
            info.mtime, info.uid, info.gid, info.uname, info.gname = epoch, 0, 0, "", ""
            if path in directories:
                info.type, info.mode = tarfile.DIRTYPE, 0o755
                archive.addfile(info)
                continue
            kind, content, mode = entries[path]
            info.mode = mode
            if kind == "symlink":
                info.type, info.linkname = tarfile.SYMTYPE, content
                archive.addfile(info)
            else:
                info.size = len(content)
                archive.addfile(info, io.BytesIO(content))
    compressed = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=compressed, compresslevel=9, mtime=0) as stream:
        stream.write(raw.getvalue())
    return compressed.getvalue()


def go_env(work, cache, target):
    """The environment of ``go build`` for ``target``: nothing inherited, the pinned toolchain,
    modules only from the Go module proxy and checked against go.sum and the checksum database,
    no cgo, no Go environment file, no telemetry and no other toolchain."""
    goos, goarch = GO_TARGETS[target]
    return {
        "PATH": f"{work / 'go' / 'go' / 'bin'}:/usr/bin:/bin",
        "HOME": str(work / "home"),
        "TMPDIR": str(work / "tmp"),
        "LANG": "C.UTF-8",
        "GOPATH": str(work / "gopath"),
        "GOMODCACHE": str(Path(cache) / "go-mod"),
        "GOCACHE": str(work / "gocache"),
        "GOENV": "off",
        "GOTELEMETRY": "off",
        "GOTOOLCHAIN": "local",
        "GOFLAGS": "-mod=readonly -modcacherw",
        "GOPROXY": GO_PROXY,
        "GOSUMDB": "sum.golang.org",
        "CGO_ENABLED": "0",
        "GOOS": goos,
        "GOARCH": goarch,
    }


def build_tunnels(release, doc, targets, cache, work):
    """``bin/vms-tunnel`` of each target, ``{target: bytes}``: the SDK commit release.json pins
    (its ``tunnel/``), built with the pinned Go toolchain."""
    work = Path(work)
    for name in ("home", "tmp", "gopath", "gocache"):
        (work / name).mkdir(parents=True, exist_ok=True)
    go = doc["go"]
    toolchain = recipe.fetch(go["url"], go["sha256"], Path(cache) / "go" / go["filename"])
    recipe.extract(toolchain.read_bytes(), work / "go", prefix="go/")
    source = work / "src-sdk"
    recipe.source_tree(release, "sdk", source)
    tunnel = source / "tunnel"
    for name in TUNNEL_SOURCES:
        require((tunnel / name).is_file(), f"the SDK commit {release['sdk']['commit']} has no tunnel/{name}")
    built = {}
    for target in targets:
        out = work / "tunnel" / target / TUNNEL
        command = ["go", "build", "-trimpath", "-buildvcs=false", "-ldflags=-s -w -buildid=", "-o", str(out), "."]
        print("+", " ".join(command), f"({target})", flush=True)
        subprocess.run(
            [str(work / "go" / "go" / "bin" / "go"), *command[1:]], cwd=tunnel, env=go_env(work, cache, target),
            check=True,
        )
        built[target] = out.read_bytes()
        print(f"{sha256(built[target])}  {TUNNEL} ({target})", flush=True)
    return built


def build_target(release, doc, target, bundle_sha256, bundle_wheels, cache, tunnel=None):
    """One target's archive, ``(filename, bytes)``; ``tunnel`` is its ``bin/vms-tunnel``."""
    require(tunnel is not None, f"the {target} archive has no {TUNNEL}")
    python = doc["targets"][target]["python"]
    match = PYTHON_FILE.fullmatch(python["filename"])
    python_data = recipe.fetch(python["url"], python["sha256"], Path(cache) / "python" / python["filename"]).read_bytes()
    entries = python_members(python_data, python["filename"])
    distributions, packages = {}, []
    for filename, data in wheel_set(release, doc, target, bundle_wheels, cache):
        name, version, files = unpack_wheel(filename, data)
        require(builder.normalized(name) not in {builder.normalized(n) for n in distributions}, f"two wheels for {name}")
        metadata = next(content for path, (content, _) in files.items() if path.count("/") == 1 and path.endswith(".dist-info/METADATA"))
        distributions[name] = (version, metadata.decode())
        packages.append({"name": name, "version": version, "wheel": filename, "sha256": sha256(data)})
        for path, (content, mode) in files.items():
            full = SITE_PACKAGES + path
            require(full not in entries, f"{filename} installs {path}, which another wheel or Python installs")
            entries[full] = ("file", content, mode)
    check_requirements(packaging_module(release, cache), distributions, target, match[1])
    for name in ("chutes", "chutes-attest", "dcap-qvl", builder.SITE_WHEEL["name"]):
        require(name in distributions, f"the {target} archive lacks {name}")
    require(distributions["chutes"][0] == release["sdk"]["version"], "the SDK is not release.json's version")
    for command in COMMANDS:
        entries[f"bin/{command}"] = ("file", LAUNCHER.format(command=command).encode(), 0o755)
    entries[f"bin/{TUNNEL}"] = ("file", tunnel, 0o755)
    info = {
        "schema": BUILD_SCHEMA,
        "name": NAME,
        "version": doc["version"],
        "target": target,
        "commands": list(COMMANDS),
        "python": {"version": match[1], "build": match[2], "filename": python["filename"], "sha256": python["sha256"]},
        **({"glibc_min": glibc_min(release, {**doc, "targets": {target: doc["targets"][target]}})} if target.startswith("linux-") else {}),
        "program_bundle": {"filename": builder.FILENAME, "sha256": bundle_sha256},
        "sdk": {"version": release["sdk"]["version"], "commit": release["sdk"]["commit"]},
        "chutes_attest": {"version": release["chutes_attest"]["version"], "commit": release["chutes_attest"]["commit"]},
        "tunnel": {"path": f"bin/{TUNNEL}", "sha256": sha256(tunnel), "source": "chutes-vm-sdk tunnel/",
                   "go": doc["go"]["filename"], "go_sha256": doc["go"]["sha256"]},
        "packages": sorted(packages, key=lambda p: builder.normalized(p["name"])),
    }
    entries["BUILD.json"] = ("file", (json.dumps(info, indent=2) + "\n").encode(), 0o644)
    entries["README.md"] = ("file", readme(doc, target, match[1], match[2]).encode(), 0o644)
    top = archive_name(doc["version"], target).removesuffix(".tar.gz")
    return archive_name(doc["version"], target), tar_gz(
        {f"{top}/{path}": value for path, value in entries.items()}, doc["source_date_epoch"]
    )


def host_target():
    machine = platform.machine().lower()
    machine = {"amd64": "x86_64", "arm64": "arm64" if sys.platform == "darwin" else "aarch64"}.get(machine, machine)
    for name, target in TARGETS.items():
        if target["host"] == (sys.platform, machine):
            return name
    return None


def run(command, env):
    return subprocess.run([str(part) for part in command], env=env, capture_output=True, text=True, check=False)


def check_archive(path, work):
    """Unpack the archive at ``path`` (for this host's platform) into the new directory ``work``
    and run it: both commands answer, the distributions are BUILD.json's, and the SDK uses
    vms.chutes.ai with no development flag and the capabilities release.json names."""
    path, work = Path(path).resolve(), Path(work).resolve()
    require(not work.exists(), f"{work} exists; the check needs a new directory")
    (work / "home").mkdir(parents=True)
    with tarfile.open(path) as archive:
        tops = {member.name.split("/")[0] for member in archive.getmembers()}
        require(len(tops) == 1, f"{path} has more than one top directory")
        archive.extractall(work, filter="data")
    root = work / tops.pop()
    info = json.loads((root / "BUILD.json").read_text())
    require(info.get("schema") == BUILD_SCHEMA, f"{path} has no {BUILD_SCHEMA} BUILD.json")
    require(info["target"] == host_target(), f"{path} is for {info['target']}, this host is {host_target()}")
    env = {"PATH": "/usr/bin:/bin", "HOME": str(work / "home"), "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}
    for command in COMMANDS:
        answer = run([root / "bin" / command, "--help"], env)
        require(answer.returncode == 0 and f"Usage: {command} " in answer.stdout,
                f"bin/{command} --help failed: {answer.returncode} {answer.stdout[-400:]} {answer.stderr[-400:]}")
    answer = run([root / "bin" / TUNNEL, "version"], env)
    require(answer.returncode == 0 and answer.stdout.startswith(f"{TUNNEL} 1 ("),
            f"bin/{TUNNEL} version failed: {answer.returncode} {answer.stdout[-400:]} {answer.stderr[-400:]}")
    python = root / "python" / "bin" / "python3.12"

    def facts(code):
        answer = run([python, "-I", "-c", code], env)
        require(answer.returncode == 0, f"the archive's Python failed: {answer.stderr[-800:]}")
        return json.loads(answer.stdout)

    found = facts(
        "import importlib.metadata as m, json; "
        "print(json.dumps(sorted((d.metadata['Name'], d.version) for d in m.distributions())))"
    )
    expected = sorted((p["name"], p["version"]) for p in info["packages"])
    require(sorted(map(tuple, found)) == expected, f"the archive's distributions differ from BUILD.json: {found}")
    profiles = facts(
        "import importlib.metadata as m, json; print(json.dumps(sorted("
        f"e.name for e in m.entry_points(group={builder.SITE_PROFILE_GROUP!r}))))"
    )
    require(profiles == [builder.PROFILE], f"the archive's default profiles are {profiles}")
    release = builder.load_release()
    builder.check_profile(release["sdk"]["capabilities"], facts(builder.PROFILE_FACTS))
    imports = facts(
        "import json, chutes.cli, chutes_attest, dcap_qvl, cryptography.hazmat.bindings._rust, "
        "pydantic_core, orjson, aiohttp, ssl; print(json.dumps(ssl.OPENSSL_VERSION))"
    )
    print(f"checked {path.name}: both commands, {TUNNEL}, {len(found)} distributions, the vms profile ({imports})")


def build(arguments):
    release = builder.load_release(arguments.release)
    doc = load_standalone(arguments.standalone, release)
    require(sys.implementation.name == "cpython" and sys.version_info[:2] == (3, 12), "run with CPython 3.12")
    out, cache, work = (Path(p).resolve() for p in (arguments.out, arguments.cache, arguments.work))
    require(not work.exists(), f"{work} exists; the build needs a new directory")
    targets = arguments.target or sorted(doc["targets"])
    require(set(targets) <= set(doc["targets"]), f"standalone.json has no target {sorted(set(targets) - set(doc['targets']))}")
    bundle_sha256, bundle_wheels = read_bundle(arguments.bundle, release)
    tunnels = build_tunnels(release, doc, targets, cache, work / "go-build")
    out.mkdir(parents=True, exist_ok=True)
    written = []
    for target in targets:
        filename, data = build_target(release, doc, target, bundle_sha256, bundle_wheels, cache, tunnels[target])
        (out / filename).write_bytes(data)
        written.append(out / filename)
        print(f"{sha256(data)}  {filename} ({len(data)} bytes)", flush=True)
    native = [path for path, target in zip(written, targets) if target == host_target()]
    for path in native:
        check_archive(path, work / "check")
    if not native:
        print(f"no archive for this host ({host_target()}) to run", flush=True)


def sums(arguments):
    directory = Path(arguments.directory)
    names = sorted(p.name for p in directory.iterdir() if p.is_file() and p.name != "SHA256SUMS")
    text = "".join(f"{sha256((directory / name).read_bytes())}  {name}\n" for name in names)
    (directory / "SHA256SUMS").write_text(text)
    print(text, end="")


def pins(arguments):
    """install.sh's VERSION and SHA256_<target> lines against standalone.json and the archives."""
    doc = load_standalone(arguments.standalone)
    path, directory = Path(arguments.install_sh), Path(arguments.directory)
    text = path.read_text()
    current = dict(INSTALL_PIN.findall(text))
    wanted = {"VERSION": doc["version"], "GLIBC_MIN": glibc_min(builder.load_release(), doc)}
    for target in TARGETS:
        archive = directory / archive_name(doc["version"], target)
        key = "SHA256_" + target.replace("-", "_")
        wanted[key] = sha256(archive.read_bytes()) if target in doc["targets"] else ""
        require(target not in doc["targets"] or archive.is_file(), f"{archive} is missing")
    require(set(current) == set(wanted), f"{path} pins {sorted(current)}, not {sorted(wanted)}")
    if arguments.write:
        text = INSTALL_PIN.sub(lambda m: f"{m[1]}={wanted[m[1]]}", text)
        path.write_text(text)
        print(f"wrote {path}: " + ", ".join(f"{k}={v}" for k, v in wanted.items()))
        return 0
    differ = [key for key in wanted if current[key] != wanted[key]]
    for key in differ:
        print(f"{path}: {key}={current[key]!r}, the archives give {wanted[key]!r}")
    if differ:
        return 1
    print(f"{path} pins these archives: " + ", ".join(f"{k}={v}" for k, v in wanted.items()))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("build")
    one.add_argument("--bundle", required=True, type=Path)
    one.add_argument("--out", required=True)
    one.add_argument("--cache", default=str(HERE / "cache"))
    one.add_argument("--work", default=str(HERE / "work" / "standalone"))
    one.add_argument("--target", action="append", choices=sorted(TARGETS))
    one.add_argument("--release", default=builder.RELEASE, type=Path)
    one.add_argument("--standalone", default=STANDALONE, type=Path)
    check = commands.add_parser("check")
    check.add_argument("--archive", required=True)
    check.add_argument("--work", required=True)
    total = commands.add_parser("sums")
    total.add_argument("directory")
    pin = commands.add_parser("pins")
    pin.add_argument("--install-sh", required=True)
    pin.add_argument("--standalone", default=STANDALONE, type=Path)
    pin.add_argument("directory")
    mode = pin.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--write", action="store_true")
    arguments = parser.parse_args(argv)
    if arguments.command == "build":
        build(arguments)
    elif arguments.command == "check":
        check_archive(arguments.archive, arguments.work)
    elif arguments.command == "sums":
        sums(arguments)
    else:
        return pins(arguments)
    return 0


if __name__ == "__main__":
    sys.exit(main())
