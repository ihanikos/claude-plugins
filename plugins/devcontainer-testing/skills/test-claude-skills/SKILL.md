---
name: test-claude-skills
description: Test Claude Code plugins, hooks, and skills in an isolated devcontainer environment. Use when testing Claude Code extensions, plugins, hooks, or skills.
---

# Testing Claude Code Skills/Plugins

Claude Code plugins and hooks must be tested in an isolated environment with a real Claude Code instance. Use devcontainers for this.

This skill covers testing in a devcontainer: every command below runs through
`devcontainer exec`, so none of it applies where there is no devcontainer.

**If you cannot use one** (for example on Claude Code web or another separate
VM), do not skip the live check, and do not run it in your own implementing
session, which cannot reliably observe its own hooks. Instead:

- Launch a second Claude Code copy that loads the plugin under test, and
  observe the behaviour in that copy's own session. Capture evidence the
  plugin produced itself — a hook's own log, or the real arguments a wrapped
  command received — rather than the copy's account of what it saw, which can
  be wrong even when the plugin worked. If plugin files changed since that
  copy last installed them, reinstall first: Claude Code caches plugins by
  version string.
- If you cannot launch a second copy either, ask the user to run it locally.
  Name exactly what to run and what to look for, and treat the work as
  unfinished until they report back.

In the ai-dev repository, "Live verification of plugin behaviour" in
`private-claude-plugins/CLAUDE.md` states this as repo policy, with the
reporting requirements that go with it.

## Setup

### 1. Create devcontainer configuration

Create `.devcontainer/devcontainer.json` in the plugin repository:

```json
{
  "name": "Claude Plugin Test",
  "image": "mcr.microsoft.com/devcontainers/base:ubuntu",
  "features": {
    "ghcr.io/devcontainers/features/node:1": {
      "version": "lts"
    },
    "ghcr.io/anthropics/devcontainer-features/claude-code:1": {},
    "ghcr.io/devcontainers-extra/features/apt-packages:1": {
      "packages": "tmux,jq"
    }
  },
  "initializeCommand": "mkdir -p ${localWorkspaceFolder}/.devcontainer/claude-auth && ([ -f ${localEnv:HOME}/.claude/.credentials.json ] && cp ${localEnv:HOME}/.claude/.credentials.json ${localWorkspaceFolder}/.devcontainer/claude-auth/ || echo 'Warning: .credentials.json not found' >&2) && ([ -f ${localEnv:HOME}/.claude.json ] && cp ${localEnv:HOME}/.claude.json ${localWorkspaceFolder}/.devcontainer/claude-auth/ || echo 'Warning: .claude.json not found' >&2)",
  "postCreateCommand": "mkdir -p /home/vscode/.claude && ([ -f .devcontainer/claude-auth/.credentials.json ] && cp .devcontainer/claude-auth/.credentials.json /home/vscode/.claude/ || true) && ([ -f .devcontainer/claude-auth/.claude.json ] && cp .devcontainer/claude-auth/.claude.json /home/vscode/ || true)"
}
```

**Key points:**

- Uses devcontainer features for Claude Code, Node.js, tmux, and jq
- Copies both `.credentials.json` (OAuth tokens) AND `.claude.json` (onboarding state) - both are required
- `initializeCommand` runs on host before container starts
- `postCreateCommand` runs inside container after creation
- Add `.devcontainer/claude-auth/` to `.gitignore` to avoid committing credentials

### 2. Start the devcontainer

```bash
devcontainer up --workspace-folder .
```

If `devcontainer` CLI is not installed:

```bash
npm install -g @devcontainers/cli
```

### 3. Rebuild after config changes

```bash
devcontainer up --workspace-folder . --remove-existing-container
```

## Testing with tmux

Interactive Claude sessions require a TTY. Use tmux to control Claude inside the container.

**Important**: Always use `--dangerously-skip-permissions` inside the container for testing. This bypasses permission prompts and lets you see hook-transformed commands directly.

### API Response Times

Claude API response times are unpredictable - sometimes fast (5-10s), sometimes slow (60s+), especially:

- First request after starting Claude
- When using Opus models
- During high API load

The sleep times in examples below are minimums. Use the polling helper function for reliable waiting.

### Helper Function for Waiting

