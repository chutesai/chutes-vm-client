"""Rebuild the vms.chutes.ai program client bundle from its public sources.

    python3.12 recipe.py bundle --work DIR --out DIR [--cache DIR]
    python3.12 recipe.py compare ZIP ZIP

``bundle`` fetches the inputs release.json pins from PyPI (the runtime wheels,
dcap-qvl and the two build tools) and checks each one's SHA-256. The SDK and
chutes-attest sources are the git submodules ``external/chutes-vm-sdk`` and
``external/chutes-attest``: this checkout's HEAD must record each at the commit
release.json pins, and the submodule must hold that commit (``git submodule
update --init``). Each source tree is ``git archive`` of that commit. It then
builds, in the new directory ``--work``:

1. the SDK wheel, with the SDK's own scripts/build_wheel.py in a virtual
   environment holding only the pinned setuptools;
2. the chutes-attest wheel, with the pinned poetry-core and SOURCE_DATE_EPOCH
   from release.json, which must be the commit's time (the date of every file
   ``git archive`` writes);
3. the program environment: a CPython 3.12 virtual environment with the
   bundle's four wheels installed offline from the pinned wheels, then
   ``pip check``;
4. the bundle and its descriptor in ``--out`` (build_bundle.py).

Both wheels must match their pinned SHA-256. Downloads come only from the URLs
in release.json; pip never reads an index. The cache keeps verified downloads;
a cached file is checked again before each use.

``compare`` prints the SHA-256 and size of two bundles and, when they differ,
the members that differ; it exits 1 then.
"""

import argparse
import hashlib
import importlib.util
import io
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
USER_AGENT = "chutes-vm-client-recipe"
# git runs without the user's and the system's configuration, and with autocrlf off and git's
# default archive umask whatever the repository sets, so no setting changes the files
# `git archive` writes.
GIT = ("git", "-c", "core.autocrlf=false", "-c", "tar.umask=0002")
GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
# The submodule of each source release.json pins, by its release.json key.
SUBMODULES = {"sdk": "external/chutes-vm-sdk", "chutes_attest": "external/chutes-attest"}


def _builder():
    spec = importlib.util.spec_from_file_location("build_bundle", HERE / "build_bundle.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


builder = _builder()


def require(condition, problem):
    if not condition:
        raise SystemExit(f"recipe.py refused: {problem}")


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def fetch(url, digest, path):
    """``path``, holding ``url``'s bytes with SHA-256 ``digest``: a cached file
    that matches is kept, anything else is downloaded again and checked."""
    path = Path(path)
    if path.is_file() and sha256_file(path) == digest:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".part")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=60) as response, open(partial, "wb") as out:
        shutil.copyfileobj(response, out)
    found = sha256_file(partial)
    if found != digest:
        partial.unlink()
        require(False, f"{url} has SHA-256 {found}, not the pinned {digest}")
    partial.replace(path)
    return path


def clean_env(work, **extra):
    """The environment of every Python build step: no inherited variables, its
    own home and temporary directory, pip without configuration or index."""
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": str(work / "home"),
        "TMPDIR": str(work / "tmp"),
        "LANG": "C.UTF-8",
        "PIP_CONFIG_FILE": os.devnull,
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "PIP_NO_INDEX": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        **extra,
    }


def run(command, work, cwd=None, **extra):
    print("+", " ".join(str(part) for part in command), flush=True)
    subprocess.run(
        [str(part) for part in command], cwd=cwd, env=clean_env(work, **extra), check=True
    )


def git(*arguments, capture=True):
    result = subprocess.run(
        [*GIT, *arguments],
        check=True,
        env=os.environ | GIT_ENV,
        stdout=subprocess.PIPE if capture else None,
    )
    return result.stdout


def extract(data, target, prefix=""):
    """Extract a tar archive's members under ``prefix`` into ``target`` (the
    ``data`` filter: no links out of it, no special files)."""
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        members = archive.getmembers()
        require(
            all(m.name == prefix.rstrip("/") or m.name.startswith(prefix) for m in members),
            f"an archive member is outside {prefix!r}",
        )
        archive.extractall(target, members=members, filter="data")


