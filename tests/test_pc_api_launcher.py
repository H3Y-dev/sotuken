from contextlib import redirect_stdout
import http.client
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from manager.storage import Storage
from pc_api.launcher import (
    VerificationLauncher,
    _check_watch_inbox_pid,
    _write_private_key_file,
    main as launcher_main,
)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = self.root / 'manager.db'
        Storage(str(self.db))
        self.incoming = self.root / 'incoming'
        self.images = self.root / 'images'
        self.overlays = self.root / 'overlays'
        self.static = self.root / 'static'
        for d in (self.incoming, self.images, self.overlays, self.static):
            d.mkdir()
        (self.static / 'index.html').write_text('<!doctype html><html><head></head><body>OK</body></html>', encoding='utf-8')
        (self.static / 'app.js').write_text('console.log(1);', encoding='utf-8')

    def test_launcher_starts_api_and_cleans_up_key_file_and_stops_in_order(self):
        receiver = Mock()
        receiver.pairing_status.return_value = None
        info = dict(
            running=True,
            server=receiver,
            thread=None,
            url='http://127.0.0.1:8765',
            external_process=False,
        )
        port = _free_port()
        with patch('pc_api.owner.init_receiver_for_app', return_value=info):
            launcher = VerificationLauncher(
                db_path=self.db,
                incoming_dir=self.incoming,
                images_dir=self.images,
                overlays_dir=self.overlays,
                static_dir=self.static,
                port=port,
                owner_port=0,
            )
            stdout_buf = io.StringIO()
            with redirect_stdout(stdout_buf):
                launcher.start()
            self.addCleanup(launcher.stop)

            self.assertIsNotNone(launcher.api_proc)
            self.assertIsNone(launcher.api_proc.poll())
            self.assertIsNotNone(launcher.launch_url)
            self.assertTrue(launcher.launch_url.startswith(f'http://127.0.0.1:{port}/#k='))
            self.assertNotIn(launcher.launch_url, stdout_buf.getvalue())
            self.assertIn('起動URLは対話端末でのみ表示します。--print-url で明示表示', stdout_buf.getvalue())
            launch_key = launcher.launch_url.split('#k=', 1)[1]

            conn = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
            try:
                conn.request('GET', '/', headers={'Host': f'127.0.0.1:{port}'})
                res = conn.getresponse()
                html = res.read().decode('utf-8')
                self.assertEqual(res.status, 200)
                self.assertNotIn('<meta name="pc-token"', html)

                conn.request(
                    'POST',
                    '/api/v1/session',
                    body=json.dumps({'launch_key': launch_key}).encode('utf-8'),
                    headers={
                        'Host': f'127.0.0.1:{port}',
                        'Origin': f'http://127.0.0.1:{port}',
                        'Content-Type': 'application/json',
                    },
                )
                sess_res = conn.getresponse()
                sess_res.read()
                self.assertEqual(sess_res.status, 200)
                cookie = sess_res.getheader('Set-Cookie').split(';', 1)[0]

                conn.request(
                    'GET',
                    '/api/v1/runtime',
                    headers={'Host': f'127.0.0.1:{port}', 'Cookie': cookie},
                )
                rt_res = conn.getresponse()
                rt_body = json.loads(rt_res.read())
                self.assertEqual(rt_res.status, 200)
                self.assertTrue(rt_body['receiver_running'])
                self.assertEqual(rt_body['owner_instance_id'], launcher.owner.instance_id)
            finally:
                conn.close()

            # Stopping API process does not stop owner.
            launcher.api_proc.terminate()
            launcher.api_proc.wait(timeout=5)
            self.assertIsNotNone(launcher.owner.httpd)

            launcher.stop()
            self.assertIsNone(launcher.owner)
            self.assertIsNone(launcher.api_proc)

    def test_missing_db_or_dead_watch_inbox_refused(self):
        launcher = VerificationLauncher(db_path=self.root / 'missing.db')
        with self.assertRaises(FileNotFoundError):
            launcher.start()
        with self.assertRaises((ValueError, RuntimeError)):
            _check_watch_inbox_pid(99999999)

    def test_watch_inbox_pid_none_warns_to_stderr(self):
        buf = io.StringIO()
        with patch('sys.stderr', buf):
            _check_watch_inbox_pid(None)
        self.assertIn('watch_inbox の確認を省略しました（--watch-inbox-pid 未指定）', buf.getvalue())

    def test_watch_inbox_pid_requires_manager_watch_inbox_cmdline(self):
        if os.name == 'nt':
            with self.assertRaises(ValueError):
                _check_watch_inbox_pid(os.getpid())
            with patch('pc_api.launcher.subprocess.run') as run_mock:
                run_mock.side_effect = [
                    subprocess.CompletedProcess(['tasklist'], 0, stdout=f'python.exe {os.getpid()} Console 1 10,000 K\n'),
                    subprocess.CompletedProcess(['powershell'], 0, stdout='python -m manager.watch_inbox --dir incoming\n'),
                ]
                _check_watch_inbox_pid(os.getpid())
        else:
            with patch('pc_api.launcher.os.kill'), patch('pc_api.launcher.Path.read_bytes', return_value=b'python\x00other.py\x00'):
                with self.assertRaises(ValueError):
                    _check_watch_inbox_pid(12345)
            with patch('pc_api.launcher.os.kill'), patch('pc_api.launcher.Path.read_bytes', return_value=b'python\x00-m\x00manager.watch_inbox\x00'):
                _check_watch_inbox_pid(12345)

    def test_main_default_waits_for_react_without_streamlit(self):
        fake_launcher = Mock()
        fake_launcher.api_proc.poll.side_effect = [None, 0]
        fake_launcher.api_proc.returncode = 0
        with patch('pc_api.launcher.VerificationLauncher', return_value=fake_launcher), \
             patch('pc_api.launcher.time.sleep'), \
             patch('run_pc.run_streamlit') as run_streamlit:
            rc = launcher_main(['--db', str(self.db), '--port', '9999'])
        self.assertEqual(rc, 0)
        run_streamlit.assert_not_called()
        fake_launcher.stop.assert_called_once()

    def test_main_streamlit_delegates_to_run_streamlit_without_starting_react(self):
        seen_argvs = []
        fake_launcher = Mock()
        fake_launcher.db_path = self.db.resolve()

        def fake_run_streamlit(argv=None):
            seen_argvs.append(list(argv) if argv is not None else None)

        previous_cwd = Path.cwd()
        try:
            os.chdir(self.root)
            with patch('pc_api.launcher.VerificationLauncher', return_value=fake_launcher), \
                 patch('run_pc.run_streamlit', side_effect=fake_run_streamlit):
                rc = launcher_main(['--db', str(self.db), '--port', '9999', '--usb-pull', '--streamlit'])
                self.assertEqual(rc, 0)
                rc2 = launcher_main(['--db', str(self.db), '--port', '9999', '--streamlit'])
                self.assertEqual(rc2, 0)
        finally:
            os.chdir(previous_cwd)

        self.assertEqual(seen_argvs, [['--usb-pull'], []])
        # --streamlit は React (8766) を起動しない: start/stop を呼ばない。
        fake_launcher.start.assert_not_called()
        fake_launcher.stop.assert_not_called()

    def test_main_streamlit_requires_cwd_manager_db(self):
        other_dir = self.root / 'other'
        other_dir.mkdir()
        stderr_buf = io.StringIO()
        with patch('sys.stderr', stderr_buf), \
             patch('run_pc.run_streamlit') as run_streamlit:
            previous_cwd = Path.cwd()
            try:
                os.chdir(other_dir)
                with self.assertRaises(SystemExit) as ctx:
                    launcher_main(['--db', str(self.db), '--streamlit'])
            finally:
                os.chdir(previous_cwd)
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn('--streamlit', stderr_buf.getvalue())
        self.assertIn('manager.db', stderr_buf.getvalue())
        run_streamlit.assert_not_called()

    def test_main_rejects_streamlit_and_no_streamlit_together(self):
        stderr_buf = io.StringIO()
        with patch('sys.stderr', stderr_buf), \
             patch('pc_api.launcher.VerificationLauncher') as launcher_cls, \
             patch('run_pc.run_streamlit') as run_streamlit:
            with self.assertRaises(SystemExit) as ctx:
                launcher_main(['--streamlit', '--no-streamlit'])
        self.assertEqual(ctx.exception.code, 2)
        launcher_cls.assert_not_called()
        run_streamlit.assert_not_called()

    def test_main_missing_db_returns_one_with_guidance(self):
        stderr_buf = io.StringIO()
        with patch('sys.stderr', stderr_buf):
            rc = launcher_main(['--db', str(self.root / 'missing.db')])
        self.assertEqual(rc, 1)
        message = stderr_buf.getvalue()
        self.assertIn('manager.db が見つかりません', message)
        self.assertIn('make_demo_db.py', message)
        self.assertIn('--db', message)

    def test_start_refuses_port_already_in_use(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(('127.0.0.1', 0))
        sock.listen(1)
        self.addCleanup(sock.close)
        used_port = sock.getsockname()[1]

        launcher = VerificationLauncher(
            db_path=self.db,
            incoming_dir=self.incoming,
            images_dir=self.images,
            overlays_dir=self.overlays,
            static_dir=self.static,
            port=used_port,
            owner_port=0,
        )
        with self.assertRaises(RuntimeError):
            launcher.start()

    def test_no_streamlit_returns_nonzero_child_exit_code(self):
        fake_launcher = Mock()
        fake_launcher.api_proc.poll.return_value = 3
        fake_launcher.api_proc.returncode = 3
        with patch('pc_api.launcher.VerificationLauncher', return_value=fake_launcher):
            rc = launcher_main(['--db', str(self.db), '--no-streamlit'])
        self.assertEqual(rc, 3)
        fake_launcher.stop.assert_called_once()

    def test_write_private_key_file_removes_key_on_icacls_failure_or_missing_username(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            key_dir = Path(tmpdir)
            with patch('pc_api.launcher.os.name', 'nt'), \
                 patch.dict(os.environ, {}, clear=True):
                with self.assertRaises(RuntimeError):
                    _write_private_key_file(key_dir, 'secret-key')
                self.assertFalse((key_dir / 'owner-key.txt').exists())

            with patch('pc_api.launcher.os.name', 'nt'), \
                 patch.dict(os.environ, {'USERNAME': 'tester'}, clear=False), \
                 patch('pc_api.launcher.subprocess.run', return_value=subprocess.CompletedProcess(['icacls'], 5)):
                with self.assertRaises(RuntimeError):
                    _write_private_key_file(key_dir, 'secret-key')
                self.assertFalse((key_dir / 'owner-key.txt').exists())

    def test_print_url_flag_and_tty_control_launch_url_output(self):
        receiver = Mock()
        receiver.pairing_status.return_value = None
        info = dict(running=True, server=receiver, thread=None, url='http://127.0.0.1:8765', external_process=False)
        port = _free_port()
        with patch('pc_api.owner.init_receiver_for_app', return_value=info):
            launcher = VerificationLauncher(
                db_path=self.db,
                incoming_dir=self.incoming,
                images_dir=self.images,
                overlays_dir=self.overlays,
                static_dir=self.static,
                port=port,
                owner_port=0,
                print_url=True,
            )
            stdout_buf = io.StringIO()
            with redirect_stdout(stdout_buf):
                launcher.start()
            self.addCleanup(launcher.stop)
            output = stdout_buf.getvalue()
            self.assertIn(launcher.launch_url, output)
            self.assertIn('[受信口] 待ち受け中:', output)
            self.assertIn('[React]  起動しました:', output)
            self.assertIn('[停止]   Ctrl+C で終了します', output)
            launcher.stop()

            tty_buf = io.StringIO()
            tty_buf.isatty = lambda: True
            launcher_tty = VerificationLauncher(
                db_path=self.db,
                incoming_dir=self.incoming,
                images_dir=self.images,
                overlays_dir=self.overlays,
                static_dir=self.static,
                port=_free_port(),
                owner_port=0,
            )
            with redirect_stdout(tty_buf):
                launcher_tty.start()
            self.addCleanup(launcher_tty.stop)
            self.assertIn(launcher_tty.launch_url, tty_buf.getvalue())
            self.assertIn('[停止]   Ctrl+C で終了します', tty_buf.getvalue())


if __name__ == '__main__':
    unittest.main()
