"""The Flatpak as a TV gets it: the release's single-file bundle (packaging/flatpak/build.sh),
installed with `flatpak install --user` and run.

Everything a Flatpak command could write to is private to this module: the user installation
(FLATPAK_USER_DIR), HOME, the XDG folders and XDG_RUNTIME_DIR. Nothing installed on the machine
is used or changed. The runtime (org.kde.Platform) is downloaded from Flathub into the private
installation. Run under dbus-run-session (the receiver and `flatpak run` want a session bus).

Only the CI `flatpak` job runs these (marker `flatpak`; the packaging job deselects them): they
need COUCHLOOM_CAST_FLATPAK_BUNDLE (the bundle to test), flatpak, appstreamcli and
desktop-file-validate. Under CI a missing bundle or tool fails the run instead of skipping.
"""

import json
import os
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import pytest
from conftest import PACKAGING

pytestmark = pytest.mark.flatpak

APP_ID = "io.github.plasmabigscreensuite.CouchloomCast"
FLATHUB = "https://dl.flathub.org/repo/flathub.flatpakrepo"
TOOLS = ("flatpak", "appstreamcli", "desktop-file-validate", "dbus-daemon")
FIXTURES = PACKAGING.parent / "protocol" / "fixtures"
DOCTOR = PACKAGING / "doctor" / "couchloom_cast_doctor.py"


def _missing(why: str):
    if os.environ.get("CI"):
        pytest.fail(why)
    pytest.skip(why)


@pytest.fixture(scope="module")
def installed(tmp_path_factory):
    """The bundle installed into a private user installation; yields the private environment."""
    bundle = os.environ.get("COUCHLOOM_CAST_FLATPAK_BUNDLE")
    if not bundle or not Path(bundle).is_file():
        _missing("COUCHLOOM_CAST_FLATPAK_BUNDLE names no bundle (packaging/flatpak/build.sh makes one)")
    missing = [tool for tool in TOOLS if shutil.which(tool) is None]
    if missing:
        _missing(f"needs {', '.join(missing)}")
    if not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        _missing("run under dbus-run-session")
    base = tmp_path_factory.mktemp("flatpak", numbered=True)
    env = {
        "FLATPAK_USER_DIR": base / "installation",
        "HOME": base / "home",
        "XDG_CONFIG_HOME": base / "home/.config",
        "XDG_DATA_HOME": base / "home/.local/share",
        "XDG_CACHE_HOME": base / "home/.cache",
        "XDG_STATE_HOME": base / "home/.local/state",
        # Short, so the shared socket's path fits a Unix socket address (108 bytes) on the host.
        "XDG_RUNTIME_DIR": Path(tempfile.mkdtemp(prefix="cc-", dir="/tmp")),
    }
    for path in env.values():
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    saved = dict(os.environ)
    os.environ.update({key: str(value) for key, value in env.items()})
    try:
        flatpak("remote-add", "--user", "--if-not-exists", "flathub", FLATHUB)
        flatpak("install", "--user", "-y", "--noninteractive", bundle)
        yield env
    finally:
        os.environ.clear()
        os.environ.update(saved)
        shutil.rmtree(env["XDG_RUNTIME_DIR"], ignore_errors=True)


def flatpak(*args: str, check: bool = True, timeout: float = 1800) -> subprocess.CompletedProcess:
    return subprocess.run(["flatpak", *args], capture_output=True, text=True, timeout=timeout, check=check)


def in_app(command: str, *args: str, options: tuple[str, ...] = (), timeout: float = 300):
    return flatpak(
        "run", "--user", *options, f"--command={command}", APP_ID, *args, timeout=timeout, check=False
    )


def test_the_receiver_runs_and_names_its_version(installed):
    done = in_app("couchloom-castd", "--version")
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith("couchloom-castd ")


