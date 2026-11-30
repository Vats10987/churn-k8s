"""Churn-risk scoring service: FastAPI + Prometheus metrics."""
import json
import os
import time
from typing import List

import joblib
import pandas as pd
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest
from pydantic import BaseModel, Field

MODEL_DIR = os.environ.get("MODEL_DIR", "model")
model = joblib.load(os.path.join(MODEL_DIR, "churn_model.joblib"))
card = json.load(open(os.path.join(MODEL_DIR, "model_card.json")))
FEATURES = card["features"]

REQUESTS = Counter("churn_requests_total", "HTTP requests", ["endpoint", "status"])
LATENCY = Histogram("churn_request_latency_seconds", "Request latency", ["endpoint"],
                    buckets=(0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0))
SCORES = Histogram("churn_predicted_probability", "Predicted churn probability",
                   buckets=[i / 10 for i in range(1, 11)])
MODEL_INFO = Gauge("churn_model_info", "Loaded model", ["version"])
MODEL_INFO.labels(card["model_version"]).set(1)

app = FastAPI(title="Churn Risk API", version=card["model_version"])


class Client(BaseModel):
    recency_days: float = Field(ge=0)
    tenure_days: float = Field(ge=0)
    frequency: float = Field(ge=1)
    monetary: float
    distinct_products: float = Field(ge=0)
    uk_customer: int = Field(ge=0, le=1)
    avg_order_value: float
    orders_last_90d: float = Field(ge=0)


def tier(p: float) -> str:
    return "high" if p >= 0.6 else "medium" if p >= 0.35 else "low"


@app.middleware("http")
async def metrics_middleware(request: Request, call_next):
    path = request.url.path
    if path == "/metrics":
        return await call_next(request)
    start = time.perf_counter()
    response = await call_next(request)
    LATENCY.labels(path).observe(time.perf_counter() - start)
    REQUESTS.labels(path, str(response.status_code)).inc()
    return response


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/ready")
def ready():
    return {"ready": True, "model_version": card["model_version"]}


@app.post("/predict")
def predict(c: Client):
    x = pd.DataFrame([c.model_dump()])[FEATURES]
    p = float(model.predict_proba(x)[0, 1])
    SCORES.observe(p)
    return {"churn_probability": round(p, 4), "risk_tier": tier(p),
            "model_version": card["model_version"]}


@app.post("/predict_batch")
def predict_batch(clients: List[Client]):
    if not clients:
        raise HTTPException(400, "empty batch")
    if len(clients) > 5000:
        raise HTTPException(413, "max 5000 clients per batch")
    x = pd.DataFrame([c.model_dump() for c in clients])[FEATURES]
    ps = model.predict_proba(x)[:, 1]
    for p in ps:
        SCORES.observe(float(p))
    return {"predictions": [{"churn_probability": round(float(p), 4), "risk_tier": tier(float(p))}
                            for p in ps],
            "model_version": card["model_version"]}


@app.get("/metrics")
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
