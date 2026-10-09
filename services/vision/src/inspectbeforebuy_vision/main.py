"""Process health endpoint for the Step 01 infrastructure skeleton."""

from fastapi import FastAPI

app = FastAPI(title="InspectBeforeBuy vision", version="0.1.0")


@app.get("/health")
def health() -> dict[str, str]:
    return {"service": "vision", "status": "ok", "stage": "infrastructure-01"}
