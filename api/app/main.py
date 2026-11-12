from fastapi import FastAPI

from .routers import auth, birds, config, edge, metrics, vision

app = FastAPI(title="Retail Vision API")
app.include_router(auth.router)
app.include_router(config.router)
app.include_router(metrics.router)
app.include_router(edge.router)
app.include_router(vision.router)
app.include_router(birds.router)


@app.get("/health")
def health() -> dict:
    return {"ok": True}
