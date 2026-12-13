"""standalone.py and install.sh: standalone.json, the platform wheels, unpacking a wheel and
python-build-standalone's install, the archive's determinism, the requirement check, the
launcher, install.sh's pins and what install.sh does. No network: archives are made here."""

import base64
import copy
import csv
import hashlib
import importlib.util
import io
import json
import os
import re
import stat
import subprocess
import tarfile
import zipfile
from pathlib import Path
from types import SimpleNamespace

import packaging.markers
import packaging.requirements
import packaging.utils
import pytest

ROOT = Path(__file__).resolve().parents[1]
EPOCH = 1797120000


def load():
    spec = importlib.util.spec_from_file_location("standalone", ROOT / "standalone.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def record_hash(data):
    return "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()


def wheel(name, version, files, data_files=None, tag="py3-none-any", record_override=None):
    """A wheel's bytes with METADATA, WHEEL, RECORD and ``files`` (and ``.data`` files)."""
    dist = f"{name}-{version}"
    members = dict(files)
    for path, content in (data_files or {}).items():
        members[f"{dist}.data/{path}"] = content
    members[f"{dist}.dist-info/METADATA"] = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n".encode()
    members[f"{dist}.dist-info/WHEEL"] = f"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: {tag}\n".encode()
    rows = [f"{path},{record_hash(content)},{len(content)}" for path, content in members.items()]
    rows.append(f"{dist}.dist-info/RECORD,,")
    members[f"{dist}.dist-info/RECORD"] = (record_override or "\n".join(rows) + "\n").encode()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for path, content in members.items():
            info = zipfile.ZipInfo(path)
            info.external_attr = (0o100755 if path.endswith(".so") else 0o100644) << 16
            archive.writestr(info, content)
    return f"{dist}-{tag}.whl", buffer.getvalue()


def python_tar(extra=None):
    """A small stand-in for python-build-standalone's install_only tar."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        def add(name, data=b"", mode=0o644, link=None):
            info = tarfile.TarInfo(name)
            info.mode = mode
            if link is not None:
                info.type, info.linkname = tarfile.SYMTYPE, link
                archive.addfile(info)
            else:
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
        add("python/bin/python3.12", b"\x7fELF", 0o775)
        add("python/bin/python3", link="python3.12")
        add("python/bin/pip", b"#!/bin/sh\n", 0o775)
        add("python/bin/pip3.12", b"#!/bin/sh\n", 0o775)
        add("python/lib/python3.12/os.py", b"# os\n", 0o664)
        add("python/lib/python3.12/site-packages/README.txt", b"site\n")
        add("python/lib/python3.12/site-packages/pip/__init__.py", b"")
        add("python/lib/python3.12/site-packages/pip-26.3.1.dist-info/METADATA", b"")
        for name, kwargs in (extra or {}).items():
            add(name, **kwargs)
    return buffer.getvalue()


def test_the_standalone_pins_load_and_name_the_sdk():
    module = load()
    release = module.builder.load_release()
    doc = module.load_standalone(release=release)
    assert doc["version"].startswith(release["sdk"]["version"].replace("+", "-"))
    assert set(doc["targets"]) == {"linux-x86_64", "linux-aarch64", "macos-arm64"}
    for target, entry in doc["targets"].items():
        assert module.TARGETS[target]["triple"] in entry["python"]["filename"]


def test_platform_wheels_must_be_the_x86_binary_wheels_at_their_versions(tmp_path):
    module = load()
    release = module.builder.load_release()
    doc = json.loads((ROOT / "standalone.json").read_text())

    def refused(change, match):
        changed = copy.deepcopy(doc)
        change(changed["targets"]["macos-arm64"]["platform_wheels"])
        path = tmp_path / "standalone.json"
        path.write_text(json.dumps(changed))
        with pytest.raises(SystemExit, match=match):
            module.load_standalone(path, release)

    refused(lambda wheels: wheels.pop(0), "missing")
    refused(lambda wheels: wheels[0].update(filename=wheels[0]["filename"].replace("3.14.3", "3.14.4"),
                                            url=wheels[0]["url"].replace("3.14.3", "3.14.4")), "other versions")
    refused(lambda wheels: wheels[0].update(filename=wheels[0]["filename"].replace("macosx_11_0_arm64", "manylinux_2_17_x86_64"),
                                            url=wheels[0]["url"].replace("macosx_11_0_arm64", "manylinux_2_17_x86_64")), "not a CPython 3.12 wheel")


@pytest.mark.parametrize(
    "change",
    [
        lambda go: go.update(url="https://example.com/" + go["filename"]),
        lambda go: go.update(filename="go1.27.5.darwin-arm64.tar.gz", url="https://go.dev/dl/go1.27.5.darwin-arm64.tar.gz"),
        lambda go: go.update(sha256="0" * 63),
        lambda go: go.pop("sha256"),
    ],
    ids=["another host", "another platform", "short sha256", "no sha256"],
)
def test_the_go_toolchain_pin_is_go_dev_s_linux_archive(tmp_path, change):
    module = load()
    doc = json.loads((ROOT / "standalone.json").read_text())
    change(doc["go"])
    (tmp_path / "s.json").write_text(json.dumps(doc))
    with pytest.raises(SystemExit, match="Go toolchain"):
        module.load_standalone(tmp_path / "s.json")


def test_go_builds_with_nothing_inherited(tmp_path, monkeypatch):
    module = load()
    monkeypatch.setenv("GOFLAGS", "-mod=mod")
    monkeypatch.setenv("GOPROXY", "https://proxy.example")
    seen = {target: module.go_env(tmp_path / "work", tmp_path / "cache", target) for target in module.GO_TARGETS}
    assert {target: (env["GOOS"], env["GOARCH"]) for target, env in seen.items()} == {
        "linux-x86_64": ("linux", "amd64"), "linux-aarch64": ("linux", "arm64"), "macos-arm64": ("darwin", "arm64"),
    }
    env = seen["macos-arm64"]
    assert env["CGO_ENABLED"] == "0" and env["GOTOOLCHAIN"] == "local" and env["GOENV"] == "off"
    assert env["GOFLAGS"] == "-mod=readonly -modcacherw" and env["GOPROXY"] == "https://proxy.golang.org"
    assert env["GOSUMDB"] == "sum.golang.org" and env["PATH"].startswith(str(tmp_path / "work" / "go" / "go" / "bin"))
    assert set(module.GO_TARGETS) == set(module.TARGETS)


def test_every_archive_ships_the_tunnel(tmp_path):
    module = load()
    release = module.builder.load_release()
    doc = module.load_standalone(release=release)
    with pytest.raises(SystemExit, match="vms-tunnel"):
        module.build_target(release, doc, "linux-x86_64", "0" * 64, {}, tmp_path, None)


def test_a_version_naming_another_sdk_is_refused(tmp_path):
    module = load()
    doc = json.loads((ROOT / "standalone.json").read_text())
    doc["version"] = "0.6.0-vms.1"
    (tmp_path / "s.json").write_text(json.dumps(doc))
    with pytest.raises(SystemExit, match="does not name the SDK"):
        module.load_standalone(tmp_path / "s.json")


@pytest.mark.parametrize(
    ("target", "filename", "fits"),
    [
        ("macos-arm64", "orjson-3.12.0-cp312-cp312-macosx_10_15_x86_64.macosx_11_0_arm64.macosx_10_15_universal2.whl", True),
        ("macos-arm64", "brotli-1.2.0-cp312-cp312-macosx_10_13_universal2.whl", True),
        ("macos-arm64", "x-1.0-cp312-cp312-macosx_10_13_x86_64.whl", False),
        ("linux-aarch64", "cryptography-50.0.1-cp311-abi3-manylinux_2_34_aarch64.whl", True),
        ("linux-aarch64", "x-1.0-cp311-cp311-manylinux_2_17_aarch64.whl", False),
        ("linux-x86_64", "x-1.0-cp312-cp312-musllinux_1_2_x86_64.whl", False),
        ("linux-x86_64", "netifaces_plus-0.12.5-cp312-cp312-manylinux1_x86_64.manylinux_2_28_x86_64.manylinux_2_5_x86_64.whl", True),
    ],
)
def test_a_binary_wheel_fits_a_target_by_its_tags(target, filename, fits):
    assert load().fits(target, filename) is fits


def test_the_glibc_floor_is_the_newest_a_linux_wheel_needs():
    module = load()
    release = module.builder.load_release()
    doc = module.load_standalone(release=release)
    assert module.glibc_min(release, doc) == "2.34"
    only_mac = {**doc, "targets": {"macos-arm64": doc["targets"]["macos-arm64"]}}
    assert module.glibc_min(release, only_mac) == "2.17"


def test_a_wheel_unpacks_into_site_packages_checked_against_its_record():
    module = load()
    filename, data = wheel("demo", "1.0", {"demo/__init__.py": b"x = 1\n", "demo/_ext.so": b"\x7fELF"},
                           {"purelib/demo_extra.py": b"y = 2\n"})
    name, version, files = module.unpack_wheel(filename, data)
    assert (name, version) == ("demo", "1.0")
    assert files["demo/__init__.py"] == (b"x = 1\n", 0o644)
    assert files["demo/_ext.so"] == (b"\x7fELF", 0o755)
    assert files["demo_extra.py"] == (b"y = 2\n", 0o644)
    record = list(csv.reader(io.StringIO(files["demo-1.0.dist-info/RECORD"][0].decode())))
    assert ["demo_extra.py", record_hash(b"y = 2\n"), "6"] in record
    assert not any(row[0].startswith("demo-1.0.data/") for row in record)


def test_a_wheel_file_that_differs_from_its_record_is_refused():
    module = load()
    filename, data = wheel("demo", "1.0", {"demo/__init__.py": b"x = 1\n"},
                           record_override="demo/__init__.py,sha256=AAAA,6\ndemo-1.0.dist-info/RECORD,,\n")
    with pytest.raises(SystemExit, match="does not match its RECORD"):
        module.unpack_wheel(filename, data)


def test_a_wheel_installing_outside_site_packages_is_refused():
    module = load()
    filename, data = wheel("demo", "1.0", {"demo/__init__.py": b""}, {"scripts/demo": b"#!/bin/sh\n"})
    with pytest.raises(SystemExit, match="outside site-packages"):
        module.unpack_wheel(filename, data)
    filename, data = wheel("demo", "1.0", {"../evil.py": b""})
    with pytest.raises(SystemExit, match="has the path"):
        module.unpack_wheel(filename, data)


def test_the_python_install_loses_its_pip_and_keeps_links_inside():
    module = load()
    entries = module.python_members(python_tar(), "py.tar.gz")
    assert set(entries) == {
        "python/bin/python3.12", "python/bin/python3", "python/lib/python3.12/os.py",
        "python/lib/python3.12/site-packages/README.txt",
    }
    assert entries["python/bin/python3"] == ("symlink", "python3.12", 0o777)
    assert entries["python/bin/python3.12"][2] == 0o755
    assert entries["python/lib/python3.12/os.py"][2] == 0o644
    with pytest.raises(SystemExit, match="links outside python/"):
        module.python_members(python_tar({"python/lib/escape": {"link": "../../etc/passwd"}}), "py.tar.gz")
    with pytest.raises(SystemExit, match="site-packages holds"):
        module.python_members(python_tar({"python/lib/python3.12/site-packages/other.py": {}}), "py.tar.gz")


def test_the_archive_is_the_same_bytes_for_the_same_entries():
    module = load()
    entries = {
        "top/bin/vms": ("file", b"#!/bin/sh\n", 0o755),
        "top/python/bin/python3": ("symlink", "python3.12", 0o777),
        "top/a/" + "long" * 40 + ".py": ("file", b"x", 0o644),
    }
    first = module.tar_gz(entries, EPOCH)
    assert module.tar_gz(dict(reversed(list(entries.items()))), EPOCH) == first
    assert first[:10] == b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x02\xff"  # gzip: no name, time 0
    with tarfile.open(fileobj=io.BytesIO(first)) as archive:
        members = archive.getmembers()
    names = [member.name for member in members]
    assert names == sorted(names)
    assert {"top", "top/bin", "top/python", "top/python/bin", "top/a"} <= set(names)
    assert {(m.uid, m.gid, m.uname, m.gname, m.mtime) for m in members} == {(0, 0, "", "", EPOCH)}
    assert {m.name: m.mode for m in members}["top/bin"] == 0o755


def test_requirements_are_checked_for_the_target_environment():
    module = load()
    pkg = SimpleNamespace(markers=packaging.markers, requirements=packaging.requirements, utils=packaging.utils)

    def meta(name, version, *requires):
        return version, f"Name: {name}\nVersion: {version}\n" + "".join(f"Requires-Dist: {r}\n" for r in requires)

    darwin_only = {
        "app": meta("app", "1.0", "lib>=2", 'macdep; sys_platform == "darwin"', "web[fast]"),
        "lib": meta("lib", "2.1"),
        "web": meta("web", "3.0", 'speedy; extra == "fast"'),
        "speedy": meta("speedy", "1.0"),
    }
    module.check_requirements(pkg, darwin_only, "linux-x86_64", "3.12.16")
    with pytest.raises(SystemExit, match="macdep"):
        module.check_requirements(pkg, darwin_only, "macos-arm64", "3.12.16")
    without_extra = {k: v for k, v in darwin_only.items() if k != "speedy"}
    with pytest.raises(SystemExit, match=r"web\[fast\] requires speedy"):
        module.check_requirements(pkg, without_extra, "linux-x86_64", "3.12.16")
    old = {**darwin_only, "lib": meta("lib", "1.9")}
    with pytest.raises(SystemExit, match="lib 1.9 is installed"):
        module.check_requirements(pkg, old, "linux-x86_64", "3.12.16")


def test_the_launcher_runs_the_archive_python_isolated_through_links(tmp_path):
    module = load()
    root = tmp_path / "chutes-vms-x"
    (root / "bin").mkdir(parents=True)
    (root / "python" / "bin").mkdir(parents=True)
    python = root / "python" / "bin" / "python3.12"
    python.write_text('#!/bin/sh\nprintf "%s\\n" "$0" "$@"\n')
    launcher = root / "bin" / "vms"
    launcher.write_text(module.LAUNCHER.format(command="vms"))
    for path in (python, launcher):
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
    (tmp_path / "current").symlink_to("chutes-vms-x")
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "vms").symlink_to(tmp_path / "current" / "bin" / "vms")
    out = subprocess.run([str(tmp_path / "bin" / "vms"), "doctor", "--json"], capture_output=True, text=True, check=True).stdout
    lines = out.splitlines()
    assert Path(lines[0]).resolve() == python.resolve()
    assert lines[1] == "-I" and lines[2] == "-c"
    assert 'sys.argv[0] = "vms"' in lines[3] and "from chutes.cli import app" in lines[3]
    assert lines[4:] == ["doctor", "--json"]


def test_install_sh_pins_this_release():
    module = load()
    release = module.builder.load_release()
    doc = module.load_standalone(release=release)
    pins = dict(module.INSTALL_PIN.findall((ROOT / "install.sh").read_text()))
    assert pins["VERSION"] == doc["version"]
    assert pins["GLIBC_MIN"] == module.glibc_min(release, doc)
    for target in module.TARGETS:
        value = pins["SHA256_" + target.replace("-", "_")]
        assert re.fullmatch(r"[0-9a-f]{64}", value) if target in doc["targets"] else value == ""


def test_install_pins_are_checked_and_written_from_the_archives(tmp_path, capsys):
    module = load()
    doc = module.load_standalone()
    script = tmp_path / "install.sh"
    script.write_text("#!/bin/sh\nVERSION=0\nGLIBC_MIN=\nSHA256_linux_x86_64=\nSHA256_linux_aarch64=\nSHA256_macos_arm64=\n")
    archives = tmp_path / "out"
    archives.mkdir()
    for target in doc["targets"]:
        (archives / module.archive_name(doc["version"], target)).write_bytes(target.encode())
    arguments = SimpleNamespace(standalone=module.STANDALONE, install_sh=script, directory=archives)
    assert module.pins(SimpleNamespace(**vars(arguments), write=False)) == 1
    assert module.pins(SimpleNamespace(**vars(arguments), write=True)) == 0
    assert module.pins(SimpleNamespace(**vars(arguments), write=False)) == 0
    text = script.read_text()
    assert f"VERSION={doc['version']}\n" in text
    assert f"SHA256_macos_arm64={sha256(b'macos-arm64')}\n" in text


def fake_release(tmp_path, version, body=b""):
    """install.sh with its pins set to a fake archive of every target, and the archives' directory."""
    files = tmp_path / "files"
    files.mkdir()
    script = (ROOT / "install.sh").read_text()
    pins = {"GLIBC_MIN": "2.17"}
    for target in ("linux-x86_64", "linux-aarch64", "macos-arm64"):
        top = f"chutes-vms-{version}-{target}"
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            for name, data in ((f"{top}/bin/vms", b'#!/bin/sh\necho "fake vms $*"\n'),
                               (f"{top}/bin/chutes", b"#!/bin/sh\n"), (f"{top}/body", body)):
                info = tarfile.TarInfo(name)
                info.mode, info.size = 0o755, len(data)
                archive.addfile(info, io.BytesIO(data))
        (files / f"{top}.tar.gz").write_bytes(buffer.getvalue())
        pins["SHA256_" + target.replace("-", "_")] = sha256(buffer.getvalue())
    for key, value in pins.items():
        script = re.sub(rf"^{key}=.*$", f"{key}={value}", script, flags=re.MULTILINE)
    (tmp_path / "install.sh").write_text(script)
    return tmp_path / "install.sh", files


def run_install(script, home, *args, **env):
    """install.sh in an environment with only PATH, HOME and ``env`` (no SHELL unless given)."""
    environment = {"PATH": "/usr/bin:/bin", "HOME": str(home), **env}
    return subprocess.run(["sh", str(script), *args], env=environment, capture_output=True, text=True)


def test_install_sh_installs_runs_again_and_uninstalls(tmp_path):
    version = re.search(r"^VERSION=(.*)$", (ROOT / "install.sh").read_text(), re.MULTILINE)[1]
    script, files = fake_release(tmp_path, version)
    home = tmp_path / "home"
    home.mkdir()
    (home / ".chutes").mkdir()
    first = run_install(script, home, CHUTES_VMS_DOWNLOAD=str(files), SHELL="/bin/bash")
    assert first.returncode == 0, first.stderr
    assert "SHA-256 checked" in first.stdout and "fake vms doctor" in first.stdout
    link = home / ".local" / "bin" / "vms"
    assert os.readlink(link) == str(home / ".chutes-vms" / "current" / "bin" / "vms")
    alias = home / ".local" / "bin" / "chutes"
    assert os.readlink(alias) == str(home / ".chutes-vms" / "current" / "bin" / "chutes")
    assert (home / ".bashrc").read_text().count("vms.chutes.ai installer") == 1
    again = run_install(script, home, CHUTES_VMS_DOWNLOAD=str(files), SHELL="/bin/bash")
    assert again.returncode == 0 and "already installed" in again.stdout
    assert (home / ".bashrc").read_text().count("vms.chutes.ai installer") == 1
    (home / ".chutes-vms" / ".install.left").mkdir()
    gone = run_install(script, home, "--uninstall")
    assert gone.returncode == 0, gone.stderr
    assert not link.exists() and not alias.exists() and not (home / ".chutes-vms").exists()
    assert "vms.chutes.ai installer" not in (home / ".bashrc").read_text()
    assert (home / ".chutes").is_dir()


def test_install_sh_refuses_an_archive_with_another_sha256(tmp_path):
    version = re.search(r"^VERSION=(.*)$", (ROOT / "install.sh").read_text(), re.MULTILINE)[1]
    script, files = fake_release(tmp_path, version)
    for archive in files.iterdir():
        archive.write_bytes(archive.read_bytes() + b"\0")
    home = tmp_path / "home"
    home.mkdir()
    result = run_install(script, home, CHUTES_VMS_DOWNLOAD=str(files))
    assert result.returncode == 1
    assert "not the pinned" in result.stderr and "nothing was installed" in result.stderr
    assert not (home / ".chutes-vms").exists() and not (home / ".local" / "bin" / "vms").exists()


def test_install_sh_leaves_programs_it_did_not_link(tmp_path):
    version = re.search(r"^VERSION=(.*)$", (ROOT / "install.sh").read_text(), re.MULTILINE)[1]
    script, files = fake_release(tmp_path, version)
    home = tmp_path / "home"
    bin_dir = home / ".local" / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "vms").write_text("another vms\n")
    result = run_install(script, home, "--no-modify-path", CHUTES_VMS_DOWNLOAD=str(files))
    assert result.returncode == 1 and "is another program" in result.stderr
    assert (bin_dir / "vms").read_text() == "another vms\n"
    assert not (home / ".chutes-vms").exists()
    (bin_dir / "vms").unlink()
    (bin_dir / "chutes").write_text("another chutes\n")
    result = run_install(script, home, "--no-modify-path", CHUTES_VMS_DOWNLOAD=str(files))
    assert result.returncode == 0, result.stderr
    assert "type vms where a page shows chutes" in result.stdout
    assert (bin_dir / "chutes").read_text() == "another chutes\n" and (bin_dir / "vms").is_symlink()
    assert run_install(script, home, "--uninstall").returncode == 0
    assert (bin_dir / "chutes").read_text() == "another chutes\n" and not (bin_dir / "vms").exists()
