"""The updater's rules without the machine: versions, checksums, the release on GitHub, the state
file the TV reads, and whole runs with stand-ins for GitHub, the receiver, flatpak and systemctl."""

import configparser
import hashlib
import io
import json
import os
import subprocess
import tarfile
from pathlib import Path

import couchloom_cast_update as up
import pytest

TAG = "v0.4.0"
BASE = f"{up.DOWNLOADS}{TAG}/"
BUNDLE = "couchloom-cast-0.4.0-x86_64.flatpak"
TARBALL = "couchloom-cast-0.4.0.tar.gz"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def tarball(files: dict[str, str], top: str = "couchloom-cast-0.4.0") -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(f"{top}/{name}" if top else name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


class GitHub:
    """GitHub's latest release and its files, from a dict; records every address asked for."""

    def __init__(self, files: dict[str, bytes], tag: str = TAG, **release):
        self.files, self.asked = files, []
        self.release = {
            "tag_name": tag,
            "assets": [{"name": n, "browser_download_url": f"{up.DOWNLOADS}{tag}/{n}"} for n in files],
            **release,
        }

    def __call__(self, url, accept="application/vnd.github+json"):
        self.asked.append(url)
        if url == up.LATEST:
            return json.dumps(self.release).encode()
        return self.files[url.rsplit("/", 1)[1]]


class Runner:
    """flatpak and systemctl: records each command and answers from `answers` (prefix -> result)."""

    def __init__(self, answers=None):
        self.calls, self.answers = [], answers or {}

    def __call__(self, command, **options):
        self.calls.append(command)
        joined = " ".join(command)
        # the exact command first, then the longest matching prefix (whole words)
        for prefix in sorted(self.answers, key=len, reverse=True):
            if joined == prefix or joined.startswith(prefix + " "):
                code, out = self.answers[prefix]
                return subprocess.CompletedProcess(command, code, out, "")
        return subprocess.CompletedProcess(command, 0, "", "")


def flatpak_places(tmp_path) -> up.Places:
    return up.Places.for_kind(up.FLATPAK, {"HOME": str(tmp_path), "XDG_RUNTIME_DIR": str(tmp_path / "run")})


def user_places(tmp_path, version="0.3.2") -> up.Places:
    places = up.Places.for_kind(up.USER, {"HOME": str(tmp_path), "XDG_RUNTIME_DIR": str(tmp_path / "run")})
    (places.data / "releases" / f"{version}-20261221030000").mkdir(parents=True)
    os.symlink(f"releases/{version}-20261221030000", places.data / "current")
    return places


def world(get, runner=None, busy=lambda sock: None, **extra) -> up.World:
    said = []
    w = up.World(
        get=get,
        runner=runner or Runner(),
        busy=busy,
        sleep=lambda seconds: None,
        clock=lambda: 1_800_000_000.0,
        arch=lambda: "x86_64",
        say=said.append,
        **extra,
    )
    w.said = said
    return w


def state_of(places) -> dict:
    return json.loads((places.folder / "state.json").read_text())


def flatpak_release(bundle=b"the new bundle", sums=None):
    return GitHub({BUNDLE: bundle, f"{BUNDLE}.sha256": (sums or f"{sha(bundle)}  {BUNDLE}\n").encode()})


def flatpak_runner(version="0.3.2"):
    return Runner({"flatpak info": (0, f"Ref: app/x\n     Version: {version}\n     Arch: x86_64\n")})


# -- small rules -------------------------------------------------------------------------------------


def test_versions():
    assert up.parse_version("v0.4.0") == (0, 4, 0) and up.parse_version("0.10.2") == (0, 10, 2)
    for bad in (None, "", "0.4", "latest", "0.4.0-dev", "v0.4.0rc1"):
        assert up.parse_version(bad) is None


def test_a_checksum_must_name_the_file_and_match():
    data = b"bytes"
    assert up.checked(data, f"{sha(data)}  name.tar.gz\n", "name.tar.gz") == data
    assert up.checked(data, f"{sha(data).upper()} *name.tar.gz\n", "name.tar.gz") == data
    for sums in ("", f"{sha(data)}  other.tar.gz", f"{sha(b'other')}  name.tar.gz", "garbage"):
        with pytest.raises(up.UpdateError) as error:
            up.checked(data, sums, "name.tar.gz")
        assert error.value.reason == "checksum"


def test_the_latest_release_and_only_its_own_files():
    github = GitHub({"SHA256SUMS": b""})
    github.release["assets"].append({"name": "evil", "browser_download_url": "https://example.org/evil"})
    github.release["assets"].append({"name": "old", "browser_download_url": f"{up.DOWNLOADS}v0.1.0/old"})
    version, files = up.latest_release(github)
    assert version == "0.4.0" and files == {"SHA256SUMS": f"{BASE}SHA256SUMS"}
    assert github.asked == [up.LATEST]
    for release in (
        {"tag_name": "nightly"},
        {"tag_name": TAG, "draft": True},
        {"tag_name": TAG, "prerelease": True},
        [],
    ):
        with pytest.raises(up.UpdateError) as error:
            up.latest_release(lambda url, release=release: json.dumps(release).encode())
        assert error.value.reason == "no_release"
    with pytest.raises(up.UpdateError, match="Unreadable"):
        up.latest_release(lambda url: b"<html>")


def test_places_for_each_install():
    env = {"HOME": "/home/tv", "XDG_RUNTIME_DIR": "/run/user/1000"}
    flatpak = up.Places.for_kind(up.FLATPAK, env)
    var = Path("/home/tv/.var/app") / up.APP_ID
    assert flatpak.folder == var / "data/couchloom-cast/update"
    assert flatpak.config == var / "config/couchloom-cast"
    assert flatpak.runtime == Path("/run/user/1000/app") / up.APP_ID / "couchloom-cast"
    user = up.Places.for_kind(up.USER, {**env, "XDG_DATA_HOME": "/data", "XDG_CONFIG_HOME": "/conf"})
    assert user.folder == Path("/data/couchloom-cast/update") and user.config == Path("/conf/couchloom-cast")
    assert user.units == Path("/conf/systemd/user") and user.bin == Path("/home/tv/.local/bin")
    assert user.runtime == Path("/run/user/1000/couchloom-cast")
    assert up.Places.for_kind(up.USER, {"HOME": "/home/tv"}).runtime == Path(
        f"/run/user/{os.getuid()}/couchloom-cast"
    )


def test_the_install_kind_comes_from_the_receivers_unit(tmp_path):
    env = {"HOME": str(tmp_path)}
    assert up.install_kind(env) is None
    unit = tmp_path / ".config/systemd/user/couchloom-castd.service"
    unit.parent.mkdir(parents=True)
    unit.write_text(f"ExecStart=/usr/bin/flatpak run --command=couchloom-castd {up.APP_ID}\n")
    assert up.install_kind(env) == up.FLATPAK
    unit.write_text("ExecStart=%h/.local/share/couchloom-cast/current/bin/couchloom-castd\n")
    assert up.install_kind(env) == up.USER
    unit.write_text("ExecStart=/opt/other\n")
    assert up.install_kind(env) is None


def test_the_installed_version(tmp_path):
    flatpak = flatpak_places(tmp_path)
    assert up.installed_version(flatpak, flatpak_runner("0.3.2")) == "0.3.2"
    assert up.installed_version(flatpak, Runner({"flatpak info": (0, "Version: dev\n")})) is None
    assert up.installed_version(flatpak, Runner({"flatpak info": (1, "Version: 0.3.2\n")})) is None
    user = up.Places.for_kind(up.USER, {"HOME": str(tmp_path)})
    assert up.installed_version(user) is None  # no "current" link
    user_places(tmp_path, "0.3.2")
    assert up.installed_version(user) == "0.3.2"
    os.remove(user.data / "current")
    os.symlink("releases/0.0.0-dev-20261221030000", user.data / "current")
    assert up.installed_version(user) is None


def test_the_state_file_is_written_whole_and_merged(tmp_path):
    path = tmp_path / "update/state.json"
    state = up.State(path, lambda: 1_800_000_000.0)
    state.write(phase="checking", version="0.3.2")
    assert json.loads(path.read_text()) == {
        "phase": "checking",
        "phase_at": "2027-01-15T08:00:00Z",
        "version": "0.3.2",
    }
    state.finish("failed", "timer", reason="offline", detail="GitHub unreachable")
    again = up.State(path)
    assert again.values["phase"] == "idle" and again.values["last"]["from"] == "0.3.2"
    assert again.values["last"]["reason"] == "offline" and not list(path.parent.glob(".state.json.*"))
    path.write_text("[]")
    assert up.State(path).values == {}


def test_a_request_is_taken_once_and_one_left_for_the_other_install_is_cleared(tmp_path):
    places = flatpak_places(tmp_path)
    assert up.take_request(places) is None
    other = up.Places.for_kind(up.USER, {"HOME": str(tmp_path)}).folder
    for folder, text in ((places.folder, '{"force": true, "at": "x"}'), (other, "{}")):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "request").write_text(text)
    assert up.take_request(places) == {"force": True, "at": "x"}
    assert not (places.folder / "request").exists() and not (other / "request").exists()
    (places.folder / "request").write_text("not json")
    assert up.take_request(places) == {}
    (places.folder / "request").write_text("[1]")
    assert up.take_request(places) == {}


