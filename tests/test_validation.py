"""Account-name validation (safety.py): the names that flow into
filesystem paths and xdotool searches must be plain tokens."""
import pytest

from gw2_alt_gui.safety import is_valid_account_name, validate_account_name


@pytest.mark.parametrize("name", ["main", "alt1", "my-alt_2", "A", "a-b_c9"])
def test_valid_names(name):
    assert validate_account_name(name) == name
    assert is_valid_account_name(name) is True


@pytest.mark.parametrize(
    "name",
    [
        "",
        "../escape",
        "..",
        "a/b",
        "a b",
        "a\tb",
        "-leading-dash",
        "trailing/",
        "with.dot",
        "with;semicolon",
        "with$dollar",
        "with'quote",
        'with"quote',
        "with\\backslash",
    ],
)
def test_invalid_names(name):
    with pytest.raises(ValueError):
        validate_account_name(name)
    assert is_valid_account_name(name) is False


def test_non_string_rejected():
    with pytest.raises(ValueError):
        validate_account_name(None)
    assert is_valid_account_name(None) is False
