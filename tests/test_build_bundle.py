"""build_bundle.py: release.json, the site marker, requirements.txt, the
archive's determinism, the README and the refusals on wrong inputs."""

import ast
import base64
import copy
import hashlib
import importlib.metadata
import importlib.util
import io
import json
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BUILDER = ROOT / "build_bundle.py"
SITE_WHEEL = "chutes_site_vms-1.0.0-py3-none-any.whl"
# The marker's bytes are fixed: a change to them is a new pin here.
SITE_WHEEL_SHA256 = "3ff355d3ccc4d99f469f98f09bad376bdfdb056a1fcbabb225dca2ee091cca66"
INFO = "chutes_site_vms-1.0.0.dist-info"
COMMAND = '"$HOME/.venvs/chutes-vms-program/bin/chutes"'


def load():
    spec = importlib.util.spec_from_file_location("build_bundle", BUILDER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def zip_members(data):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        infos = archive.infolist()
        return infos, {info.filename: archive.read(info.filename) for info in infos}


def write_wheel(path, files):
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)


def test_every_check_is_explicit():
    """No ``assert`` in the build (``python -O`` drops those); ``require``
    stops it with the reason."""
    for script in (BUILDER, ROOT / "recipe.py"):
        tree = ast.parse(script.read_text())
        assert not [node for node in ast.walk(tree) if isinstance(node, ast.Assert)], script
    with pytest.raises(SystemExit, match="refused: the reason"):
        load().require(False, "the reason")


def test_the_release_loads_and_names_its_sources():
    module = load()
    release = module.load_release()
    assert release["sdk"]["repository"] == "https://github.com/chutesai/chutes-vm-sdk"
    assert release["chutes_attest"]["repository"] == "https://github.com/chutesai/chutes-attest"
    assert release["sdk"]["wheel"] == f"chutes-{release['sdk']['version']}-py3-none-any.whl"
    assert release["chutes_attest"]["wheel"] == (
        f"chutes_attest-{release['chutes_attest']['version']}-py3-none-any.whl"
    )
    names = {entry["filename"].split("-")[0].lower() for entry in release["runtime_wheels"]}
    assert not names & {"chutes", "chutes_attest", "dcap_qvl", "chutes_site_vms", "pip"}


def mutate(release, path, value):
    target = release
    for key in path[:-1]:
        target = target[key]
    if value is KeyError:
        del target[path[-1]]
    else:
        target[path[-1]] = value


@pytest.mark.parametrize(
    "path, value, problem",
    [
        (("schema",), "chutes.other.v1", "is not chutes.vm-client-release.v1"),
        (("python",), "3.13", "not for CPython 3.12"),
        (("sdk", "commit"), "c3a8752", "not a full commit id"),
        (("sdk", "repository"), "https://example.com/sdk", "not a chutesai GitHub"),
        (("sdk", "sha256"), "Z" * 64, "sdk wheel has no SHA-256"),
        (("sdk", "wheel"), "chutes-0.7.0-py3-none-any.whl", "is not version"),
        (("sdk", "capabilities"), ["owner-vm/v2", "owner-vm/v2"], "distinct names"),
        (("sdk", "build_tool", "url"), "https://example.com/setuptools.whl", "not a PyPI download"),
        (("chutes_attest", "source_date_epoch"), "1795554900", "epoch is not a positive integer"),
        (("chutes_attest", "archive_sha256"), "0" * 64, "chutes_attest is incomplete"),
        (("chutes_attest", "sha256"), KeyError, "chutes_attest is incomplete"),
        (("dcap_qvl", "version"), "0.5.4", "dcap_qvl wheel is not version 0.5.4"),
        (("vms", "l0_key_id"), KeyError, "vms pins are incomplete"),
        (("runtime_wheels", 0, "url"), "https://pypi.org/simple/aiodns/", "not a PyPI download"),
        (("runtime_wheels", 0, "sha256"), "0" * 64 + "0", "has no SHA-256"),
        (("runtime_wheels",), [], "pins no runtime wheels"),
    ],
)
def test_a_wrong_release_is_refused(tmp_path, path, value, problem):
    module = load()
    release = json.loads(module.RELEASE.read_text())
    mutate(release, path, value)
    target = tmp_path / "release.json"
    target.write_text(json.dumps(release))
    with pytest.raises(SystemExit, match=problem):
        module.load_release(target)


