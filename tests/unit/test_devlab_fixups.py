import json
import os
import subprocess
from pathlib import Path

import pytest

EXISTING_SUBIDS = "user1:100000:65536\nuser2:165536:65536\n"
DEVLAB_IDS = {
    "install-podman",
    "devlab-user",
    "devlab-subids",
    "devlab-linger",
    "devlab-cpu-weight",
    "devlab-delegate",
    "devlab-sudoers",
}


@pytest.fixture
def root(monkeypatch):
    from support.fixups_world import FakeRoot
    return FakeRoot(monkeypatch)


@pytest.fixture
def config():
    from support.fixups_world import make_config

    return make_config()


@pytest.mark.parametrize(
    ("assignments", "expected"),
    [(["devlab"], DEVLAB_IDS), (["devlab_models"], DEVLAB_IDS), (["llm"], set())],
)
def test_plugin_gives_fix_command_its_fixups_by_assignment(tmp_path, assignments, expected):
    from sa_home_node.config import load_config
    from sa_home_node.fixups.core import FixupContext
    from sa_home_node.fixups.registry import collect
    from sa_home_node.host import current

    from sa_home_devlab import PLUGIN

    config_path = tmp_path / "config.toml"
    config_path.write_text(
        f'[node]\nid = "n1"\nassignments = {json.dumps(assignments)}\n', encoding="utf-8"
    )
    ctx = FixupContext.build(load_config(config_path), current(), [PLUGIN])

    assert {fixup.id for fixup in collect(ctx, [PLUGIN])} & DEVLAB_IDS == expected


def test_subid_parsing_on_existing_content():
    from sa_home_devlab.fixups.devlab import SUBID_FIRST, next_free_subid, subid_owners

    assert subid_owners(EXISTING_SUBIDS) == {"user1", "user2"}
    assert next_free_subid(EXISTING_SUBIDS, "") == 231072
    assert next_free_subid("", "") == SUBID_FIRST


@pytest.mark.parametrize(
    ("subuid", "subgid", "ok"),
    [
        (EXISTING_SUBIDS, EXISTING_SUBIDS, False),
        (EXISTING_SUBIDS + "devlab:231072:65536\n", EXISTING_SUBIDS, False),
        (EXISTING_SUBIDS + "devlab:231072:65536\n", EXISTING_SUBIDS + "devlab:231072:65536\n", True),
    ],
)
def test_subids_check_needs_both_files(root, config, subuid, subgid, ok):
    from sa_home_devlab.fixups.devlab import SUBGID_FILE, SUBUID_FILE, make_devlab_subids_fixup

    root.files[str(SUBUID_FILE)] = subuid
    root.files[str(SUBGID_FILE)] = subgid
    assert make_devlab_subids_fixup(config).check() is ok


def test_subids_apply_adds_range_after_highest_taken(root, config):
    from sa_home_devlab.fixups.devlab import SUBGID_FILE, SUBUID_FILE, make_devlab_subids_fixup

    root.files[str(SUBUID_FILE)] = EXISTING_SUBIDS
    root.files[str(SUBGID_FILE)] = EXISTING_SUBIDS
    make_devlab_subids_fixup(config).apply()
    span = "231072-296607"
    assert root.sudo_commands("usermod") == [
        ["usermod", "--add-subuids", span, "--add-subgids", span, "devlab"]
    ]


def test_subids_apply_refuses_without_user(root, config):
    from sa_home_devlab.fixups import FixupError
    from sa_home_devlab.fixups.devlab import make_devlab_subids_fixup

    root.outputs["getent passwd devlab"] = None
    with pytest.raises(FixupError):
        make_devlab_subids_fixup(config).apply()


def test_user_fixup_creates_system_user_with_home_under_root(root, config):
    from sa_home_devlab.fixups.devlab import make_devlab_user_fixup

    fixup = make_devlab_user_fixup(config)
    root.outputs["getent passwd devlab"] = None
    assert fixup.check() is False
    fixup.apply()
    assert root.sudo_commands("install") == [
        ["install", "-d", "-m", "0755", "/models/sa-home/devlab"]
    ]
    assert root.sudo_commands("useradd") == [
        [
            "useradd",
            "--system",
            "--user-group",
            "--create-home",
            "--home-dir",
            "/models/sa-home/devlab/home",
            "--shell",
            "/usr/sbin/nologin",
            "devlab",
        ]
    ]


