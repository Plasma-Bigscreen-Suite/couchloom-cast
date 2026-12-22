"""Couchloom Cast's suite integrations: Couchloom Remote, Home Assistant and Glance.

Loaded by the receiver through the ``couchloom_cast.plugins`` entry point (``plugin.register``).
Everything here talks to the logged-in user's session bus and nothing else: no network listener,
no broker connection, no Home Assistant credential.
"""

__version__ = "0.1.0"