def test_automatic_updates_follow_the_tvs_setting(tmp_path):
    places = flatpak_places(tmp_path)
    assert up.auto_enabled(places)
    places.config.mkdir(parents=True)
    (places.config / "settings.json").write_text('{"update.auto": false}')
    assert not up.auto_enabled(places)
    (places.config / "settings.json").write_text('{"update.auto": true}')
    assert up.auto_enabled(places)
    (places.config / "settings.json").write_text("{")
    assert up.auto_enabled(places)


def test_the_architecture_names(monkeypatch):
    monkeypatch.setattr(up.platform, "machine", lambda: "AMD64")
    assert up.machine() == "x86_64"
    monkeypatch.setattr(up.platform, "machine", lambda: "aarch64")
    assert up.machine() == "aarch64"


def test_unpacking_refuses_more_than_one_folder_and_links(tmp_path):
    archive = tmp_path / "a.tar.gz"
    archive.write_bytes(tarball({"packaging/install.sh": "echo"}))
    assert up.unpack(archive, tmp_path / "out") == tmp_path / "out/couchloom-cast-0.4.0"
    archive.write_bytes(tarball({"a/x": "1", "b/y": "2"}, top=""))
    with pytest.raises(up.UpdateError, match="not one folder"):
        up.unpack(archive, tmp_path / "two")
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        link = tarfile.TarInfo("top/escape")
        link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
        tar.addfile(link)
    archive.write_bytes(buffer.getvalue())
    with pytest.raises(up.UpdateError, match="Could not unpack"):
        up.unpack(archive, tmp_path / "link")
    archive.write_bytes(b"not a tarball")
    with pytest.raises(up.UpdateError, match="Could not unpack"):
        up.unpack(archive, tmp_path / "bad")


