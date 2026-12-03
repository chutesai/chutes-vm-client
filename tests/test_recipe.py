"""recipe.py: the pinned downloads, the SDK and chutes-attest sources from
their submodules, and the comparison of two bundles. No network: downloads are
stubbed and the submodules are local repositories."""

import hashlib
import importlib.util
import io
import os
import subprocess
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
EPOCH = 1795554900


def load():
    spec = importlib.util.spec_from_file_location("recipe", ROOT / "recipe.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def serve(monkeypatch, module, data):
    """urlopen answers ``data``; returns the list of requested URLs."""
    requested = []

    def urlopen(request, timeout):
        requested.append(request.full_url)
        return io.BytesIO(data)

    monkeypatch.setattr(module.urllib.request, "urlopen", urlopen)
    return requested


def test_a_matching_cached_file_is_kept_and_a_new_one_checked(tmp_path, monkeypatch):
    module = load()
    path = tmp_path / "a.whl"
    requested = serve(monkeypatch, module, b"wheel")
    assert module.fetch("https://example.invalid/a.whl", sha256(b"wheel"), path) == path
    assert path.read_bytes() == b"wheel"
    assert requested == ["https://example.invalid/a.whl"]
    module.fetch("https://example.invalid/a.whl", sha256(b"wheel"), path)
    assert len(requested) == 1
    # A cached file with other bytes is downloaded again.
    path.write_bytes(b"changed")
    module.fetch("https://example.invalid/a.whl", sha256(b"wheel"), path)
    assert path.read_bytes() == b"wheel"
    assert len(requested) == 2


def test_a_download_with_another_sha256_is_refused(tmp_path, monkeypatch):
    module = load()
    serve(monkeypatch, module, b"something else")
    with pytest.raises(SystemExit, match="not the pinned"):
        module.fetch("https://example.invalid/a.whl", sha256(b"wheel"), tmp_path / "a.whl")
    assert list(tmp_path.iterdir()) == []


def git(*arguments, cwd, date=EPOCH):
    environment = {
        **os.environ,
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_AUTHOR_DATE": f"@{date} +0000",
        "GIT_COMMITTER_NAME": "test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_DATE": f"@{date} +0000",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    return subprocess.run(
        ["git", "-c", "protocol.file.allow=always", *arguments],
        cwd=cwd,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def source_repository(path, files, date=EPOCH):
    """A repository with one commit of ``files``, dated ``date``; its commit id."""
    path.mkdir()
    git("init", "--quiet", ".", cwd=path)
    for name, data in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_bytes(data)
    git("add", ".", cwd=path)
    git("commit", "--quiet", "-m", "one", cwd=path, date=date)
    return git("rev-parse", "HEAD", cwd=path)


ATTEST_FILES = {"pyproject.toml": b"[tool.poetry]\n", "chutes_attest/__init__.py": b"x = 1\r\n"}
SDK_FILES = {"setup.py": b"print()\n", "scripts/build_wheel.py": b""}


def checkout(tmp_path, date=EPOCH):
    """A checkout like this one: the SDK and chutes-attest repositories as its
    submodules at their only commits, recorded in its HEAD; the release that
    pins them."""
    attest = source_repository(tmp_path / "attest-src", ATTEST_FILES, date)
    sdk = source_repository(tmp_path / "sdk-src", SDK_FILES)
    root = tmp_path / "client"
    root.mkdir()
    git("init", "--quiet", ".", cwd=root)
    for name, path in (("sdk-src", "external/chutes-vm-sdk"), ("attest-src", "external/chutes-attest")):
        git("submodule", "add", "--quiet", (tmp_path / name).as_uri(), path, cwd=root)
    git("commit", "--quiet", "-m", "client", cwd=root)
    release = {
        "sdk": {"commit": sdk},
        "chutes_attest": {"commit": attest, "source_date_epoch": EPOCH},
    }
    return root, release


def work_dir(tmp_path, name="work"):
    work = tmp_path / name
    (work / "src").mkdir(parents=True)
    return work


def test_the_sources_are_the_pinned_commits_of_the_submodules(tmp_path):
    module = load()
    root, release = checkout(tmp_path)
    work = work_dir(tmp_path)
    tree = module.attest_source(release, work, root)
    assert tree == work / "src" / "chutes-attest"
    assert {
        str(path.relative_to(tree)): path.read_bytes() for path in tree.rglob("*") if path.is_file()
    } == ATTEST_FILES
    module.source_tree(release, "sdk", work / "src" / "sdk", root)
    assert (work / "src" / "sdk" / "setup.py").read_bytes() == b"print()\n"
    # The submodule's own settings change neither the bytes nor the modes.
    submodule = root / "external/chutes-attest"
    git("config", "core.autocrlf", "true", cwd=submodule)
    git("config", "tar.umask", "0077", cwd=submodule)
    again = module.attest_source(release, work_dir(tmp_path, "again"), root)
    for name in ATTEST_FILES:
        assert (again / name).read_bytes() == (tree / name).read_bytes()
        assert (again / name).stat().st_mode == (tree / name).stat().st_mode
    # The files come from the commit, not from the submodule's work tree.
    (submodule / "pyproject.toml").write_bytes(b"changed\n")
    (submodule / "untracked.py").write_bytes(b"")
    third = module.attest_source(release, work_dir(tmp_path, "third"), root)
    assert (third / "pyproject.toml").read_bytes() == ATTEST_FILES["pyproject.toml"]
    assert not (third / "untracked.py").exists()


def test_a_submodule_at_another_commit_is_refused(tmp_path):
    module = load()
    root, release = checkout(tmp_path)
    for key in ("sdk", "chutes_attest"):
        other = {**release, key: {**release[key], "commit": "b" * 40}}
        with pytest.raises(SystemExit, match="release.json pins " + "b" * 40):
            module.source_tree(other, key, work_dir(tmp_path, key) / "src" / "x", root)


def test_an_uninitialised_submodule_is_refused(tmp_path):
    module = load()
    root, release = checkout(tmp_path)
    clone = tmp_path / "clone"
    git("clone", "--quiet", str(root), str(clone), cwd=tmp_path)
    with pytest.raises(SystemExit, match="not initialised: run git submodule update --init"):
        module.attest_source(release, work_dir(tmp_path), clone)
    git("submodule", "update", "--init", "--quiet", cwd=clone)
    assert module.attest_source(release, work_dir(tmp_path, "after"), clone).is_dir()


def test_a_checkout_without_the_submodule_is_refused(tmp_path):
    module = load()
    root, release = checkout(tmp_path)
    git("rm", "--quiet", "external/chutes-attest", cwd=root)
    git("commit", "--quiet", "-m", "without", cwd=root)
    with pytest.raises(SystemExit, match="has no submodule external/chutes-attest"):
        module.attest_source(release, work_dir(tmp_path), root)
    with pytest.raises(SystemExit, match="is not a git checkout"):
        module.attest_source(release, work_dir(tmp_path, "plain"), tmp_path / "plain")


def test_the_attest_commit_must_be_dated_the_pinned_epoch(tmp_path):
    module = load()
    root, release = checkout(tmp_path, date=EPOCH + 1)
    with pytest.raises(SystemExit, match="not dated the pinned SOURCE_DATE_EPOCH"):
        module.attest_source(release, work_dir(tmp_path), root)


def test_release_json_pins_the_commits_this_checkout_records():
    """release.json names the commits of the submodules, and their repositories;
    read from git's records, so the submodules need not be initialised."""
    module = load()
    release = module.builder.load_release()
    for key, path in module.SUBMODULES.items():
        assert module.gitlink(module.HERE, path) == release[key]["commit"]
        url = git("config", "--file", ".gitmodules", f"submodule.{path}.url", cwd=ROOT)
        assert url == release[key]["repository"] + ".git"


def bundle(path, members):
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in members.items():
            archive.writestr(zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0)), data)
    return path


def test_compare_prints_both_digests_and_the_differing_members(tmp_path, capsys):
    module = load()
    first = bundle(tmp_path / "a.zip", {"README.md": b"a", "x.whl": b"x"})
    same = bundle(tmp_path / "b.zip", {"README.md": b"a", "x.whl": b"x"})
    other = bundle(tmp_path / "c.zip", {"README.md": b"b", "x.whl": b"x", "y.whl": b"y"})
    assert module.compare(SimpleNamespace(first=first, second=same)) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith(sha256(first.read_bytes()))
    assert out[1].startswith(sha256(same.read_bytes()))
    assert out[2] == "equal"
    assert module.compare(SimpleNamespace(first=first, second=other)) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[2:] == ["differs: README.md", "differs: y.whl", "different"]
    (tmp_path / "d.zip").write_bytes(b"not a zip")
    assert module.compare(SimpleNamespace(first=first, second=tmp_path / "d.zip")) == 1


def test_compare_names_the_zip_fields_when_the_members_are_equal(tmp_path, capsys):
    module = load()
    first = bundle(tmp_path / "a.zip", {"README.md": b"a", "x.whl": b"x"})
    later = tmp_path / "b.zip"
    with zipfile.ZipFile(later, "w") as archive:
        archive.writestr(zipfile.ZipInfo("x.whl", date_time=(2026, 1, 1, 0, 0, 0)), b"x")
        archive.writestr(zipfile.ZipInfo("README.md", date_time=(2026, 1, 2, 0, 0, 0)), b"a")
    assert module.compare(SimpleNamespace(first=first, second=later)) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[2:] == [
        "member order differs",
        "metadata differs: README.md (date_time)",
        "different",
    ]
