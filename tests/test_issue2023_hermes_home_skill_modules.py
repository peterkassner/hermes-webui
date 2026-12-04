"""Regression coverage for issue #2023.

Process-wide profile switches must keep both skill tool modules pointed at the
active profile home.  The modules live in hermes-agent and may not be importable
in this test environment, so the test injects lightweight stand-ins into
``sys.modules``.
"""
import contextvars
import sys
import threading
import types

import pytest


def _imported_resolver_modules(monkeypatch, baseline):
    """Mirror the Agent's reader plus marker-free imported manager resolver."""
    home = contextvars.ContextVar("test_skill_profile_home", default=baseline)
    reader = types.ModuleType("tools.skills_tool")
    reader.__dict__.update(SKILLS_DIR=baseline / "skills")
    reader.__dict__["_SKILLS_DIR_AT_IMPORT"] = reader.SKILLS_DIR

    def _skills_dir():
        configured = reader.SKILLS_DIR
        return configured if configured != reader._SKILLS_DIR_AT_IMPORT else home.get() / "skills"

    reader.__dict__["_skills_dir"] = _skills_dir
    manager = types.ModuleType("tools.skill_manager_tool")
    manager.__dict__["_skills_dir"] = reader._skills_dir
    monkeypatch.setitem(sys.modules, reader.__name__, reader)
    monkeypatch.setitem(sys.modules, manager.__name__, manager)
    return home, reader, manager


