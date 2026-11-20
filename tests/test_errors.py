import pytest

from ghprov.errors import GhprovError, error_context
from ghprov.identity.graph import GraphAuthError, GraphError


def test_context_is_rendered_outermost_first() -> None:
    error = GhprovError("boom")
    error.add_context("reading group 'g'")
    error.add_context("planning org-a")

    assert str(error) == "planning org-a: reading group 'g': boom"
    assert error.message == "boom"


def test_error_context_keeps_type_and_attributes() -> None:
    with pytest.raises(GraphAuthError) as excinfo, error_context("listing groups"):
        raise GraphAuthError("403 forbidden", status=403, code="Denied")

    assert str(excinfo.value) == "listing groups: 403 forbidden"
    assert excinfo.value.status == 403
    assert excinfo.value.code == "Denied"


def test_nested_error_context_stacks() -> None:
    with pytest.raises(GraphError) as excinfo, error_context("outer"), error_context("inner"):
        raise GraphError("boom")

    assert str(excinfo.value) == "outer: inner: boom"


def test_error_context_ignores_unrelated_exceptions() -> None:
    with pytest.raises(ValueError, match="bug"), error_context("ignored"):
        raise ValueError("bug")
