"""Every /api/v1 response is private and must never be stored by a client or a proxy."""

from starlette.types import ASGIApp, Message, Receive, Scope, Send

NO_STORE_PATH_PREFIX = "/api/v1/"


class NoStoreMiddleware:
    """Adds ``Cache-Control: no-store`` and ``Pragma: no-cache`` to every /api/v1 response.

    It wraps the whole application, so it also covers error envelopes, 401/403 responses and
    responses a route forgot to mark. Each header is replaced rather than duplicated.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith(NO_STORE_PATH_PREFIX):
            await self.app(scope, receive, send)
            return

        async def send_with_no_store(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = [
                    (name, value)
                    for name, value in message.get("headers", [])
                    if name.lower() not in (b"cache-control", b"pragma")
                ]
                headers.append((b"cache-control", b"no-store"))
                headers.append((b"pragma", b"no-cache"))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_no_store)
