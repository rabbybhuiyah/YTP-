from fastapi import FastAPI

from .routers import auth, config, edge, metrics

app = FastAPI(title="Retail Vision API")
app.include_router(auth.router)
app.include_router(config.router)
app.include_router(metrics.router)
app.include_router(edge.router)


@app.get("/health")
def health() -> dict:
    return {"ok": True}