def test_unsorted_or_repeated_runtime_wheels_are_refused(tmp_path):
    module = load()
    release = json.loads(module.RELEASE.read_text())
    wheels = release["runtime_wheels"]
    for changed in (wheels[1:2] + wheels[:1] + wheels[2:], wheels[:1] + wheels):
        release["runtime_wheels"] = changed
        target = tmp_path / "release.json"
        target.write_text(json.dumps(release))
        with pytest.raises(SystemExit, match="not sorted and distinct"):
            module.load_release(target)


def test_the_marker_wheel_is_fixed_metadata_with_one_entry_point():
    module = load()
    filename, data = module.site_wheel()
    assert (filename, sha256(data)) == (SITE_WHEEL, SITE_WHEEL_SHA256)
    assert module.site_wheel()[1] == data
    infos, files = zip_members(data)
    assert [info.filename for info in infos] == [
        f"{INFO}/METADATA",
        f"{INFO}/WHEEL",
        f"{INFO}/entry_points.txt",
        f"{INFO}/RECORD",
    ]
    assert {info.date_time for info in infos} == {module.DATE_TIME}
    assert {info.compress_type for info in infos} == {zipfile.ZIP_STORED}
    assert {info.external_attr >> 16 for info in infos} == {0o100644}
    assert files[f"{INFO}/entry_points.txt"] == (
        b"[chutes.website_profile]\nvms = chutes.entrypoint.website_auth\n"
    )
    assert b"Name: chutes-site-vms\nVersion: 1.0.0\n" in files[f"{INFO}/METADATA"]
    assert b"Tag: py3-none-any\n" in files[f"{INFO}/WHEEL"]
    # RECORD hashes every other member (PEP 427) and lists itself without one.
    record = files[f"{INFO}/RECORD"].decode().splitlines()
    assert record[-1] == f"{INFO}/RECORD,,"
    for line in record[:-1]:
        name, digest, size = line.split(",")
        raw = base64.urlsafe_b64encode(hashlib.sha256(files[name]).digest())
        assert digest == "sha256=" + raw.rstrip(b"=").decode()
        assert int(size) == len(files[name])
    assert len(record) == len(files)
    assert module.wheel_metadata(filename, data) == ("chutes-site-vms", "1.0.0")


def test_an_unpacked_marker_names_the_vms_profile(tmp_path):
    """What the installed client reads: importlib.metadata finds the marker's
    one entry point in the group, named vms."""
    _, data = load().site_wheel()
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        archive.extractall(tmp_path)
    distribution = importlib.metadata.PathDistribution(tmp_path / INFO)
    assert distribution.metadata["Name"] == "chutes-site-vms"
    assert distribution.version == "1.0.0"
    entries = distribution.entry_points.select(group="chutes.website_profile")
    assert [entry.name for entry in entries] == ["vms"]


def test_the_written_marker_is_the_builders(tmp_path, capsys):
    module = load()
    module.main(["--write-site-wheel", str(tmp_path)])
    assert (tmp_path / SITE_WHEEL).read_bytes() == module.site_wheel()[1]
    assert capsys.readouterr().out == f"{SITE_WHEEL_SHA256}  {SITE_WHEEL}\n"


def runtime_wheel(directory, filename, name, version):
    dist = filename.split("-")[0]
    write_wheel(
        directory / filename,
        {
            f"{dist}/__init__.py": "",
            f"{dist}-{version}.dist-info/METADATA": (
                f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
            ),
        },
    )


def lock_of(directory):
    return [
        {"filename": path.name, "url": "", "sha256": sha256(path.read_bytes())}
        for path in sorted(directory.iterdir())
    ]


def test_requirements_pin_the_bundles_wheels_then_the_runtime_wheels(tmp_path):
    module = load()
    release = module.load_release()
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    runtime_wheel(wheels, "alpha-1.0-py3-none-any.whl", "alpha", "1.0")
    runtime_wheel(wheels, "Beta_Two-2.0-py3-none-any.whl", "Beta.Two", "2.0")
    versions = {
        "alpha": "1.0",
        "beta-two": "2.0",
        "chutes": release["sdk"]["version"],
        "chutes-attest": release["chutes_attest"]["version"],
        "dcap-qvl": release["dcap_qvl"]["version"],
        "chutes-site-vms": "1.0.0",
        "pip": "25.0.1",
    }
    pinned = module.runtime_wheels(wheels, lock_of(wheels), versions)
    own = module.inputs(release)
    lines = module.requirements_text(pinned, own).splitlines()
    assert lines[:4] == module.REQUIREMENTS_HEADER.splitlines()
    assert lines[1].endswith("this bundle's four wheels")
    alpha = sha256((wheels / "alpha-1.0-py3-none-any.whl").read_bytes())
    beta = sha256((wheels / "Beta_Two-2.0-py3-none-any.whl").read_bytes())
    assert lines[4:] == [
        f"./{release['sdk']['wheel']} --hash=sha256:{release['sdk']['sha256']}",
        f"./{release['chutes_attest']['wheel']} "
        f"--hash=sha256:{release['chutes_attest']['sha256']}",
        f"./{release['dcap_qvl']['filename']} --hash=sha256:{release['dcap_qvl']['sha256']}",
        f"./{SITE_WHEEL} --hash=sha256:{SITE_WHEEL_SHA256}",
        f"alpha==1.0 --hash=sha256:{alpha}",
        f"Beta.Two==2.0 --hash=sha256:{beta}",
    ]


