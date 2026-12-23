import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import run_pc

REPO_ROOT = Path(run_pc.REPO_ROOT)


class RunPcTests(unittest.TestCase):
    def setUp(self):
        # 起動処理が作る manager.db をリポジトリに残さないよう、一時フォルダで実行する。
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)

    def test_main_creates_empty_db_only_without_db_option(self):
        with patch('pc_api.launcher.main', return_value=0):
            with self.assertRaises(SystemExit):
                run_pc.main(['--db', 'other.db'])
            self.assertFalse(os.path.exists('manager.db'))
            with self.assertRaises(SystemExit):
                run_pc.main([])
            self.assertTrue(os.path.exists('manager.db'))

    def test_module_import_is_lazy_for_streamlit_and_receiver(self):
        # トップレベル import を遅延化した契約: モジュール属性として残らない。
        self.assertFalse(hasattr(run_pc, 'stcli'))
        self.assertFalse(hasattr(run_pc, 'init_receiver_for_app'))

        # Streamlit を import 不能にしても `import run_pc` が通る。
        code = (
            "import sys\n"
            "sys.modules['streamlit'] = None\n"
            "sys.modules['streamlit.web'] = None\n"
            "sys.modules['streamlit.web.cli'] = None\n"
            "import run_pc\n"
            "print('ok')\n"
        )
        result = subprocess.run(
            [sys.executable, '-c', code],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('ok', result.stdout)

    def test_main_default_starts_react_launcher(self):
        seen = []

        def fake_launcher(argv=None):
            seen.append(list(argv))
            return 0

        with patch('pc_api.launcher.main', side_effect=fake_launcher):
            with self.assertRaises(SystemExit) as ctx:
                run_pc.main([])
        self.assertEqual(ctx.exception.code, 0)
        self.assertEqual(seen, [[]])

    def test_main_default_forwards_arguments(self):
        seen = []

        def fake_launcher(argv=None):
            seen.append(list(argv))
            return 0

        with patch('pc_api.launcher.main', side_effect=fake_launcher):
            with self.assertRaises(SystemExit) as ctx:
                run_pc.main(['--usb-pull', '--print-url'])
        self.assertEqual(ctx.exception.code, 0)
        self.assertEqual(seen, [['--usb-pull', '--print-url']])

    def test_main_streamlit_routes_to_run_streamlit(self):
        seen = []

        def fake_run_streamlit(argv=None):
            seen.append(list(argv) if argv is not None else None)

        with patch('run_pc.run_streamlit', side_effect=fake_run_streamlit), \
             patch('pc_api.launcher.main') as launcher_main:
            run_pc.main(['--streamlit', '--usb-pull'])
        self.assertEqual(seen, [['--usb-pull']])
        launcher_main.assert_not_called()

    def test_main_streamlit_uses_sys_argv_when_omitted(self):
        seen = []

        def fake_run_streamlit(argv=None):
            seen.append(list(argv) if argv is not None else None)

        with patch.object(sys, 'argv', ['run_pc.py', '--streamlit']), \
             patch('run_pc.run_streamlit', side_effect=fake_run_streamlit):
            run_pc.main()
        self.assertEqual(seen, [[]])

    def test_main_rejects_both_streamlit_flags(self):
        stderr = io.StringIO()
        with patch.object(sys, 'stderr', stderr), \
             patch('run_pc.run_streamlit') as run_streamlit, \
             patch('pc_api.launcher.main') as launcher_main:
            with self.assertRaises(SystemExit) as ctx:
                run_pc.main(['--streamlit', '--no-streamlit'])
        self.assertEqual(ctx.exception.code, 2)
        run_streamlit.assert_not_called()
        launcher_main.assert_not_called()
        self.assertIn('--streamlit', stderr.getvalue())
        self.assertIn('--no-streamlit', stderr.getvalue())

    def test_run_streamlit_starts_receiver_usb_pull_and_stcli(self):
        saved_argv = sys.argv
        captured = {}

        def fake_stcli_main():
            captured['argv'] = list(sys.argv)
            return 5

        try:
            with patch('manager.receiver.init_receiver_for_app', return_value={'running': False, 'error': 'x'}), \
                 patch('manager.usb_pull_service.init_usb_pull_for_app') as usb_init, \
                 patch('streamlit.web.cli.main', side_effect=fake_stcli_main) as stcli_main:
                with self.assertRaises(SystemExit) as ctx:
                    run_pc.run_streamlit(['--usb-pull', '--server.port', '8501'])
        finally:
            sys.argv = saved_argv
        self.assertEqual(ctx.exception.code, 5)
        self.assertIs(sys.argv, saved_argv)
        usb_init.assert_called_once()
        stcli_main.assert_called_once_with()
        app_path = os.path.join(run_pc.REPO_ROOT, 'app.py')
        self.assertEqual(captured['argv'], ['streamlit', 'run', app_path, '--server.port', '8501'])

    def test_run_streamlit_without_usb_pull(self):
        saved_argv = sys.argv
        try:
            with patch('manager.receiver.init_receiver_for_app', return_value={'running': True, 'external_process': False, 'url': 'http://127.0.0.1:8765'}), \
                 patch('manager.usb_pull_service.init_usb_pull_for_app') as usb_init, \
                 patch('streamlit.web.cli.main', return_value=0):
                with self.assertRaises(SystemExit) as ctx:
                    run_pc.run_streamlit(['--server.port', '8501'])
        finally:
            sys.argv = saved_argv
        self.assertEqual(ctx.exception.code, 0)
        self.assertIs(sys.argv, saved_argv)
        usb_init.assert_not_called()


if __name__ == '__main__':
    unittest.main()
