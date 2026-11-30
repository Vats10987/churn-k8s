"""Train the churn model on real data (UCI Online Retail) and package it for serving.

Writes model/churn_model.joblib, model/model_card.json and
model/sample_requests.json (real feature rows used by the load test).
"""
import json
import os
import sys
import time

import numpy as np
import pandas as pd
import joblib
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

WINDOW = 90
VERSION = os.environ.get("MODEL_VERSION", "1.0.0")
FEATURES = ["recency_days", "tenure_days", "frequency", "monetary",
            "distinct_products", "uk_customer", "avg_order_value", "orders_last_90d"]
UCI_URL = ("https://archive.ics.uci.edu/ml/machine-learning-databases/"
           "00352/Online%20Retail.xlsx")


def load():
    if os.environ.get("SYNTHETIC_TEST") == "1":
        rng = np.random.default_rng(0)
        rows = []
        for cid in range(12000, 13500):
            t = pd.Timestamp("2010-12-01") + pd.Timedelta(days=int(rng.integers(0, 330)))
            for _ in range(int(rng.geometric(0.25))):
                if t > pd.Timestamp("2011-12-09"):
                    break
                rows.append([str(500000 + len(rows)), f"S{rng.integers(1, 300)}", int(rng.integers(1, 20)),
                             t, float(rng.uniform(0.5, 10)), cid,
                             "United Kingdom" if rng.random() < .9 else "France"])
                t += pd.Timedelta(days=int(rng.exponential(45)) + 1)
        return pd.DataFrame(rows, columns=["InvoiceNo", "StockCode", "Quantity", "InvoiceDate",
                                           "UnitPrice", "CustomerID", "Country"])
    for attempt in range(3):
        try:
            print(f"Downloading UCI Online Retail (attempt {attempt + 1})...")
            return pd.read_excel(UCI_URL)
        except Exception as e:
            print(f"  failed: {e}")
            time.sleep(10)
    sys.exit("Could not download training data")


def clean(df):
    df = df.copy()
    df["InvoiceNo"] = df["InvoiceNo"].astype(str)
    df["StockCode"] = df["StockCode"].astype(str)
    df["InvoiceDate"] = pd.to_datetime(df["InvoiceDate"])
    df = df[~df["InvoiceNo"].str.startswith("C")]
    df = df[df["CustomerID"].notna() & (df["Quantity"] > 0) & (df["UnitPrice"] > 0)].drop_duplicates()
    df["CustomerID"] = df["CustomerID"].astype(int)
    df["Revenue"] = df["Quantity"] * df["UnitPrice"]
    return df


def snapshot(df, cutoff):
    past = df[df["InvoiceDate"] < cutoff]
    future = df[(df["InvoiceDate"] >= cutoff) & (df["InvoiceDate"] < cutoff + pd.Timedelta(days=WINDOW))]
    g = past.groupby("CustomerID")
    f = pd.DataFrame({
        "recency_days": (cutoff - g["InvoiceDate"].max()).dt.days,
        "tenure_days": (cutoff - g["InvoiceDate"].min()).dt.days,
        "frequency": g["InvoiceNo"].nunique(),
        "monetary": g["Revenue"].sum(),
        "distinct_products": g["StockCode"].nunique(),
        "uk_customer": (g["Country"].first() == "United Kingdom").astype(int),
    })
    f["avg_order_value"] = f["monetary"] / f["frequency"]
    recent = past[past["InvoiceDate"] >= cutoff - pd.Timedelta(days=90)]
    f["orders_last_90d"] = recent.groupby("CustomerID")["InvoiceNo"].nunique().reindex(f.index).fillna(0)
    f["monetary"] = np.log1p(f["monetary"])
    f["avg_order_value"] = np.log1p(f["avg_order_value"])
    f["churned"] = (~f.index.isin(set(future["CustomerID"]))).astype(int)
    return f


def main():
    df = clean(load())
    end = df["InvoiceDate"].max().normalize()
    test_cut = end - pd.Timedelta(days=WINDOW)
    train_cut = test_cut - pd.Timedelta(days=WINDOW)
    train, test = snapshot(df, train_cut), snapshot(df, test_cut)
    model = make_pipeline(StandardScaler(), LogisticRegression(max_iter=1000))
    model.fit(train[FEATURES], train["churned"])
    auc = roc_auc_score(test["churned"], model.predict_proba(test[FEATURES])[:, 1])

    os.makedirs("model", exist_ok=True)
    joblib.dump(model, "model/churn_model.joblib")
    card = {"model_version": VERSION, "features": FEATURES, "out_of_time_auroc": round(auc, 4),
            "train_rows": int(len(train)), "test_rows": int(len(test)),
            "train_snapshot": str(train_cut.date())}
    json.dump(card, open("model/model_card.json", "w"), indent=2)
    sample = test[FEATURES].head(1000).astype(float).to_dict("records")
    for r in sample:
        r["uk_customer"] = int(r["uk_customer"])
    json.dump(sample, open("model/sample_requests.json", "w"))
    print(f"Trained on {len(df):,} clean transactions | out-of-time AUROC {auc:.3f} | "
          f"saved model v{VERSION}")


if __name__ == "__main__":
    main()
