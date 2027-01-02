import importlib.util
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SCRIPTS = Path(__file__).parents[1]
sys.path.insert(0, str(SCRIPTS))
import fetch_alert


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


snapshot = load('alert_snapshot', 'run-scheduled-snapshot.py')
due = load('alert_due', 'run-due-snapshot.py')
DOWN = 'OpenD is not listening at 127.0.0.1:11111. Start and log in to moomoo OpenD.'


class OutageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'scheduler/fetch-alert.json'
        self.sent, self.ok = [], True

    def send(self, message):
        if not self.ok:
            return {'sent': False, 'error': 'telegram down'}
        self.sent.append(message)
        return {'sent': True, 'error': None}

    def run_at(self, at, code=1, stderr=DOWN, count=0, send=None):
        with redirect_stderr(io.StringIO()) as log:
            fetch_alert.process(self.path, send or self.send, exit_code=code, stderr=stderr, candidate_count=count,
                                session_label='盤中', previous_data_at='2026-11-24T05:05:00+08:00',
                                now=datetime.fromisoformat(at))
        return log.getvalue()

    def test_first_failure_daily_reminder_and_single_recovery(self):
        self.run_at('2026-12-30T22:00:00+08:00')
        self.run_at('2026-12-30T22:15:00+08:00')
        self.run_at('2026-12-31T01:00:00+08:00')  # Still December 30 in New York.
        self.assertEqual(len(self.sent), 1)
        for text in ('抓取失敗', 'OpenD', '2026-11-24', '登入'):
            self.assertIn(text, self.sent[0])
        self.run_at('2026-12-31T22:00:00+08:00')
        self.run_at('2026-12-31T22:15:00+08:00')
        self.assertEqual(len(self.sent), 2)
        self.assertIn('Still failing', self.sent[1])
        self.run_at('2026-12-31T22:30:00+08:00', code=0, count=12830)
        self.run_at('2026-12-31T22:45:00+08:00', code=0, count=12830)
        self.assertEqual(len(self.sent), 3)
        self.assertIn('12,830', self.sent[2])
        self.run_at('2026-12-31T23:00:00+08:00')
        self.assertEqual(len(self.sent), 4)
        self.assertIn('2026-12-31 22:45', self.sent[3])

    def test_healthy_fetch_is_silent(self):
        self.run_at('2026-12-30T22:00:00+08:00', code=0, count=10)
        self.assertEqual(self.sent, [])

    def test_zero_candidates_and_other_errors_alert(self):
        self.run_at('2026-12-30T22:00:00+08:00', code=0, stderr='')
        self.assertIn('zero candidates', self.sent[0])
        self.assertIn('TypeError: bad_value', fetch_alert.failure_reason(1, 'Traceback\nTypeError: bad_value\n', 0))
        self.assertIn('exit code -9', fetch_alert.failure_reason(-9, '', 0))

    def test_unsent_alert_and_recovery_are_retried(self):
        self.ok = False
        self.assertIn('not sent', self.run_at('2026-12-30T22:00:00+08:00'))
        self.ok = True
        self.run_at('2026-12-30T22:15:00+08:00')
        self.assertIn('Fetch failed', self.sent[0])
        self.ok = False
        self.run_at('2026-12-30T22:30:00+08:00', code=0, count=5)
        self.ok = True
        self.run_at('2026-12-30T22:45:00+08:00', code=0, count=5)
        self.assertEqual(len(self.sent), 2)
        self.assertIn('Recovered', self.sent[1])

    def test_failure_after_unsent_recovery_is_a_new_outage(self):
        self.run_at('2026-12-30T22:00:00+08:00')
        self.ok = False
        self.run_at('2026-12-30T22:15:00+08:00', code=0, count=5)
        self.ok = True
        self.run_at('2026-12-30T22:30:00+08:00')
        self.assertIn('Fetch failed', self.sent[-1])
        self.assertEqual(len(self.sent), 2)

    def test_exceptions_and_corrupt_state_do_not_escape_or_leak_secrets(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text('{broken')

        def explode(message):
            raise ValueError('bad url /botfake-token/sendMessage')
        with patch.dict('os.environ', {'TELEGRAM_BOT_TOKEN': 'fake-token'}):
            log = self.run_at('2026-12-30T22:00:00+08:00', send=explode)
        self.assertIn('[redacted]', log)
        self.assertNotIn('fake-token', log)
        self.assertTrue(json.loads(self.path.read_text())['active'])
        with patch.object(fetch_alert, 'save_state', side_effect=OSError('disk full')):
            self.assertIn('OSError', self.run_at('2026-12-30T22:15:00+08:00'))


class WiringTests(unittest.TestCase):
    def run_main(self, exit_code, candidates, *flags):
        fetched = {'exitCode': exit_code, 'stdout': '', 'stderr': DOWN if exit_code else '', 'command': 'x'}
        ok = {'exitCode': 0, 'stdout': '', 'stderr': '', 'command': 'x'}
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(sys, 'argv', ['x', '--session', 'half_hourly', '--skip-gex', '--skip-news', '--no-publish', *flags]), \
                patch.object(snapshot, 'FETCH_ALERT_STATE_PATH', Path(folder) / 'alert.json'), \
                patch.object(snapshot, 'load_env'), patch.object(snapshot, 'run_fetch', return_value=fetched), \
                patch.object(snapshot, 'load_watchlists', return_value={'leaps': [], 'weekly_csp': [], 'combined': ['SOXL']}), \
                patch.object(snapshot, 'read_json', return_value=candidates), \
                patch.object(snapshot, 'update_tracking', return_value={}), patch.object(snapshot, 'build_report', return_value='r'), \
                patch.object(snapshot, 'write_outputs', return_value={'reportPath': 'r'}), \
                patch.object(snapshot, 'run_youtuber_lifecycle', return_value=ok), \
                patch.object(snapshot, 'send_telegram', return_value={'sent': True, 'error': None}) as send, \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return snapshot.main(), send

    def test_failed_and_empty_fetches_alert_without_changing_exit_codes(self):
        code, send = self.run_main(1, [], '--fetch-alerts')
        self.assertEqual(code, 1)
        send.assert_called_once()
        self.assertIsNone(send.call_args.kwargs['parse_mode'])
        code, send = self.run_main(0, [], '--fetch-alerts')
        self.assertEqual(code, 0)
        send.assert_called_once()

    def test_manual_run_without_flag_never_alerts(self):
        self.run_main(1, [])[1].assert_not_called()

    def test_scheduler_passes_flag_for_quote_only_runs_unless_telegram_is_off(self):
        for flags, expected in ([], True), (['--no-telegram'], False):
            with tempfile.TemporaryDirectory() as folder, \
                    patch.object(sys, 'argv', ['x', '--no-gex', *flags]), \
                    patch.object(due, 'due_job', return_value={'session': 'half_hourly', 'key': 'quotes_0945'}), \
                    patch.object(due, 'STATE_DIR', Path(folder)), patch.object(due, 'STATE_PATH', Path(folder) / 's.json'), \
                    patch.object(due, 'LOCK_PATH', Path(folder) / 'l'), \
                    patch.object(due.subprocess, 'run', return_value=SimpleNamespace(returncode=0)) as run, \
                    redirect_stdout(io.StringIO()):
                due.main()
            # The snapshot runs first; the paper-trading tick follows it.
            command = run.call_args_list[0].args[0]
            self.assertEqual('--fetch-alerts' in command, expected)
            self.assertNotIn('--send-telegram', command)

    def test_plain_text_mode_is_optional(self):
        with patch.dict('os.environ', {'TELEGRAM_BOT_TOKEN': 'fake', 'TELEGRAM_CHAT_ID': '1'}), \
                patch.object(snapshot.urllib.request, 'urlopen') as urlopen:
            urlopen.return_value.__enter__.return_value.read.return_value = b'{}'
            snapshot.send_telegram('a_b', parse_mode=None)
            self.assertNotIn(b'parse_mode', urlopen.call_args.args[0].data)
            snapshot.send_telegram('report')
            self.assertIn(b'parse_mode=Markdown', urlopen.call_args.args[0].data)


if __name__ == '__main__':
    unittest.main()
