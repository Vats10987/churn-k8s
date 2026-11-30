"""Post-deployment verification: load test the live service, then confirm that
Prometheus scraped it and Grafana is serving the dashboard. Prints a summary
(and writes it to the GitHub Actions job summary when available)."""
import json
import os
import sys
import time

import numpy as np
import requests

API = os.environ.get("API_URL", "http://localhost:8080")
PROM = os.environ.get("PROM_URL", "http://localhost:9090")
GRAFANA = os.environ.get("GRAFANA_URL", "http://localhost:3000")
N = int(os.environ.get("N_REQUESTS", "1000"))
CHECK_MONITORING = os.environ.get("CHECK_MONITORING", "1") == "1"

rows = json.load(open("model/sample_requests.json"))
card = json.load(open("model/model_card.json"))
lines, failures = [], []


def log(msg):
    print(msg)
    lines.append(msg)


def wait_ok(url, tries=60):
    for _ in range(tries):
        try:
            if requests.get(url, timeout=2).ok:
                return True
        except requests.RequestException:
            pass
        time.sleep(2)
    return False


if not wait_ok(f"{API}/ready"):
    sys.exit("API never became ready")

# 1. Load test single predictions with real feature rows.
lat, errors = [], 0
s = requests.Session()
for i in range(N):
    t0 = time.perf_counter()
    r = s.post(f"{API}/predict", json=rows[i % len(rows)], timeout=5)
    lat.append((time.perf_counter() - t0) * 1000)
    errors += r.status_code != 200
lat = np.array(lat)

# 2. Batch scoring.
t0 = time.perf_counter()
rb = s.post(f"{API}/predict_batch", json=rows, timeout=30)
batch_ms = (time.perf_counter() - t0) * 1000
if rb.status_code != 200 or len(rb.json()["predictions"]) != len(rows):
    failures.append("batch scoring")

# 3. Input validation.
if s.post(f"{API}/predict", json=dict(rows[0], recency_days=-1), timeout=5).status_code != 422:
    failures.append("input validation")
if errors:
    failures.append(f"{errors} failed requests")

log("## Churn API on Kubernetes: deployment verification")
log(f"- Model v{card['model_version']}, out-of-time AUROC {card['out_of_time_auroc']}")
log(f"- Load test: {N:,} requests, {errors} errors | p50 {np.percentile(lat, 50):.1f} ms | "
    f"p95 {np.percentile(lat, 95):.1f} ms | p99 {np.percentile(lat, 99):.1f} ms "
    f"(through kubectl port-forward)")
log(f"- Batch: {len(rows):,} clients scored in {batch_ms:.0f} ms")

# 4. Monitoring: Prometheus scraped every replica, Grafana dashboard is live.
if CHECK_MONITORING:
    time.sleep(20)                      # allow at least 3 scrapes (5 s interval)

    def prom(q):
        r = requests.get(f"{PROM}/api/v1/query", params={"query": q}, timeout=10).json()
        res = r["data"]["result"]
        return float(res[0]["value"][1]) if res else float("nan")

    targets = prom('count(up{job="churn-api"} == 1)')
    total = prom('sum(churn_requests_total{endpoint="/predict"})')
    p95 = prom('histogram_quantile(0.95, sum(rate(churn_request_latency_seconds_bucket'
               '{endpoint="/predict"}[5m])) by (le)) * 1000')
    log(f"- Prometheus: {targets:.0f} replicas scraped and healthy | "
        f"{total:,.0f} /predict requests recorded | server-side p95 {p95:.2f} ms")
    if not targets >= 1:
        failures.append("prometheus targets")
    gh = requests.get(f"{GRAFANA}/api/health", timeout=10)
    dash = requests.get(f"{GRAFANA}/api/search", params={"query": "Churn"}, timeout=10).json()
    log(f"- Grafana: health {gh.json().get('database', '?')} | dashboards found: "
        f"{', '.join(d['title'] for d in dash) or 'none'}")
    if not dash:
        failures.append("grafana dashboard")

log(f"- Result: {'PASS' if not failures else 'FAIL: ' + ', '.join(failures)}")
if os.environ.get("GITHUB_STEP_SUMMARY"):
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
        f.write("\n".join(lines) + "\n")
sys.exit(1 if failures else 0)