# -- whole runs ----------------------------------------------------------------------------------------


def test_the_flatpak_is_updated_checked_and_the_receiver_restarted(tmp_path):
    places = flatpak_places(tmp_path)
    runner = flatpak_runner()
    runner.answers[
        f"flatpak run --command=cat {up.APP_ID} /app/share/couchloom-cast/couchloom-cast-update"
    ] = (
        0,
        "#!/usr/bin/env python3\n",
    )
    runner.answers["flatpak run --command=cat"] = (0, "[Unit]\n")
    github = flatpak_release()
    w = world(github, runner)
    assert up.run(places, world=w) == 0
    state = state_of(places)
    assert state["phase"] == "idle" and state["version"] == "0.4.0" and state["install"] == "flatpak"
    assert state["last"] == {
        "outcome": "updated",
        "reason": None,
        "detail": None,
        "from": "0.3.2",
        "to": "0.4.0",
        "trigger": "timer",
        "at": "2027-01-15T08:00:00Z",
    }
    install = next(c for c in runner.calls if c[:2] == ["flatpak", "install"])
    assert install[:-1] == up.FLATPAK_INSTALL
    assert install[-1].endswith(BUNDLE)
    restart = runner.calls.index(["systemctl", "--user", "restart", "couchloom-castd.service"])
    assert ["systemctl", "--user", "daemon-reload"] in runner.calls[:restart]
    # the units and the updater as the new Flatpak carries them
    assert (places.units / "couchloom-cast-update.timer").read_text() == "[Unit]\n"
    updater = places.bin / "couchloom-cast-update"
    assert updater.read_text().startswith("#!") and os.access(updater, os.X_OK)
    # only GitHub releases of this repository were asked for
    assert all(url == up.LATEST or url.startswith(BASE) for url in github.asked)
    assert not (places.folder / "work").exists()


def test_a_flatpak_that_lacks_a_file_keeps_the_hosts_copy(tmp_path):
    places = flatpak_places(tmp_path)
    places.units.mkdir(parents=True)
    (places.units / "couchloom-cast-update.path").write_text("kept")
    runner = Runner({"flatpak run": (1, "")})
    up.refresh_host_files(places, runner)
    assert (places.units / "couchloom-cast-update.path").read_text() == "kept"


def test_the_per_user_install_runs_the_releases_install_sh(tmp_path):
    places = user_places(tmp_path)
    data = tarball({"packaging/install.sh": "echo installing", "VERSION": "0.4.0"})
    github = GitHub({TARBALL: data, "SHA256SUMS": f"{sha(data)}  {TARBALL}\n{sha(b'x')}  get.sh\n".encode()})
    runner = Runner()
    assert up.run(places, now=True, world=world(github, runner)) == 0
    script = next(c for c in runner.calls if c[0] == "sh")
    assert script[1].endswith("couchloom-cast-0.4.0/packaging/install.sh")
    assert script[2:] == [
        "--package",
        script[1].rsplit("/packaging/", 1)[0],
        "--version",
        "0.4.0",
        "--no-start",
    ]
    assert ["systemctl", "--user", "restart", "couchloom-castd.service"] in runner.calls
    assert state_of(places)["last"]["trigger"] == "manual" and state_of(places)["version"] == "0.4.0"