Use this function to wait for Claude responses with a timeout:

```bash
# Wait for Claude output to stabilize (with timeout)
wait_for_claude() {
  local timeout=${1:-60}
  local prev_output=""
  local stable_count=0
  local elapsed=0

  while [ $elapsed -lt $timeout ]; do
    output=$(devcontainer exec --workspace-folder . tmux capture-pane -t claude-test -p -S -30 2>/dev/null)
    if [ "$output" = "$prev_output" ]; then
      stable_count=$((stable_count + 1))
      # Output stable for 3 checks (6 seconds) = likely done
      if [ $stable_count -ge 3 ]; then
        echo "$output"
        return 0
      fi
    else
      stable_count=0
      prev_output="$output"
    fi
    sleep 2
    elapsed=$((elapsed + 2))
  done

  echo "Timeout after ${timeout}s waiting for response"
  echo "$output"
  return 1
}
```

### Start tmux session

**Always use `devcontainer exec` to create and interact with tmux — never `su -` or `docker exec` directly.**

The tmux socket path is user+uid specific (`/tmp/tmux-{uid}/default`).

If you create a tmux session via `su - <user>` or `docker exec -u <user>`, the socket will be owned by that user's uid. Subsequent `devcontainer exec tmux ...` calls run as the `remoteUser` defined in `devcontainer.json` — if the uids differ, you'll get an error like:

```text
no server running on /tmp/tmux-1001/default
```

Use `devcontainer exec` for all tmux operations so the socket is always created and accessed by the same uid.

```bash
devcontainer exec --workspace-folder . tmux new-session -d -s claude-test
```

### Start Claude

```bash
devcontainer exec --workspace-folder . tmux send-keys -t claude-test 'cd /workspaces/your-repo && claude --dangerously-skip-permissions' Enter
sleep 5  # Initial startup is usually fast
```

### Capture output

```bash
# Capture last 50 lines
devcontainer exec --workspace-folder . tmux capture-pane -t claude-test -p -S -50
```

### Reading tmux output - submitted vs pending input

When reading captured tmux output, distinguish between submitted and pending input:

**Pending input (NOT yet submitted):**

- Text appears with `❯` prefix on the same line
- Text appears between two separator lines (`───────...`)
- Example:

  ```text
  ❯ echo hello world
  ─────────────────────────────────────────────────
  ```

**Submitted input (processed by Claude):**

- Text appears WITHOUT `❯` prefix
- Claude's response (`●` bullets) appears below
- Example:

  ```text
  ❯ echo hello world

  ● Bash(echo hello world)
    ⎿  hello world
  ```

If input appears pending, send `C-m` again to submit it.

### Send text to Claude

```bash
devcontainer exec --workspace-folder . tmux send-keys -t claude-test 'your message here' Enter
wait_for_claude 120  # Wait up to 120 seconds
```

### Clean up

```bash
devcontainer exec --workspace-folder . tmux kill-session -t claude-test
```

## Installing Plugins from Local Marketplace

To test plugins with hooks, you must install via the `/plugin` UI (not `--plugin-dir`).

### 1. Add local marketplace

```bash
# Open plugin menu
devcontainer exec --workspace-folder . tmux send-keys -t claude-test '/plugin' Enter
sleep 2

# Navigate to Marketplaces tab (press Right twice)
devcontainer exec --workspace-folder . tmux send-keys -t claude-test Right Right
sleep 1

# Select "Add Marketplace"
devcontainer exec --workspace-folder . tmux send-keys -t claude-test Enter
sleep 1

# Type the local path (repo root containing .claude-plugin/marketplace.json)
devcontainer exec --workspace-folder . tmux send-keys -t claude-test '/workspaces/your-repo' Enter
sleep 2
```

### 2. Install plugin

```bash
# Go to Discover tab
devcontainer exec --workspace-folder . tmux send-keys -t claude-test Left Left
sleep 1

# Select your plugin and press Enter for details
devcontainer exec --workspace-folder . tmux send-keys -t claude-test Enter
sleep 1

# Press Enter to install (user scope)
devcontainer exec --workspace-folder . tmux send-keys -t claude-test Enter
sleep 3
```

### 3. Verify installation

