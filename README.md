# Hermes × Vigil × T3 Code

A local bridge that lets Hermes read a personal dashboard and hand coding tasks to an already-running T3 Code desktop app.

I moved my full Hermes setup from a ZimaBoard to my Linux PC, keeping its history, skills, credentials, jobs and notes. The source copy remains intact for rollback. I wanted Hermes to understand the same information I see in **Vigil**, my personal dashboard, and turn messages like “save this idea” or “implement this task” into work in **T3 Code**.

This repository contains the integration, not my dashboard, personal data, credentials, chat history, or migration backups. Vigil remains a separate project.

```mermaid
flowchart LR
    User[Notes and tasks] --> Hermes[Hermes in Docker]
    Hermes --> MCP[stdio MCP client]
    MCP -->|Private Unix socket| Bridge[Host bridge]
    Bridge -->|Documented GET APIs| Vigil[Vigil dashboard backend]
    Bridge -->|Authenticated HTTP API| T3[Existing T3 Code server]
    T3 --> Worktree[New thread and isolated Git worktree]
    T3 -->|Progress and results| Bridge
```

## What it does

| Tool | Purpose |
| --- | --- |
| `vigil_catalog` | Discover the dashboard's current read endpoints and query parameters |
| `vigil_read` | Read dashboard information and history, retaining source freshness/error fields |
| `t3_projects` | List existing T3 projects |
| `t3_threads` | Inspect thread progress without changing it |
| `t3_thread` | Read a thread's messages and result |
| `t3_submit` | Save notes, or launch a task in a new thread and required separate worktree |
| `t3_tasks` | List persisted handoffs and thread IDs |
| `t3_run_note` | Run a saved note once |

Examples to send to Hermes:

> What does Vigil show about my recent sleep and glucose? Check the source freshness.
>
> Save these notes for my app in T3: improve the search screen and make empty states clearer.
>
> Run those notes as a new isolated T3 task, then check its progress.

Each task has a UUID request ID. Reusing it returns the original handoff instead of starting duplicate work. If dispatch times out, the thread ID is retained and the command is not automatically repeated.

## How it protects ongoing work

The bridge exposes no stop, interrupt, archive, approval-response, or arbitrary dispatch tools. It never sends prompts to existing user threads. A new task must get a separate worktree; it cannot fall back to the active checkout. It starts from the selected project's committed HEAD, so uncommitted edits are not copied. The broker creates a new branch/worktree with Git hooks disabled, then uses T3's HTTP API to create its thread and start the prompt. It does not run setup scripts or fetch remotes. New tasks use `auto-accept-edits`; operations requiring approval may wait in T3.

The bridge does not restart T3 or Vigil. Its host service runs at low CPU priority. A coding task still uses normal model and machine resources when explicitly launched.

## Setup

This is a Linux reference integration. It assumes a Docker Hermes home bind-mounted at `/opt/data`, a local Vigil/FastAPI backend, and the Linux T3 desktop package. Adapt paths and IDs to your machine. The host uses Python's standard library; the Hermes client needs the MCP Python SDK, which was already installed in my Hermes runtime.

1. Clone this repository on the host. Keep runtime task records outside the repository; the default is `~/.local/state/hermes-vigil-t3/tasks`.
2. Make a `host-bridge` directory inside the **host** Hermes data directory. The host account needs traversal permission on the parent and write permission on this directory. Give it the Hermes container's group and set mode `2770`, so the created socket inherits that group. Do not recursively change ownership of migrated Hermes data. If needed, a named POSIX ACL can grant the host user traversal only on the parent.
3. Copy `client.py` into that directory. Ensure the container's Hermes user can read it. The client will see `/opt/data/host-bridge/client.py` and `/opt/data/host-bridge/bridge.sock`.
4. Copy `hermes-local-bridge.service.example` to `~/.config/systemd/user/hermes-local-bridge.service`, replace both checkout paths, and set any environment overrides below. The `prepare_socket.py` pre-start helper uses Docker to reapply the traversal-only ACL: Hermes can normalize its home back to mode 0700, masking an existing ACL after installation. The helper preserves other entries, backs up the initial ACL and refuses to replace a broader named host entry. It requires host-user access to Docker. Start only the new bridge:

   ```bash
   systemctl --user daemon-reload
   systemctl --user enable --now hermes-local-bridge.service
   ```

5. Back up the PC's Hermes config, then add this entry under its existing `mcp_servers` mapping:

   ```yaml
   mcp_servers:
     local-vigil-t3:
       command: /opt/hermes/.venv/bin/python
       args: [/opt/data/host-bridge/client.py]
       timeout: 180
       connect_timeout: 30
   ```

6. Reload Hermes MCP tools. Add a short note to its persistent instructions explaining the workflow and the rule to leave existing user threads alone. Test `vigil_catalog`, `vigil_read`, and `t3_projects` before launching a harmless task in a disposable project.