def test_nothing_newer_means_nothing_is_downloaded_or_restarted(tmp_path):
    places = flatpak_places(tmp_path)
    for installed in ("0.4.0", "0.5.1"):  # the same, or newer than GitHub's latest: never downgrade
        github, runner = flatpak_release(), flatpak_runner(installed)
        assert up.run(places, world=world(github, runner)) == 0
        assert github.asked == [up.LATEST]
        assert not any(c[:2] == ["flatpak", "install"] or "restart" in c for c in runner.calls)
        assert state_of(places)["last"]["outcome"] == "up_to_date"
        assert state_of(places)["latest"] == "0.4.0" and state_of(places)["checked_at"]


def test_check_only_says_what_it_would_do(tmp_path):
    places = flatpak_places(tmp_path)
    github, runner = flatpak_release(), flatpak_runner()
    w = world(github, runner)
    assert up.main(["--check"], env={"HOME": str(tmp_path)}, world=w) == 1  # no receiver unit
    assert up.run(places, check=True, world=w) == 0
    assert "Couchloom Cast 0.4.0 is out (0.3.2 is installed)" in w.said
    assert github.asked == [up.LATEST] and state_of(places)["phase"] == "idle"
    assert "last" not in state_of(places)


def test_a_bad_download_installs_nothing(tmp_path):
    places = flatpak_places(tmp_path)
    runner = flatpak_runner()
    github = flatpak_release(sums=f"{sha(b'other')}  {BUNDLE}\n")
    assert up.run(places, world=world(github, runner)) == 0
    assert state_of(places)["last"]["reason"] == "checksum"
    assert not any(c[:2] == ["flatpak", "install"] for c in runner.calls)
    # a release without a bundle for this machine
    github = GitHub({"SHA256SUMS": b""})
    assert up.run(places, world=world(github, runner)) == 0
    assert state_of(places)["last"]["reason"] == "no_package"
    assert "aarch64" not in json.dumps(state_of(places))


def test_failures_are_recorded_with_a_reason(tmp_path):
    places = flatpak_places(tmp_path)

    def offline(url, accept=None):
        raise up.UpdateError("offline", "GitHub unreachable (URLError)")

    w = world(offline, flatpak_runner())
    assert up.run(places, world=w) == 1  # the unit tries again a little later
    assert state_of(places)["last"]["reason"] == "offline"
    assert "Update failed: GitHub unreachable (URLError)" in w.said
    failing = flatpak_runner()
    failing.answers["flatpak install"] = (1, "")
    assert up.run(places, world=world(flatpak_release(), failing)) == 0
    assert state_of(places)["last"]["reason"] == "install_failed"
    assert not any("restart" in c for c in failing.calls)
    assert up.run(places, world=world(flatpak_release(), Runner())) == 0
    assert state_of(places)["last"]["reason"] == "unknown_version"
    user = user_places(tmp_path / "user")
    data = tarball({"packaging/install.sh": "exit 3"})
    github = GitHub({TARBALL: data, "SHA256SUMS": f"{sha(data)}  {TARBALL}\n".encode()})
    assert up.run(user, world=world(github, Runner({"sh": (3, "")}))) == 0
    assert state_of(user)["last"]["reason"] == "install_failed"


def test_automatic_updates_off_skips_the_night_run_but_not_update_now(tmp_path):
    places = flatpak_places(tmp_path)
    places.config.mkdir(parents=True)
    (places.config / "settings.json").write_text('{"update.auto": false}')
    github = flatpak_release()
    assert up.run(places, world=world(github, flatpak_runner())) == 0
    assert state_of(places)["last"]["reason"] == "auto_off" and github.asked == []
    places.folder.mkdir(parents=True, exist_ok=True)
    (places.folder / "request").write_text('{"force": false, "at": "2027-01-15T08:00:00Z"}')
    assert up.run(places, world=world(github, flatpak_runner())) == 0
    assert state_of(places)["last"]["outcome"] == "updated"
    assert state_of(places)["last"]["trigger"] == "request"
    assert not (places.folder / "request").exists()


def test_the_night_run_waits_while_something_plays(tmp_path, monkeypatch):
    monkeypatch.setattr(up, "MAX_WAITS", 2)
    places = flatpak_places(tmp_path)
    answers = iter(["playing", "assistant", None, None, None])  # asked again before installing and restarting
    slept = []
    w = world(flatpak_release(), flatpak_runner(), busy=lambda sock: next(answers))
    w.sleep = slept.append
    phases = []
    real_write = up.State.write

    def spy(self, **changes):
        phases.append(changes.get("phase"))
        real_write(self, **changes)

    monkeypatch.setattr(up.State, "write", spy)
    assert up.run(places, world=w) == 0
    assert "waiting" in phases and sum(slept) == 2 * up.WAIT_SECONDS
    assert state_of(places)["last"]["outcome"] == "updated"
    assert "Something is playing; looking again in 10 minutes" in w.said
    assert "The assistant is in use; looking again in 10 minutes" in w.said


