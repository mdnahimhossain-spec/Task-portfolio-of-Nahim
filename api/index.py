from fastapi import FastAPI

from app.main import app as inner

# Vercel rewrites every request to /api/index, so the inner app (whose routes
# live at "/", "/sbu/...", "/static/...") must be mounted under that prefix.
# Locally (uvicorn app.main:app) nothing changes: the inner app runs at root.
outer = FastAPI(title="Task portfolio of Nahim")
outer.mount("/api/index", inner)
app = outer
