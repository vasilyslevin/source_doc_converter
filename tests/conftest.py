"""Shared pytest configuration.

The window-geometry assertions in these tests compare a widget's client-set
geometry against the available screen area. A live compositor (WSLg, X11, or
Wayland) may reposition or decorate a window after show(), so those assertions
only hold on a platform that honours client geometry. Defaulting to Qt's
offscreen platform keeps the suite deterministic and headless; an explicit
QT_QPA_PLATFORM from the environment still wins.
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