def test_the_runtime_wheels_must_be_the_program_environments(tmp_path):
    """The wheels are exactly the lock's files and hashes, and their
    distributions and versions are exactly the program environment's, apart
    from the bundle's own wheels and pip."""
    module = load()
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    runtime_wheel(wheels, "alpha-1.0-py3-none-any.whl", "alpha", "1.0")
    runtime_wheel(wheels, "Beta_Two-2.0-py3-none-any.whl", "Beta.Two", "2.0")
    versions = {"alpha": "1.0", "beta-two": "2.0", "chutes": "1", "pip": "25.0.1"}
    lock = lock_of(wheels)
    assert set(module.runtime_wheels(wheels, lock, versions)) == {"alpha", "beta-two"}

    def refused(match, lock=lock, runtime=versions):
        with pytest.raises(SystemExit, match=match):
            module.runtime_wheels(wheels, lock, runtime)

    refused("not the program environment's 1.1", runtime={**versions, "alpha": "1.1"})
    refused(r"missing \['gamma'\]", runtime={**versions, "gamma": "3.0"})
    refused(r"extra \['beta-two'\]", runtime={"alpha": "1.0"})
    absent = {"filename": "delta-1.0-py3-none-any.whl", "url": "", "sha256": "0" * 64}
    refused(r"missing \['delta-1.0-py3-none-any.whl'\]", lock=[*lock, absent])
    runtime_wheel(wheels, "gamma-3.0-py3-none-any.whl", "gamma", "3.0")
    refused(r"extra \['gamma-3.0-py3-none-any.whl'\]")
    (wheels / "gamma-3.0-py3-none-any.whl").unlink()
    with (wheels / "alpha-1.0-py3-none-any.whl").open("ab") as stream:
        stream.write(b"x")
    refused("does not match its SHA-256")
    (wheels / "alpha-1.0-py3-none-any.whl").unlink()
    runtime_wheel(wheels, "alpha-1.0-py3-none-any.whl", "alpha", "1.2")
    refused("is not alpha 1.2", lock=lock_of(wheels))


def test_a_wheel_must_name_its_own_metadata():
    module = load()
    with pytest.raises(SystemExit, match="is not a wheel"):
        module.wheel_metadata("alpha-1.0-py3-none-any.whl", b"not a zip")
    empty = io.BytesIO()
    write_wheel(empty, {"alpha/__init__.py": ""})
    with pytest.raises(SystemExit, match="has no single METADATA"):
        module.wheel_metadata("alpha-1.0-py3-none-any.whl", empty.getvalue())
    other = io.BytesIO()
    write_wheel(other, {"beta-1.0.dist-info/METADATA": "Name: beta\nVersion: 1.0\n"})
    with pytest.raises(SystemExit, match="is not beta 1.0"):
        module.wheel_metadata("alpha-1.0-py3-none-any.whl", other.getvalue())


def test_the_archive_is_deterministic():
    """Same members, same bytes: name order, one timestamp, mode 0644, stored,
    and SHA256SUMS over every other member."""
    module = load()
    members = {"README.md": b"readme\n", "BUILD.json": b"{}\n", "a.whl": b"wheel"}
    bundle = module.bundle_archive(members)
    assert module.bundle_archive(dict(reversed(members.items()))) == bundle
    infos, files = zip_members(bundle)
    assert [info.filename for info in infos] == ["BUILD.json", "README.md", "SHA256SUMS", "a.whl"]
    assert {info.date_time for info in infos} == {module.DATE_TIME}
    assert {info.compress_type for info in infos} == {zipfile.ZIP_STORED}
    assert {info.external_attr >> 16 for info in infos} == {0o100644}
    assert {info.create_system for info in infos} == {3}
    assert files["SHA256SUMS"].decode() == "".join(
        f"{sha256(data)}  {name}\n" for name, data in sorted(members.items())
    )
    assert module.bundle_archive({**members, "README.md": b"other\n"}) != bundle