For immediate troubleshooting from the container:

```bash
/opt/hermes/.venv/bin/python /opt/data/host-bridge/client.py vigil_read '{"path":"/api/health"}'
/opt/hermes/.venv/bin/python /opt/data/host-bridge/client.py t3_projects
```

| Host variable | Default |
| --- | --- |
| `HERMES_DATA_DIR` | `~/services/hermes/data` |
| `T3CODE_HOME` | `~/.t3` |
| `VIGIL_URL` | `http://127.0.0.1:8000` |
| `BRIDGE_SOCKET` | `$HERMES_DATA_DIR/host-bridge/bridge.sock` |
| `BRIDGE_TASKS_DIR` | `~/.local/state/hermes-vigil-t3/tasks` |
| `BRIDGE_WORKTREES_DIR` | `~/.local/share/hermes-vigil-t3/worktrees` |
| `HERMES_CONTAINER` | `hermes` (pre-start helper only) |
| `T3_BINARY` | `/usr/lib/t3code/t3code` |
| `T3_SERVER_ENTRY` | `/usr/lib/t3code/resources/app.asar/apps/server/dist/bin.mjs` |

The container client separately supports `BRIDGE_SOCKET`; its default is the path inside `/opt/data`.

## Authentication and data boundaries

There is no new TCP listener or public endpoint. Access to the Unix socket grants the listed operations. The broker runs as the host user and should be treated as a trusted local service.

The broker uses the **installed** T3 CLI to issue a one-hour client credential, keeps the token in memory, and refreshes after 50 minutes. It does not save bearer tokens to a config file. T3's official CLI persists its own session metadata; the bridge never directly opens or edits T3's database. The CLI-issued credential has administrative scope inside the broker, while Hermes sees only the narrow tool set. T3's runtime file supplies the current local port.

Vigil access is limited to documented JSON GET endpoints. OAuth start/callback flows and write endpoints are excluded. Existing dashboard locks still apply: finance amounts hidden by Vigil's privacy lock remain hidden here. Source data may be missing, stale, or disconnected; a successful HTTP request does not establish source accuracy or completeness. Binary downloads and records larger than 16 MiB need a narrower query or a separate adapter.

## Migration lesson: one gateway

Copying Hermes to another host is not enough: ensure only one Telegram gateway uses the bot token. A retained source container can restart later and cause a polling conflict. Preserve the original data for rollback, stop the old gateway, disable its container restart policy, then recover the destination gateway. Avoid starting a second gateway to test integrations. This bridge only adds an MCP client process.

## Compatibility and verification

T3 integration interfaces change quickly. This implementation was based on the exact installed desktop server contracts, rather than assuming the public repository's current main branch matches. It uses `/api/orchestration/snapshot`, `/api/orchestration/threads/:id`, and `/api/orchestration/dispatch`. In the tested build, HTTP dispatch does not implement the combined worktree/thread bootstrap that the WebSocket handler supports. This bridge instead creates the isolated Git worktree, dispatches `thread.create` with that path, then dispatches `thread.turn.start`. The bundled desktop CLI path is Linux-package-specific. T3's native `/mcp` endpoint in that build requires provider-scoped credentials and is not a general external orchestration endpoint.

During validation, 51 selected live Vigil reads returned JSON, the live schema exposed 80 information endpoints, authenticated T3 reads succeeded, and all eight tools appeared in MCP discovery under Hermes's actual runtime user. A real smoke task then ran from the Hermes container into a new T3 thread/worktree in a disposable project and returned `HERMES_T3_BRIDGE_OK`; the result was retrieved through the bridge. No existing project thread was steered or stopped. These checks describe that installation, not a compatibility guarantee for other versions.

Run the boundary and retry tests:

```bash
python -m unittest -v test_bridge.py
```

The tests cover documented endpoint restrictions, note-only behavior, deduplicated retries, required worktree isolation, and uncertain dispatch handling. They use mocks and do not stop services, mutate T3 projects, or invoke models.

For alternatives, see [T3 Code](https://github.com/pingdotgg/t3code), [t3code-threads](https://github.com/kcosr/t3code-threads), and [t3code-mcp-v2](https://github.com/Errantial/t3code-mcp-v2). A maintained general-purpose MCP adapter may be preferable if its supported T3 protocol matches your installation.

## Current limits

Progress/results are retrieved when asked. There is no automatic completion notification or background task runner. The bridge does not automatically merge worktrees or approve pending commands. Saved notes do not run until explicitly submitted with `run=true` or passed to `t3_run_note`.

To remove it, disable only the bridge user service, remove its MCP entry and instruction note, and restore any saved permission changes. Keep task records and worktrees until their results have been reviewed. Never delete the retained migration source as part of uninstalling the bridge.
