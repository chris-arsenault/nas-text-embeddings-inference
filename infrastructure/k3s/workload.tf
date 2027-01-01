data "aws_ssm_parameter" "router" {
  for_each = {
    TRUST_ANCHOR_ARN = "trust-anchor-arn"
    PROFILE_ARN      = "profile-arn"
    ENTRY_ROLE_ARN   = "entry-role-arn"
    ROLE_ARN         = "workloads/nas-text-embeddings-inference/router/role-arn"
  }
  name = "/ahara/machines/${each.value}"
}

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

resource "kubernetes_persistent_volume_claim_v1" "router_storage" {
  for_each = {
    identity = "64Mi"
    qwen     = "8Gi"
  }
  wait_until_bound = false
  metadata {
    name      = "tei-${each.key}"
    namespace = kubernetes_namespace_v1.tei.metadata[0].name
  }
  spec {
    access_modes       = ["ReadWriteOnce"]
    storage_class_name = "local-path"
    resources {
      requests = { storage = each.value }
    }
  }
}

resource "kubernetes_deployment_v1" "tei" {
  timeouts {
    create = "25m"
    update = "25m"
  }

  metadata {
    name      = "text-embeddings-inference"
    namespace = kubernetes_namespace_v1.tei.metadata[0].name
    labels = {
      "app.kubernetes.io/name"    = "text-embeddings-inference"
      "app.kubernetes.io/part-of" = "nas-text-embeddings-inference"
    }
  }

  spec {
    replicas                  = 1
    progress_deadline_seconds = 1320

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
        automount_service_account_token = false
        priority_class_name             = "apps-standard"
        host_network                    = true
        dns_policy                      = "ClusterFirstWithHostNet"

        container {
          name  = "text-embeddings-inference"
          image = "ghcr.io/huggingface/text-embeddings-inference:cpu-1.9"

          security_context {
            allow_privilege_escalation = false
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
            value = "127.0.0.1"
          }
          env {
            name  = "PORT"
            value = "15362"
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
              host = "127.0.0.1"
              port = 15362
            }
            initial_delay_seconds = 10
            period_seconds        = 10
            timeout_seconds       = 5
            failure_threshold     = 30
          }

          liveness_probe {
            http_get {
              path = "/health"
              host = "127.0.0.1"
              port = 15362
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

        container {
          name    = "qwen"
          image   = "ghcr.io/ggml-org/llama.cpp@sha256:70418097fb0c345b461a32359a2ac0273e7bf455180037ee4ebc0952dbe220c2"
          command = ["/bin/sh", "-ec", file("${path.module}/qwen.sh")]

          security_context {
            allow_privilege_escalation = false
          }
          volume_mount {
            name       = "qwen"
            mount_path = "/models"
          }

          startup_probe {
            http_get {
              host = "127.0.0.1"
              port = 15363
              path = "/health"
            }
            period_seconds    = 10
            failure_threshold = 120
            timeout_seconds   = 5
          }
          readiness_probe {
            http_get {
              host = "127.0.0.1"
              port = 15363
              path = "/health"
            }
            period_seconds  = 15
            timeout_seconds = 5
          }
          resources {
            requests = {
              cpu    = "500m"
              memory = "5Gi"
            }
            limits = {
              cpu    = "4"
              memory = "12Gi"
            }
          }
        }

        container {
          name  = "router"
          image = "ghcr.io/chris-arsenault/nas-text-embeddings-inference/router:${var.image_tag}"

          security_context {
            allow_privilege_escalation = false
            capabilities {
              drop = ["ALL"]
            }
          }
          port {
            name           = "http"
            container_port = 5361
            protocol       = "TCP"
          }
          env {
            name  = "AWS_REGION"
            value = "us-east-1"
          }
          env {
            name  = "AWS_RA_ROUTER_WORKLOAD_ID"
            value = "spiffe://ahara/nas-text-embeddings-inference/router"
          }
          env {
            name  = "AWS_RA_ROUTER_ENROLLMENT_URL"
            value = "https://trust.local.ahara.io:8443"
          }
          dynamic "env" {
            for_each = data.aws_ssm_parameter.router
            content {
              name  = "AWS_RA_ROUTER_${env.key}"
              value = env.value.value
            }
          }
          volume_mount {
            name       = "identity"
            mount_path = "/identity"
          }
          readiness_probe {
            http_get {
              path = "/health"
              port = 5361
            }
            period_seconds  = 10
            timeout_seconds = 5
          }
          liveness_probe {
            http_get {
              path = "/live"
              port = 5361
            }
            period_seconds  = 15
            timeout_seconds = 5
          }
          resources {
            requests = {
              cpu    = "100m"
              memory = "192Mi"
            }
            limits = {
              cpu    = "2"
              memory = "1Gi"
            }
          }
        }

        dynamic "volume" {
          for_each = kubernetes_persistent_volume_claim_v1.router_storage
          content {
            name = volume.key
            persistent_volume_claim {
              claim_name = volume.value.metadata[0].name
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
