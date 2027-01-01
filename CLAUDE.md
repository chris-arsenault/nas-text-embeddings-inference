# nas-text-embeddings-inference

This repo owns the single NAS K3s deployment in infrastructure/k3s and the
embedding router in router/. Keep the LAN endpoint on port 5361 and use the
upstream TEI and llama.cpp images for local inference.

- Preserve unprefixed Nomic requests and the native TEI routes. Never fall
  back across models or send local traffic to a hosted model.
- Keep IAM and SSM discovery parameters in ahara-infra and the workload
  enrollment declaration in ahara-trust. Only the router mounts /identity.
  Keep secrets, input text and vectors out of logs and source control.
- Keep shared build and deployment tooling in ahara. Run make ci before handoff.
