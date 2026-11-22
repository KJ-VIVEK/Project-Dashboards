"""The helper-module reload guard, with fake modules and a fake clock for file times."""
import types

import reload_guard


def mods():
    a, b = types.ModuleType("a"), types.ModuleType("b")
    a.__file__, b.__file__ = "a.py", "b.py"
    return a, b


class Clock:
    def __init__(self): self.t = {"a.py": 1.0, "b.py": 1.0}
    def __call__(self, path): return self.t[path]


def run(modules, seen, clock, log):
    return reload_guard.refresh_stale(modules, seen, clock, lambda m: log.append(m.__name__))


def test_the_first_call_only_records_and_reloads_nothing():
    a, b = mods(); seen, log = {}, []
    assert run([a, b], seen, Clock(), log) == [] and log == [] and seen == {"a": 1.0, "b": 1.0}


def test_nothing_changed_nothing_reloaded():
    a, b = mods(); seen, log, clock = {}, [], Clock()
    run([a, b], seen, clock, log)
    assert run([a, b], seen, clock, log) == [] and log == []


def test_an_edited_file_reloads_every_module_in_order_once():
    a, b = mods(); seen, log, clock = {}, [], Clock()
    run([a, b], seen, clock, log)
    clock.t["b.py"] = 2.0                                              # b was edited
    assert run([a, b], seen, clock, log) == ["b"] and log == ["a", "b"]
    assert run([a, b], seen, clock, log) == [] and log == ["a", "b"]    # and not again until the next edit
    clock.t["a.py"] = 3.0
    assert run([a, b], seen, clock, log) == ["a"] and log == ["a", "b", "a", "b"]


def test_the_real_reload_picks_up_a_new_function(tmp_path, monkeypatch):
    """The exact failure: a module imported before an edit lacks the function the new app code calls."""
    import importlib, sys, os
    (tmp_path / "helper_mod.py").write_text("def old(): return 1\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    helper = importlib.import_module("helper_mod")
    seen = {}
    reload_guard.refresh_stale([helper], seen)                         # first sight
    assert not hasattr(helper, "new")
    (tmp_path / "helper_mod.py").write_text("def old(): return 1\ndef new(): return 2\n")
    os.utime(tmp_path / "helper_mod.py", (os.path.getmtime(helper.__file__) + 5,) * 2)    # an unmistakably later time
    assert reload_guard.refresh_stale([helper], seen) == ["helper_mod"]
    assert helper.new() == 2                                           # the in-memory module now has it
    sys.modules.pop("helper_mod", None)
