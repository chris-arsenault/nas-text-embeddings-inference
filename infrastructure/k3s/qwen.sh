#!/bin/sh
set -eu

# Keep downloads out of pod initialization so a cache miss only delays Qwen.
file=/models/Qwen3-Embedding-8B-Q4_K_M.gguf
sha=3fcd3febec8b3fd64435204db75bf0dd73b91e8d0661e0331acfe7e7c3120b85
revision=69d0e58a13e463cd99a9b83e3f5fee7c10265fab
verify() {
    printf '%s  %s\n' "$sha" "$1" | sha256sum --check --status
}
if ! test -f "$file" || ! verify "$file"; then
    rm -f "$file"
    curl --fail --silent --show-error --location --retry 3 --max-time 900 \
        "https://huggingface.co/Qwen/Qwen3-Embedding-8B-GGUF/resolve/$revision/${file##*/}" \
        -o "$file.part"
    verify "$file.part"
    mv "$file.part" "$file"
fi
exec /app/llama-server -m "$file" --alias qwen3-8b --host 127.0.0.1 --port 15363 \
    --embeddings --pooling last --no-webui --log-disable --threads 4 --threads-batch 4 \
    --parallel 1 --ctx-size 8192 --batch-size 8192 --ubatch-size 8192
