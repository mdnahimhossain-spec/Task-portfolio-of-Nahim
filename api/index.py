from app.main import app as inner


class NormalizePath:
    """Vercel rewrites every request to /api/index, so the function receives
    paths like /api/index or /api/index/sbu/AAIL. This middleware strips that
    prefix before the inner app (whose routes live at '/', '/sbu/...', ...) sees
    the request. Locally (uvicorn app.main:app) this file is never used, so the
    inner app keeps working at root as before."""

    PREFIX = "/api/index"

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http":
            path = scope.get("path", "")
            print("[DEBUG] received path:", path, flush=True)
            if path == self.PREFIX:
                scope = {**scope, "path": "/"}
            elif path.startswith(self.PREFIX + "/"):
                scope = {**scope, "path": path[len(self.PREFIX):] or "/"}
            print("[DEBUG] normalized to:", scope.get("path"), flush=True)
        await self.app(scope, receive, send)


app = NormalizePath(inner)
