"""``couchloom-castd`` for the end-to-end tests: the real daemon, its real plugins, a fake Internet.

Runs ``couchloom_receiver.daemon.main`` unchanged in its own process, with the plugins installed
for ``couchloom_cast.plugins``. Only the name lookups change: the receiver's fetcher and the
media plugin's address policy answer from the table in ``$COUCHLOOM_E2E_NETWORK`` (the adapters'
``TestNetwork``: public-looking names and addresses that dial the local fake sites). Every
address check of the real fetcher still runs. Refuses to start without ``COUCHLOOM_CAST_TEST=1``.
"""

import json
import os
import sys
from pathlib import Path


def network_from(path: Path):
    from couchloom_adapters.testing.network import TestNetwork

    table = json.loads(path.read_text())
    network = TestNetwork()
    network.hosts = {host: [list(answer) for answer in answers] for host, answers in table["hosts"].items()}
    network.ports = {address: (host, port) for address, (host, port) in table["ports"].items()}
    return network


class NoStream:
    """A sound server that is there and never gives a stream: the receiver offers a mirrored phone's
    sound, and no sound output of this machine is opened."""

    pa_simple_new = staticmethod(lambda *_: None)


def main() -> int:
    if os.environ.get("COUCHLOOM_CAST_TEST") != "1":
        print("castd.py is for the end-to-end tests only (COUCHLOOM_CAST_TEST=1)", file=sys.stderr)
        return 2
    import couchloom_media.plugin as media_plugin
    from couchloom_adapters.testing import PlainFetcher
    from couchloom_adapters.testing.network import policy_for
    from couchloom_media.netguard import GuardedFetcher
    from couchloom_receiver import daemon

    network = network_from(Path(os.environ["COUCHLOOM_E2E_NETWORK"]))
    daemon.SafeFetcher = lambda: PlainFetcher(GuardedFetcher(policy_for(network), timeout=5))
    media_plugin.Policy = lambda: policy_for(network)
    if os.environ.get("COUCHLOOM_E2E_SOUND") == "1":
        media_plugin.pulse_reachable = lambda: True
        media_plugin.load_pulse = NoStream
    return daemon.main(sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
