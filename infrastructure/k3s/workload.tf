resource "kubernetes_namespace_v1" "tei" {
  metadata {
    name = "nas-text-embeddings-inference"
    labels = {
      "app.kubernetes.io/managed-by" = "terraform"
      "app.kubernetes.io/part-of"    = "nas-text-embeddings-inference"
    }
  }
}

resource "kubernetes_persistent_volume_claim_v1" "model_cache" {
  wait_until_bound = false

  metadata {
    name      = "tei-model-cache"
    namespace = kubernetes_namespace_v1.tei.metadata[0].name
  }

  spec {
    access_modes       = ["ReadWriteOnce"]
    storage_class_name = "local-path"
    resources {
      requests = {
        storage = "4Gi"
      }
    }
  }
}

resource "kubernetes_deployment_v1" "tei" {
  metadata {
    name      = "text-embeddings-inference"
    namespace = kubernetes_namespace_v1.tei.metadata[0].name
    labels = {
      "app.kubernetes.io/name"    = "text-embeddings-inference"
      "app.kubernetes.io/part-of" = "nas-text-embeddings-inference"
    }
  }

  spec {
    replicas = 1

    # Single-node hostNetwork deployment: old pod must release :5361 before the
    # replacement binds.
    strategy {
      type = "Recreate"
    }

    selector {
      match_labels = {
        "app.kubernetes.io/name" = "text-embeddings-inference"
      }
    }

    template {
      metadata {
        labels = {
          "app.kubernetes.io/name"    = "text-embeddings-inference"
          "app.kubernetes.io/part-of" = "nas-text-embeddings-inference"
        }
      }

      spec {
        priority_class_name = "apps-standard"
        host_network        = true
        dns_policy          = "ClusterFirstWithHostNet"

        container {
          name  = "text-embeddings-inference"
          image = "ghcr.io/huggingface/text-embeddings-inference:cpu-1.9"

          security_context {
            allow_privilege_escalation = false
          }

          port {
            name           = "http"
            container_port = 5361
            protocol       = "TCP"
          }

          env {
            name  = "MODEL_ID"
            value = "nomic-ai/nomic-embed-text-v1.5"
          }
          env {
            name  = "REVISION"
            value = "e5cf08aadaa33385f5990def41f7a23405aec398"
          }
          env {
            name  = "HOSTNAME"
            value = "0.0.0.0"
          }
          env {
            name  = "PORT"
            value = "5361"
          }
          env {
            name  = "HUGGINGFACE_HUB_CACHE"
            value = "/data"
          }
          env {
            name  = "MAX_CLIENT_BATCH_SIZE"
            value = "32"
          }
          env {
            name  = "POOLING"
            value = "mean"
          }
          env {
            name  = "AUTO_TRUNCATE"
            value = "true"
          }
          env {
            name  = "TOKENIZATION_WORKERS"
            value = "8"
          }
          env {
            name  = "OMP_NUM_THREADS"
            value = "8"
          }
          env {
            name  = "RAYON_NUM_THREADS"
            value = "8"
          }

          volume_mount {
            name       = "model-cache"
            mount_path = "/data"
          }

          readiness_probe {
            http_get {
              path = "/health"
              port = 5361
            }
            initial_delay_seconds = 10
            period_seconds        = 10
            timeout_seconds       = 5
            failure_threshold     = 30
          }

          liveness_probe {
            http_get {
              path = "/health"
              port = 5361
            }
            initial_delay_seconds = 180
            period_seconds        = 30
            timeout_seconds       = 5
          }

          resources {
            requests = {
              cpu    = "500m"
              memory = "2Gi"
            }
            limits = {
              cpu    = "8"
              memory = "12Gi"
            }
          }
        }

        volume {
          name = "model-cache"
          persistent_volume_claim {
            claim_name = kubernetes_persistent_volume_claim_v1.model_cache.metadata[0].name
          }
        }
      }
    }
  }
}
