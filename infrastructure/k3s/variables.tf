variable "k3s_host" {
  description = "K3s apiserver URL (loopback SSM tunnel during CI deploy)."
  type        = string
}

variable "k3s_ca_cert" {
  description = "PEM-encoded K3s cluster CA certificate."
  type        = string
}

variable "k3s_token" {
  description = "Bearer token for the K3s deployer ServiceAccount."
  type        = string
  sensitive   = true
}

variable "image_tag" {
  description = "Unused for vendor image; accepted by the shared deploy-k3s action."
  type        = string
  default     = "latest"
}
