"""Keep the helper modules fresh without a restart.

Streamlit re-reads app.py on every rerun, but it keeps the helper modules it already imported (db, garmin_sync...)
unless its file watcher notices a change, and on some setups it does not. The result is app.py calling a function the
old, in-memory copy of a helper does not have ("module has no attribute ..."). This reloads the helpers whenever one of
their files is newer than the copy in memory.
"""
from __future__ import annotations

import importlib
import os


def refresh_stale(modules, seen: dict, getmtime=os.path.getmtime, reload=importlib.reload) -> list[str]:
    """Reload `modules` (given in dependency order) when any source file changed since it was last seen.

    `seen` is a dict kept for the life of the server process. The first call only records the files' times. Returns the
    names of the modules whose files had changed (empty = nothing was reloaded)."""
    current = {m.__name__: getmtime(m.__file__) for m in modules}
    if not seen:
        seen.update(current)
        return []
    changed = [name for name, mtime in current.items() if seen.get(name) != mtime]
    if not changed:
        return []
    for m in modules:                      # all of them, in order: one may import another by attribute
        reload(m)
    seen.update(current)
    return changed