def test_imported_manager_resolver_preserves_concurrent_profile_isolation(monkeypatch, tmp_path):
    from api.profiles import _skill_modules_support_profile_home

    home, reader, manager = _imported_resolver_modules(monkeypatch, tmp_path / "base")
    barrier = threading.Barrier(2, timeout=5)
    errors = []
    results = []

    def worker(profile):
        token = home.set(profile)
        try:
            barrier.wait()
            assert _skill_modules_support_profile_home(profile) is True
            barrier.wait()
            results.append((reader._skills_dir(), manager._skills_dir(), profile / "skills"))
        except BaseException as exc:
            errors.append(exc)
            barrier.abort()
        finally:
            home.reset(token)

    threads = [threading.Thread(target=worker, args=(tmp_path / name,)) for name in ("alpha", "beta")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert not any(thread.is_alive() for thread in threads)
    assert not errors, errors
    assert len(results) == 2
    assert all(reader_path == manager_path == expected for reader_path, manager_path, expected in results)
    assert home.get() == tmp_path / "base"
    assert not hasattr(manager, "SKILLS_DIR")
    assert not hasattr(manager, "_SKILLS_DIR_AT_IMPORT")


@pytest.mark.parametrize("unsafe_shape", [
    "unrelated_resolver", "wrapper_resolver", "missing_resolver", "noncallable_resolver",
    "manager_path_only", "manager_baseline_only", "manager_patched",
    "reader_patched", "reader_missing_baseline", "reader_raises", "wrong_profile", "missing_reader",
])
def test_imported_manager_resolver_rejects_unsafe_shapes(monkeypatch, tmp_path, unsafe_shape):
    from api.profiles import _skill_modules_support_profile_home

    profile = tmp_path / "profile"
    home, reader, manager = _imported_resolver_modules(monkeypatch, tmp_path / "base")
    if unsafe_shape == "unrelated_resolver":
        manager.__dict__["_skills_dir"] = lambda: profile / "skills"
    elif unsafe_shape == "wrapper_resolver":
        manager.__dict__["_skills_dir"] = lambda: reader._skills_dir()
    elif unsafe_shape == "missing_resolver":
        del manager.__dict__["_skills_dir"]
    elif unsafe_shape == "noncallable_resolver":
        manager.__dict__["_skills_dir"] = profile / "skills"
    elif unsafe_shape == "manager_path_only":
        manager.__dict__["SKILLS_DIR"] = reader.SKILLS_DIR
    elif unsafe_shape == "manager_baseline_only":
        manager.__dict__["_SKILLS_DIR_AT_IMPORT"] = reader.SKILLS_DIR
    elif unsafe_shape == "manager_patched":
        manager.__dict__.update(SKILLS_DIR=profile / "skills", _SKILLS_DIR_AT_IMPORT=reader.SKILLS_DIR)
    elif unsafe_shape == "reader_patched":
        reader.__dict__["SKILLS_DIR"] = profile / "skills"
    elif unsafe_shape == "reader_missing_baseline":
        del reader.__dict__["_SKILLS_DIR_AT_IMPORT"]
    elif unsafe_shape == "reader_raises":
        def raises():
            raise RuntimeError("resolver unavailable")
        reader.__dict__["_skills_dir"] = raises
        manager.__dict__["_skills_dir"] = raises
    elif unsafe_shape == "missing_reader":
        monkeypatch.delitem(sys.modules, "tools.skills_tool")
    token = home.set(tmp_path / "other" if unsafe_shape == "wrong_profile" else profile)
    try:
        assert _skill_modules_support_profile_home(profile) is False
    finally:
        home.reset(token)


def _skill_module(name, home):
    module = types.ModuleType(name)
    module.HERMES_HOME = home
    module.SKILLS_DIR = home / "skills"
    return module


def test_set_hermes_home_patches_both_skill_tool_module_caches(monkeypatch, tmp_path):
    from api.profiles import _set_hermes_home

    old_home = tmp_path / "old-home"
    new_home = tmp_path / "new-home"
    skills_tool = _skill_module("tools.skills_tool", old_home)
    skill_manager_tool = _skill_module("tools.skill_manager_tool", old_home)

    monkeypatch.setitem(sys.modules, "tools.skills_tool", skills_tool)
    monkeypatch.setitem(sys.modules, "tools.skill_manager_tool", skill_manager_tool)

    _set_hermes_home(new_home)

    assert skills_tool.HERMES_HOME == new_home
    assert skills_tool.SKILLS_DIR == new_home / "skills"
    assert skill_manager_tool.HERMES_HOME == new_home
    assert skill_manager_tool.SKILLS_DIR == new_home / "skills"


def test_skill_modules_support_profile_home_returns_true_for_dynamic_modules(monkeypatch, tmp_path):
    from api.profiles import _skill_modules_support_profile_home

    profile_home = tmp_path / "profile"
    expected = profile_home / "skills"
    baseline = tmp_path / "base" / "skills"

    skills_tool = types.ModuleType("tools.skills_tool")
    skills_tool.HERMES_HOME = profile_home.parent
    skills_tool.SKILLS_DIR = baseline
    skills_tool._SKILLS_DIR_AT_IMPORT = baseline
    skills_tool._skills_dir = lambda: expected
    skill_manager_tool = types.ModuleType("tools.skill_manager_tool")
    skill_manager_tool.HERMES_HOME = profile_home.parent
    skill_manager_tool.SKILLS_DIR = baseline
    skill_manager_tool._SKILLS_DIR_AT_IMPORT = baseline
    skill_manager_tool._skills_dir = lambda: expected

    monkeypatch.setitem(sys.modules, "tools.skills_tool", skills_tool)
    monkeypatch.setitem(sys.modules, "tools.skill_manager_tool", skill_manager_tool)

    assert _skill_modules_support_profile_home(profile_home) is True


def test_skill_modules_support_profile_home_returns_false_when_already_globally_patched(monkeypatch, tmp_path):
    from api.profiles import _skill_modules_support_profile_home

    profile_home = tmp_path / "profile"
    expected = profile_home / "skills"
    baseline = tmp_path / "base" / "skills"
    patched = tmp_path / "alpha" / "skills"

    skills_tool = types.ModuleType("tools.skills_tool")
    skills_tool.HERMES_HOME = profile_home.parent
    skills_tool.SKILLS_DIR = patched
    skills_tool._SKILLS_DIR_AT_IMPORT = baseline
    skills_tool._skills_dir = lambda: expected

    skill_manager_tool = types.ModuleType("tools.skill_manager_tool")
    skill_manager_tool.HERMES_HOME = profile_home.parent
    skill_manager_tool.SKILLS_DIR = baseline
    skill_manager_tool._SKILLS_DIR_AT_IMPORT = baseline
    skill_manager_tool._skills_dir = lambda: expected

    monkeypatch.setitem(sys.modules, "tools.skills_tool", skills_tool)
    monkeypatch.setitem(sys.modules, "tools.skill_manager_tool", skill_manager_tool)

    assert _skill_modules_support_profile_home(profile_home) is False


def test_skill_modules_support_profile_home_returns_false_when_module_is_static(monkeypatch, tmp_path):
    from api.profiles import _skill_modules_support_profile_home

    profile_home = tmp_path / "profile"
    expected = profile_home / "skills"
    baseline = tmp_path / "base" / "skills"

    skills_tool = types.ModuleType("tools.skills_tool")
    skills_tool.SKILLS_DIR = baseline
    skills_tool._SKILLS_DIR_AT_IMPORT = baseline
    skills_tool._skills_dir = expected
    skill_manager_tool = types.ModuleType("tools.skill_manager_tool")
    skill_manager_tool.SKILLS_DIR = baseline
    skill_manager_tool._SKILLS_DIR_AT_IMPORT = baseline
    skill_manager_tool._skills_dir = lambda: expected

    monkeypatch.setitem(sys.modules, "tools.skills_tool", skills_tool)
    monkeypatch.setitem(sys.modules, "tools.skill_manager_tool", skill_manager_tool)

    assert _skill_modules_support_profile_home(profile_home) is False


def test_skill_modules_support_profile_home_returns_false_when_resolver_raises(monkeypatch, tmp_path):
    from api.profiles import _skill_modules_support_profile_home

    profile_home = tmp_path / "profile"
    expected = profile_home / "skills"
    baseline = tmp_path / "base" / "skills"

    def _raise():
        raise RuntimeError("not callable")

    skills_tool = types.ModuleType("tools.skills_tool")
    skills_tool.SKILLS_DIR = baseline
    skills_tool._SKILLS_DIR_AT_IMPORT = baseline
    skills_tool._skills_dir = _raise
    skill_manager_tool = types.ModuleType("tools.skill_manager_tool")
    skill_manager_tool.SKILLS_DIR = baseline
    skill_manager_tool._SKILLS_DIR_AT_IMPORT = baseline
    skill_manager_tool._skills_dir = lambda: expected

    monkeypatch.setitem(sys.modules, "tools.skills_tool", skills_tool)
    monkeypatch.setitem(sys.modules, "tools.skill_manager_tool", skill_manager_tool)

    assert _skill_modules_support_profile_home(profile_home) is False


def test_skill_modules_support_profile_home_returns_false_when_module_missing(monkeypatch, tmp_path):
    from api.profiles import _skill_modules_support_profile_home

    profile_home = tmp_path / "profile"
    expected = profile_home / "skills"
    baseline = tmp_path / "base" / "skills"

    skill_manager_tool = types.ModuleType("tools.skill_manager_tool")
    skill_manager_tool.SKILLS_DIR = baseline
    skill_manager_tool._SKILLS_DIR_AT_IMPORT = baseline
    skill_manager_tool._skills_dir = lambda: expected

    monkeypatch.delitem(sys.modules, "tools.skills_tool", raising=False)
    monkeypatch.setitem(sys.modules, "tools.skill_manager_tool", skill_manager_tool)

    assert _skill_modules_support_profile_home(profile_home) is False
