"""Deterministic URL helpers.

Both the demo signer and the mock server canonicalize URLs the same way. This
avoids signature mismatches caused solely by query-parameter ordering.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


def canonical_url(url: str, *, exclude: Iterable[str] = ()) -> str:
    """Return a stable representation of ``url``.

    Query parameters are sorted by name then value. ``exclude`` removes
    authentication parameters (for example ``sig`` and ``ts``) before
    canonicalization. The fragment is dropped because it is never sent to the
    server.
    """

    parts = urlsplit(url)
    excluded = set(exclude)
    pairs = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key not in excluded
    ]
    pairs.sort(key=lambda item: (item[0], item[1]))
    query = urlencode(pairs, doseq=True)
    return urlunsplit(
        (parts.scheme.lower(), parts.netloc.lower(), parts.path, query, "")
    )


def with_query_params(url: str, params: Mapping[str, str]) -> str:
    """Return ``url`` with ``params`` added, replacing existing keys."""

    parts = urlsplit(url)
    replaced = set(params)
    pairs = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key not in replaced
    ]
    pairs.extend((str(key), str(value)) for key, value in params.items())
    query = urlencode(pairs, doseq=True)
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, query, parts.fragment)
    )
