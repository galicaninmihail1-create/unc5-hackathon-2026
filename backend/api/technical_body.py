"""Reject oversized technical JSON before FastAPI decodes it."""

from fastapi import Request
from fastapi.routing import APIRoute

from backend.services.errors import DomainError
from backend.services.technical_workspace import MAX_BYTES


class TechnicalBodyRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def bounded(request: Request):
            if request.method != "POST":
                return await handle(request)
            buf = bytearray()
            async for chunk in request.stream():
                if len(buf) + len(chunk) > MAX_BYTES:
                    raise DomainError(
                        "technical_resource_limit", "Превышен размер технической записи.", 413
                    )
                buf.extend(chunk)
            body = bytes(buf)

            async def receive():
                return {"type": "http.request", "body": body, "more_body": False}

            return await handle(Request(request.scope, receive))

        return bounded