def test_still_playing_after_four_hours_waits_for_the_next_night(tmp_path, monkeypatch):
    monkeypatch.setattr(up, "MAX_WAITS", 1)
    places = flatpak_places(tmp_path)
    runner = flatpak_runner()
    assert up.run(places, world=world(flatpak_release(), runner, busy=lambda sock: "transfer")) == 0
    assert state_of(places)["last"]["outcome"] == "skipped" and state_of(places)["last"]["reason"] == "busy"
    assert state_of(places)["last"]["to"] == "0.4.0"
    assert not any(c[:2] == ["flatpak", "install"] for c in runner.calls)


def test_update_now_pressed_while_the_night_run_waits(tmp_path, monkeypatch):
    places = flatpak_places(tmp_path)
    asked = []

    def busy(sock):
        asked.append(sock)
        return "playing"

    def sleep(seconds):
        # the person presses Update now and confirms: the request appears in the shared folder
        places.folder.mkdir(parents=True, exist_ok=True)
        (places.folder / "request").write_text('{"force": true, "at": "2027-01-15T08:00:00Z"}')

    w = world(flatpak_release(), flatpak_runner(), busy=busy)
    w.sleep = sleep
    assert up.run(places, world=w) == 0
    assert len(asked) == 1 and asked[0] == places.runtime / "ui.sock"
    assert state_of(places)["last"]["outcome"] == "updated"
    # without force it looks again at once (and here keeps waiting)
    monkeypatch.setattr(up, "MAX_WAITS", 1)

    def sleep_plain(seconds):
        (places.folder / "request").write_text('{"force": false}')

    w = world(flatpak_release(), flatpak_runner("0.3.9"), busy=busy)
    w.sleep = sleep_plain
    assert up.run(places, world=w) == 0
    assert state_of(places)["last"]["reason"] == "busy"


def test_a_forced_request_does_not_ask_the_receiver(tmp_path):
    places = flatpak_places(tmp_path)
    places.folder.mkdir(parents=True)
    (places.folder / "request").write_text('{"force": true, "at": "2027-01-15T08:00:00Z"}')
    w = world(flatpak_release(), flatpak_runner(), busy=lambda sock: pytest.fail("asked"))
    assert up.run(places, world=w) == 0 and state_of(places)["last"]["outcome"] == "updated"


