"""Unit tests for the scoring service. Uses a small stand-in model so tests run in seconds."""
import json
import os
import sys

import joblib
import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

FEATURES = ["recency_days", "tenure_days", "frequency", "monetary",
            "distinct_products", "uk_customer", "avg_order_value", "orders_last_90d"]
GOOD = {"recency_days": 30, "tenure_days": 200, "frequency": 4, "monetary": 6.5,
        "distinct_products": 20, "uk_customer": 1, "avg_order_value": 5.1, "orders_last_90d": 1}


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    d = tmp_path_factory.mktemp("model")
    rng = np.random.default_rng(0)
    X = pd.DataFrame(rng.random((200, len(FEATURES))), columns=FEATURES)
    y = (X["recency_days"] > 0.5).astype(int)
    joblib.dump(make_pipeline(StandardScaler(), LogisticRegression()).fit(X, y),
                d / "churn_model.joblib")
    json.dump({"model_version": "test", "features": FEATURES}, open(d / "model_card.json", "w"))
    os.environ["MODEL_DIR"] = str(d)
    sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
    import app.main as main  # imported once, after MODEL_DIR is set
    return TestClient(main.app)


def test_health_and_ready(client):
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/ready").json()["model_version"] == "test"


def test_predict_returns_probability_and_tier(client):
    r = client.post("/predict", json=GOOD)
    assert r.status_code == 200
    body = r.json()
    assert 0.0 <= body["churn_probability"] <= 1.0
    assert body["risk_tier"] in {"low", "medium", "high"}


def test_invalid_input_rejected(client):
    assert client.post("/predict", json=dict(GOOD, recency_days=-5)).status_code == 422
    assert client.post("/predict", json=dict(GOOD, uk_customer=3)).status_code == 422
    bad = dict(GOOD)
    bad.pop("frequency")
    assert client.post("/predict", json=bad).status_code == 422


def test_batch_matches_single(client):
    single = client.post("/predict", json=GOOD).json()["churn_probability"]
    batch = client.post("/predict_batch", json=[GOOD, GOOD]).json()["predictions"]
    assert len(batch) == 2 and all(b["churn_probability"] == single for b in batch)


def test_batch_limits(client):
    assert client.post("/predict_batch", json=[]).status_code == 400
    assert client.post("/predict_batch", json=[GOOD] * 5001).status_code == 413


def test_metrics_exposed(client):
    client.post("/predict", json=GOOD)
    text = client.get("/metrics").text
    assert "churn_requests_total" in text
    assert "churn_request_latency_seconds_bucket" in text
    assert "churn_predicted_probability_bucket" in text