def test_every_package_the_receiver_and_the_tv_app_load_is_inside(installed):
    imports = (
        "import PySide6.QtQuick, PySide6.QtDBus, aiohttp, zeroconf, cryptography, dbus_next;"
        " import aiortc, av, segno;"
        " import couchloom_receiver.daemon, couchloom_media.plugin, couchloom_adapters.plugin,"
        " couchloom_integrations.plugin, couchloom_cast_tv.app;"
        " from importlib.metadata import entry_points;"
        " print(sorted(e.name for e in entry_points(group='couchloom_cast.plugins')))"
    )
    done = in_app("python3", "-c", imports)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "['adapters', 'integrations', 'media']"


QML_CHECK = """
import sys
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlComponent, QQmlEngine
app = QGuiApplication(sys.argv[:1])
engine = QQmlEngine()
component = QQmlComponent(engine)
component.setData(b'''
import QtQuick
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigScreen
import org.kde.layershell as LayerShell
Item {}
''', "check.qml")
created = component.create()
print("errors:", [e.toString() for e in component.errors()])
sys.exit(0 if created is not None else 1)
"""


def test_kde_bigscreen_ui_kirigami_and_layer_shell_load_offscreen(installed):
    done = in_app("python3", "-c", QML_CHECK, options=("--env=QT_QPA_PLATFORM=offscreen",))
    assert done.returncode == 0, done.stdout + done.stderr
    assert "errors: []" in done.stdout


def wait_for(path: Path, process: subprocess.Popen, seconds: float = 120) -> None:
    deadline = time.monotonic() + seconds
    while not path.exists():
        if process.poll() is not None or time.monotonic() > deadline:
            process.kill()
            out = process.stdout.read() if process.stdout else ""
            pytest.fail(f"{path.name} did not appear:\n{out[-4000:]}")
        time.sleep(0.2)


