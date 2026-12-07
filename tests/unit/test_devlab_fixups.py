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
def settings():
    from support.fixups_world import make_settings
    return make_settings(["devlab"])


@pytest.mark.parametrize(
    ("assignments", "expected"),
    [(["devlab"], DEVLAB_IDS), (["devlab_models"], DEVLAB_IDS), (["llm"], set())],
)
def test_devlab_fixups_follow_assignments(root, assignments, expected):
    from support.fixups_world import make_settings

    from sa_home_devlab.fixups.devlab import devlab_fixups

    ids = {f.id for f in devlab_fixups(make_settings(assignments))}
    assert ids & DEVLAB_IDS == expected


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
def test_subids_check_needs_both_files(root, settings, subuid, subgid, ok):
    from sa_home_devlab.fixups.devlab import SUBGID_FILE, SUBUID_FILE, make_devlab_subids_fixup

    root.files[str(SUBUID_FILE)] = subuid
    root.files[str(SUBGID_FILE)] = subgid
    assert make_devlab_subids_fixup(settings).check() is ok


def test_subids_apply_adds_range_after_highest_taken(root, settings):
    from sa_home_devlab.fixups.devlab import SUBGID_FILE, SUBUID_FILE, make_devlab_subids_fixup

    root.files[str(SUBUID_FILE)] = EXISTING_SUBIDS
    root.files[str(SUBGID_FILE)] = EXISTING_SUBIDS
    make_devlab_subids_fixup(settings).apply()
    span = "231072-296607"
    assert root.sudo_commands("usermod") == [
        ["usermod", "--add-subuids", span, "--add-subgids", span, "devlab"]
    ]


def test_subids_apply_refuses_without_user(root, settings):
    from sa_home_devlab.fixups import FixupError
    from sa_home_devlab.fixups.devlab import make_devlab_subids_fixup

    root.outputs["getent passwd devlab"] = None
    with pytest.raises(FixupError):
        make_devlab_subids_fixup(settings).apply()


def test_user_fixup_creates_system_user_with_home_under_root(root, settings):
    from sa_home_devlab.fixups.devlab import make_devlab_user_fixup

    fixup = make_devlab_user_fixup(settings)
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


def test_linger_check_reads_linger_dir(root, settings):
    from sa_home_devlab.fixups.devlab import make_devlab_linger_fixup

    fixup = make_devlab_linger_fixup(settings)
    assert fixup.check() is False
    fixup.apply()
    assert root.sudo_commands("loginctl") == [["loginctl", "enable-linger", "devlab"]]
    root.files["/var/lib/systemd/linger/devlab"] = ""
    assert fixup.check() is True


def test_sudoers_fixup_installs_exact_wrapper_and_snippet(root, settings, monkeypatch):
    from sa_home_devlab.fixups.devlab import (
        DEVLAB_SUDOERS_FILE,
        DEVLAB_WRAPPER_PATH,
        make_devlab_sudoers_fixup,
    )
    from sa_home_devlab.fixups.privileged import SUDOERS_DIR

    monkeypatch.setattr("sa_home_devlab.fixups.devlab.getuser", lambda: "testuser")
    fixup = make_devlab_sudoers_fixup(settings)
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


def test_cpu_weight_fixup_writes_dropin_for_the_devlab_user_slice(root, settings):
    from sa_home_devlab.fixups.devlab import make_devlab_cpu_weight_fixup

    root.outputs["id -u devlab"] = "991\n"
    fixup = make_devlab_cpu_weight_fixup(settings)
    dropin = "/etc/systemd/system/user-991.slice.d/50-sa-home-devlab.conf"
    assert fixup.check() is False
    fixup.apply()
    assert root.installed[dropin] == "[Slice]\nCPUWeight=10\n"
    assert root.sudo_commands("systemctl") == [["systemctl", "daemon-reload"]]
    assert fixup.check() is True
    root.files[dropin] = "[Slice]\nCPUWeight=100\n"
    assert fixup.check() is False


def test_cpu_weight_fixup_needs_the_user(root, settings):
    from sa_home_devlab.fixups import FixupError
    from sa_home_devlab.fixups.devlab import make_devlab_cpu_weight_fixup

    root.outputs["id -u devlab"] = None
    fixup = make_devlab_cpu_weight_fixup(settings)
    assert fixup.check() is False
    with pytest.raises(FixupError):
        fixup.apply()


DELEGATE_DROPIN = "/etc/systemd/system/user@991.service.d/50-sa-home-devlab-delegate.conf"
CONTROLLERS = "/sys/fs/cgroup/user.slice/user-991.slice/user@991.service/cgroup.controllers"


def test_delegate_fixup_writes_dropin_and_restarts_the_user_manager(root, settings):
    from sa_home_devlab.fixups.devlab import make_devlab_delegate_fixup

    root.outputs["id -u devlab"] = "991\n"
    root.files[CONTROLLERS] = "cpu memory pids\n"
    fixup = make_devlab_delegate_fixup(settings)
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


def test_delegate_fixup_starts_manager_that_did_not_come_up(root, settings):
    from sa_home_devlab.fixups.devlab import make_devlab_delegate_fixup

    root.outputs["id -u devlab"] = "991\n"
    fixup = make_devlab_delegate_fixup(settings)
    fixup.apply()
    assert ["systemctl", "start", "user@991.service"] in root.sudo_commands("systemctl")
    root.calls.clear()
    root.active_units.add("user@991.service")
    fixup.apply()
    assert ["systemctl", "start", "user@991.service"] not in root.sudo_commands("systemctl")


def test_delegate_fixup_needs_the_user(root, settings):
    from sa_home_devlab.fixups import FixupError
    from sa_home_devlab.fixups.devlab import make_devlab_delegate_fixup

    root.outputs["id -u devlab"] = None
    fixup = make_devlab_delegate_fixup(settings)
    assert fixup.check() is False
    with pytest.raises(FixupError):
        fixup.apply()


def test_wrapper_content_has_pause_subcommands(settings):
    from sa_home_devlab.fixups.devlab import devlab_wrapper_content

    content = devlab_wrapper_content(settings)
    assert "pause|unpause)" in content and "interrupt)" in content
