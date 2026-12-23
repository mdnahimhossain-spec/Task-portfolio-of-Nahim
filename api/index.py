from app.main import app as inner


class NormalizePath:
    """Vercel routes requests to this function through the /api/index rewrite,
    so the ASGI app may receive paths like /api/index or /api/index/sbu/AAIL.
    Strip the prefix before the inner app (whose routes live at '/', '/sbu/...',
    '/static/...') sees the request. Locally (uvicorn app.main:app) this file is
    never used, so the inner app keeps working at root unchanged."""

    PREFIX = "/api/index"

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http":
            path = scope.get("path", "")
            if path == self.PREFIX:
                scope = {**scope, "path": "/"}
            elif path.startswith(self.PREFIX + "/"):
                scope = {**scope, "path": path[len(self.PREFIX):] or "/"}
        await self.app(scope, receive, send)


app = NormalizePath(inner)