@pytest.fixture(scope="module")
def receiver(installed):
    """couchloom-castd in fixture mode inside the Flatpak, as the systemd unit starts it."""
    shared = installed["XDG_RUNTIME_DIR"] / "app" / APP_ID
    shared.mkdir(parents=True, exist_ok=True)
    ready = shared / "ready-test.json"
    # The same file as the receiver sees it: the sandbox's XDG_RUNTIME_DIR is /run/user/<uid>.
    inside = f"/run/user/{os.getuid()}/app/{APP_ID}/{ready.name}"
    options = [
        "--env=COUCHLOOM_CAST_TEST=1",
        f"--env=COUCHLOOM_CAST_FIXTURES={FIXTURES}",
        f"--filesystem={FIXTURES}:ro",
    ]
    arguments = ["--fixture", "household-owner", "--native-port", "0", "--browser-port", "0", "--no-mdns"]
    process = subprocess.Popen(
        [
            "flatpak",
            "run",
            "--user",
            *options,
            "--command=couchloom-castd",
            APP_ID,
            *arguments,
            "--ready-file",
            inside,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )
    wait_for(ready, process)
    process.ready = json.loads(ready.read_text())
    process.socket = shared / "couchloom-cast" / "ui.sock"
    yield process
    if process.poll() is None:
        process.send_signal(signal.SIGTERM)
        try:
            process.wait(20)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(5)


def test_the_receiver_answers_on_the_shared_socket_and_to_phones(receiver):
    # The socket is in $XDG_RUNTIME_DIR/app/<app id>: the host and every instance of the Flatpak
    # (the TV app is another one) see the same file.
    assert receiver.socket.is_socket()
    assert (receiver.socket.stat().st_mode & 0o777) == 0o600
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(20)
        client.connect(str(receiver.socket))
        stream = client.makefile("rwb")
        snapshot = json.loads(stream.readline())
        assert snapshot["type"] == "snapshot" and snapshot["you"]["role"] == "owner"
        stream.write(json.dumps({"id": "smoke-1", "command": "settings.get"}).encode() + b"\n")
        stream.flush()
        while True:
            reply = json.loads(stream.readline())
            if reply.get("id") == "smoke-1":
                break
        assert reply["ok"] is True and "tv.name" in reply["result"]
    # The phones' listener (TLS with the TV's own certificate, which phones pin).
    port = receiver.ready["native_port"]
    insecure = ssl.create_default_context()
    insecure.check_hostname = False
    insecure.verify_mode = ssl.CERT_NONE
    with urllib.request.urlopen(f"https://127.0.0.1:{port}/api/v1/info", timeout=20, context=insecure) as r:
        info = json.load(r)
    assert info["protocol"] == 1


def test_the_tv_app_connects_to_the_receiver_offscreen(receiver):
    process = subprocess.Popen(
        ["flatpak", "run", "--user", "--env=QT_QPA_PLATFORM=offscreen", APP_ID, "--windowed"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )
    try:
        time.sleep(15)
        assert process.poll() is None, process.stdout.read()
    finally:
        os.killpg(process.pid, signal.SIGTERM)
        output = process.communicate(timeout=30)[0]
    assert "is not installed" not in output and 'module "org.kde' not in output, output[-4000:]
    # The app never started a second receiver: one answered on the shared socket.
    assert "Started the receiver" not in output


def test_yt_dlp_is_inside_at_its_locked_version(installed):
    [locked] = [
        line.split("==")[1].split()[0]
        for line in (PACKAGING / "yt-dlp/requirements.txt").read_text().splitlines()
        if line.startswith("yt-dlp==")
    ]
    done = in_app("python3", "-m", "yt_dlp", "--version")
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == locked


def test_the_doctor_inside_the_flatpak(receiver):
    done = in_app(
        "couchloom-cast-doctor",
        "--offline",
        "--json",
        "--native-port",
        str(receiver.ready["native_port"]),
        "--browser-port",
        str(receiver.ready["browser_port"]),
    )
    findings = {f["what"]: f["level"] for f in json.loads(done.stdout)}
    assert findings["Checking inside the Flatpak"] == "ok"
    assert findings["The receiver (couchloom-castd) is running"] == "ok"
    assert findings["The TV app's local socket is private"] == "ok"
    assert findings["KDE Bigscreen UI is installed"] == "ok"
    assert findings["mpv is installed (direct videos and files)"] == "ok"
    assert any(w.startswith("yt-dlp ") and level == "ok" for w, level in findings.items()), findings


def test_the_doctor_on_the_host_reads_the_flatpak(receiver, installed):
    done = subprocess.run(
        [sys.executable, str(DOCTOR), "--offline", "--json", "--install", "flatpak"],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    findings = {f["what"]: f["level"] for f in json.loads(done.stdout)}
    assert findings[f"Checking the Flatpak {APP_ID}"] == "ok"
    assert findings["KDE Bigscreen UI is in the Flatpak"] == "ok"
    assert findings["mpv is in the Flatpak (direct videos and files)"] == "ok"
    assert any(w.startswith("yt-dlp ") and level == "ok" for w, level in findings.items()), findings
    assert findings["The TV app's local socket is private"] == "ok"


def test_the_bundled_mpv_plays_a_file(installed):
    script = (
        "ffmpeg -loglevel error -f lavfi -i testsrc=duration=1:size=320x240:rate=25"
        " -f lavfi -i sine=duration=1 -shortest -y /tmp/smoke.mkv"
        " && mpv --no-config --vo=null --ao=null --frames=20 /tmp/smoke.mkv"
    )
    done = in_app("sh", "-c", script)
    assert done.returncode == 0, done.stdout + done.stderr


AIRPLAY_ELEMENTS = (
    # UxPlay's pipelines (H.264 and H.265 screens, AAC-ELD and ALAC sound), then YouTube's HLS
    "appsrc h264parse h265parse avdec_h264 avdec_h265 decodebin videoconvert waylandsink"
    " avdec_aac avdec_alac audioconvert audioresample volume level pulsesink autoaudiosink"
    " playbin3 hlsdemux2 souphttpsrc tsdemux aacparse"
)


def test_uxplay_runs_inside_with_its_gstreamer_elements_and_licences(installed):
    helped = in_app("uxplay", "-h")
    assert "UxPlay 1.73" in helped.stdout + helped.stderr
    for option in ("-pin", "-reg", "-pw", "-hls", "-p "):  # what couchloom_media.airplay passes
        assert option in helped.stdout, option
    check = f'for e in {AIRPLAY_ELEMENTS}; do gst-inspect-1.0 --exists "$e" || echo "missing $e"; done'
    done = in_app("sh", "-c", check)
    assert done.returncode == 0 and "missing" not in done.stdout, done.stdout + done.stderr
    licences = in_app("sh", "-c", f"cd /app/share/licenses/{APP_ID} && head -3 uxplay/LICENSE && ls").stdout
    assert "GNU GENERAL PUBLIC LICENSE" in licences
    assert {"uxplay", "libplist", "avahi"} <= set(licences.split())


def test_the_host_service_file_runs_the_flatpak(installed):
    done = in_app("cat", "/app/share/couchloom-cast/couchloom-castd.service")
    assert done.stdout == (PACKAGING / "flatpak/couchloom-castd.service").read_text()


def ui_call(path: Path, command: str, **args) -> dict:
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(20)
        client.connect(str(path))
        stream = client.makefile("rwb")
        stream.readline()  # the snapshot
        stream.write(json.dumps({"id": "t", "command": command, **args}).encode() + b"\n")
        stream.flush()
        while True:
            reply = json.loads(stream.readline())
            if reply.get("id") == "t":
                return reply


def test_the_updater_and_its_units_are_inside_for_the_host(installed):
    for name, source in (
        ("couchloom-cast-update", "update/couchloom_cast_update.py"),
        ("couchloom-cast-update.service", "systemd/couchloom-cast-update.service"),
        ("couchloom-cast-update.timer", "systemd/couchloom-cast-update.timer"),
        ("couchloom-cast-update.path", "systemd/couchloom-cast-update.path"),
    ):
        assert in_app("cat", f"/app/share/couchloom-cast/{name}").stdout == (PACKAGING / source).read_text()


def test_update_now_reaches_the_host_without_any_new_permission(receiver, installed):
    """The sandboxed receiver writes the request into its own data folder, which is where the
    host's path unit looks (~/.var/app/<app id>/data/couchloom-cast/update/request), and reads the
    host updater's state.json from the same folder."""
    folder = installed["HOME"] / ".var/app" / APP_ID / "data/couchloom-cast/update"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "state.json").write_text(
        json.dumps(
            {"phase": "idle", "phase_at": "2026-12-22T03:00:00Z", "version": "0.1.0", "install": "flatpak"}
        )
    )
    deadline = time.monotonic() + 20
    while not (status := ui_call(receiver.socket, "update.status")["result"])["update"]["available"]:
        assert time.monotonic() < deadline, status
        time.sleep(0.5)
    assert status["busy"] == "playing"  # the household fixture plays Alpine Light
    refused = ui_call(receiver.socket, "update.request")
    assert refused["ok"] is False and refused["error"]["code"] == "conflict"
    assert ui_call(receiver.socket, "update.request", force=True)["ok"] is True
    assert json.loads((folder / "request").read_text())["force"] is True
    # the path unit watches exactly this file
    watched = (PACKAGING / "systemd/couchloom-cast-update.path").read_text()
    assert f"%h/.var/app/{APP_ID}/data/couchloom-cast/update/request" in watched


def older_bundle(installed) -> str:
    """A bundle that turns the installed app into an older release: the installed commit, copied out
    of the private installation into a local repository, committed again on top of itself with an
    older date (``--force``: the content is the same) and bundled as a delta from the installed
    commit. Only the commit differs, so making it takes seconds, where compressing the whole app
    into a second full bundle took six minutes."""
    repo = installed["HOME"] / "bundle-repo"
    ref = f"app/{APP_ID}/{flatpak('--default-arch').stdout.strip()}/stable"
    before = installed_commit()
    out = installed["HOME"] / "older.flatpak"
    steps = [
        ["ostree", "init", "--mode=bare-user-only", f"--repo={repo}"],
        ["ostree", "pull-local", f"--repo={repo}", str(installed["FLATPAK_USER_DIR"] / "repo"), before],
        ["ostree", "refs", f"--repo={repo}", f"--create={ref}", before],
        [
            "flatpak",
            "build-commit-from",
            "--force",
            "--timestamp=2026-01-01T00:00:00Z",
            f"--src-ref={ref}",
            "--subject=older",
            str(repo),
            ref,
        ],
        [
            "flatpak",
            "build-bundle",
            f"--from-commit={before}",
            f"--runtime-repo={FLATHUB}",
            str(repo),
            str(out),
            APP_ID,
            "stable",
        ],
    ]
    for step in steps:
        done = subprocess.run(step, capture_output=True, text=True, timeout=600)
        assert done.returncode == 0, (step, done.stdout, done.stderr)
    return str(out)


def installed_commit() -> str:
    info = flatpak("info", "--user", APP_ID).stdout
    return next(
        line.split(":", 1)[1].strip() for line in info.splitlines() if line.strip().startswith("Commit:")
    )


def test_the_host_updater_reads_the_version_and_installs_a_newer_bundle(installed):
    """The updater's own commands against the real flatpak: the installed version (``--init``), and
    its install command (FLATPAK_INSTALL) with the release's own full bundle over an older commit,
    which is what an update on a TV is."""
    import couchloom_cast_update as up

    units = installed["HOME"] / ".config/systemd/user"
    units.mkdir(parents=True, exist_ok=True)
    (units / "couchloom-castd.service").write_text(
        f"[Service]\nExecStart=/usr/bin/flatpak run --command=couchloom-castd {APP_ID}\n"
    )
    updater = installed["HOME"] / "couchloom-cast-update"
    updater.write_text(in_app("cat", "/app/share/couchloom-cast/couchloom-cast-update").stdout)
    done = subprocess.run(
        [sys.executable, str(updater), "--init"], capture_output=True, text=True, timeout=120
    )
    assert done.returncode == 0, done.stderr
    state = json.loads(
        (installed["HOME"] / ".var/app" / APP_ID / "data/couchloom-cast/update/state.json").read_text()
    )
    assert state["install"] == "flatpak" and state["version"] and state["version"][0].isdigit()
    release = installed_commit()
    flatpak("install", "--user", "-y", "--noninteractive", "--bundle", older_bundle(installed))
    assert installed_commit() != release
    bundle = os.environ["COUCHLOOM_CAST_FLATPAK_BUNDLE"]
    done = flatpak(*up.FLATPAK_INSTALL[1:], bundle, check=False)
    assert done.returncode == 0, done.stderr
    assert installed_commit() == release
    # the app still runs after the update
    assert in_app("couchloom-castd", "--version").returncode == 0


def test_the_web_app_and_the_icons_are_inside(installed):
    location = Path(flatpak("info", "--user", "--show-location", APP_ID).stdout.strip())
    files = location / "files"
    assert (files / "share/couchloom-cast/web/index.html").is_file()
    assert (files / f"share/icons/hicolor/scalable/apps/{APP_ID}.svg").is_file()
    assert (files / "share/licenses" / APP_ID / "bigscreen-ui").is_dir()


def test_metainfo_and_desktop_entry_are_valid(installed):
    files = Path(flatpak("info", "--user", "--show-location", APP_ID).stdout.strip()) / "files"
    metainfo = files / f"share/metainfo/{APP_ID}.metainfo.xml"
    checked = subprocess.run(
        ["appstreamcli", "validate", "--no-net", "--explain", str(metainfo)], capture_output=True, text=True
    )
    assert checked.returncode == 0, checked.stdout + checked.stderr
    desktop = files / f"share/applications/{APP_ID}.desktop"
    validated = subprocess.run(["desktop-file-validate", str(desktop)], capture_output=True, text=True)
    assert validated.returncode == 0 and not validated.stdout.strip(), validated.stdout
