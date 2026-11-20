import httpx
import pytest
import respx

from ghprov.identity.graph import GRAPH_BASE_URL, GraphAuthError, GraphClient, GraphError


def make_client(sleeps: list[float] | None = None, max_retries: int = 3) -> GraphClient:
    recorded = sleeps if sleeps is not None else []
    return GraphClient(lambda: "tok", max_retries=max_retries, sleep=recorded.append)


@respx.mock
def test_follows_next_link_and_sends_bearer_token() -> None:
    route = respx.get(f"{GRAPH_BASE_URL}/groups").mock(
        side_effect=[
            httpx.Response(
                200,
                json={"value": [{"id": "1"}], "@odata.nextLink": f"{GRAPH_BASE_URL}/groups?page=2"},
            ),
            httpx.Response(200, json={"value": [{"id": "2"}]}),
        ]
    )

    items = list(make_client().get_paged("/groups", {"$top": "999"}))

    assert [i["id"] for i in items] == ["1", "2"]
    assert all(c.request.headers["Authorization"] == "Bearer tok" for c in route.calls)
    assert route.calls[1].request.url.params["page"] == "2"
    assert "$top" not in route.calls[1].request.url.params


@respx.mock
def test_refuses_next_link_to_another_host() -> None:
    respx.get(f"{GRAPH_BASE_URL}/groups").mock(
        return_value=httpx.Response(
            200, json={"value": [], "@odata.nextLink": "https://evil.example/steal"}
        )
    )
    with pytest.raises(GraphError, match="different host"):
        list(make_client().get_paged("/groups"))


@respx.mock
def test_retries_throttling_using_retry_after() -> None:
    route = respx.get(f"{GRAPH_BASE_URL}/groups").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "7"}),
            httpx.Response(503),
            httpx.Response(200, json={"value": [{"id": "1"}]}),
        ]
    )
    sleeps: list[float] = []

    items = list(make_client(sleeps).get_paged("/groups"))

    assert items == [{"id": "1"}]
    assert route.call_count == 3
    assert sleeps == [7.0, 2.0]


@respx.mock
def test_gives_up_after_max_retries() -> None:
    route = respx.get(f"{GRAPH_BASE_URL}/groups").mock(return_value=httpx.Response(429))
    with pytest.raises(GraphError) as excinfo:
        list(make_client(max_retries=2).get_paged("/groups"))
    assert excinfo.value.status == 429
    assert route.call_count == 3


@respx.mock
@pytest.mark.parametrize("status", [401, 403])
def test_auth_failures_raise_auth_error_without_retry(status: int) -> None:
    route = respx.get(f"{GRAPH_BASE_URL}/groups").mock(
        return_value=httpx.Response(
            status, json={"error": {"code": "Authorization_RequestDenied", "message": "nope"}}
        )
    )
    with pytest.raises(GraphAuthError, match="GroupMember.Read.All") as excinfo:
        list(make_client().get_paged("/groups"))
    assert route.call_count == 1
    assert f"GET {GRAPH_BASE_URL}/groups returned {status}" in str(excinfo.value)
    assert "nope" in str(excinfo.value)


@respx.mock
def test_error_names_the_request_without_leaking_query_values() -> None:
    respx.get(f"{GRAPH_BASE_URL}/groups/abc/transitiveMembers/microsoft.graph.user").mock(
        return_value=httpx.Response(404, json={"error": {"code": "NotFound", "message": "gone"}})
    )
    with pytest.raises(GraphError) as excinfo:
        list(
            make_client().get_paged(
                "/groups/abc/transitiveMembers/microsoft.graph.user", {"$select": "id"}
            )
        )
    text = str(excinfo.value)
    assert "/groups/abc/transitiveMembers/microsoft.graph.user" in text
    assert "$select" not in text
    assert "gone" in text


@respx.mock
def test_exhausted_retries_say_so() -> None:
    respx.get(f"{GRAPH_BASE_URL}/groups").mock(return_value=httpx.Response(429))
    with pytest.raises(GraphError, match="gave up after 2 retries"):
        list(make_client(max_retries=2).get_paged("/groups"))


@respx.mock
def test_transport_failure_names_the_request_and_retry_count() -> None:
    respx.get(f"{GRAPH_BASE_URL}/groups").mock(side_effect=httpx.ConnectError("dns failure"))
    with pytest.raises(GraphError, match=r"GET .*/groups failed after 1 retries.*dns failure"):
        list(make_client(max_retries=1).get_paged("/groups"))


@respx.mock
@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (httpx.Response(200, text="<html>proxy login</html>"), "not valid JSON"),
        (httpx.Response(200, json=["a"]), "not an object"),
    ],
)
def test_unexpected_response_bodies_fail_with_context(
    response: httpx.Response, expected: str
) -> None:
    respx.get(f"{GRAPH_BASE_URL}/groups").mock(return_value=response)
    with pytest.raises(GraphError, match=expected):
        list(make_client().get_paged("/groups"))


@respx.mock
def test_retries_transport_errors() -> None:
    route = respx.get(f"{GRAPH_BASE_URL}/groups").mock(
        side_effect=[httpx.ConnectError("boom"), httpx.Response(200, json={"value": []})]
    )
    assert list(make_client().get_paged("/groups")) == []
    assert route.call_count == 2
