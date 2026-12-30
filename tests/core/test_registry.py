import pytest

from promise_pi.core import ComponentRegistry


def test_same_component_handles_multiple_types():
    registry = ComponentRegistry()

    class Formatter:
        def normalize(self, text):
            return text.strip()

        def format_number(self, number):
            return f"{number:03d}"

    formatter = Formatter()
    registry.register(str, formatter.normalize)
    registry.register(int, formatter.format_number)
    assert registry.dispatch(" hi ") == "hi"
    assert registry.dispatch(2) == "002"


def test_duplicate_registration_does_not_replace_handler():
    registry = ComponentRegistry()
    registry.register(str, str.upper)
    with pytest.raises(ValueError, match="已注册.*str"):
        registry.register(str, str.lower)
    assert registry.dispatch("abc") == "ABC"


def test_exact_type_only_and_unknown_type_is_explicit():
    registry = ComponentRegistry()
    registry.register(int, str)
    with pytest.raises(LookupError, match="未注册.*bool"):
        registry.dispatch(True)


def test_invalid_handler_fails_at_registration():
    with pytest.raises(TypeError):
        ComponentRegistry().register(str, None)