def test_linger_check_reads_linger_dir(root, config):
    from sa_home_devlab.fixups.devlab import make_devlab_linger_fixup

    fixup = make_devlab_linger_fixup(config)
    assert fixup.check() is False
    fixup.apply()
    assert root.sudo_commands("loginctl") == [["loginctl", "enable-linger", "devlab"]]
    root.files["/var/lib/systemd/linger/devlab"] = ""
    assert fixup.check() is True


def test_sudoers_fixup_installs_exact_wrapper_and_snippet(root, config, monkeypatch):
    from sa_home_devlab.fixups.devlab import (
        DEVLAB_SUDOERS_FILE,
        DEVLAB_WRAPPER_PATH,
        make_devlab_sudoers_fixup,
    )
    from sa_home_devlab.fixups.privileged import SUDOERS_DIR

    monkeypatch.setattr("sa_home_devlab.fixups.devlab.getuser", lambda: "testuser")
    fixup = make_devlab_sudoers_fixup(config)
    assert fixup.check() is False
    fixup.apply()
    assert fixup.check() is True
    wrapper = root.installed[str(DEVLAB_WRAPPER_PATH)]
    assert wrapper.startswith("#!/bin/sh\nset -eu\n")
    assert "export HOME=/models/sa-home/devlab/home\n" in wrapper
    assert "--network none" in wrapper
    assert root.installed[str(SUDOERS_DIR / DEVLAB_SUDOERS_FILE)] == (
        "testuser ALL=(devlab) NOPASSWD: /usr/local/libexec/sa-home-devlab *\n"
    )


@pytest.mark.parametrize(("missing", "ok"), [(set(), True), ({"podman"}, False)])
def test_podman_check_needs_podman_and_newuidmap(root, missing, ok):
    from sa_home_devlab.fixups.devlab import INSTALL_PODMAN

    root.missing_tools = missing
    assert INSTALL_PODMAN.check() is ok


def test_cpu_weight_fixup_writes_dropin_for_the_devlab_user_slice(root, config):
    from sa_home_devlab.fixups.devlab import make_devlab_cpu_weight_fixup

    root.outputs["id -u devlab"] = "991\n"
    fixup = make_devlab_cpu_weight_fixup(config)
    dropin = "/etc/systemd/system/user-991.slice.d/50-sa-home-devlab.conf"
    assert fixup.check() is False
    fixup.apply()
    assert root.installed[dropin] == "[Slice]\nCPUWeight=10\n"
    assert root.sudo_commands("systemctl") == [["systemctl", "daemon-reload"]]
    assert fixup.check() is True
    root.files[dropin] = "[Slice]\nCPUWeight=100\n"
    assert fixup.check() is False


def test_cpu_weight_fixup_needs_the_user(root, config):
    from sa_home_devlab.fixups import FixupError
    from sa_home_devlab.fixups.devlab import make_devlab_cpu_weight_fixup

    root.outputs["id -u devlab"] = None
    fixup = make_devlab_cpu_weight_fixup(config)
    assert fixup.check() is False
    with pytest.raises(FixupError):
        fixup.apply()


DELEGATE_DROPIN = "/etc/systemd/system/user@991.service.d/50-sa-home-devlab-delegate.conf"
CONTROLLERS = "/sys/fs/cgroup/user.slice/user-991.slice/user@991.service/cgroup.controllers"


def test_delegate_fixup_writes_dropin_and_restarts_the_user_manager(root, config):
    from sa_home_devlab.fixups.devlab import make_devlab_delegate_fixup

    root.outputs["id -u devlab"] = "991\n"
    root.files[CONTROLLERS] = "cpu memory pids\n"
    fixup = make_devlab_delegate_fixup(config)
    assert fixup.check() is False
    fixup.apply()
    assert root.installed[DELEGATE_DROPIN] == "[Service]\nDelegate=cpu cpuset io memory pids\n"
    assert root.sudo_commands("systemctl")[:2] == [
        ["systemctl", "daemon-reload"],
        ["systemctl", "restart", "user@991.service"],
    ]
    assert fixup.check() is False
    root.files[CONTROLLERS] = "cpu cpuset io memory pids\n"
    assert fixup.check() is True
    root.files[DELEGATE_DROPIN] = "[Service]\nDelegate=yes\n"
    assert fixup.check() is False


