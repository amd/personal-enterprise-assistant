# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

# Environment for the docs-index branch. Source before any `cos` command:
#   source .dev-docs/branch-env.sh
#
# Everything here exists to keep this branch's work off main's installation.
# Nothing in it is meant to ship -- the real settings live in the database and
# in `cos models set-host`, which this duplicates only so a fresh shell can
# reproduce the state without a tour of the conversation that built it.

# A separate data_dir means a separate cos.db, so main's index at
# %LOCALAPPDATA%\ChiefOfStaff is untouched by anything done here.
export COS_DATA_DIR="${LOCALAPPDATA:?Set LOCALAPPDATA to your Windows local app data directory}/ChiefOfStaff-docs"

# EmbeddingGemma 2, Q8_0, **with its vision projector**.
#
# Measured against nomic-embed-text-v1 Q4_K_S on 200 real documents and 16
# queries: Gemma separates a question with an answer from one without on
# absolute cosine (worst real 0.665 vs best unanswerable 0.628), and nomic does
# not separate on any rule tried (worst real 0.630 vs best unanswerable 0.639).
# `.dev-docs/compare_models.py` is that measurement.
#
# One model name for text *and* images, not two, because `item_vectors` is
# loaded by model name -- images stored under a second name would be invisible
# to every query. Safe to merge them: the projector only adds a vision tower,
# so this model's text vectors are identical to the text-only registration's
# (cosine 1.000000, measured).
#
# Registered once, through the API rather than by editing Lemonade's config:
#
#   POST http://127.0.0.1:14307/api/v1/pull
#   {"model_name": "user.embeddinggemma-2-vision",
#    "checkpoint": "unsloth/embeddinggemma-2-GGUF:embeddinggemma-2-Q8_0.gguf",
#    "mmproj": "mmproj-Q8_0.gguf", "recipe": "llamacpp",
#    "labels": ["custom", "embeddings", "vision"]}
#
# The `user.` prefix is required and the call 400s without it. `mmproj` names a
# file in the same HF repo -- the same shape Lemonade's own catalogue uses for
# its 41 vision models (`resources/server_models.json`).
export COS_MODELS__EMBEDDING_MODEL="user.embeddinggemma-2-vision"

# The branch's own Lemonade: **public stable v2026.43.3** on port 14307, with
# its own cache and config dirs. Main's *embedded* Lemonade stays on 13306 and
# is never touched.
#
# This used to be a release *candidate* (v2026.43.0), because EmbeddingGemma 2
# needs llama.cpp b11452 or newer -- below that the GGUF fails to load with
# `unknown model architecture: 'gemma-embedding2'` -- and no stable release
# had it. v2026.43.3 (21 Oct 2026) does: its `llamacpp:rocm` backend is
# **b11580**. Verified end to end on 2026-10-28 -- starts, loads the model
# registration, embeds a 3,000-character chunk, embeds two different pictures
# to cosine 0.629, discovers 64 cloud models and dispatches gpt-6-sol.
#
# **The backend, not the release, is what carries the build.** In the same
# release `vulkan`, `cpu` and `metal` are b11393 and `cuda` is b11395 -- all
# below the floor. So this model loads on an AMD GPU through ROCm and nowhere
# else, which is a product constraint rather than a packaging detail.
# `resources/backend_versions.json` inside the package is the authority, and
# it can be read without installing anything.
#
# A separate instance is still needed only because main's embedded Lemonade
# (2026.39.1) ships b10825.
#
# Both ports are named: `preferred_port` is what a spawn would use, and
# `attach_ports` is what `LemonadeSupervisor.find_existing` probes. Setting
# only the embedding host is not enough -- `_embedder()` resolves a live server
# through the supervisor first, and would find main's 13306 and stop there.
export COS_LEMONADE__PREFERRED_PORT=14307
export COS_LEMONADE__ATTACH_PORTS='[14307]'

# The AMD gateway key, if it has been written. Lemonade holds a cloud key in
# process memory only, so it has to reach `lemond` through the environment or
# it is lost on every restart -- and the symptom is nasty: the server is
# healthy, every local model works, and `Tag.CHAT` alone answers
# `404 model_not_found` because zero cloud models were discovered. Untracked;
# see `.dev-docs/.gitignore`.
if [ -f "$(dirname "${BASH_SOURCE[0]}")/cloud-key.sh" ]; then
  . "$(dirname "${BASH_SOURCE[0]}")/cloud-key.sh"
fi

# Start the branch Lemonade. **Give it ~2 minutes**: it logs "Building models
# cache..." and sits there before binding, which looks exactly like a hang and
# was mistaken for one.
#
#   cd "/c/path/to/lemonade-stable-43.3"   # use your extracted release
#   KEY=$(python -c "from chief_of_staff.auth.secrets import SecretStore; \
#                    print(SecretStore().get('lemonade.api_key'))")
#   LEMONADE_API_KEY="$KEY" LLAMA_MEDIA_MARKER='<__media__>' \
#     ./app/lemonade-embeddable-2026.43.3-windows-x64/lemond.exe \
#     "...\lemonade-public-2026.42.1\rcstate\cache" \
#     "...\lemonade-public-2026.42.1\rcstate\config" --port 14307 --no-broadcast &
#
# The cache and config dirs still sit under the old `rcstate` path. That is
# deliberate: the cache holds 9.3 GB of already-downloaded backends and the
# config holds the model registration, and v2026.43.3 reads both unchanged.
# Only the binary moved. The directory name is now a misnomer, not a mistake.

# The anchored backend, so the branch app behaves the way the eval says it
# should. Measured on the document seed set: coverage 0.753 vs hybrid's 0.721,
# MRR 0.806 vs 0.694, and results for an unanswerable question down from ten to
# one and a half (`.dev-docs/compare_ranking.py`).
#
# A setting rather than a changed default: main's corpus is mail and Teams,
# where a two-word anchor is not yet measured. Stage 2d flips it for real.
export COS_MODELS__SEARCH_BACKEND=anchored
