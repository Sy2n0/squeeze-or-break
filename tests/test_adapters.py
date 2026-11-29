import pytest

from squeeze_or_break.adapters import Adapter, BaselineAdapter, get_adapter


def test_registry():
    assert isinstance(get_adapter("baseline"), BaselineAdapter)
    with pytest.raises(ValueError, match="unknown tool"):
        get_adapter("nope")


def test_baseline_passes_env_through_without_mutation(tmp_path):
    a = get_adapter("baseline")
    a.install()
    assert a.version()
    env = {"FOO": "bar"}
    out = a.setup(tmp_path, env)
    assert out == env and out is not env
    a.teardown()


def test_adapter_is_abstract():
    with pytest.raises(TypeError):
        Adapter()  # type: ignore[abstract]
