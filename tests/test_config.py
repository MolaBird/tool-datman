"""The configuration file, project detection, and provenance of the running code."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
import tomllib
import types
import warnings
from pathlib import Path

import pytest

import datman
from datman import config
from datman.config import Config, collect_source, config_path, detect_project, load_config, save_config, typed_folder
from datman.errors import ConfigError, DatmanWarning

@pytest.fixture(autouse=True)
def clean_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No setting leaks in from the real environment, and the real configuration file is never looked at."""
    monkeypatch.setenv("DATMAN_CONFIG", str(tmp_path / "unused-config.toml"))
    for name in ("DATMAN_LOCAL", "DATMAN_REMOTE", "DATMAN_AUTHOR", "DATMAN_PROJECT", "JPY_SESSION_NAME"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A temporary home folder, so that `~` never reaches the real one."""
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.setenv("HOME", str(folder))
    monkeypatch.setenv("USERPROFILE", str(folder))
    return folder


def has_project_above(folder: Path) -> bool:
    """True if some folder above `folder` would itself be detected as a project (a home folder under git, say)."""
    return any((parent / ".git").exists() or (parent / "datman.toml").exists() for parent in folder.resolve().parents)


# --- configuration file -------------------------------------------------------------------


def test_the_file_is_looked_for_in_the_home_folder_unless_the_environment_names_it(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert config_path() == tmp_path / "unused-config.toml"  # set by the fixture above
    monkeypatch.delenv("DATMAN_CONFIG")
    assert config_path() == home / ".datman" / "config.toml"
    monkeypatch.setenv("DATMAN_CONFIG", str(tmp_path / "elsewhere.toml"))
    assert config_path() == tmp_path / "elsewhere.toml"
    monkeypatch.setenv("DATMAN_CONFIG", "~/custom/datman.toml")
    assert config_path() == home / "custom" / "datman.toml"


def test_a_missing_file_gives_an_empty_configuration(tmp_path: Path) -> None:
    assert load_config(tmp_path / "absent.toml") == Config()
    assert Config() == Config(local=None, remote=None, author="", host="", project=None, mirror=True)


def test_every_setting_survives_saving_and_loading(tmp_path: Path) -> None:
    written = Config(
        local=tmp_path / "local data",
        remote=tmp_path / "remote" / "Data-Storage",
        author='Ruiheng "Ray" Yin \\ 尹睿恒 \U0001f52c',
        host="XIAOXIN",
        project="exp-cavity_scan",
        mirror=False,
    )
    path = save_config(written, tmp_path / "nested" / "config.toml")

    assert path == tmp_path / "nested" / "config.toml"
    assert load_config(path) == written
    first = path.read_bytes()
    save_config(load_config(path), path)
    assert path.read_bytes() == first  # saving what was loaded changes nothing


def test_text_with_control_characters_survives_too(tmp_path: Path) -> None:
    written = Config(author="tab\there, bell\x07, delete\x7f")
    assert load_config(save_config(written, tmp_path / "config.toml")) == written


def test_only_the_settings_that_are_set_are_written(tmp_path: Path) -> None:
    path = save_config(Config(local=tmp_path / "data", author="Ruiheng Yin"), tmp_path / "config.toml")
    text = path.read_text(encoding="utf-8")

    assert set(tomllib.loads(text)) == {"local", "author", "mirror"}
    assert 'author = "Ruiheng Yin"' in text and "mirror = true" in text
    assert "\\" not in text  # paths are written with forward slashes
    assert set(tomllib.loads(save_config(Config(), path).read_text(encoding="utf-8"))) == {"mirror"}
    assert load_config(path) == Config()


def test_the_default_location_is_used_when_no_path_is_given(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATMAN_CONFIG", str(tmp_path / "deep" / "config.toml"))
    assert save_config(Config(author="Me")) == tmp_path / "deep" / "config.toml"
    assert load_config() == Config(author="Me")


def test_saving_replaces_the_file_as_a_whole(tmp_path: Path) -> None:
    path = save_config(Config(author="First", project="one"), tmp_path / "config.toml")
    save_config(Config(author="Second"), path)

    assert load_config(path) == Config(author="Second")
    assert [item.name for item in tmp_path.iterdir()] == ["config.toml"]  # no temporary file is left behind


def test_the_environment_overrides_the_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = save_config(
        Config(local=tmp_path / "a", remote=tmp_path / "b", author="File", host="FILEHOST", project="from-file"),
        tmp_path / "config.toml",
    )
    monkeypatch.setenv("DATMAN_LOCAL", str(tmp_path / "env-local"))
    monkeypatch.setenv("DATMAN_REMOTE", str(tmp_path / "env-remote"))
    monkeypatch.setenv("DATMAN_AUTHOR", "Environment")
    monkeypatch.setenv("DATMAN_PROJECT", "from-env")

    assert load_config(path) == Config(
        local=tmp_path / "env-local",
        remote=tmp_path / "env-remote",
        author="Environment",
        host="FILEHOST",
        project="from-env",
    )


def test_the_environment_alone_is_enough_and_empty_variables_count_as_unset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATMAN_CONFIG", str(tmp_path / "absent.toml"))
    monkeypatch.setenv("DATMAN_LOCAL", str(tmp_path / "data"))
    monkeypatch.setenv("DATMAN_AUTHOR", "   ")

    assert load_config() == Config(local=tmp_path / "data")


def test_a_tilde_in_a_path_means_the_home_folder(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "config.toml"
    path.write_text('local = "~/data"\nremote = "~"\n', encoding="utf-8")
    assert load_config(path) == Config(local=home / "data", remote=home)

    monkeypatch.setenv("DATMAN_REMOTE", "~/mirror")
    assert load_config(path).remote == home / "mirror"

    (home / "settings.toml").write_text('author = "At home"\n', encoding="utf-8")
    monkeypatch.setenv("DATMAN_CONFIG", "~/settings.toml")
    assert load_config().author == "At home"
    assert load_config(Path("~/settings.toml")).author == "At home"


def test_a_hand_written_file_may_use_single_quotes_comments_and_a_byte_order_mark(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_bytes(
        b"\xef\xbb\xbf# written in an editor\r\n"
        b"local = 'D:\\data\\store'   # single quotes keep backslashes\r\n"
        b'author = "Ruiheng Yin"\r\nmirror = false\r\nfuture_option = 3\r\n'
    )
    loaded = load_config(path)

    assert loaded == Config(local=Path("D:\\data\\store"), author="Ruiheng Yin", mirror=False)


@pytest.mark.parametrize(
    "text",
    [
        'local = "D:\\data"',  # the classic: a backslash in a basic string
        "local = ",
        "local = 5",
        "remote = true",
        "author = 3",
        "host = ['a']",
        'mirror = "yes"',
        "mirror = 1",
        'project = "not a valid name"',
        'project = "../escape"',
        'project = "_hidden"',
        'local = "D:\\temp"',  # valid TOML, but \t is a tab
    ],
)
def test_an_invalid_file_is_reported_with_its_name(tmp_path: Path, text: str) -> None:
    path = tmp_path / "broken.toml"
    path.write_text(text + "\n", encoding="utf-8")

    with pytest.raises(ConfigError, match="broken.toml"):
        load_config(path)


def test_the_message_for_a_backslash_path_says_how_to_write_it(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('remote = "S:\\sun\\Data-Storage"\n', encoding="utf-8")

    with pytest.raises(ConfigError, match="single quotes"):
        load_config(path)


def test_an_unreadable_file_is_reported_with_its_name(tmp_path: Path) -> None:
    (tmp_path / "config.toml").mkdir()  # a folder where the file should be
    with pytest.raises(ConfigError, match="config.toml"):
        load_config(tmp_path / "config.toml")

    (tmp_path / "binary.toml").write_bytes(b"\xff\xfe\x00not text")
    with pytest.raises(ConfigError, match="binary.toml"):
        load_config(tmp_path / "binary.toml")


def test_an_invalid_value_in_the_environment_names_the_variable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATMAN_PROJECT", "no spaces allowed")
    with pytest.raises(ConfigError, match="DATMAN_PROJECT"):
        load_config(tmp_path / "absent.toml")


def test_an_invalid_project_is_not_saved(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="project"):
        save_config(Config(project="not valid!"), tmp_path / "config.toml")
    assert not (tmp_path / "config.toml").exists()


def test_a_file_that_cannot_be_written_is_reported_with_its_name(tmp_path: Path) -> None:
    (tmp_path / "blocker").write_text("a file, not a folder", encoding="utf-8")
    with pytest.raises(ConfigError, match="blocker"):
        save_config(Config(author="Me"), tmp_path / "blocker" / "config.toml")


# --- project detection --------------------------------------------------------------------


def test_a_git_folder_names_the_project(tmp_path: Path) -> None:
    project = tmp_path / "exp-cavity_scan"
    (project / ".git").mkdir(parents=True)
    (project / "analysis" / "deep").mkdir(parents=True)

    assert detect_project(project) == ("exp-cavity_scan", project.resolve())
    assert detect_project(project / "analysis" / "deep") == ("exp-cavity_scan", project.resolve())


def test_a_git_file_counts_as_well(tmp_path: Path) -> None:
    worktree = tmp_path / "sim-worktree"
    worktree.mkdir()
    (worktree / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")  # worktrees and submodules

    assert detect_project(worktree) == ("sim-worktree", worktree.resolve())


def test_datman_toml_names_the_project(tmp_path: Path) -> None:
    project = tmp_path / "some folder (2)"
    (project / "notebooks").mkdir(parents=True)
    (project / "datman.toml").write_text('project = "sim-tantala_nanobeam"\n', encoding="utf-8")

    assert detect_project(project / "notebooks") == ("sim-tantala_nanobeam", project.resolve())


def test_datman_toml_wins_over_git_in_the_same_folder(tmp_path: Path) -> None:
    project = tmp_path / "sim-tantala_nanobeam-backup"
    (project / ".git").mkdir(parents=True)
    (project / "datman.toml").write_text('project = "sim-tantala_nanobeam"\n', encoding="utf-8")

    assert detect_project(project) == ("sim-tantala_nanobeam", project.resolve())


def test_the_nearest_marker_decides(tmp_path: Path) -> None:
    outer = tmp_path / "outer"
    (outer / ".git").mkdir(parents=True)
    (outer / "datman.toml").write_text('project = "outer-project"\n', encoding="utf-8")
    repository = outer / "inner-repo"
    (repository / ".git").mkdir(parents=True)
    part = outer / "part"
    part.mkdir()
    (part / "datman.toml").write_text('project = "inner-part"\n', encoding="utf-8")

    assert detect_project(repository) == ("inner-repo", repository.resolve())
    assert detect_project(part) == ("inner-part", part.resolve())
    assert detect_project(outer) == ("outer-project", outer.resolve())


def test_a_datman_toml_without_a_project_does_not_decide(tmp_path: Path) -> None:
    project = tmp_path / "exp-demo"
    (project / ".git").mkdir(parents=True)
    (project / "sub").mkdir()
    (project / "datman.toml").write_text("# nothing here yet\n", encoding="utf-8")
    (project / "sub" / "datman.toml").write_text('other = "setting"\n', encoding="utf-8")

    assert detect_project(project / "sub") == ("exp-demo", project.resolve())


def test_the_start_may_be_a_file_and_defaults_to_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "exp-demo"
    (project / ".git").mkdir(parents=True)
    (project / "scan.py").write_text("pass\n", encoding="utf-8")

    assert detect_project(project / "scan.py") == ("exp-demo", project.resolve())
    monkeypatch.chdir(project)
    assert detect_project() == ("exp-demo", project.resolve())


@pytest.mark.parametrize("line", ['project = "not valid"', 'project = "-leading-dash"', "project = 7", 'project = ""'])
def test_an_invalid_project_in_datman_toml_is_rejected_with_the_file_name(tmp_path: Path, line: str) -> None:
    (tmp_path / "datman.toml").write_text(line + "\n", encoding="utf-8")

    with pytest.raises(ConfigError, match="datman.toml"):
        detect_project(tmp_path)


def test_a_broken_datman_toml_is_rejected_with_the_file_name(tmp_path: Path) -> None:
    (tmp_path / "datman.toml").write_text("project = exp-demo\n", encoding="utf-8")  # the quotes are missing

    with pytest.raises(ConfigError, match="datman.toml"):
        detect_project(tmp_path)


def test_a_repository_whose_folder_name_cannot_be_a_project_is_not_detected(tmp_path: Path) -> None:
    repository = tmp_path / "my experiment (final)"
    (repository / ".git").mkdir(parents=True)

    with pytest.warns(DatmanWarning, match="datman.toml"):
        assert detect_project(repository) is None

    (repository / "datman.toml").write_text('project = "my-experiment"\n', encoding="utf-8")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert detect_project(repository) == ("my-experiment", repository.resolve())


def test_no_marker_up_to_the_filesystem_root_means_no_project(tmp_path: Path) -> None:
    if has_project_above(tmp_path / "x"):
        pytest.skip("the temporary folder itself lies inside a project")
    (tmp_path / "plain" / "folder").mkdir(parents=True)

    assert detect_project(tmp_path / "plain" / "folder") is None
    assert detect_project(tmp_path / "does" / "not" / "exist") is None


# --- provenance ---------------------------------------------------------------------------

KEYS = ["repo", "commit", "dirty", "script", "python", "datman", "platform"]


def git(folder: Path, *arguments: str) -> str:
    """Run git for a test repository, independent of the user's own git settings."""
    identity = ["-c", "user.name=Tester", "-c", "user.email=tester@example.com", "-c", "commit.gpgsign=false"]
    done = subprocess.run(
        ["git", *identity, *arguments], cwd=folder, check=True, capture_output=True, text=True, timeout=60
    )
    return done.stdout.strip()


@pytest.fixture
def repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A real git repository with one commit and an origin that carries credentials."""
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    (tmp_path / "gitconfig").write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    folder = tmp_path / "exp-cavity_scan"
    (folder / "analysis").mkdir(parents=True)
    (folder / "scan.py").write_text("print('scan')\n", encoding="utf-8")
    git(folder, "init", "--quiet")
    git(folder, "add", "scan.py")
    git(folder, "commit", "--quiet", "-m", "first")
    git(folder, "remote", "add", "origin", "https://ruiheng:s3cret-token@example.com/lab/exp-cavity_scan.git")
    return folder


def test_provenance_of_a_real_repository(repository: Path) -> None:
    source = collect_source(repository / "analysis")

    assert list(source) == KEYS
    assert source["repo"] == "https://example.com/lab/exp-cavity_scan.git"
    assert source["commit"] == git(repository, "rev-parse", "HEAD") and len(source["commit"]) == 40
    assert source["dirty"] is False
    assert source["python"] == platform.python_version()
    assert source["datman"] == datman.__version__
    assert source["platform"] == f"{platform.system()}-{platform.release()}"


def test_dirty_means_that_tracked_files_differ_from_the_commit(repository: Path) -> None:
    (repository / "notes-untracked.txt").write_text("scratch\n", encoding="utf-8")
    assert collect_source(repository)["dirty"] is False

    (repository / "scan.py").write_text("print('changed')\n", encoding="utf-8")
    assert collect_source(repository)["dirty"] is True


def test_a_repository_without_origin_or_commit_gives_none(repository: Path, tmp_path: Path) -> None:
    git(repository, "remote", "remove", "origin")
    source = collect_source(repository)
    assert source["repo"] is None and len(source["commit"]) == 40

    empty = tmp_path / "fresh"
    empty.mkdir()
    git(empty, "init", "--quiet")
    source = collect_source(empty)
    assert (source["repo"], source["commit"], source["dirty"]) == (None, None, None)


def test_git_gets_at_most_three_short_calls_without_a_shell(repository: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict] = []
    run = subprocess.run

    def spy(command, **options):
        calls.append({"command": command, **options})
        return run(command, **options)

    monkeypatch.setattr(config.subprocess, "run", spy)
    collect_source(repository)

    assert 1 <= len(calls) <= 3
    for call in calls:
        assert call["command"][0] == "git" and isinstance(call["command"], list)
        assert not call.get("shell") and 0 < call["timeout"] <= 5


def test_outside_any_repository_git_is_not_even_started(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if has_project_above(tmp_path / "x"):
        pytest.skip("the temporary folder itself lies inside a project")

    def forbidden(*_arguments, **_options):
        raise AssertionError("git must not be started outside a repository")

    monkeypatch.setattr(config.subprocess, "run", forbidden)
    source = collect_source(tmp_path)

    assert list(source) == KEYS
    assert (source["repo"], source["commit"], source["dirty"]) == (None, None, None)
    assert source["python"] == platform.python_version() and source["datman"] == datman.__version__
    assert isinstance(source["platform"], str) and source["platform"]


@pytest.mark.parametrize(
    "failure",
    [FileNotFoundError("git"), PermissionError("git"), subprocess.TimeoutExpired("git", 2.0), RuntimeError("boom")],
)
def test_a_missing_slow_or_failing_git_never_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    (tmp_path / "exp-demo" / ".git").mkdir(parents=True)

    def broken(*_arguments, **_options):
        raise failure

    monkeypatch.setattr(config.subprocess, "run", broken)
    source = collect_source(tmp_path / "exp-demo")

    assert (source["repo"], source["commit"], source["dirty"]) == (None, None, None)
    assert source["python"] == platform.python_version()


def test_git_reporting_failure_gives_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "exp-demo" / ".git").mkdir(parents=True)  # not a real repository: git exits with an error

    def failing(command, **_options):
        return subprocess.CompletedProcess(command, 128, stdout="", stderr="fatal: not a git repository")

    monkeypatch.setattr(config.subprocess, "run", failing)
    source = collect_source(tmp_path / "exp-demo")
    assert (source["repo"], source["commit"], source["dirty"]) == (None, None, None)


def test_collect_source_never_raises_whatever_breaks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "datman.toml").write_text("this is not toml at all [\n", encoding="utf-8")
    assert list(collect_source(tmp_path)) == KEYS  # a broken datman.toml is detect_project's business, not ours

    def broken(*_arguments, **_options):
        raise RuntimeError("everything is on fire")

    for name in ("_upwards", "_running_file", "_version"):
        monkeypatch.setattr(config, name, broken)
    monkeypatch.setattr(config.platform, "python_version", broken)
    monkeypatch.setattr(config.platform, "system", broken)

    assert collect_source(tmp_path) == dict.fromkeys(KEYS)


@pytest.mark.parametrize(
    ("url", "cleaned"),
    [
        ("https://github.com/user/repo.git", "https://github.com/user/repo.git"),
        ("https://user:password@github.com/user/repo.git", "https://github.com/user/repo.git"),
        ("https://ghp_0123456789abcdef@github.com/user/repo", "https://github.com/user/repo"),
        ("https://x-access-token:ghs_secret@github.com/user/repo.git", "https://github.com/user/repo.git"),
        ("http://user:p@ss:w0rd@host.example:8080/r.git", "http://host.example:8080/r.git"),
        ("HTTPS://User:Secret@Example.com/r.git", "HTTPS://Example.com/r.git"),
        ("ssh://git@github.com/user/repo.git", "ssh://git@github.com/user/repo.git"),
        ("ssh://deploy:hunter2@server.example/srv/repo.git", "ssh://deploy@server.example/srv/repo.git"),
        ("git@github.com:user/repo.git", "git@github.com:user/repo.git"),
        ("https://example.com/path/with@sign.git", "https://example.com/path/with@sign.git"),
        ("C:/Users/someone/repos/project.git", "C:/Users/someone/repos/project.git"),
        ("../relative/remote", "../relative/remote"),
    ],
)
def test_credentials_are_removed_from_the_origin_url(url: str, cleaned: str) -> None:
    assert config._without_credentials(url) == cleaned


# --- the running script or notebook -------------------------------------------------------


@pytest.fixture
def project(tmp_path: Path) -> Path:
    folder = tmp_path / "exp-cavity_scan"
    (folder / ".git").mkdir(parents=True)
    (folder / "analysis").mkdir()
    return folder


@pytest.fixture
def no_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """The script tests are not about git: keep them from starting it."""
    monkeypatch.setattr(config, "_git", lambda *_arguments: None)


def fake_ipython(monkeypatch: pytest.MonkeyPatch, **user_namespace: object) -> None:
    """Pretend that IPython is running with these variables in the user's namespace."""
    shell = types.SimpleNamespace(user_ns=dict(user_namespace))
    monkeypatch.setitem(sys.modules, "IPython", types.SimpleNamespace(get_ipython=lambda: shell))


def test_a_plain_script_is_named_relative_to_its_project(
    project: Path, no_git: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delitem(sys.modules, "IPython", raising=False)
    monkeypatch.setattr(sys.modules["__main__"], "__file__", str(project / "analysis" / "run_scan.py"), raising=False)

    assert collect_source(project)["script"] == "analysis/run_scan.py"
    assert collect_source(project / "analysis")["script"] == "analysis/run_scan.py"


def test_a_script_outside_the_project_keeps_its_full_path(
    project: Path, tmp_path: Path, no_git: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delitem(sys.modules, "IPython", raising=False)
    elsewhere = tmp_path / "tools" / "batch.py"
    monkeypatch.setattr(sys.modules["__main__"], "__file__", str(elsewhere), raising=False)

    assert collect_source(project)["script"] == elsewhere.resolve().as_posix()


def test_a_vs_code_notebook_is_found_through_the_ipython_namespace(
    project: Path, no_git: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_ipython(monkeypatch, __vsc_ipynb_file__=str(project / "analysis" / "cavity_scan.ipynb"))
    monkeypatch.setenv("JPY_SESSION_NAME", str(project / "other.ipynb"))  # the more specific source wins

    assert collect_source(project)["script"] == "analysis/cavity_scan.ipynb"


def test_a_jupyter_notebook_is_found_through_the_session_name(
    project: Path, no_git: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_ipython(monkeypatch)  # a kernel: IPython runs, and __main__ has no file
    monkeypatch.delattr(sys.modules["__main__"], "__file__", raising=False)
    monkeypatch.setenv("JPY_SESSION_NAME", str(project / "lab.ipynb"))

    assert collect_source(project)["script"] == "lab.ipynb"


def test_a_script_started_from_a_notebook_is_not_mistaken_for_the_notebook(
    project: Path, no_git: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delitem(sys.modules, "IPython", raising=False)
    monkeypatch.setenv("JPY_SESSION_NAME", str(project / "launcher.ipynb"))  # inherited from the kernel
    monkeypatch.setattr(sys.modules["__main__"], "__file__", str(project / "worker.py"), raising=False)

    assert collect_source(project)["script"] == "worker.py"


def test_the_command_line_is_the_last_resort_but_never_names_a_kernel_launcher(
    project: Path, no_git: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    launched = project / "tool.py"
    launched.write_text("pass\n", encoding="utf-8")
    monkeypatch.delitem(sys.modules, "IPython", raising=False)
    monkeypatch.delattr(sys.modules["__main__"], "__file__", raising=False)
    monkeypatch.setattr(sys, "argv", [str(launched), "--flag"])
    assert collect_source(project)["script"] == "tool.py"

    monkeypatch.setattr(sys, "argv", ["-c"])
    assert collect_source(project)["script"] is None

    monkeypatch.setattr(sys, "argv", [str(launched)])
    fake_ipython(monkeypatch)  # inside a kernel, argv[0] is the kernel's launcher
    assert collect_source(project)["script"] is None


def test_ipython_is_never_imported_to_find_the_script(project: Path, no_git: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delitem(sys.modules, "IPython", raising=False)
    collect_source(project)
    assert "IPython" not in sys.modules


def test_environment_is_left_alone(repository: Path) -> None:
    before = dict(os.environ)
    collect_source(repository)
    assert dict(os.environ) == before


def test_the_update_check_is_on_unless_switched_off(tmp_path: Path) -> None:
    path = save_config(Config(check_updates=False), tmp_path / "config.toml")
    assert "check_updates = false" in path.read_text(encoding="utf-8")
    assert load_config(path).check_updates is False
    path.write_text('check_updates = "no"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="check_updates must be true or false"):
        load_config(path)


def test_a_project_name_is_pinned_once_and_survives_a_rename(tmp_path: Path) -> None:
    from datman.config import pin_project

    repo = tmp_path / "exp-old_name"
    (repo / ".git").mkdir(parents=True)
    (repo / "analysis").mkdir()
    name, path, written = pin_project(repo / "analysis")
    assert (name, path, written) == ("exp-old_name", repo / "datman.toml", True)
    assert tomllib.loads(path.read_text(encoding="utf-8")) == {"project": "exp-old_name"}
    assert pin_project(repo) == ("exp-old_name", path, False)
    with pytest.raises(ConfigError, match="already names this project"):
        pin_project(repo, "other")

    renamed = repo.rename(tmp_path / "exp-new_name")
    assert detect_project(renamed / "analysis") == ("exp-old_name", renamed)


def test_pinning_keeps_what_a_datman_toml_already_says(tmp_path: Path) -> None:
    from datman.config import pin_project

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "datman.toml").write_text("# settings of this project", encoding="utf-8")
    assert pin_project(repo, "chosen")[0] == "chosen"
    assert (repo / "datman.toml").read_text(encoding="utf-8") == '# settings of this project\nproject = "chosen"\n'
    (tmp_path / "plain").mkdir()
    with pytest.raises(ConfigError, match="not a valid project name"):
        pin_project(tmp_path / "plain", "bad name")
    assert not (tmp_path / "plain" / "datman.toml").exists()


def test_saving_under_a_folder_name_says_once_how_to_pin_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "exp-thing"
    (repo / ".git").mkdir(parents=True)
    monkeypatch.chdir(repo)
    store = datman.Store(tmp_path / "local", author="A", host="h").init()
    with pytest.warns(DatmanWarning, match="datman init"):
        store.save("first", {"a.txt": "x"})
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        store.save("second", {"a.txt": "x"})  # once per process
        monkeypatch.setattr(datman.config, "_hinted", set())
        store.save("named", {"a.txt": "x"}, project="explicit")  # an explicit name needs no hint
        (repo / "datman.toml").write_text('project = "exp-thing"\n', encoding="utf-8")
        assert store.save("pinned", {"a.txt": "x"}).project == "exp-thing"


# --- folders as people type them -----------------------------------------------------------

windows_only = pytest.mark.skipif(os.name != "nt", reason="drive letters and Git Bash are matters of Windows")


@windows_only
@pytest.mark.parametrize(
    ("typed", "meant"),
    [
        ("D:/Data-Storage", "D:/Data-Storage"),
        ("D:\\Data-Storage", "D:/Data-Storage"),
        ("/d/Data-Storage", "D:/Data-Storage"),  # the way Git Bash shows that folder
        ("/s/group/someone/Data-Storage", "S:/group/someone/Data-Storage"),
        ("/cygdrive/d/Data-Storage", "D:/Data-Storage"),
        ("/d", "D:/"),
        ("//server/share/Data-Storage", "//server/share/Data-Storage"),
        ("\\\\server\\share\\Data-Storage", "//server/share/Data-Storage"),
        ("  D:/Data-Storage  ", "D:/Data-Storage"),
        ("~/Data-Storage", "~/Data-Storage"),  # the caller expands it
        ("data/local", "data/local"),  # relative: for the caller to accept or refuse
    ],
)
def test_a_typed_folder_is_read_as_it_was_meant(typed: str, meant: str) -> None:
    assert typed_folder(typed) == Path(meant)


@windows_only
@pytest.mark.parametrize(
    ("typed", "complaint"),
    [
        ("D:Data-Storage", "no slash follows 'D:'"),  # what Git Bash leaves of D:\Data-Storage
        ("S:groupsomeoneData-Storage", "no slash follows 'S:'"),
        ("D:", "no slash follows 'D:'"),
        ("/Data-Storage", "names no drive"),
        ("/tmp/data", "names no drive"),  # a path that only Git Bash itself understands
        ("\\serversharedata", "names no drive"),  # what Git Bash leaves of \\server\share\data
    ],
)
def test_a_folder_that_a_shell_has_damaged_is_refused(typed: str, complaint: str) -> None:
    """Windows would take each of these for a folder below wherever the command happens to run."""
    with pytest.raises(ValueError) as refused:
        typed_folder(typed)
    assert complaint in str(refused.value) and f"'{typed}'" in str(refused.value)
    assert "forward slashes" in str(refused.value)


@windows_only
def test_a_folder_may_be_configured_the_way_git_bash_shows_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file = tmp_path / "config.toml"
    file.write_text('local = "/d/Data-Storage"\nremote = "/s/group/Data-Storage"\n', encoding="utf-8")
    loaded = load_config(file)
    assert (loaded.local, loaded.remote) == (Path("D:/Data-Storage"), Path("S:/group/Data-Storage"))
    monkeypatch.setenv("DATMAN_LOCAL", "/e/elsewhere")
    assert load_config(file).local == Path("E:/elsewhere")


RELATIVE = ["data", "./data", "../Data-Storage"]
DAMAGED = ["D:Data-Storage", "S:groupsomeoneData-Storage", "/Data-Storage"] if os.name == "nt" else []


@pytest.mark.parametrize("text", RELATIVE + DAMAGED)
def test_a_configured_folder_must_be_a_full_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    """A data folder that depended on where a script runs would scatter the data of one computer."""
    file = tmp_path / "config.toml"
    file.write_text(f'remote = "{text}"\n', encoding="utf-8")
    with pytest.raises(ConfigError) as refused:
        load_config(file)
    assert str(file) in str(refused.value) and "remote" in str(refused.value) and text in str(refused.value)

    monkeypatch.setenv("DATMAN_LOCAL", text)
    with pytest.raises(ConfigError, match="DATMAN_LOCAL"):
        load_config(tmp_path / "absent.toml")


# --- dirty: does the commit hold the code that ran? -------------------------------------------


def running(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    """Pretend that this script is the one that runs."""
    monkeypatch.delitem(sys.modules, "IPython", raising=False)
    monkeypatch.setattr(sys.modules["__main__"], "__file__", str(path), raising=False)


def test_a_script_that_is_not_committed_yet_makes_the_source_dirty(repository: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A new study saves a result before anybody commits it: the commit alone cannot say what ran."""
    study = repository / "studies" / "2026-12-21_R3-C2_linewidth" / "fit [v2].py"  # brackets: no pattern for git
    study.parent.mkdir(parents=True)
    study.write_text("print('fit')\n", encoding="utf-8")
    running(monkeypatch, study)
    assert collect_source(repository)["dirty"] is True
    assert collect_source(study.parent)["script"] == "studies/2026-12-21_R3-C2_linewidth/fit [v2].py"

    git(repository, "add", "--all")
    git(repository, "commit", "--quiet", "-m", "the study")
    assert collect_source(repository)["dirty"] is False

    study.write_text("print('fit, another window')\n", encoding="utf-8")
    assert collect_source(repository)["dirty"] is True


def test_a_script_that_git_ignores_makes_the_source_dirty(repository: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (repository / ".gitignore").write_text("scratch/\n", encoding="utf-8")
    git(repository, "add", ".gitignore")
    git(repository, "commit", "--quiet", "-m", "ignore scratch")
    (repository / "scratch").mkdir()
    (repository / "scratch" / "try.py").write_text("print('try')\n", encoding="utf-8")
    running(monkeypatch, repository / "scratch" / "try.py")
    assert collect_source(repository)["dirty"] is True


def test_the_committed_script_and_stray_files_leave_the_source_clean(repository: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    running(monkeypatch, repository / "scan.py")
    (repository / "notes-untracked.txt").write_text("scratch\n", encoding="utf-8")
    assert collect_source(repository / "analysis")["dirty"] is False


def test_a_script_outside_the_repository_says_nothing_about_it(repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A tool run from elsewhere is not the repository's code: the commit is still that of the folder."""
    tool = tmp_path / "tools" / "batch.py"
    tool.parent.mkdir()
    tool.write_text("print('batch')\n", encoding="utf-8")
    running(monkeypatch, tool)
    assert collect_source(repository)["dirty"] is False


def test_code_typed_into_a_console_says_nothing_about_it(repository: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    running(monkeypatch, repository / "<stdin>")
    assert collect_source(repository)["dirty"] is False
