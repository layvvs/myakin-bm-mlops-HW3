#!/bin/sh
# Qwen2.5 7B Instruct Q4_K_M on Apple Silicon; path may also be supplied explicitly.
set -eu
rev=6dde1782483d6b0a1d59f5a5fbcb3119b9d34c27
model=${MODEL_FILE:-"$HOME/.ollama/models/blobs/sha256-2bada8a7450677000f678be90653b85d364de7db25eb5ea54136ada5f3933730"}
if [ ! -r "$model" ]; then
    echo 'Set MODEL_FILE to Qwen2.5-7B-Instruct Q4_K_M GGUF, or pull qwen2.5:7b with Ollama.' >&2
    exit 1
fi
if [ ! -x .runtime/llama-build/bin/llama-server ]; then
    mkdir -p .runtime
    if [ ! -d .runtime/llama-src ]; then
        git init --quiet .runtime/llama-src
        git -C .runtime/llama-src fetch --depth 1 https://github.com/ggml-org/llama.cpp.git "$rev"
        git -C .runtime/llama-src checkout --detach FETCH_HEAD
    fi
    cmake -S .runtime/llama-src -B .runtime/llama-build -DCMAKE_BUILD_TYPE=Release \
        -DGGML_METAL_EMBED_LIBRARY=ON -DGGML_OPENMP=OFF -DLLAMA_CURL=OFF -DLLAMA_BUILD_TESTS=OFF
    cmake --build .runtime/llama-build --target llama-server -j 6
fi
exec .runtime/llama-build/bin/llama-server -m "$model" --alias qwen2.5-7b-instruct \
    --host 127.0.0.1 --port 8182 -c 16384 -np 4 -ngl 99 -t 5
