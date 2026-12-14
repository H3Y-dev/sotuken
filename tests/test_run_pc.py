import os
import sys
import unittest
from unittest.mock import patch

import run_pc


class RunPcTests(unittest.TestCase):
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

    def test_run_streamlit_starts_receiver_usb_pull_and_stcli(self):
        saved_argv = sys.argv
        try:
            with patch('run_pc.init_receiver_for_app', return_value={'running': False, 'error': 'x'}), \
                 patch('manager.usb_pull_service.init_usb_pull_for_app') as usb_init, \
                 patch('run_pc.stcli') as stcli:
                stcli.main.return_value = 5
                with self.assertRaises(SystemExit) as ctx:
                    run_pc.run_streamlit(['--usb-pull', '--server.port', '8501'])
                observed_argv = list(sys.argv)
        finally:
            sys.argv = saved_argv
        self.assertEqual(ctx.exception.code, 5)
        usb_init.assert_called_once()
        app_path = os.path.join(run_pc.REPO_ROOT, 'app.py')
        self.assertEqual(observed_argv, ['streamlit', 'run', app_path, '--server.port', '8501'])

    def test_run_streamlit_without_usb_pull(self):
        saved_argv = sys.argv
        try:
            with patch('run_pc.init_receiver_for_app', return_value={'running': True, 'external_process': False, 'url': 'http://127.0.0.1:8765'}), \
                 patch('manager.usb_pull_service.init_usb_pull_for_app') as usb_init, \
                 patch('run_pc.stcli') as stcli:
                stcli.main.return_value = 0
                with self.assertRaises(SystemExit) as ctx:
                    run_pc.run_streamlit(['--server.port', '8501'])
        finally:
            sys.argv = saved_argv
        self.assertEqual(ctx.exception.code, 0)
        usb_init.assert_not_called()


if __name__ == '__main__':
    unittest.main()
