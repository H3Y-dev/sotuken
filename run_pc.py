"""
PC用起動スクリプト (run_pc.py)。
既定では React 画面 (pc_api.launcher: 受信口8765＋React 8766) を起動する。
--streamlit を指定したときだけ、従来どおり以下を実行する。
1. 起動時に受信口 (manager/receiver.py) をバックグラウンドスレッドで起動。
2. 続けて同じプロセスで Streamlit (app.py) を起動。
"""
import os
import sys

REPO_ROOT = os.path.dirname(os.path.abspath(__file__))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

def run_streamlit(argv=None) -> None:
    # 遅延 import: Streamlit 無し環境でも `python run_pc.py` を動かせるようにする。
    from manager.receiver import init_receiver_for_app
    from streamlit.web import cli as stcli

    streamlit_args = list(sys.argv[1:] if argv is None else argv)
    # --usb-pull はこのスクリプト専用のオプション。Streamlit には渡さない。
    usb_pull_enabled = "--usb-pull" in streamlit_args
    if usb_pull_enabled:
        streamlit_args = [arg for arg in streamlit_args if arg != "--usb-pull"]

    # 1. 起動時に受信口をバックグラウンドで起動（ブラウザを開かなくても待受開始）
    receiver_info = init_receiver_for_app()
    if receiver_info.get("running"):
        if receiver_info.get("external_process"):
            print(f"[受信口] 別プロセスで起動済みです: {receiver_info.get('url')}")
        else:
            print(f"[受信口] 待ち受け開始: {receiver_info.get('url')}")
    else:
        print(f"[受信口] 警告: 受信口の起動に失敗しました: {receiver_info.get('error')}")

    # USB吸い出しは --usb-pull が指定されたときだけ起動する。
    if usb_pull_enabled:
        from manager.usb_pull_service import init_usb_pull_for_app
        init_usb_pull_for_app()
        print("[USB吸い出し] 動作中 (--usb-pull)")

    # 2. 続けて同じプロセスでStreamlitを起動 (streamlit run app.py 相当)
    app_path = os.path.join(REPO_ROOT, "app.py")
    saved_argv = sys.argv
    try:
        sys.argv = ["streamlit", "run", app_path] + streamlit_args
        sys.exit(stcli.main())
    finally:
        sys.argv = saved_argv


def main(argv=None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    if "--streamlit" in args and "--no-streamlit" in args:
        print("エラー: --streamlit と --no-streamlit は同時に指定できません。", file=sys.stderr)
        raise SystemExit(2)
    if "--streamlit" in args:
        # 旧Streamlit画面。--streamlit 自体は Streamlit へ渡さない。
        run_streamlit([arg for arg in args if arg != "--streamlit"])
        return

    # 既定は React 画面 (pc_api.launcher: 受信口＋React)。
    # 初回起動: --db の指定が無く manager.db も無ければ空の DB を作る（旧画面と同じ挙動）。
    if not any(a == "--db" or a.startswith("--db=") for a in args) and not os.path.exists("manager.db"):
        from manager.storage import Storage
        Storage("manager.db")
    from pc_api.launcher import main as launcher_main
    raise SystemExit(launcher_main(args))


if __name__ == "__main__":
    main()
