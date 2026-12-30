from types import SimpleNamespace

from api.telemetry import _add_request_attributes, _add_response_attributes


class FakeSpan:
    def __init__(self):
        self.attrs = {}

    def set_attribute(self, key, value):
        self.attrs[key] = value


def test_request_headers_are_redacted():
    span = FakeSpan()
    request = SimpleNamespace(
        headers={"Authorization": "Bearer abc123", "Cookie": "sid=xyz", "Accept": "*/*"}
    )
    _add_request_attributes(span, request)
    out = span.attrs["http.request.headers"]
    assert "abc123" not in out and "sid=xyz" not in out
    assert "*/*" in out


def test_response_headers_are_redacted():
    span = FakeSpan()
    response = SimpleNamespace(
        headers={"Set-Cookie": "sid=xyz", "Content-Type": "application/json"},
        status_code=200,
    )
    _add_response_attributes(span, response)
    out = span.attrs["http.response.headers"]
    assert "sid=xyz" not in out
    assert "application/json" in out
