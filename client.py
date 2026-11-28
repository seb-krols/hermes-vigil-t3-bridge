#!/usr/bin/env python3
"""Hermes stdio MCP client for the private host bridge; also usable as a CLI."""
import json
import os
import socket
import sys

SOCKET = os.environ.get('BRIDGE_SOCKET', '/opt/data/host-bridge/bridge.sock')

def call(action, args=None):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(180)
        s.connect(SOCKET)
        s.sendall(json.dumps({'action': action, 'args': args or {}}).encode() + b'\n')
        with s.makefile('rb') as f:
            result = json.loads(f.readline(20 * 1024 * 1024))
    if not result['ok']:
        raise ValueError(result['error'])
    return result['result']

if len(sys.argv) > 1:
    print(json.dumps(call(sys.argv[1], json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}), indent=2))
else:
    from mcp.server.fastmcp import FastMCP
    mcp = FastMCP('local-vigil-t3')

    @mcp.tool()
    def vigil_catalog() -> dict:
        """List every readable Vigil dashboard API with query parameters. Fresh live schema. OAuth write flows excluded."""
        return call('vigil_catalog')

    @mcp.tool()
    def vigil_read(path: str, query: dict | None = None) -> dict:
        """Read live Vigil dashboard data: health/glucose/WHOOP, finance, email, calendar, tasks, news, audio, location, insights, settings and history. Use catalog for required query parameters. Source errors and freshness are preserved; no write endpoints."""
        return call('vigil_read', {'path': path, 'query': query or {}})

    @mcp.tool()
    def t3_projects() -> list:
        """List existing local T3 projects; select the project ID for a task. Does not change any project."""
        return call('t3_projects')

    @mcp.tool()
    def t3_threads(project_id: str | None = None) -> list:
        """Read T3 thread progress, sessions and latest turn; optionally filter by project. Never interrupts work."""
        return call('t3_threads', {'project_id': project_id})

    @mcp.tool()
    def t3_thread(thread_id: str, turn_limit: int = 3) -> dict:
        """Read recent messages/results for a T3 thread. Read-only, including existing user threads."""
        return call('t3_thread', {'thread_id': thread_id, 'turn_limit': turn_limit})

    @mcp.tool()
    def t3_submit(project_id: str, title: str, text: str, request_id: str,
                  run: bool = False, model_selection: dict | None = None) -> dict:
        """Save notes/task for T3. Generate a UUID request_id once and reuse it on retries. run=false saves notes; run=true starts a NEW thread in a REQUIRED separate Git worktree at current committed HEAD. Uncommitted user edits are not copied. Inherits project's recent model unless specified. No setup scripts; auto-accept-edits mode. Never sends to/interrupts existing threads. Report thread_id to user; poll t3_thread for results."""
        return call('t3_submit', {'project_id': project_id, 'title': title, 'text': text,
                                 'request_id': request_id, 'run': run, 'model_selection': model_selection})

    @mcp.tool()
    def t3_tasks() -> list:
        """List persisted Hermes notes/tasks and their T3 thread IDs; read thread for live completion/results."""
        return call('t3_tasks')

    @mcp.tool()
    def t3_run_note(task_id: str) -> dict:
        """Run a saved Hermes note/task once as a new isolated T3 thread; repeated calls never duplicate it."""
        return call('t3_run_note', {'task_id': task_id})

    mcp.run()