def test_the_archive_has_a_size_cap(monkeypatch):
    module = load()
    monkeypatch.setattr(module, "MAX_BUNDLE", 100)
    with pytest.raises(SystemExit, match="exceeds 10 MiB"):
        module.bundle_archive({"a.whl": b"x" * 200})


def test_the_readme_is_the_sites():
    module = load()
    release = module.load_release()
    readme = module.readme(release, len(release["runtime_wheels"]))
    flat = " ".join(readme.replace("\\\n", " ").split())
    commands = [
        " ".join(line.split())
        for line in readme.replace("\\\n", " ").splitlines()
        if line.startswith(COMMAND)
    ]
    assert commands == [
        f"{COMMAND} auth login",
        f"{COMMAND} run ubuntu-24.04",
        f"{COMMAND} ps",
        f"{COMMAND} trust save --review REVIEW_ID",
        f"{COMMAND} connect --job JOB_UUID --trust-file ~/.chutes/trust/JOB_UUID.json",
        f"{COMMAND} ssh --job JOB_UUID --trust-file ~/.chutes/trust/JOB_UUID.json",
        f"{COMMAND} connect --iface chutes0 --down",
        f"{COMMAND} rm CONTAINER_ID --yes",
        f"{COMMAND} auth logout",
        f"{COMMAND} doctor --json",
        f"{COMMAND} run alpine-3.24 --json",
        f"{COMMAND} volume list --json",
        f"{COMMAND} vm image import ./disk.img --name my-image",
    ]
    assert "`$HOME/.venvs/chutes-vms-program/bin/vms`" in flat
    # The bundle has no vms-tunnel: exec, cp and logs point to the self-contained client.
    assert "need the self-contained client (`curl -fsSL https://vms.chutes.ai/install.sh | sh`)" in flat
    assert "The SDK's docs/agents.md describes the result and error objects" in flat
    # For coding agents: the MCP server, the skill and the docs offline.
    assert 'claude mcp add vms -- "$HOME/.venvs/chutes-vms-program/bin/vms" mcp' in flat
    assert "`chutes skill install`" in flat and "`chutes docs`" in flat and "The SDK's docs/mcp.md" in flat
    assert (
        '"$HOME/.venvs/chutes-vms-program/bin/python" -m pip install --require-hashes '
        "--only-binary=:all: --no-deps -r requirements.txt"
    ) in flat
    assert flat.count("-m pip install") == 1
    assert "unzip chutes-vms-program-cli.zip" in flat
    assert "https://vms.chutes.ai/api/compute/cli/installation?client=program" in flat
    assert f"and their {len(release['runtime_wheels'])} dependencies" in flat
    assert "chutes-site-vms, makes `vms` this client's default profile" in flat
    assert f"wheel SHA-256 {SITE_WHEEL_SHA256}" in flat
    for value in (
        release["sdk"]["commit"],
        release["chutes_attest"]["commit"],
        release["dcap_qvl"]["sha256"],
        *(value for value in release["vms"].values() if isinstance(value, str)),
    ):
        assert value in flat
    assert f"chutes-attest {release['chutes_attest']['version']}" in flat
    assert "--upgrade" not in readme
    # What it connects to, the firmware's reference values, updates.
    assert (
        "It connects to the containers and VMs you deploy there, on Traditional Cloud and Chutes "
        "bare metal, and checks each machine first."
    ) in flat
    assert (
        "on AMD SEV-SNP the firmware measurement and PCR0, on Intel TDX MRTD and RTMR0" in flat
    )
    assert "Get each update from Account on this site" in flat
    for internal in ("sek8s", "tieriv", "Model-A", "website-dev", "reviewed bundle"):
        assert internal not in readme


def sdk_wheel(statements=None, publisher=b"publisher\n", policy=None):
    """A wheel with the SDK files check_vms_sdk reads, and the vms pins that
    match it."""
    module = load()
    policy = policy or {"require_transparency": True, "allow_dev_identity": False}
    anchors = json.dumps(
        {
            "environment": "vms",
            "receipt_public_keys": [{"key_id": "r" * 64}],
            "provenance_public_key": {"pem_sha256": "p" * 64},
            "l0_publisher_registry": {"keys": [{"key_id": "vms-site-1"}]},
            "policy": policy,
        }
    ).encode()
    files = {
        "chutes/entrypoint/vms-publisher.pem": publisher,
        "chutes/entrypoint/vms-receipt-anchors.json": anchors,
    }
    for name, lines in (statements or module.SDK_STATEMENTS).items():
        files[name] = ("x = 1\n" + "".join(f"{line}\n" for line in lines)).encode()
    buffer = io.BytesIO()
    write_wheel(buffer, files)
    vms = {
        "publisher_sha256": sha256(b"publisher\n"),
        "anchors_sha256": sha256(anchors),
        "receipt_key_id": "r" * 64,
        "provenance_pem_sha256": "p" * 64,
        "l0_key_id": "vms-site-1",
        "policy": {"require_transparency": True, "allow_dev_identity": False},
    }
    return buffer.getvalue(), vms


