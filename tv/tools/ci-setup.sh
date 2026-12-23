#!/bin/sh
# Sets up the CI `tv` job's Fedora container for one test level:
#
#   sh tv/tools/ci-setup.sh [unit]
#
# Without an argument (the component and integration levels, and lint): Qt Quick, PySide6,
# Kirigami, layer-shell-qt, a D-Bus daemon for the private session, the test tools, KDE Bigscreen
# UI built from the commit the suite pins (plasma-bigscreen-suite versions.toml;
# BIGSCREEN_UI_DEPENDENCIES.md), installed into the container's Qt, and the receiver that
# tests/integration starts. The commit is a copy of that pin, not a pin of its own. CI only: on
# a television the module comes from the distribution or the owner (packaging/bigscreen-ui/).
#
# `unit` installs only what the unit level imports (PySide6 and the test tools): no QML runs
# there, so KDE Bigscreen UI is not built.
#
# PySide6, Kirigami and KDE Bigscreen UI must be built against one Qt, so they all come from the
# distribution, and the tests run on that distribution's Python (not the TV's 3.12; ruff's
# py312 target guards the syntax). The receiver is installed from this checkout on the same
# Python, its dependencies from the distribution too.
set -eu
level=${1:-all}
commit=ef7d939b8de6485ae2a64a7bce21182cd7991df6
lock="$(dirname "$0")/../requirements-ci.txt"
# Every download gets a time limit and three tries: a stalled mirror otherwise holds the job
# until its 45-minute limit. The echo names the step, so a slow one shows in the log.
net() {
    limit=$1
    shift
    try=1
    until echo "ci-setup: $1 ${2:-} ${3:-} (try $try)" && timeout "$limit" "$@"; do
        [ "$try" -lt 3 ] || return 1
        try=$((try + 1))
        sleep 5
    done
}
# dnf fetches hundreds of small packages, so more at a time than its default of 3.
if [ "$level" = unit ]; then
    net 600 dnf -y -q install --setopt=install_weak_deps=False --setopt=max_parallel_downloads=20 \
        python3-pyside6 dbus-daemon python3-pip python3-pytest
    net 300 python3 -m pip install -q --no-deps --require-hashes --break-system-packages -r "$lock"
    exit 0
fi
net 900 dnf -y -q install --setopt=install_weak_deps=False --setopt=max_parallel_downloads=20 \
    cmake gcc-c++ git gettext extra-cmake-modules \
    qt6-qtbase-devel qt6-qtdeclarative-devel kf6-kirigami-devel kf6-ki18n-devel \
    kf6-kcolorscheme-devel kf6-kcoreaddons-devel kf6-kconfig-devel \
    python3-pyside6 kf6-kirigami kf6-qqc2-desktop-style layer-shell-qt \
    dbus-daemon dbus-tools google-noto-sans-fonts procps-ng \
    python3-pip python3-pytest python3-setuptools \
    python3-aiohttp python3-zeroconf python3-cryptography
# segno (QR codes) and the coverage tools (coverage, pytest-cov): pip, from a lock with hashes,
# nothing else resolved.
net 300 python3 -m pip install -q --no-deps --require-hashes --break-system-packages -r "$lock"
src=$(mktemp -d)
# Fetching into an existing repository can be retried after a try that timed out. KDE's read-only
# mirror on GitHub carries the same commits; invent.kde.org answers hosted runners with 403.
git init -q "$src"
net 300 git -C "$src" fetch -q https://github.com/KDE/bigscreen-ui.git \
    '+refs/heads/*:refs/remotes/origin/*'
git -C "$src" checkout -q "$commit"
# With Qt's defaults nearly the whole build is the compiler working through the C++ that Qt makes
# from every QML file, a minute or more in every job. With QT_QML_NO_CACHEGEN the engine compiles
# the same QML as it loads it. The Flatpak's build keeps the C++, and its tests run the app on it.
cmake -S "$src" -B "$src/build" -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=/usr \
    -DBUILD_TESTING=OFF -DQT_QML_NO_CACHEGEN=ON > "$src/configure.log"
cmake --build "$src/build" -j4 > "$src/build.log"
cmake --install "$src/build" > "$src/install.log"
rm -rf "$src"
top=$(cd "$(dirname "$0")/../.." && pwd)
python3 -m pip install -q --no-deps --no-build-isolation --break-system-packages \
    -e "$top/protocol" -e "$top/receiver"
command -v couchloom-castd > /dev/null
test -f "$(qtpaths6 --query QT_INSTALL_QML 2>/dev/null || qtpaths-qt6 --query QT_INSTALL_QML)/org/kde/bigscreen/ui/qmldir"