def try_git(*arguments):
    """git's output, or None when it fails (no repository, no such object)."""
    result = subprocess.run(
        [*GIT, *arguments],
        env=os.environ | GIT_ENV,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    return result.stdout if result.returncode == 0 else None


def gitlink(root, path):
    """The commit the HEAD of the checkout ``root`` records for its submodule at ``path``."""
    listing = try_git("-C", str(root), "ls-tree", "-z", "HEAD", "--", path)
    require(listing is not None, f"{root} is not a git checkout with a commit")
    entries = [entry for entry in listing.split(b"\0") if entry]
    require(len(entries) == 1, f"this checkout's HEAD has no submodule {path}")
    meta, name = entries[0].split(b"\t", 1)
    mode, kind, commit = meta.decode().split(" ")
    require(
        name.decode() == path and mode == "160000" and kind == "commit",
        f"{path} is not a submodule in this checkout's HEAD",
    )
    return commit


def source_tree(release, key, target, root=HERE):
    """Extract the files of the commit release.json pins for ``key`` (``sdk`` or
    ``chutes_attest``) from its submodule into the new directory ``target``, and
    return the archive's members. The checkout's HEAD must record the submodule
    at that commit, the submodule must hold it, and the archive git writes must
    name it (its pax comment)."""
    commit = release[key]["commit"]
    path = SUBMODULES[key]
    recorded = gitlink(root, path)
    require(
        recorded == commit,
        f"this checkout's HEAD records {path} at {recorded}, release.json pins {commit}",
    )
    submodule = Path(root) / path
    top = try_git("-C", str(submodule), "rev-parse", "--show-toplevel")
    require(
        top is not None and Path(top.decode().strip()).resolve() == submodule.resolve(),
        f"{path} is not initialised: run git submodule update --init",
    )
    require(
        try_git("-C", str(submodule), "cat-file", "-e", commit + "^{commit}") is not None,
        f"{path} does not hold {commit}: run git submodule update --init",
    )
    data = git("-C", str(submodule), "archive", "--format=tar", commit)
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        members = archive.getmembers()
        require(
            archive.pax_headers.get("comment") == commit,
            f"the archive of {path} does not name {commit}",
        )
    target.mkdir()
    extract(data, target)
    return members


def attest_source(release, work, root=HERE):
    """The chutes-attest source tree: its submodule's pinned commit, whose files
    git dates with the commit time, which must be the pinned SOURCE_DATE_EPOCH."""
    target = work / "src" / "chutes-attest"
    members = source_tree(release, "chutes_attest", target, root)
    require(
        {member.mtime for member in members} == {release["chutes_attest"]["source_date_epoch"]},
        "the chutes-attest commit is not dated the pinned SOURCE_DATE_EPOCH",
    )
    return target


def check_wheel(directory, part):
    """The one wheel a build wrote, with its pinned name and SHA-256."""
    found = sorted(path.name for path in directory.glob("*.whl"))
    require(found == [part["wheel"]], f"{directory} holds {found}, not {part['wheel']}")
    digest = sha256_file(directory / part["wheel"])
    require(
        digest == part["sha256"],
        f"the built {part['wheel']} has SHA-256 {digest}, not the pinned {part['sha256']}",
    )
    print(f"{digest}  {part['wheel']}", flush=True)


def build(arguments):
    release = builder.load_release(arguments.release)
    require(
        sys.implementation.name == "cpython"
        and sys.version_info[:2] == (3, 12)
        and sys.platform == "linux"
        and platform.machine() == "x86_64",
        "run the recipe with CPython 3.12 on Linux x86-64",
    )
    cache, work, out = (Path(p).resolve() for p in (arguments.cache, arguments.work, arguments.out))
    require(not work.exists(), f"{work} exists; the build needs a new directory")
    for name in ("home", "tmp", "src", "wheels", "runtime-wheels"):
        (work / name).mkdir(parents=True)
    sdk, attest, dcap = release["sdk"], release["chutes_attest"], release["dcap_qvl"]

    # The pinned downloads.
    pypi = cache / "pypi"
    for entry in (*release["runtime_wheels"], dcap, sdk["build_tool"], attest["build_tool"]):
        fetch(entry["url"], entry["sha256"], pypi / entry["filename"])

    # The SDK and chutes-attest sources: the pinned commits of their submodules.
    sdk_tree = work / "src" / "sdk"
    source_tree(release, "sdk", sdk_tree)
    attest_tree = attest_source(release, work)
    for entry in release["runtime_wheels"]:
        shutil.copyfile(pypi / entry["filename"], work / "runtime-wheels" / entry["filename"])

    # The SDK and chutes-attest wheels, each in its own build environment.
    for name, part in (("sdk", sdk), ("attest", attest)):
        venv = work / f"build-{name}"
        run([sys.executable, "-m", "venv", venv], work)
        run(
            [venv / "bin/python", "-m", "pip", "install", "--quiet", "--no-deps",
             pypi / part["build_tool"]["filename"]],
            work,
        )
    (work / "wheels" / "attest").mkdir()
    run(
        [work / "build-attest/bin/python", "-I", "-c",
         "import sys; from poetry.core.masonry.api import build_wheel; build_wheel(sys.argv[1])",
         work / "wheels/attest"],
        work,
        cwd=attest_tree,
        SOURCE_DATE_EPOCH=str(attest["source_date_epoch"]),
    )
    check_wheel(work / "wheels/attest", attest)
    # scripts/build_wheel.py creates its own output directory.
    run(
        [work / "build-sdk/bin/python", "-I", "scripts/build_wheel.py", "--output",
         work / "wheels/sdk"],
        work,
        cwd=sdk_tree,
    )
    check_wheel(work / "wheels/sdk", sdk)

    # The program environment: the bundle's wheels, installed offline.
    run(
        [sys.executable, "-I", HERE / "build_bundle.py", "--write-site-wheel", work / "site-wheel"],
        work,
    )
    env = work / "programenv"
    run([sys.executable, "-m", "venv", env], work)
    run(
        [env / "bin/python", "-m", "pip", "install", "--quiet", "--no-index", "--find-links",
         work / "runtime-wheels", work / "wheels/sdk" / sdk["wheel"],
         work / "wheels/attest" / attest["wheel"], pypi / dcap["filename"],
         *sorted((work / "site-wheel").iterdir())],
        work,
    )
    run([env / "bin/python", "-m", "pip", "check"], work)

    run(
        [sys.executable, "-I", HERE / "build_bundle.py", "--release", arguments.release,
         "--sdk-wheel", work / "wheels/sdk" / sdk["wheel"], "--sdk-source", sdk_tree,
         "--attest-wheel", work / "wheels/attest" / attest["wheel"],
         "--attest-source", attest_tree, "--dcap-wheel", pypi / dcap["filename"],
         "--runtime-wheels", work / "runtime-wheels", "--runtime-python", env / "bin/python",
         "--out-dir", out],
        work,
    )
    bundle = out / builder.FILENAME
    print(f"{sha256_file(bundle)}  {bundle} ({bundle.stat().st_size} bytes)")


def members(path):
    with zipfile.ZipFile(path) as archive:
        return {name: hashlib.sha256(archive.read(name)).hexdigest() for name in archive.namelist()}


ZIP_FIELDS = (
    "date_time", "compress_type", "compress_size", "external_attr", "internal_attr",
    "create_system", "create_version", "extract_version", "flag_bits", "extra", "comment",
)


def zip_entries(path):
    """The member names in archive order, each member's zip fields, and the archive comment."""
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
        fields = {info.filename: {f: getattr(info, f) for f in ZIP_FIELDS} for info in infos}
        return [info.filename for info in infos], fields, archive.comment


def metadata_differences(first, second):
    """How two archives whose members have the same contents differ."""
    (order_a, fields_a, comment_a), (order_b, fields_b, comment_b) = (
        zip_entries(first), zip_entries(second)
    )
    lines = ["member order differs"] if order_a != order_b else []
    for name in sorted(fields_a):
        changed = [f for f in ZIP_FIELDS if fields_a[name][f] != fields_b[name][f]]
        if changed:
            lines.append(f"metadata differs: {name} ({', '.join(changed)})")
    if comment_a != comment_b:
        lines.append("archive comment differs")
    return lines or ["the archives differ outside their members' contents and zip fields"]


def compare(arguments):
    digests = []
    for path in (arguments.first, arguments.second):
        digests.append(sha256_file(path))
        print(f"{digests[-1]}  {path} ({Path(path).stat().st_size} bytes)")
    if digests[0] == digests[1]:
        print("equal")
        return 0
    try:
        first, second = members(arguments.first), members(arguments.second)
    except zipfile.BadZipFile as error:
        print(f"different: {error}")
        return 1
    differing = [
        name for name in sorted(set(first) | set(second)) if first.get(name) != second.get(name)
    ]
    for name in differing:
        print(f"differs: {name}")
    if not differing:
        for line in metadata_differences(arguments.first, arguments.second):
            print(line)
    print("different")
    return 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    bundle = commands.add_parser("bundle")
    bundle.add_argument("--work", required=True)
    bundle.add_argument("--out", required=True)
    bundle.add_argument("--cache", default=str(HERE / "cache"))
    bundle.add_argument("--release", default=builder.RELEASE, type=Path)
    pair = commands.add_parser("compare")
    pair.add_argument("first", type=Path)
    pair.add_argument("second", type=Path)
    arguments = parser.parse_args(argv)
    if arguments.command == "bundle":
        build(arguments)
        return 0
    return compare(arguments)


if __name__ == "__main__":
    sys.exit(main())
