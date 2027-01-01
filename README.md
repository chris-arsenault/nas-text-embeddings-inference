# NAS text embeddings

One K3s pod serves the LAN at `http://192.168.66.3:5361`. The router owns
the HTTP API. Hugging Face TEI and llama.cpp listen on host loopback at
15362 and 15363. The LAN endpoint has no per-caller authentication.
Anyone with access to it can request a billable Titan invocation.

## Choosing a model

Send a string or up to 32 strings to `POST /v1/embeddings`. The response
uses OpenAI-style indexed embeddings, the canonical model and token usage.
Use `encoding_format` of `float` (default) or `base64` (little-endian float32).
`GET /v1/models` lists the routes and default dimensions.

| Model ID | Where input goes | Default dimensions | Input handling |
| --- | --- | ---: | --- |
| `nomic-ai/nomic-embed-text-v1.5` | Local TEI | 768 | Plain input by default. Explicit `input_type` adds `search_query: ` or `search_document: `. |
| `qwen3-8b` | Local llama.cpp, Qwen3 Embedding 8B Q4_K_M | 4096 | Queries get an instruction. Documents and plain input pass through unchanged. |
| `amazon.titan-embed-text-v2:0` | Direct Bedrock in us-east-1 | 1024 | Plain text for both roles. Only an explicit request for this ID sends text to AWS. |

Omitting `model` or using the older `nomic-embed-text` name selects Nomic.
Existing clients that already prefix text should omit `input_type`.
Use separate indexes for distinct models, dimensions and formatting conventions.
Changing document formatting requires embedding the documents again.
A failed request never switches models.

For a local Qwen search, embed passages with `input_type: "document"` and
search them with `input_type: "query"` at the same dimensions.

```sh
curl -fsS http://192.168.66.3:5361/v1/embeddings \
  -H 'Content-Type: application/json' \
  -d '{"model":"qwen3-8b","input":"Where are backups kept?","input_type":"query","dimensions":1024}'
```

Qwen queries accept an optional `instruction` replacing the default retrieval
task. The router produces `Instruct: <task>\nQuery: <text>`. Qwen uses one CPU
slot with 8192 tokens including the instruction. Shortened vectors (32 to
4096 dimensions) are normalized after slicing. Nomic delegates dimensionality
and truncation to TEI. Titan supports 256, 512 or 1024 dimensions and one
input per invocation, with up to eight requests in flight. All routes accept
at most 50,000 characters per item and remain subject to model token limits.

Native `/info`, `/embed`, `/tokenize` and `/decode` go directly to Nomic.
`/live` checks the router and `/health` checks Nomic. K3s checks Qwen
separately. None of these probes invokes Bedrock. `/metrics` exports router
latency, tokens and errors by model. The router disables access logs.

## Deployment order

1. Apply the ahara-infra control stack. The machine role
   `ahara-machine-nas-text-embeddings-inference-router` trusts the shared
   IAM Roles Anywhere entry role for
   `spiffe://ahara/nas-text-embeddings-inference/router`. Its permissions
   boundary allows only `bedrock:InvokeModel` for Titan Text Embeddings V2
   in us-east-1. The deployer reads the published role ARN and shared
   discovery parameters under `/ahara/machines/`.
2. Deploy the matching allowed workload in ahara-trust. The router generates
   its own private key on the identity PVC. It pins the CA at first enrollment,
   verifies the certificate and URI, and renews over mutual TLS at half life.
   The AWS SDK runs the signing helper to obtain temporary entry credentials
   and assumes the router role. Only the router mounts this volume. If the
   pin is damaged, restore it from a trusted copy. Verify any CA change
   independently before deliberately re-enrolling.
3. Release this repo through the shared Ahara workflow. It publishes the
   router image tagged with the commit SHA and applies infrastructure/k3s.
   The host-network deployment uses Recreate, so expect a brief interruption.
   Nomic reuses the existing 4 GiB cache and pinned revision
   `e5cf08aadaa33385f5990def41f7a23405aec398`. Qwen downloads the pinned
   GGUF to its own 8 GiB claim and verifies SHA-256 before loading.
4. Verify a synthetic request on each route, including an explicit Titan
   request to check the deployed role. If enrollment or AWS is unavailable,
   local inference continues. Model discovery alone does not test credentials.

## Checks

Run `make ci` with Terraform, uv and Docker. This includes an isolated
certificate enrollment and renewal test with a temporary authority and
external networking disabled. For provider validation run
`terraform -chdir=infrastructure/k3s init -backend=false` followed by
`terraform -chdir=infrastructure/k3s validate`.
