"""Safety boundaries and retry semantics; no live app writes or model calls."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import bridge


class BridgeTests(unittest.TestCase):
    def test_vigil_only_documented_reads(self):
        with patch.object(bridge, 'vigil_catalog', return_value={
            '/api/health': {}, '/api/news/themes/{theme_id}/sample': {}}), patch.object(bridge, 'http', return_value={'ok': True}) as http:
            bridge.vigil_read('/api/health')
            bridge.vigil_read('/api/news/themes/example/sample', {'limit': 2})
            self.assertEqual(http.call_args.args[0], 'http://127.0.0.1:8000/api/news/themes/example/sample?limit=2')
            for path in ['http://evil.test', '/api/health?url=evil', '/api/../settings', '/api/health%2fextra', '/api/oauth/google/start', '/api/health/extra']:
                with self.assertRaises(ValueError):
                    bridge.vigil_read(path)

    def test_notes_do_not_dispatch_and_retries_do_not_duplicate(self):
        with tempfile.TemporaryDirectory() as d, patch.object(bridge, 'TASKS', Path(d)), patch.object(bridge, 'dispatch') as dispatch:
            args = {'request_id': '12345678-1234-4234-8234-123456789abc',
                    'project_id': 'project', 'title': 'note', 'text': 'remember this', 'run': False}
            a = bridge.handle('t3_submit', args)
            b = bridge.handle('t3_submit', args)
            self.assertEqual(a, b)
            self.assertEqual(len(bridge.tasks()), 1)
            dispatch.assert_not_called()
            with self.assertRaises(ValueError):
                bridge.handle('t3_submit', {**args, 'text': 'different task'})

    def test_launch_requires_isolation_and_does_not_touch_existing_threads(self):
        with tempfile.TemporaryDirectory() as d, patch.object(bridge, 'TASKS', Path(d)), patch.object(bridge, 'WORKTREES', Path(d) / 'worktrees'), \
                patch.object(bridge, 'snapshot', return_value={
                    'projects': [{'id': 'project', 'workspaceRoot': '/example'}],
                    'threads': [{'id': 'user-active-thread', 'projectId': 'project', 'updatedAt': '2026',
                                 'modelSelection': {'instanceId': 'codex', 'model': 'example'}}]}), \
                patch.object(bridge.subprocess, 'run') as git, patch.object(bridge, 'dispatch', return_value={'sequence': 1}) as dispatch:
            git.return_value.returncode = 0
            git.return_value.stdout = 'a' * 40
            task = bridge.handle('t3_submit', {'request_id': '12345678-1234-4234-8234-123456789abc',
                        'project_id': 'project', 'title': 'task', 'text': 'do work', 'run': True})
            create = dispatch.call_args_list[0].args[0]
            command = dispatch.call_args_list[1].args[0]
            self.assertNotEqual(command['threadId'], 'user-active-thread')
            self.assertTrue(create['worktreePath'].startswith(d + '/worktrees/'))
            self.assertEqual(create['type'], 'thread.create')
            self.assertNotIn('bootstrap', command)
            worktree_args = git.call_args.args[0]
            self.assertIn('core.hooksPath=/dev/null', worktree_args)
            self.assertIn('worktree', worktree_args)
            self.assertEqual(worktree_args[-1], 'a' * 40)
            self.assertNotIn('checkout', worktree_args)
            self.assertNotIn('fetch', worktree_args)
            self.assertEqual(command['runtimeMode'], 'auto-accept-edits')
            bridge.handle('t3_run_note', {'task_id': task['id']})
            self.assertEqual(dispatch.call_count, 2)

    def test_uncertain_dispatch_is_not_automatically_repeated(self):
        with tempfile.TemporaryDirectory() as d, patch.object(bridge, 'TASKS', Path(d)), patch.object(bridge, 'WORKTREES', Path(d) / 'worktrees'), \
                patch.object(bridge, 'snapshot', return_value={
                    'projects': [{'id': 'project', 'workspaceRoot': '/example',
                                  'defaultModelSelection': {'instanceId': 'codex', 'model': 'example'}}], 'threads': []}), \
                patch.object(bridge.subprocess, 'run') as git, patch.object(bridge, 'dispatch', side_effect=TimeoutError('timeout')) as dispatch:
            git.return_value.returncode = 0
            git.return_value.stdout = 'a' * 40
            args = {'request_id': '12345678-1234-4234-8234-123456789abc',
                    'project_id': 'project', 'title': 'task', 'text': 'do work', 'run': True}
            with self.assertRaises(TimeoutError):
                bridge.handle('t3_submit', args)
            retry = bridge.handle('t3_submit', args)
            self.assertEqual(retry['status'], 'dispatch_uncertain')
            self.assertTrue(retry['thread_id'])
            self.assertEqual(dispatch.call_count, 1)


if __name__ == '__main__':
    unittest.main()
