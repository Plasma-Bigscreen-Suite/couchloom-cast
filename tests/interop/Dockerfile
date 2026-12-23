# The container for tests/interop: Python 3.12 (the TV's), the locked test dependencies (aiortc
# included), dbus-daemon for the acceptance harness and Playwright's Chromium as the libwebrtc
# sender. Built and run by run.sh.
FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends dbus-daemon && rm -rf /var/lib/apt/lists/*
COPY requirements-test.txt /tmp/requirements-test.txt
# The lock's hashes cover the x86_64 wheels the CI uses; elsewhere the same pinned versions install
# without them.
RUN pip install --no-cache-dir -r /tmp/requirements-test.txt \
    || pip install --no-cache-dir $(grep -E '^[A-Za-z0-9_.-]+==' /tmp/requirements-test.txt | cut -d' ' -f1)
# Browsers outside HOME: the tests give every receiver a private HOME.
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright
RUN pip install --no-cache-dir playwright==1.57.0 \
    && playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/*