def test_delegate_fixup_starts_manager_that_did_not_come_up(root, config):
    from sa_home_devlab.fixups.devlab import make_devlab_delegate_fixup

    root.outputs["id -u devlab"] = "991\n"
    fixup = make_devlab_delegate_fixup(config)
    fixup.apply()
    assert ["systemctl", "start", "user@991.service"] in root.sudo_commands("systemctl")
    root.calls.clear()
    root.active_units.add("user@991.service")
    fixup.apply()
    assert ["systemctl", "start", "user@991.service"] not in root.sudo_commands("systemctl")


def test_delegate_fixup_needs_the_user(root, config):
    from sa_home_devlab.fixups import FixupError
    from sa_home_devlab.fixups.devlab import make_devlab_delegate_fixup

    root.outputs["id -u devlab"] = None
    fixup = make_devlab_delegate_fixup(config)
    assert fixup.check() is False
    with pytest.raises(FixupError):
        fixup.apply()


def test_wrapper_content_has_pause_subcommands(config):
    from sa_home_devlab.fixups.devlab import devlab_wrapper_content

    content = devlab_wrapper_content(config)
    assert "pause|unpause)" in content and "interrupt)" in content


def _setup_fake_wrapper(tmp_path: Path, podman_body: str = ""):
    from support.fixups_world import make_config

    from sa_home_devlab.fixups.devlab import devlab_wrapper_content

    cfg = make_config()
    cfg.root = str(tmp_path / "root")
    cfg.work_dir = str(tmp_path / "executor")
    home = Path(cfg.root) / "home"
    (home / "work").mkdir(parents=True)
    wrapper = tmp_path / "wrapper.sh"
    wrapper.write_text(devlab_wrapper_content(cfg), encoding="utf-8")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls_log = tmp_path / "podman_calls.jsonl"
    podman = bin_dir / "podman"
    podman.write_text(
        f"#!/usr/bin/env python3\n"
        f"import json, sys\n"
        f"with open({str(calls_log)!r}, 'a', encoding='utf-8') as f:\n"
        f"    f.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        f"{podman_body}\n",
        encoding="utf-8",
    )
    podman.chmod(0o755)
    env = {"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}"}
    return wrapper, calls_log, home, Path(cfg.work_dir) / "proxy", env


