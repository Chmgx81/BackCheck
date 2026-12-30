from fastapi import FastAPI

app = FastAPI(
    title="BACKCHECK API",
    version="0.1.0",
    description="Backup recovery verification orchestration API.",
)


@app.get("/health", tags=["health"])
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "backcheck-api"}
