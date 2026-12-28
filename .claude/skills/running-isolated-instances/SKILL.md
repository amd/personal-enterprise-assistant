---
name: running-isolated-instances
description: Use when starting, running, or debugging this app in a git worktree while another worktree is already running it — two instances collide on the backend port, the Vite port and the window title, and the backend collision is silent. Also use when a window shows another branch's data, when "address already in use" or a Tauri dev build dies on startup, or when deciding whether a port/title edit may be committed.
---

# Running isolated instances

Several worktrees of this repo run the desktop app at once. Three values are
hardcoded rather than configurable, and each collides:

| What | Where | What a collision looks like |
|---|---|---|
| backend port | `desktop/src/lib/api.ts` → `BASE_URL` | **silent** — the window shows another branch's data |
| Vite port | `desktop/vite.config.ts` → `server.port`, `strictPort: true` | Tauri's dev build dies; the error reads as a Tauri fault |
| window title | `desktop/src-tauri/tauri.conf.json`, `tauri.macos.conf.json` | two identical windows; a screenshot proves nothing |

The backend one is why this matters. Nothing errors — Vite serves, the window
opens, the app authenticates — and you are looking at a different worktree's
database through this worktree's frontend.

**The backend must be told the Vite port too.** `api/security.py` admits the dev
server's origin, and it defaults to 1420 — the port every instance *except* the
primary has moved off. A backend that still admits only 1420 rejects its own
front end with `400 Disallowed CORS origin` on every call: the window renders,
the token is fine, the server is healthy, and every panel reads "Failed to
fetch". Launch the backend with **both**:

```bash
COS_API_PORT=<backend>  COS_DEV_VITE_PORT=<vite>  .venv/Scripts/cos.exe serve
```

`scripts/instance.py --status` prints the exact line. `instance-keeper` does
this for you — this note is here for when something has gone wrong and you are
reading rather than delegating.

Do **not** fix a CORS rejection by widening `allowed_origins`. That is the
Origin check itself, not a knob — see the AGENTS.md invariant. `COS_DEV_VITE_PORT`
is interpolated into loopback origins only, so a wrong value can only fail to
admit our own UI; a hand-edited allowlist can admit someone else's page.

## Do this

```bash
python scripts/instance.py            # show the plan
python scripts/instance.py --apply    # claim a name and ports, protect the files
```

Instances are named for Greek letters in order — Alpha, Beta, Gamma. The script
takes the first name no sibling worktree has claimed, then the first **verified
free** port pair, and rewrites those files.

`--status` reports this worktree's name, its ports, whether those ports are
actually free right now, and which names the siblings hold. Run it first when a
window is showing something unexpected.

## Never commit the port or title edits

They are environment, not product. `--apply` marks those files
`git update-index --skip-worktree`, so `git add -A` cannot sweep them in.

**Before any commit that touches `desktop/`**, confirm the guard is still on:

```bash
python scripts/instance.py --status   # expect: protected 3/3
```

### When an edit vanishes from your diff

`skip-worktree` makes `git add` a **silent no-op** on these files. A real
change to one of them is simply absent from the commit, with no error at any
step. That has already cost one lost change and one file of copied code.

```bash
git ls-files -v -- desktop/src/lib/api.ts   # lowercase `S` in column 1 = held
```

`git check-ignore` is **not** this check and will send you the wrong way: an
ignored file is not listed by `ls-files` at all, a skip-worktree file is listed
with `S`. Same symptom, opposite remedies.

To change a window title *as a real product change*:

```bash
python scripts/instance.py --release  # unprotect
# make the edit, commit it
python scripts/instance.py --apply    # re-protect
```

That is the only reason to release them. A port value in a diff is always a mistake.

**`--release` does not revert the port and title already in your working copy.**
It only clears the bit, so a `git add -A` straight afterwards commits this
worktree's local port or its `Chief of Staff - Gamma` title into main — breaking
every worktree, including whichever one next claims that value. Stage the one
file you meant to change, by name.

## Ports are checked, not assumed

The script **binds** each candidate port rather than connecting to it. A connect
probe cannot tell "free" from "bound but not yet accepting", which is precisely
the state a sibling is in while its Vite child starts — so a connect probe hands
you a port that fails seconds later.

A port being unclaimed by a sibling is also not evidence it is free: the
occupant may be something unrelated to this repo. Name and ports are therefore
allocated separately, and the ports are allocated by probing.

## An agent owns the running processes — not you

**Never start, stop or restart the backend or the desktop app directly.** Spawn
the `instance-keeper` agent once per session and ask it to do those things.

```
Agent(subagent_type: "instance-keeper", model: "sonnet",
      prompt: "Stand by. Report your instance name and ports; start nothing yet.")
```

Then: *"start the stack"*, *"recycle the frontend"*, *"status"*, *"stop everything"*.

Two reasons, both learned the hard way:

- **Killing a launcher shell leaves its child holding the port**, so the next
  launch dies on `WinError 10048` and reads as a fresh bug. An owner that tracks
  PIDs and kills by port recycles cleanly; a session shelling out ad-hoc does not.
- **Several worktrees run this app at once**, and their `desktop.exe` processes
  are indistinguishable in `tasklist`. The agent attributes by parent PID before
  killing anything. A direct `taskkill` on the wrong PID destroys a colleague's
  running work — and the same applies to `msedgewebview2.exe` trees, one of which
  has already turned out to belong to an unrelated application on this machine.

It deliberately has **no edit tools**. When a launch fails it reports the real
error rather than adjusting the command until the failure stops — an app that
starts because its launch command was bent is not the app under test.

## After claiming

The app still needs this worktree's own `.venv`, for two unrelated reasons:
`desktop/src-tauri/src/lib.rs` bakes `<worktree>/.venv/Scripts/cos.exe` in at
compile time, and the shared venv's editable install points at the **main
checkout**, so `pytest` here would test main's code while you edit this branch.

```bash
uv venv .venv --python 3.12
uv pip install --python .venv/Scripts/python.exe -e .
./.venv/Scripts/python.exe -c "import chief_of_staff;print(chief_of_staff.__file__)"
```

That last line must print a path inside this worktree. If it prints the main
checkout, stop — tests and the app will both be running the wrong source.

Then hand the running of it to `instance-keeper` (above). It reads the allocated
ports from `--status` itself, so it needs no arguments beyond "start the stack".
