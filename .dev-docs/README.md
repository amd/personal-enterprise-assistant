# Branch scratch: `docs-index`

Probes and environment for the local-document indexing work. Nothing here ships.
The scripts are tracked because `AGENTS.md` constraints 30-33 cite measurements,
and a constraint whose evidence cannot be re-run is just an assertion.

## The seed set is deliberately not tracked

`compare_ranking.py` needs `seeds-docs.json`, which `build_seeds.py` generates
from the live index. **Both are git-ignored**, because both name real internal
documents, mail threads and customer engagements in plain text, and this
repository is pushed. Regenerate rather than recover:

    source .dev-docs/branch-env.sh && python -I .dev-docs/build_seeds.py

What the set must contain, so it can be rebuilt from scratch if lost:

- **Seven pinpoint questions** — "find that specific slide or doc" — each
  phrased by *content*, never by filename. A question that restates the title
  is won by keyword search and measures nothing.
- **Five cross-source questions** — "summarise project X" — whose answers span
  documents, Teams and Outlook. These are the ones that need the branch index
  to hold more than documents.
- **Two controls that expect nothing.** Without them the only way the numbers
  can move is up: a backend that returns more scores at least as well, so
  "return everything" wins on coverage. `Report.noise` is the counterweight.

Expectations are **cluster keys**, not item keys. One Outlook thread is one row
per reply, and any of them answers a question about it. `score_one` matches on
either key.

## Standing up the environment

```bash
source .dev-docs/branch-env.sh      # data_dir, model, Lemonade port
```

That points `cos` at a **separate index** (`%LOCALAPPDATA%\ChiefOfStaff-docs`)
and a **separate Lemonade** on port 14307. Main's index and its embedded
Lemonade on 13306 are never touched.

If port 14307 does not answer, start it. **This is the public stable release
v2026.43.3, not a release candidate** -- the RC was only ever needed because no
stable build carried llama.cpp b11452+, and v2026.43.3's `llamacpp:rocm`
backend is b11580. The key must be the one CoS currently holds, or
`find_existing()` returns None and every model call fails:

```bash
source .dev-docs/branch-env.sh          # also sources cloud-key.sh if present
KEY=$(python -c "import sys; sys.path.insert(0,'src'); from chief_of_staff.auth.secrets import SecretStore; print(SecretStore().get('lemonade.api_key'))")
cd "/c/path/to/lemonade-stable-43.3"
LEMONADE_API_KEY="$KEY" LLAMA_MEDIA_MARKER='<__media__>' \
  ./app/lemonade-embeddable-2026.43.3-windows-x64/lemond.exe \
  "C:/path/to/lemonade-public-2026.42.1/rcstate/cache" "C:/path/to/lemonade-public-2026.42.1/rcstate/config" --port 14307 --no-broadcast &
```

**Give it two minutes.** It logs `Building models cache...` and binds well
after; that is not a hang, and it has been read as one twice.

```bash
cos lemonade embed-setup     # ALWAYS: a fresh server defaults to a 512-token batch
```

**Cache and config still live under the old `rcstate` path.** Deliberate: the
cache holds 9.3 GB of downloaded backends and the config holds the model
registration, and v2026.43.3 reads both unchanged. Only the binary moved.

**If chat 404s on `amdoai.gpt-6-sol` but everything else works**, the cloud key
did not reach `lemond`. It is held in process memory only and lost on every
restart unless `LEMONADE_AMDOAI_API_KEY` is in the environment -- which is what
`cloud-key.sh` (untracked) is for. `GET /api/v1/system-info` reports
`env_var_set` and `models_discovered` per provider.

