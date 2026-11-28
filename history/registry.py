"""Remembers AI investigations created in this process so the recorder can save them.

Follow-up questions and recovery explanations change the same Investigation object,
and the recorder saves the updated version on its next pass.
"""

import threading

_lock = threading.Lock()
_investigations = {}


def register_investigation(inv):
    with _lock:
        _investigations[inv.id] = inv


def investigations():
    with _lock:
        return list(_investigations.values())


def clear():
    with _lock:
        _investigations.clear()
