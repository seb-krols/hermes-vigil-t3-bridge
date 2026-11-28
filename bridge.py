#!/usr/bin/env python3
"""Host-side local API bridge. No TCP listener, no T3 database access."""
import datetime as dt
import json
import os
from pathlib import Path
import re
import socketserver
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parent
HERMES_DATA = Path(os.environ.get('HERMES_DATA_DIR', str(Path.home() / 'services/hermes/data')))
T3_HOME = Path(os.environ.get('T3CODE_HOME', str(Path.home() / '.t3')))
SOCKET = Path(os.environ.get('BRIDGE_SOCKET', str(HERMES_DATA / 'host-bridge/bridge.sock')))
RUNTIME = T3_HOME / 'userdata/server-runtime.json'
TASKS = Path(os.environ.get('BRIDGE_TASKS_DIR', str(Path.home() / '.local/state/hermes-vigil-t3/tasks')))
WORKTREES = Path(os.environ.get('BRIDGE_WORKTREES_DIR', str(Path.home() / '.local/share/hermes-vigil-t3/worktrees')))
VIGIL_URL = os.environ.get('VIGIL_URL', 'http://127.0.0.1:8000').rstrip('/')
T3_BINARY = os.environ.get('T3_BINARY', '/usr/lib/t3code/t3code')
T3_SERVER_ENTRY = os.environ.get('T3_SERVER_ENTRY', '/usr/lib/t3code/resources/app.asar/apps/server/dist/bin.mjs')
LOCK = threading.RLock()
TOKEN = None
TOKEN_UNTIL = 0

def now():
    return dt.datetime.now(dt.timezone.utc).isoformat().replace('+00:00', 'Z')

def http(url, payload=None, headers=None, timeout=30):
    req = urllib.request.Request(url, data=None if payload is None else json.dumps(payload).encode(),
                                 headers={'Content-Type': 'application/json', **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read(16 * 1024 * 1024 + 1)
            if len(raw) > 16 * 1024 * 1024:
                raise ValueError('Response exceeds 16 MiB; narrow the query or use pagination.')
            try:
                return json.loads(raw)
            except (ValueError, UnicodeDecodeError):
                raise ValueError('Endpoint did not return JSON.')
    except urllib.error.HTTPError as e:
        raise ValueError(f'Upstream HTTP {e.code}: {e.read(1500).decode(errors="replace")}') from None

def t3(path, payload=None):
    global TOKEN, TOKEN_UNTIL
    with LOCK:
        if time.monotonic() >= TOKEN_UNTIL:
            result = subprocess.run([
                T3_BINARY, T3_SERVER_ENTRY,
                'auth', 'session', 'issue', '--base-dir', str(T3_HOME),
                '--ttl', '1h', '--label', 'Hermes bridge', '--subject', 'hermes-integration', '--token-only'
            ], env={**os.environ, 'ELECTRON_RUN_AS_NODE': '1'}, capture_output=True, text=True, timeout=20)
            if result.returncode:
                raise ValueError('T3 could not issue a short-lived client credential.')
            TOKEN = result.stdout.strip()
            TOKEN_UNTIL = time.monotonic() + 3000
        # Read the desktop runtime file on every request: no hard-coded changing port.
        runtime = json.loads(RUNTIME.read_text())
        if runtime['host'] not in ('127.0.0.1', 'localhost', '::1'):
            raise ValueError('Expected a loopback T3 server.')
        origin = 'http://127.0.0.1:' + str(int(runtime['port']))
        token = TOKEN
    return http(origin + path, payload, {'Authorization': 'Bearer ' + token}, timeout=120)

def snapshot():
    return t3('/api/orchestration/snapshot')

def dispatch(command):
    command.setdefault('commandId', str(uuid.uuid4()))
    return t3('/api/orchestration/dispatch', command)

def task_path(task_id):
    return TASKS / (str(uuid.UUID(task_id)) + '.json')

def save_task(task):
    TASKS.mkdir(mode=0o700, exist_ok=True)
    target = task_path(task['id'])
    tmp = target.with_suffix('.tmp')
    tmp.write_text(json.dumps(task, indent=2))
    tmp.chmod(0o600)
    tmp.replace(target)

def tasks():
    return [json.loads(p.read_text()) for p in sorted(TASKS.glob('*.json'))]

def thread_summary(t):
    return {k: t.get(k) for k in ('id', 'projectId', 'title', 'session', 'latestTurn',
                                 'modelSelection', 'branch', 'worktreePath', 'updatedAt', 'archivedAt')}

def vigil_catalog():
    schema = http(VIGIL_URL + '/openapi.json')
    return {p: {k: v for k, v in methods['get'].items()
                if k in ('summary', 'description', 'parameters', 'responses')}
            for p, methods in schema['paths'].items()
            if 'get' in methods and not p.endswith(('/start', '/callback'))}

def vigil_read(path, query=None):
    if not isinstance(path, str) or '?' in path or '#' in path or '%' in path or '..' in path:
        raise ValueError('Supply an API path and separate query object.')
    catalog = vigil_catalog()
    matched = any(re.fullmatch(re.sub(r'\{[^}]+\}', '[^/]+', re.escape(p).replace(r'\{', '{').replace(r'\}', '}')), path)
                  for p in catalog)
    if not matched:
        raise ValueError('Path is not a documented read endpoint. Use vigil_catalog.')
    qs = urllib.parse.urlencode(query or {}, doseq=True)
    return {'fetched_at': now(), 'path': path,
            'data': http(VIGIL_URL + path + ('?' + qs if qs else ''), timeout=45)}

def launch_task(task):
    if task.get('thread_id'):
        return task  # retrying never dispatches a duplicate prompt
    s = snapshot()
    project = next((p for p in s['projects'] if p['id'] == task['project_id'] and not p.get('deletedAt')), None)
    if project is None:
        raise ValueError('Select an existing T3 project with t3_projects.')
    # Never send messages, interrupts or configuration changes to pre-existing threads.
    # Prepare a separate worktree; never check out or stash the user's working tree.
    cwd = project['workspaceRoot']
    ref = subprocess.run(['git', '-C', cwd, 'rev-parse', 'HEAD'], capture_output=True, text=True, timeout=5)
    if ref.returncode:
        raise ValueError('Project needs a Git commit before an isolated task can run.')
    model = task.get('model_selection') or project.get('defaultModelSelection')
    if not model:
        recent = sorted([t for t in s['threads'] if t['projectId'] == project['id'] and not t.get('deletedAt')],
                        key=lambda t: t['updatedAt'], reverse=True)
        if not recent:
            raise ValueError('Specify model_selection; this project has no existing model choice.')
        model = recent[0]['modelSelection']
    thread_id = str(uuid.uuid4())
    stamp = now()
    branch = 'hermes/' + task['id'][:12]
    worktree = WORKTREES / task['id']
    create = {'type': 'thread.create', 'commandId': str(uuid.uuid4()),
              'threadId': thread_id, 'projectId': project['id'], 'title': 'Hermes: ' + task['title'],
              'modelSelection': model, 'runtimeMode': 'auto-accept-edits',
              'interactionMode': 'default', 'branch': branch, 'worktreePath': str(worktree), 'createdAt': stamp}
    command = {
        'type': 'thread.turn.start', 'commandId': task['command_id'], 'threadId': thread_id,
        'message': {'messageId': str(uuid.uuid4()), 'role': 'user', 'attachments': [],
                    'text': 'Task handed off by Hermes. Work only in this isolated worktree. '
                            'Do not change, stop, restart, or steer other T3 sessions or services.\n\n' + task['text']},
        'modelSelection': model, 'runtimeMode': 'auto-accept-edits', 'interactionMode': 'default',
        'createdAt': stamp}
    task.update(thread_id=thread_id, status='preparing', command=command,
                create_command=create, worktree_path=str(worktree))
    save_task(task)  # preserve IDs before dispatch; a timeout cannot create duplicate jobs
    try:
        WORKTREES.mkdir(mode=0o700, parents=True, exist_ok=True)
        prepared = subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', '-C', cwd,
                                   'worktree', 'add', '-b', branch, str(worktree), ref.stdout.strip()],
                                  capture_output=True, text=True, timeout=90)
        if prepared.returncode:
            raise ValueError('Could not create isolated worktree: ' + prepared.stderr[:1000])
        task['create_result'] = dispatch(create)
        task['status'] = 'dispatching'
        save_task(task)
        task['dispatch_result'] = dispatch(command)
        task.update(status='submitted', submitted_at=now())
    except Exception as e:
        task.update(status='dispatch_uncertain', error=str(e))
        save_task(task)
        raise
    save_task(task)
    return task

