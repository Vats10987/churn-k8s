# Churn Risk API on Kubernetes: CI/CD, Terraform, Prometheus & Grafana

A production-style deployment of a churn-risk model trained on real e-commerce
transactions (UCI Online Retail, 541,909 rows).

Every push to `main` runs a GitHub Actions pipeline that:

1. **Tests** the service (pytest: predictions, input validation, batch limits, metrics).
2. **Trains** the model on real data with an out-of-time validation split.
3. **Builds** a container image (non-root, slim Python base).
4. **Creates** a Kubernetes cluster (kind) and **deploys with Terraform** (IaC):
   2 API replicas with readiness/liveness probes, resource limits and a
   zero-downtime rolling-update strategy, plus Prometheus and Grafana.
5. **Verifies** the live deployment: a load test (p50/p95/p99 latency, errors),
   batch scoring, input validation, Prometheus scraping every replica, and the
   provisioned Grafana dashboard.
6. **Rolls** every replica with zero unavailable pods.

```
GitHub push -> pytest -> train.py -> docker build -> kind cluster
            -> terraform apply (API x2 + Prometheus + Grafana)
            -> smoke_test.py (load test + monitoring checks) -> rolling restart
```

## Service
| Endpoint | Purpose |
| --- | --- |
| `GET /health`, `GET /ready` | liveness / readiness probes |
| `POST /predict` | churn probability + risk tier for one client |
| `POST /predict_batch` | up to 5,000 clients per call |
| `GET /metrics` | Prometheus metrics: request count, latency histogram, score distribution |

## Results
See the latest run's **job summary** in the Actions tab.

## Run the infrastructure elsewhere
Point `kube_context` in `terraform/main.tf` at any cluster (EKS, GKE, AKS) and push
the image to a registry; the same Terraform applies unchanged.