`embed-setup` is not optional. Without it the batch limit is 512 tokens *per
input* and an index build loses most of the corpus while reporting partial
success — 408 of 581 documents failed exactly this way once already
(`AGENTS.md` #22).

**If embedding suddenly 401s**, the stored `lemonade.api_key` no longer matches
the one the running server was started with. Restart Lemonade with the current
key as above.

This used to happen constantly and the cause is now fixed (`66f3d4b`): running
`pytest` overwrote the key in the real Windows Credential Manager, because
`test_sidecar_autostart` patched `SecretStore.get` but not `.set`. If it happens
again, `tests/conftest.py` should have failed loudly first — check there before
assuming the credential store is at fault.

## The probes, and what each one established

| Script | Establishes |
|---|---|
| `compare_models.py` | EmbeddingGemma 2 separates answerable from unanswerable questions on absolute cosine (+0.093); nomic does not separate on any rule tried. The basis for the model choice. |
| `verify_search.py` | End-to-end retrieval through the real `search.build`, plus whether the cosine floor still holds at full corpus size. |
| `test_image_embed.py` | Images embed only when `LLAMA_MEDIA_MARKER` is pinned — **and** that two different images give two different vectors. Without that second check the broken case returns HTTP 200 with a valid-looking vector (`AGENTS.md` #32). |
| `test_cross_modal.py` | Cross-modal retrieval with ground truth: recall@1 4/10 against 1/10 chance, and the +0.083 modality gap that makes per-modality z-scoring load-bearing. |
| `check_rank_neutral.py` | That z-scoring (`search.vector.meaning`) leaves text-only ranking untouched on the *real* index, not just in a property test — the safety claim behind Stage 2a. Also prints the top z per query, which is how "lemon drizzle cake" was caught scoring +3.33 and a z-gate ruled out. |
| `compare_ranking.py` | Scores every backend against the document seed set: coverage, MRR, hit rate and **noise** (results returned for questions the corpus cannot answer). The A/B harness Stage 2c was decided on. |
| `survey_images.py` | How many embedded pictures a corpus holds and how big: 5,795 across 197 documents, 638 MB, 48% below any readable size. The measurement that said "never store them" and "filter on pixel dimensions, not bytes". |
| `survey_onenote.py` | What OneNote returns: `/me/onenote` sees **1** notebook against `getRecentNotebooks`' **7**, and the site-wide page listing fails on two of three sites (422 "Sync of this section is not supported", 400 "maximum sections exceeded"). Per section, all 76 succeed and return **759 pages against 35**. Also the throttling measurement -- 0.5s a page alone, 6s a page in bulk -- that `MAX_FETCHED_PER_RUN` is sized from. |
| `survey_shared.py` | What `sharedWithMe` returns: 500 items, 180 extractable, 34.5 GB dominated by video, every item carrying `lastModifiedDateTime` and a `webUrl`. The measurement Stage 6's design came from. |
| `can_lemonade_see.py` | Whether image embedding works **through Lemonade** rather than a separate llama-server -- and the two-different-images check that distinguishes working from silently broken (`AGENTS.md` #32). |
| `test_prefixes.py` | Whether EmbeddingGemma 2's documented task prefixes improve retrieval. On the known miss they made it **worse** (rank 4 -> 5). Kept because "we tried the obvious thing and it did not help" is worth as much as a success. |
| `check_dates.py` | The rank-8 miss, measured four ways: the sentence as sent (8), subject only (3), subject plus a window (2), and the whole sentence plus the window (2). The basis for Stage 7's split of time out of the query, and for making `dates` reach the ranker rather than filtering results. |
| `test_idf.py` | Whether weighting coverage by word rarity helps. It does not: MRR 0.854 -> 0.819 with rarity in the score, and -> 0.744 with it in the gate as well. Two queries move, one up and one down. The reason is in the first lines it prints -- on the query that motivated it the top four candidates all have coverage **1.000**, so nothing a reweighting can do separates them. |
| `compare_backends.py` | Vulkan against ROCm for this model at one llama.cpp commit. They agree to **cosine >= 0.99987** on text and images, so a corpus embedded on one is queryable from the other; warm, Vulkan is ~3x faster on text and ~4x on images on this APU. The measurement that showed "EmbeddingGemma 2 is AMD-ROCm-only" to be a Lemonade pin rather than a llama.cpp limitation. Needs both prebuilt servers running -- see its docstring. |
| `experiment.py` | The original standalone spike, kept because it crawls and searches without touching `cos.db` at all — useful for trying extraction changes in isolation. |

`test_image_embed.py` and `test_cross_modal.py` need a multimodal server, which
is **not** what `branch-env.sh` starts:

```bash
SNAP=~/.cache/huggingface/hub/models--unsloth--embeddinggemma-2-GGUF/snapshots/031f0d4b35536f69ab3509d4893c923264fcf253
LLAMA_MEDIA_MARKER='<__media__>' llama-server.exe --model "$SNAP/embeddinggemma-2-Q8_0.gguf" \
  --mmproj "$SNAP/mmproj-Q8_0.gguf" --embedding --pooling mean --port 18297 -b 8192 -ub 8192
```

using the `rocm-stable` binary under `lemonade-public-2026.42.1/rcstate/cache/bin/`
— Lemonade's *stable* backends are b11393 and cannot load this architecture at all.
