# Infrastructure as code for the churn scoring service and its monitoring stack.
# Target: any Kubernetes cluster (CI uses a kind cluster; point kube_context at EKS/GKE/AKS in production).

terraform {
  required_version = ">= 1.5"
  required_providers {
    kubernetes = {
      source  = "hashicorp/kubernetes"
      version = "~> 2.35"
    }
  }
}

provider "kubernetes" {
  config_path    = "~/.kube/config"
  config_context = var.kube_context
}

variable "image" {
  description = "Container image for the churn API"
  type        = string
}

variable "replicas" {
  description = "Number of API replicas"
  type        = number
  default     = 2
}

variable "kube_context" {
  description = "kubeconfig context to deploy into"
  type        = string
  default     = "kind-churn"
}

locals {
  ns         = kubernetes_namespace_v1.ml.metadata[0].name
  api_labels = { app = "churn-api" }
}

resource "kubernetes_namespace_v1" "ml" {
  metadata {
    name = "ml"
  }
}

# ---------------------------------------------------------------- churn API
resource "kubernetes_deployment_v1" "api" {
  metadata {
    name      = "churn-api"
    namespace = local.ns
    labels    = local.api_labels
  }

  spec {
    replicas = var.replicas

    selector {
      match_labels = local.api_labels
    }

    strategy {
      type = "RollingUpdate"
      rolling_update {
        max_unavailable = "0"
        max_surge       = "1"
      }
    }

    template {
      metadata {
        labels = local.api_labels
      }

      spec {
        container {
          name              = "api"
          image             = var.image
          image_pull_policy = "IfNotPresent"

          port {
            container_port = 8000
          }

          resources {
            requests = {
              cpu    = "100m"
              memory = "256Mi"
            }
            limits = {
              cpu    = "500m"
              memory = "512Mi"
            }
          }

          readiness_probe {
            http_get {
              path = "/ready"
              port = 8000
            }
            initial_delay_seconds = 3
            period_seconds        = 5
          }

          liveness_probe {
            http_get {
              path = "/health"
              port = 8000
            }
            initial_delay_seconds = 10
            period_seconds        = 10
          }
        }
      }
    }
  }

  wait_for_rollout = true
}

resource "kubernetes_service_v1" "api" {
  metadata {
    name      = "churn-api"
    namespace = local.ns
  }
  spec {
    selector = local.api_labels
    port {
      port        = 80
      target_port = 8000
    }
  }
}

# Headless service: Prometheus discovers and scrapes every replica individually.
resource "kubernetes_service_v1" "api_headless" {
  metadata {
    name      = "churn-api-headless"
    namespace = local.ns
  }
  spec {
    cluster_ip = "None"
    selector   = local.api_labels
    port {
      port        = 8000
      target_port = 8000
    }
  }
}

# ---------------------------------------------------------------- Prometheus
resource "kubernetes_config_map_v1" "prometheus" {
  metadata {
    name      = "prometheus-config"
    namespace = local.ns
  }
  data = {
    "prometheus.yml" = <<-EOT
      global:
        scrape_interval: 5s
      scrape_configs:
        - job_name: churn-api
          dns_sd_configs:
            - names: ["churn-api-headless.ml.svc.cluster.local"]
              type: A
              port: 8000
    EOT
  }
}

resource "kubernetes_deployment_v1" "prometheus" {
  metadata {
    name      = "prometheus"
    namespace = local.ns
    labels    = { app = "prometheus" }
  }
  spec {
    replicas = 1
    selector {
      match_labels = { app = "prometheus" }
    }
    template {
      metadata {
        labels = { app = "prometheus" }
      }
      spec {
        container {
          name  = "prometheus"
          image = "prom/prometheus:v2.53.0"
          args  = ["--config.file=/etc/prometheus/prometheus.yml"]
          port {
            container_port = 9090
          }
          volume_mount {
            name       = "config"
            mount_path = "/etc/prometheus"
          }
        }
        volume {
          name = "config"
          config_map {
            name = kubernetes_config_map_v1.prometheus.metadata[0].name
          }
        }
      }
    }
  }
}

resource "kubernetes_service_v1" "prometheus" {
  metadata {
    name      = "prometheus"
    namespace = local.ns
  }
  spec {
    selector = { app = "prometheus" }
    port {
      port        = 9090
      target_port = 9090
    }
  }
}

# ---------------------------------------------------------------- Grafana
resource "kubernetes_config_map_v1" "grafana_provisioning" {
  metadata {
    name      = "grafana-provisioning"
    namespace = local.ns
  }
  data = {
    "datasources.yml" = <<-EOT
      apiVersion: 1
      datasources:
        - name: Prometheus
          uid: prom
          type: prometheus
          access: proxy
          url: http://prometheus.ml.svc.cluster.local:9090
          isDefault: true
    EOT
    "dashboards.yml" = <<-EOT
      apiVersion: 1
      providers:
        - name: churn
          type: file
          options:
            path: /var/lib/grafana/dashboards
    EOT
  }
}

resource "kubernetes_config_map_v1" "grafana_dashboards" {
  metadata {
    name      = "grafana-dashboards"
    namespace = local.ns
  }
  data = {
    "churn-api.json" = file("${path.module}/churn_dashboard.json")
  }
}

resource "kubernetes_deployment_v1" "grafana" {
  metadata {
    name      = "grafana"
    namespace = local.ns
    labels    = { app = "grafana" }
  }
  spec {
    replicas = 1
    selector {
      match_labels = { app = "grafana" }
    }
    template {
      metadata {
        labels = { app = "grafana" }
      }
      spec {
        container {
          name  = "grafana"
          image = "grafana/grafana:11.1.0"
          env {
            name  = "GF_AUTH_ANONYMOUS_ENABLED"
            value = "true"
          }
          env {
            name  = "GF_AUTH_ANONYMOUS_ORG_ROLE"
            value = "Viewer"
          }
          port {
            container_port = 3000
          }
          volume_mount {
            name       = "provisioning"
            mount_path = "/etc/grafana/provisioning/datasources/datasources.yml"
            sub_path   = "datasources.yml"
          }
          volume_mount {
            name       = "provisioning"
            mount_path = "/etc/grafana/provisioning/dashboards/dashboards.yml"
            sub_path   = "dashboards.yml"
          }
          volume_mount {
            name       = "dashboards"
            mount_path = "/var/lib/grafana/dashboards"
          }
        }
        volume {
          name = "provisioning"
          config_map {
            name = kubernetes_config_map_v1.grafana_provisioning.metadata[0].name
          }
        }
        volume {
          name = "dashboards"
          config_map {
            name = kubernetes_config_map_v1.grafana_dashboards.metadata[0].name
          }
        }
      }
    }
  }
}

resource "kubernetes_service_v1" "grafana" {
  metadata {
    name      = "grafana"
    namespace = local.ns
  }
  spec {
    selector = { app = "grafana" }
    port {
      port        = 3000
      target_port = 3000
    }
  }
}

output "api_replicas" {
  value = var.replicas
}