def test_the_sdk_must_hold_the_vms_profile_the_readme_describes():
    module = load()
    wheel, vms = sdk_wheel()
    module.check_vms_sdk(wheel, vms)
    for key, value, problem in (
        ("publisher_sha256", "0" * 64, "not the site catalog publisher key"),
        ("anchors_sha256", "0" * 64, "vms-receipt-anchors.json is not the pinned one"),
        ("receipt_key_id", "s" * 64, "receipt key is not the site's"),
        ("provenance_pem_sha256", "q" * 64, "provenance key is not the site's"),
        ("l0_key_id", "vms-site-2", "L0 publisher key is not the site's"),
        ("policy", {"require_transparency": False}, "policy is not the pinned one"),
    ):
        with pytest.raises(SystemExit, match=problem):
            module.check_vms_sdk(wheel, {**vms, key: value})
    other, _ = sdk_wheel(publisher=b"another key\n")
    with pytest.raises(SystemExit, match="not the site catalog publisher key"):
        module.check_vms_sdk(other, vms)


def test_an_sdk_without_a_statement_or_with_it_twice_is_refused():
    module = load()
    name = "chutes/entrypoint/website_auth.py"
    line = 'DEFAULT_PROFILE_GROUP = "chutes.website_profile"'
    for changed in (
        tuple(item for item in module.SDK_STATEMENTS[name] if item != line),
        (*module.SDK_STATEMENTS[name], line),
    ):
        statements = copy.deepcopy(module.SDK_STATEMENTS)
        statements[name] = changed
        wheel, vms = sdk_wheel(statements)
        with pytest.raises(SystemExit, match="DEFAULT_PROFILE_GROUP"):
            module.check_vms_sdk(wheel, vms)
    statements = dict(module.SDK_STATEMENTS)
    del statements["chutes/entrypoint/receipt_anchors.py"]
    wheel, vms = sdk_wheel(statements)
    with pytest.raises(SystemExit, match="lacks a vms file"):
        module.check_vms_sdk(wheel, vms)


def test_the_installed_sdk_must_behave_as_the_readme_says():
    module = load()
    facts = {"origin": "https://vms.chutes.ai", "capabilities": ["b/v1", "a/v1"], "dev_flags": []}
    module.check_profile(["a/v1", "b/v1"], facts)
    for changed, problem in (
        ({"origin": "https://example.com"}, "origin is https://example.com"),
        ({"dev_flags": ["FLAG"]}, "accepts development statement flags"),
        ({"capabilities": ["a/v1"]}, "are not the SDK's"),
        ({"capabilities": ["a/v1", "b/v1", "c/v1"]}, "are not the SDK's"),
        ({"capabilities": ["a/v1", "b/v1", "b/v1"]}, "are not the SDK's"),
    ):
        with pytest.raises(SystemExit, match=problem):
            module.check_profile(["a/v1", "b/v1"], {**facts, **changed})


def test_the_wheel_files_must_be_the_source_files(tmp_path):
    module = load()
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "a.py").write_bytes(b"a\n")
    (tmp_path / "pkg" / "data.txt").write_bytes(b"d\n")
    files = {"pkg/a.py": b"a\n"}
    module.check_source(files, tmp_path, "pkg/", exact=False)
    with pytest.raises(SystemExit, match=r"differ from .*\['pkg/data.txt'\]"):
        module.check_source(files, tmp_path, "pkg/", exact=True)
    with pytest.raises(SystemExit, match="files differ from"):
        module.check_source({"pkg/a.py": b"changed\n"}, tmp_path, "pkg/", exact=False)
    with pytest.raises(SystemExit, match="files differ from"):
        module.check_source({"pkg/b.py": b"b\n"}, tmp_path, "pkg/", exact=False)
    with pytest.raises(SystemExit, match="has no pkg/"):
        module.check_source({}, tmp_path, "pkg/", exact=False)
