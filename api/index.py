from fastapi import FastAPI, Request

from app.main import app as inner

app = FastAPI(title="Task portfolio of Nahim")


@app.get("/{full_path:path}")
async def reveal(full_path: str, request: Request):
    # Temporary diagnostic: reveal the exact path Vercel sends the function.
    return {
        "scope_path": request.scope.get("path"),
        "root_path": request.scope.get("root_path"),
        "full_path": full_path,
        "url": str(request.url),
    }


app.mount("/api/index", inner)