```bash
# Check Installed tab
devcontainer exec --workspace-folder . tmux send-keys -t claude-test '/plugin' Enter
sleep 2
devcontainer exec --workspace-folder . tmux send-keys -t claude-test Right  # Go to Installed
sleep 1
devcontainer exec --workspace-folder . tmux capture-pane -t claude-test -p -S -30
```

Look for `✔ enabled` status. If you see `✘ error`, press Enter on the plugin to see details.

### 4. Restart Claude after plugin changes

Plugins load at startup. After installing or updating:

```bash
devcontainer exec --workspace-folder . tmux send-keys -t claude-test C-d  # Exit Claude
sleep 2
devcontainer exec --workspace-folder . tmux send-keys -t claude-test 'claude --dangerously-skip-permissions' Enter
sleep 5
```

**Required: reinstall, don't just restart, whenever plugin files changed since the last install.**

Claude Code caches an installed plugin by its version string, not by file
content. A restart alone reloads whatever is currently cached under that
version — it does **not** pick up new plugin file contents unless the
version string itself changed. In the consuming repo's convention, a plugin
gets at most one version bump per PR regardless of commit count, so a later
edit to the same plugin's files within that same PR leaves the version
string unchanged. If you only restart at that point, the behavioral test
runs against the stale, previously-installed copy and silently reports a
false pass for code that is not what will actually ship.

So before trusting any behavioral test result, confirm the installed
plugin's content matches the current checkout — do not assume a restart is
enough:

- If the plugin's files changed since the last install/update step —
  whether or not the version string changed — reinstall it via the
  `/plugin` UI (uninstall it, then install it again, or use the `u` update
  action from the Marketplaces tab), **then** restart Claude as above.
- Only skip the reinstall when nothing in the plugin's files has changed
  since the install you are currently testing against.

Skipping this step is not a shortcut — it produces false-pass results, since
the test would be exercising stale plugin code instead of the current
checkout.

## Plugin Schema Requirements

Common issues with plugin.json:

1. **Don't specify `hooks` field** - Claude auto-loads `hooks/hooks.json` from plugin root. Specifying it causes "duplicate hooks file" error.

2. **`repository` must be a string**, not an object:

   ```json
   "repository": "https://github.com/user/repo"
   ```

   Not:

   ```json
   "repository": { "type": "git", "url": "..." }
   ```

3. **Bump version** when making changes - Claude caches plugins by version.
   A version bump alone does not guarantee the installed copy is current —
   see the required reinstall-verification step in "4. Restart Claude after
   plugin changes" above.

## Important Notes

1. **Hooks require proper installation**: The `--plugin-dir` flag loads skills/commands but NOT hooks. For hooks to work, install via `/plugin` UI.

2. **Both credential files required**:
   - `~/.claude/.credentials.json` - OAuth tokens
   - `~/.claude.json` - Onboarding state (skips first-run setup)

3. **Credentials can become stale**: The `initializeCommand` only copies credentials when the container is created. If your OAuth tokens expire or refresh, the container will have stale credentials (401 errors in debug logs). Refresh them manually:

   ```bash
   # Copy fresh credentials into running container
   devcontainer exec --workspace-folder . bash -c 'cat > /home/vscode/.claude/.credentials.json' < ~/.claude/.credentials.json
   devcontainer exec --workspace-folder . bash -c 'cat > /home/vscode/.claude.json' < ~/.claude.json
   ```

4. **Non-interactive mode (`-p`)**: Slash commands don't work in `-p` mode. Use tmux for interactive testing.

5. **Plugin UI navigation**:
   - `Left`/`Right` or `Tab` - Switch tabs (Discover/Installed/Marketplaces)
   - `Up`/`Down` - Navigate items
   - `Enter` - Select/confirm
   - `Escape` - Go back
   - `Space` - Toggle selection
   - `u` - Update (in Marketplaces tab)

6. **Debug hooks**: Use environment variables for conditional logging:

   ```bash
   [ -n "$MY_HOOK_DEBUG" ] && echo "HOOK TRIGGERED" >> /tmp/hook-debug.log
   ```

   Then run with debugging: `MY_HOOK_DEBUG=1 claude --dangerously-skip-permissions`
   Check logs: `devcontainer exec --workspace-folder . cat /tmp/hook-debug.log`