def test_a_second_run_while_one_is_at_work_ends_at_once(tmp_path):
    import fcntl

    places = flatpak_places(tmp_path)
    places.folder.mkdir(parents=True)
    with open(places.folder / "lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        w = world(flatpak_release(), flatpak_runner())
        assert up.run(places, world=w) == 0
    assert w.said == ["Another update is already running"]
    assert not (places.folder / "state.json").exists()


# -- trying again (README "Updates") -----------------------------------------------------------------


def ask(places, **request):
    places.folder.mkdir(parents=True, exist_ok=True)
    (places.folder / "request").write_text(json.dumps({"force": False, "at": "x", **request}))


def unreachable(times: int, then=None):
    """GitHub before the network is up: the first ``times`` requests get no answer."""
    asked = []

    def get(url, accept=None):
        asked.append(url)
        if len(asked) <= times:
            raise up.Unreachable("offline", "GitHub unreachable (URLError)")
        return then(url)

    get.asked = asked
    return get


def test_a_run_as_the_tv_wakes_gives_the_network_a_minute(tmp_path):
    places, slept = flatpak_places(tmp_path), []
    w = world(unreachable(3, flatpak_release()), flatpak_runner())
    w.sleep = slept.append
    assert up.run(places, world=w) == 0
    assert slept == [5, 10, 15] and state_of(places)["last"]["outcome"] == "updated"
    # still nothing after a minute: the unit tries again (exit 1)
    slept.clear()
    get = unreachable(99)
    w = world(get, flatpak_runner())
    w.sleep = slept.append
    assert up.run(places, world=w) == 1
    assert slept == list(up.NETWORK_WAITS) and len(get.asked) == len(slept) + 1
    assert state_of(places)["last"]["reason"] == "offline"


def test_a_person_who_pressed_update_now_is_told_at_once(tmp_path):
    places, get = flatpak_places(tmp_path), unreachable(99)
    ask(places)
    w = world(get, flatpak_runner())
    w.sleep = lambda seconds: pytest.fail("waited")
    assert up.run(places, world=w) == 1 and len(get.asked) == 1
    assert state_of(places)["last"]["trigger"] == "request"


def test_a_failed_update_now_is_not_repeated_by_itself_with_automatic_updates_off(tmp_path):
    places = flatpak_places(tmp_path)
    places.config.mkdir(parents=True)
    (places.config / "settings.json").write_text('{"update.auto": false}')
    ask(places)
    assert up.run(places, world=world(unreachable(99), flatpak_runner())) == 0
    # someone at a terminal still gets the failure as the exit code
    assert up.run(places, now=True, world=world(unreachable(99), flatpak_runner())) == 1


def test_the_receivers_request_after_a_start_up_is_an_automatic_run(tmp_path):
    places = flatpak_places(tmp_path)
    ask(places, auto=True)
    runner = flatpak_runner()
    assert up.run(places, world=world(unreachable(1, flatpak_release()), runner)) == 0
    assert ["systemctl", "--user", "is-enabled", "couchloom-cast-update.timer"] in runner.calls
    assert state_of(places)["last"]["outcome"] == "updated" and state_of(places)["last"]["trigger"] == "timer"
    assert not (places.folder / "request").exists()


def test_a_start_up_never_updates_with_automatic_updates_off(tmp_path):
    places, github = flatpak_places(tmp_path), flatpak_release()
    # the nightly timer was turned off on the host: the last result stays as it is
    up.State(places.folder / "state.json").finish("failed", "request", reason="offline")
    before = state_of(places)
    ask(places, auto=True)
    runner = flatpak_runner()
    runner.answers["systemctl --user is-enabled"] = (1, "disabled\n")
    assert up.run(places, world=world(github, runner)) == 0
    assert state_of(places) == before and not (places.folder / "request").exists()
    # the TV's own setting
    places.config.mkdir(parents=True)
    (places.config / "settings.json").write_text('{"update.auto": false}')
    ask(places, auto=True)
    assert up.run(places, world=world(github, flatpak_runner())) == 0
    assert state_of(places)["last"]["reason"] == "auto_off" and github.asked == []


def test_something_started_during_the_download_is_not_interrupted(tmp_path, monkeypatch):
    monkeypatch.setattr(up, "MAX_WAITS", 1)
    places, runner = flatpak_places(tmp_path), flatpak_runner()
    answers = iter([None, "playing", "playing"])
    w = world(flatpak_release(), runner, busy=lambda sock: next(answers))
    assert up.run(places, world=w) == 0
    assert state_of(places)["last"]["reason"] == "busy"
    assert not any(c[:2] == ["flatpak", "install"] or "restart" in c for c in runner.calls)
    assert any("trying again at the next start-up or tonight" in line for line in w.said)
    # it ends in time: the file is not downloaded again
    answers = iter([None, "playing", None, None])
    github = flatpak_release()
    assert up.run(places, world=world(github, runner, busy=lambda sock: next(answers))) == 0
    assert state_of(places)["last"]["outcome"] == "updated"
    assert len(github.asked) == len(set(github.asked))


def test_a_hanging_flatpak_is_a_recorded_failure_without_its_command_line(tmp_path):
    places = flatpak_places(tmp_path)
    good = flatpak_runner()

    def hangs(command, **options):
        if command[:2] == ["flatpak", "install"]:
            raise subprocess.TimeoutExpired(command, 1800)
        return good(command, **options)

    w = world(flatpak_release(), hangs)
    assert up.run(places, world=w) == 0
    assert w.said[-1] == "Update failed: TimeoutExpired"
    last = state_of(places)["last"]
    assert (last["outcome"], last["reason"], last["detail"]) == ("failed", "install_failed", "TimeoutExpired")
    assert state_of(places)["phase"] == "idle"


def test_a_request_during_another_run_waits_for_it_instead_of_starting_over_and_over(tmp_path):
    import fcntl

    places = flatpak_places(tmp_path)
    ask(places)
    slept = []
    with open(places.folder / "lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)

        def sleep(seconds):
            slept.append(seconds)
            fcntl.flock(held, fcntl.LOCK_UN)  # the other run ends

        w = world(flatpak_release(), flatpak_runner())
        w.sleep = sleep
        assert up.run(places, world=w) == 0
    assert slept == [up.STEP_SECONDS] and state_of(places)["last"]["outcome"] == "updated"


def test_the_units_leave_room_for_an_hour_without_a_network():
    """A start limit that is hit takes the path unit, and so Update now, down with the service
    (systemd.path(5)): the tries of Restart=on-failure alone must never reach it."""
    systemd = Path(up.__file__).parents[1] / "systemd"
    service = configparser.ConfigParser(strict=False, interpolation=None)
    service.optionxform = str
    service.read_string((systemd / "couchloom-cast-update.service").read_text())
    unit = service["Unit"]
    assert (unit["StartLimitIntervalSec"], service["Service"]["RestartSec"]) == ("1h", "5min")
    assert int(unit["StartLimitBurst"]) >= 2 * 60 // 5
    assert unit["Wants"] == "couchloom-cast-update.path" and service["Service"]["Restart"] == "on-failure"
    assert not any("install" in key.lower() for key in service)  # started by its timer and path only


# -- an update that is cut off, or finds the disk full --------------------------------------------------


def carrying(version):
    """A Flatpak of ``version`` with its host files, as `flatpak run --command=cat` reads them."""
    runner = flatpak_runner(version)
    runner.answers["flatpak run --command=cat"] = (0, "new\n")
    return runner


RESTART = ["systemctl", "--user", "restart", "couchloom-castd.service"]
RELOAD = ["systemctl", "--user", "daemon-reload"]


@pytest.mark.parametrize("cut", [KeyboardInterrupt(), OSError(5, "Input/output error"), "timeout"])
def test_an_update_cut_off_after_the_install_is_finished_by_the_next_run(tmp_path, cut):
    places, good = flatpak_places(tmp_path), carrying("0.3.2")
    error = subprocess.TimeoutExpired("flatpak", 1800) if cut == "timeout" else cut

    def dies(command, **options):
        if command[:2] == ["flatpak", "run"]:  # installed; the host files are next
            raise error
        return good(command, **options)

    if isinstance(cut, KeyboardInterrupt):  # the power goes: nothing after this line runs
        with pytest.raises(KeyboardInterrupt):
            up.run(places, world=world(flatpak_release(), dies))
        assert state_of(places)["phase"] == "installing"
    else:
        assert up.run(places, world=world(flatpak_release(), dies)) == 0
        assert state_of(places)["last"]["reason"] == "install_failed"
    assert RESTART not in good.calls
    # the new version is installed, so there is nothing newer; the rest is still done, once
    github, runner = flatpak_release(), carrying("0.4.0")
    w = world(github, runner)
    assert up.run(places, check=True, world=w) == 0 and "was cut off" in w.said[-1]
    assert up.run(places, world=world(github, runner)) == 0
    assert all((places.units / name).read_text() == "new\n" for name in up.FLATPAK_FILES if "." in name)
    assert (places.bin / "couchloom-cast-update").read_text() == "new\n"
    assert runner.calls.index(RELOAD) < runner.calls.index(RESTART)
    assert not any(c[:2] == ["flatpak", "install"] for c in runner.calls)
    assert set(github.asked) == {up.LATEST}  # nothing is downloaded again
    assert state_of(places)["last"]["outcome"] == "updated" and state_of(places)["version"] == "0.4.0"
    again = carrying("0.4.0")
    assert up.run(places, world=world(github, again)) == 0
    assert state_of(places)["last"]["outcome"] == "up_to_date" and RESTART not in again.calls


def test_a_per_user_install_that_was_cut_off_runs_install_sh_again(tmp_path):
    places = user_places(tmp_path, "0.4.0")  # install.sh had switched to the new release already
    places.folder.mkdir()
    (places.folder / "installing").write_text("0.4.0\n")
    data = tarball({"packaging/install.sh": "echo"})
    github = GitHub({TARBALL: data, "SHA256SUMS": f"{sha(data)}  {TARBALL}\n".encode()})
    runner = Runner()
    assert up.run(places, world=world(github, runner)) == 0
    assert any(c[0] == "sh" for c in runner.calls) and RESTART in runner.calls
    assert state_of(places)["last"]["outcome"] == "updated"
    assert not (places.folder / "installing").exists()


def test_playback_that_starts_during_the_install_is_not_cut_by_the_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(up, "MAX_WAITS", 1)
    places, runner = flatpak_places(tmp_path), carrying("0.3.2")
    answers = iter([None, None, "playing", "playing"])
    assert up.run(places, world=world(flatpak_release(), runner, busy=lambda sock: next(answers))) == 0
    assert any(c[:2] == ["flatpak", "install"] for c in runner.calls) and RESTART not in runner.calls
    assert state_of(places)["last"]["reason"] == "busy"
    # the next run has only the restart left
    runner = carrying("0.4.0")
    assert up.run(places, world=world(flatpak_release(), runner)) == 0
    assert RESTART in runner.calls and state_of(places)["last"]["outcome"] == "updated"


def test_a_receiver_that_does_not_answer_is_waited_for_but_updated_in_the_end(tmp_path, monkeypatch):
    monkeypatch.setattr(up, "MAX_WAITS", 2)
    places, slept = flatpak_places(tmp_path), []
    w = world(flatpak_release(), flatpak_runner(), busy=lambda sock: up.UNKNOWN)
    w.sleep = slept.append
    assert up.run(places, world=w) == 0
    assert sum(slept) == 2 * up.WAIT_SECONDS  # in all, not at each look
    assert "The receiver does not answer; looking again in 10 minutes" in w.said
    assert state_of(places)["last"]["outcome"] == "updated"


def test_a_full_disk_is_recorded_once_the_download_is_gone(tmp_path, monkeypatch):
    places = flatpak_places(tmp_path)
    real_bytes, real_text = Path.write_bytes, Path.write_text
    work = places.folder / "work"

    def write_bytes(self, data):
        real_bytes(self, data[:4])
        raise OSError(28, "No space left on device", str(self))

    def write_text(self, text, *args, **options):
        if work.exists() and any(work.iterdir()):  # the half download takes all the room
            real_text(self, "")
            raise OSError(28, "No space left on device", str(self))
        return real_text(self, text, *args, **options)

    monkeypatch.setattr(Path, "write_bytes", write_bytes)
    monkeypatch.setattr(Path, "write_text", write_text)
    w = world(flatpak_release(), flatpak_runner())
    assert up.run(places, world=w) == 0  # not 1: the unit would download it all again in 5 minutes
    last = state_of(places)["last"]
    assert (last["outcome"], last["reason"], last["detail"]) == (
        "failed",
        "install_failed",
        "OSError (errno 28)",
    )
    assert w.said[-1] == "Update failed: OSError (errno 28)"
    assert not any(str(tmp_path) in line for line in w.said)
    assert not work.exists() and not list(places.folder.glob(".state.json.*"))


def test_a_disk_with_no_room_for_the_result_either_ends_quietly(tmp_path, monkeypatch):
    places = flatpak_places(tmp_path)
    real_text = Path.write_text

    def write_text(self, text, *args, **options):
        real_text(self, "")
        raise OSError(28, "No space left on device", str(self))

    monkeypatch.setattr(Path, "write_text", write_text)
    w = world(flatpak_release(), flatpak_runner())
    assert up.run(places, world=w) == 0
    assert w.said[-1] == "The result could not be written (errno 28)"
    assert not list(places.folder.glob(".state.json.*"))


def test_with_the_timer_off_a_failed_update_now_is_not_carried_on_by_systemd(tmp_path):
    places, github = flatpak_places(tmp_path), flatpak_release()
    ask(places)
    runner = flatpak_runner()
    runner.answers["systemctl --user is-enabled"] = (1, "disabled\n")
    assert up.run(places, world=world(unreachable(99), runner)) == 0  # no retry in 5 minutes
    before = state_of(places)
    assert before["last"]["reason"] == "offline"
    # and a run nobody asked for does nothing
    assert up.run(places, world=world(github, runner)) == 0
    assert github.asked == [] and state_of(places) == before
    # Update now works all the same
    ask(places)
    assert up.run(places, world=world(github, runner)) == 0
    assert state_of(places)["last"]["outcome"] == "updated"


@pytest.mark.parametrize("pressed", [False, True])
def test_automatic_updates_turned_off_while_a_run_waits(tmp_path, pressed):
    """Then it installs nothing, unless a person pressed Update now meanwhile."""
    places, runner = flatpak_places(tmp_path), flatpak_runner()
    answers = iter(["playing"])

    def sleep(seconds):
        places.config.mkdir(parents=True, exist_ok=True)
        (places.config / "settings.json").write_text('{"update.auto": false}')
        if pressed:
            ask(places)

    w = world(flatpak_release(), runner, busy=lambda sock: next(answers, None))
    w.sleep = sleep
    assert up.run(places, world=w) == 0
    assert any(c[:2] == ["flatpak", "install"] for c in runner.calls) is pressed
    last = state_of(places)["last"]
    assert last["outcome"] == "updated" if pressed else last["reason"] == "auto_off"


def test_a_confirmation_to_stop_what_plays_does_not_last(tmp_path, monkeypatch):
    clock = lambda: 1_800_000_000.0  # noqa: E731 - 2027-01-15T08:00:00Z
    assert up.forced({"force": True, "at": "2027-01-15T07:58:00Z"}, clock)
    for request in (
        None,
        {"force": False, "at": "2027-01-15T08:00:00Z"},
        {"force": True, "at": "2027-01-15T07:57:59Z"},
        {"force": True, "at": "soon"},
        {"force": True},
    ):
        assert not up.forced(request, clock)
    monkeypatch.setattr(up, "MAX_WAITS", 0)
    places, runner = flatpak_places(tmp_path), flatpak_runner()
    ask(places, force=True, at="2027-01-15T07:55:00Z")  # held back while systemd waited to try again
    assert up.run(places, world=world(flatpak_release(), runner, busy=lambda sock: "playing")) == 0
    assert state_of(places)["last"]["reason"] == "busy" and RESTART not in runner.calls