def test_wrapper_cli_run_passes_exact_podman_args_with_json_and_spaces(tmp_path: Path):
    wrapper, calls_log, home, proxy_dir, env = _setup_fake_wrapper(tmp_path)
    (home / "cli-homes" / "agy-1").mkdir(parents=True)
    settings_json = '{"permissions":{"deny":["command(*)"]}}'
    prompt_arg = "hello world 'quoted'"
    proc = subprocess.run(
        [
            "sh",
            str(wrapper),
            "cli-run",
            "job-1",
            "agy-1",
            "ext-agy",
            "2.5",
            "4g",
            "--settings",
            settings_json,
            "--note",
            prompt_arg,
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    calls = [json.loads(line) for line in calls_log.read_text(encoding="utf-8").splitlines()]
    assert calls == [
        [
            "run",
            "--rm",
            "-i",
            "--name",
            "devcli-job-1",
            "--network",
            "none",
            "--replace",
            "--cpus",
            "2.5",
            "--memory",
            "4g",
            "--pids-limit",
            "4096",
            "--volume",
            f"{home}/work/job-1:/work",
            "--volume",
            f"{home}/cli-homes/agy-1:/home/agent",
            "--volume",
            f"{proxy_dir}:/run/proxy:ro",
            "--workdir",
            "/work",
            "--read-only",
            "--tmpfs",
            "/tmp",
            "--cap-drop",
            "all",
            "--security-opt",
            "no-new-privileges",
            "devlab/ext-agy",
            "--settings",
            settings_json,
            "--note",
            prompt_arg,
        ]
    ]


@pytest.mark.parametrize(
    "args",
    [
        ["cli-run", "job-1", "agy-1", "ext-agy", "2", "4g", "--help"],
        ["cli-query", "agy-1", "ext-agy", "usage", "--json"],
    ],
)
def test_wrapper_cli_requires_existing_home_unless_login(tmp_path: Path, args: list[str]):
    wrapper, calls_log, home, proxy_dir, env = _setup_fake_wrapper(tmp_path)
    proc = subprocess.run(
        ["sh", str(wrapper), *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 2
    assert "сначала cli-login" in proc.stderr
    assert not calls_log.exists()

    login_proc = subprocess.run(
        ["sh", str(wrapper), "cli-login", "agy-1", "ext-agy"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert login_proc.returncode == 0, login_proc.stderr
    assert (home / "cli-homes" / "agy-1").stat().st_mode & 0o777 == 0o700

    query_proc = subprocess.run(
        ["sh", str(wrapper), "cli-query", "agy-1", "ext-agy", "usage", "--json"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert query_proc.returncode == 0, query_proc.stderr
    calls = [json.loads(line) for line in calls_log.read_text(encoding="utf-8").splitlines()]
    assert calls[0][:10] == [
        "run",
        "--rm",
        "-it",
        "--name",
        "devcli-login-agy-1",
        "--network",
        "none",
        "--replace",
        "--memory",
        "2g",
    ]
    assert "--pids-limit" in calls[0] and calls[0][calls[0].index("--pids-limit") + 1] == "512"
    assert calls[1][:10] == [
        "run",
        "--rm",
        "-i",
        "--name",
        "devcli-query-agy-1",
        "--network",
        "none",
        "--replace",
        "--memory",
        "2g",
    ]
    assert calls[1][-2:] == ["usage", "--json"]
    assert f"{proxy_dir}:/run/proxy:ro" in calls[1]


@pytest.mark.parametrize(
    "args",
    [
        ["cli-run", "../bad", "agy-1", "ext-agy", "2", "4g", "--help"],
        ["cli-run", "job-1", "BadLogin", "ext-agy", "2", "4g", "--help"],
        ["cli-run", "job-1", "agy-1", "ext:tag", "2", "4g", "--help"],
        ["cli-run", "job-1", "agy-1", "ext-agy", "2;rm", "4g", "--help"],
        ["cli-run", "job-1", "agy-1", "ext-agy", "2", "4x", "--help"],
        ["cli-query", "-bad", "ext-agy", "usage"],
        ["cli-login", "agy-1", "bad/tag"],
        ["cli-stop", "job-1", "INT"],
    ],
)
def test_wrapper_cli_rejects_bad_names_and_args(tmp_path: Path, args: list[str]):
    wrapper, calls_log, _, _, env = _setup_fake_wrapper(tmp_path)
    proc = subprocess.run(
        ["sh", str(wrapper), *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 2
    assert not calls_log.exists()


def test_wrapper_sweep_removes_orphaned_devcli_and_pause_ignores_them(tmp_path: Path):
    podman_body = (
        "if sys.argv[1] == 'ps' and '--filter' in sys.argv:\n"
        "    flt = sys.argv[sys.argv.index('--filter') + 1]\n"
        "    if flt == 'name=devlab-':\n"
        "        print('devlab-keep1\\ndevlab-drop1')\n"
        "    elif flt == 'name=devcli-':\n"
        "        print('devcli-keep1\\ndevcli-drop1')\n"
    )
    wrapper, calls_log, _, _, env = _setup_fake_wrapper(tmp_path, podman_body=podman_body)
    proc = subprocess.run(
        ["sh", str(wrapper), "sweep", "keep1"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    calls = [json.loads(line) for line in calls_log.read_text(encoding="utf-8").splitlines()]
    assert ["rm", "--force", "devlab-drop1"] in calls
    assert ["rm", "--force", "devcli-drop1"] in calls
    assert ["rm", "--force", "devlab-keep1"] not in calls
    assert ["rm", "--force", "devcli-keep1"] not in calls

    calls_log.unlink()
    pause_proc = subprocess.run(
        ["sh", str(wrapper), "pause"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert pause_proc.returncode == 0, pause_proc.stderr
    pause_calls = [json.loads(line) for line in calls_log.read_text(encoding="utf-8").splitlines()]
    assert all("name=devcli-" not in call for call in pause_calls)
    assert any("name=devlab-" in call for call in pause_calls)