def handle(action, args):
    if action == 'vigil_catalog':
        return vigil_catalog()
    if action == 'vigil_read':
        return vigil_read(args['path'], args.get('query'))
    if action == 't3_projects':
        return snapshot()['projects']
    if action == 't3_threads':
        return [thread_summary(t) for t in snapshot()['threads'] if not t.get('deletedAt')
                and (not args.get('project_id') or t['projectId'] == args['project_id'])]
    if action == 't3_thread':
        tid = str(uuid.UUID(args['thread_id']))
        return t3('/api/orchestration/threads/' + tid + '?turnLimit=' + str(min(20, max(1, int(args.get('turn_limit', 3))))))
    if action == 't3_tasks':
        return [{k: v for k, v in t.items() if k != 'command'} for t in tasks()]
    if action == 't3_submit':
        title, text = args['title'].strip(), args['text'].strip()
        if not title or not text or len(text) > 100000:
            raise ValueError('A title and nonempty task/notes text under 100000 characters are required.')
        with LOCK:
            # Caller-chosen request IDs make retries idempotent across Hermes turns.
            request_id = str(uuid.UUID(args['request_id']))
            existing = next((t for t in tasks() if t['id'] == request_id), None)
            if existing:
                if (existing['title'], existing['text'], existing['project_id']) != (title, text, args['project_id']):
                    raise ValueError('Request ID already belongs to a different task.')
                return {k: v for k, v in existing.items() if k != 'command'}
            task = {'id': request_id, 'command_id': str(uuid.uuid4()), 'title': title,
                    'text': text, 'project_id': args['project_id'], 'status': 'note', 'created_at': now()}
            if args.get('model_selection'):
                task['model_selection'] = args['model_selection']
            save_task(task)
            if args.get('run', False):
                task = launch_task(task)
            return {k: v for k, v in task.items() if k != 'command'}
    if action == 't3_run_note':
        with LOCK:
            task = json.loads(task_path(args['task_id']).read_text())
            return {k: v for k, v in launch_task(task).items() if k != 'command'}
    raise ValueError('Unknown bridge action.')

class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(180)
        try:
            raw = self.rfile.readline(1024 * 1024 + 1)
            if len(raw) > 1024 * 1024:
                raise ValueError('Request too large.')
            request = json.loads(raw)
            result = {'ok': True, 'result': handle(request['action'], request.get('args', {}))}
        except Exception as e:
            result = {'ok': False, 'error': str(e)}
        self.wfile.write(json.dumps(result).encode() + b'\n')

class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True

if __name__ == '__main__':
    os.umask(0o007)
    SOCKET.unlink(missing_ok=True)
    with Server(str(SOCKET), Handler) as server:
        SOCKET.chmod(0o660)
        server.serve_forever()
