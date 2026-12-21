"""Bounded, non-redirecting JSON transport for model metadata requests."""

import json
from typing import Any
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Do not forward credential headers to a redirected host.
        raise HTTPError(req.full_url, code, "Model endpoint redirected", headers, fp)


def _request_json(url: str, headers: dict[str, str], timeout: float, *, direct: bool = False) -> Any:
    request = Request(url, headers=headers, method="GET")
    handlers = (_NoRedirect(), ProxyHandler({})) if direct else (_NoRedirect(),)
    with build_opener(*handlers).open(request, timeout=timeout) as response:
        body = response.read(2_000_001)
    if len(body) > 2_000_000:
        raise ValueError("Catalog response too large")
    return json.loads(body)
