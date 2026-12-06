"""Property-based tests for namespaced channel-name validation.

The enumerated cases in ``test_channel_validation.py`` stay in place as named
examples and regressions.  These tests state the same rule as invariants over
generated names, so a new character class or boundary is checked without
editing a case list.

The strategy generates stream segments from the documented grammar.  The
oracle is an independent statement of that rule, not a copy of the validator.
"""

from __future__ import annotations

import re

import pytest
from hypothesis import given
from hypothesis import strategies as st
from mansio.operations import OperationError
from mansio.operations.validation import validate_channel_name

NAMESPACE = "project:team"

# Stream segments: 1-64 chars, lowercase, first char alphanumeric, last char
# alphanumeric, and no consecutive dots.
_STREAM_FIRST = "abcdefghijklmnopqrstuvwxyz0123456789"
_STREAM_CHARS = "abcdefghijklmnopqrstuvwxyz0123456789.-_"
_STREAM_ENDS = "abcdefghijklmnopqrstuvwxyz0123456789"
_DOUBLE_DOTS = re.compile(r"\.\.")

valid_streams = st.builds(
    lambda first, middle, last: first + middle + last,
    st.sampled_from(_STREAM_FIRST),
    st.text(alphabet=_STREAM_CHARS, min_size=0, max_size=62),
    st.sampled_from(_STREAM_ENDS),
).filter(lambda name: _DOUBLE_DOTS.search(name) is None)


def _spec_stream(name: str) -> bool:
    """Independent statement of the stream naming rule."""
    return (
        1 <= len(name) <= 64
        and name[0] in _STREAM_FIRST
        and all(char in _STREAM_CHARS for char in name)
        and name[-1] in _STREAM_ENDS
        and _DOUBLE_DOTS.search(name) is None
    )


@given(valid_streams)
def test_generated_project_stream_names_are_accepted(name: str) -> None:
    assert _spec_stream(name)
    validate_channel_name(f"{NAMESPACE}/{name}")


@given(valid_streams)
def test_stream_name_mutations_are_rejected(name: str) -> None:
    mutations = [
        "",
        name + "a" * (65 - len(name)),
        "_" + name,
        "." + name,
        name.upper() if name.upper() != name else name + "A",
        name[:1] + ".." + name[1:],
        name + ":",
        "x:" + name,
    ]
    for mutated in mutations:
        with pytest.raises(OperationError):
            validate_channel_name(f"{NAMESPACE}/{mutated}")


def test_project_channel_name_with_trailing_newline_is_rejected() -> None:
    with pytest.raises(OperationError):
        validate_channel_name(f"{NAMESPACE}/abc\n")
