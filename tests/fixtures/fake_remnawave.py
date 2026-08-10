"""Фейк Remnawave API поверх httpx.MockTransport (ТЗ раздел 4.1 и 4.3).

`routes`: {префикс пути: результат}. Результат это `httpx.Response`,
исключение (бросается транспортом, для таймаутов) или список результатов,
который выдаётся по одному на запрос (для проверки ретраев; после исчерпания
повторяется последний элемент).

    client = make_remnawave_client({
        '/api/users': httpx.Response(200, json={'response': {'users': []}}),
        '/api/nodes': [httpx.Response(500), httpx.Response(200, json={})],
        '/api/slow': httpx.ConnectTimeout('boom'),
    })
"""

from __future__ import annotations

from collections.abc import Mapping

import httpx


RouteResult = httpx.Response | Exception
Route = RouteResult | list[RouteResult]


def make_remnawave_client(routes: Mapping[str, Route] | None = None) -> httpx.AsyncClient:
    routes = dict(routes or {})
    calls: dict[str, int] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        for prefix, route in routes.items():
            if not request.url.path.startswith(prefix):
                continue
            if isinstance(route, list):
                index = calls.get(prefix, 0)
                calls[prefix] = index + 1
                route = route[min(index, len(route) - 1)]
            if isinstance(route, Exception):
                raise route
            return route
        return httpx.Response(404, json={'error': f'no route for {request.url.path}'})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url='https://panel.test')
