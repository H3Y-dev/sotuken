"""Unit tests for tools/pose_train/train.py."""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.pose_train import train as pose_train


class TestBuildKwargs(unittest.TestCase):
    def test_defaults_enforce_zero_fliplr(self):
        kwargs = pose_train.build_train_kwargs("C:/tmp/data.yaml")
        self.assertEqual(kwargs["fliplr"], 0.0)
        self.assertEqual(kwargs["epochs"], 100)
        self.assertEqual(kwargs["imgsz"], 640)
        self.assertEqual(kwargs["batch"], 16)
        self.assertEqual(kwargs["device"], 0)
        self.assertEqual(kwargs["workers"], 2)
        self.assertEqual(kwargs["seed"], 0)
        self.assertIs(kwargs["deterministic"], True)
        self.assertEqual(kwargs["patience"], 30)
        self.assertEqual(kwargs["mosaic"], 0.5)
        self.assertEqual(kwargs["degrees"], 10.0)
        self.assertEqual(kwargs["scale"], 0.3)
        self.assertEqual(kwargs["hsv_v"], 0.3)
        self.assertEqual(kwargs["name"], "gauge_pose_v1")

    def test_custom_epochs_imgsz_device_keep_fliplr_zero(self):
        kwargs_cpu = pose_train.build_train_kwargs(
            Path("data.yaml"),
            epochs=25,
            imgsz=512,
            batch=8,
            device="cpu",
        )
        self.assertEqual(kwargs_cpu["fliplr"], 0.0)
        self.assertEqual(kwargs_cpu["epochs"], 25)
        self.assertEqual(kwargs_cpu["imgsz"], 512)
        self.assertEqual(kwargs_cpu["batch"], 8)
        self.assertEqual(kwargs_cpu["device"], "cpu")

        kwargs_gpu = pose_train.build_train_kwargs(
            Path("data.yaml"),
            epochs=50,
            imgsz=640,
            device="1",
        )
        self.assertEqual(kwargs_gpu["fliplr"], 0.0)
        self.assertEqual(kwargs_gpu["device"], 1)

    def test_invalid_hyperparams_raise_value_error(self):
        with self.assertRaises(ValueError):
            pose_train.build_train_kwargs("data.yaml", epochs=0)
        with self.assertRaises(ValueError):
            pose_train.build_train_kwargs("data.yaml", imgsz=-1)
        with self.assertRaises(ValueError):
            pose_train.build_train_kwargs("data.yaml", batch=0)

    def test_export_kwargs_contract(self):
        exp = pose_train.build_export_kwargs(imgsz=640)
        self.assertEqual(
            exp,
            {
                "format": "onnx",
                "imgsz": 640,
                "opset": 17,
                "dynamic": False,
                "simplify": False,
            },
        )


class TestDryRunAndHelp(unittest.TestCase):
    def test_dry_run_exits_zero_without_ultralytics(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            out_onnx = tmp_path / "models" / "gauge_pose.onnx"
            stdout_buf = io.StringIO()
            stderr_buf = io.StringIO()

            with patch.dict(sys.modules, {"ultralytics": None}):
                with patch.object(
                    pose_train,
                    "check_ollama_vram",
                    return_value=pose_train.VramCheckResult(
                        ollama_available=True,
                        loaded_models=(),
                        warmup_off_exists=True,
                        messages=("[INFO] `ollama ps` は空です（VRAM 競合なし）。",),
                    ),
                ):
                    with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
                        rc = pose_train.main(
                            [
                                "--dry-run",
                                "--data",
                                str(tmp_path / "missing_data.yaml"),
                                "--out-onnx",
                                str(out_onnx),
                                "--epochs",
                                "12",
                                "--imgsz",
                                "480",
                                "--device",
                                "cpu",
                            ]
                        )

            self.assertEqual(rc, 0)
            self.assertFalse(out_onnx.exists())
            out_text = stdout_buf.getvalue()
            json_start = out_text.index("{")
            payload = json.loads(out_text[json_start:])
            self.assertTrue(payload["dry_run"])
            self.assertEqual(payload["train_kwargs"]["fliplr"], 0.0)
            self.assertEqual(payload["train_kwargs"]["epochs"], 12)
            self.assertEqual(payload["train_kwargs"]["imgsz"], 480)
            self.assertEqual(payload["train_kwargs"]["device"], "cpu")
            self.assertEqual(payload["export_kwargs"]["opset"], 17)
            self.assertIs(payload["export_kwargs"]["simplify"], False)

    def test_cli_help_works_in_standard_venv(self):
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "tools" / "pose_train" / "train.py"), "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("--dry-run", proc.stdout)
        self.assertIn("--out-onnx", proc.stdout)


class TestMockedTrainAndExport(unittest.TestCase):
    def test_mocked_ultralytics_train_and_onnx_export_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            data_yaml = tmp_path / "data.yaml"
            data_yaml.write_text("path: .\ntrain: images/train\nval: images/val\n", encoding="utf-8")

            project_dir = tmp_path / "runs"
            run_name = "test_run"
            out_onnx = tmp_path / "exported" / "gauge_pose.onnx"
            fake_onnx_bytes = b"ONNX-FAKE-MODEL-BYTES"

            calls: list[tuple[str, object]] = []

            class FakeYOLO:
                def __init__(self, model_ref: str):
                    self.model_ref = model_ref
                    self.trainer = types.SimpleNamespace(save_dir=str(project_dir / run_name))
                    calls.append(("init", model_ref))

                def train(self, **kwargs):
                    calls.append(("train", kwargs))
                    weights_dir = Path(self.trainer.save_dir) / "weights"
                    weights_dir.mkdir(parents=True, exist_ok=True)
                    (weights_dir / "best.pt").write_bytes(b"FAKE-PT")
                    return types.SimpleNamespace(save_dir=self.trainer.save_dir)

                def export(self, **kwargs):
                    calls.append(("export", kwargs))
                    onnx_path = Path(self.model_ref).with_suffix(".onnx")
                    onnx_path.write_bytes(fake_onnx_bytes)
                    return str(onnx_path)

            fake_ultralytics = types.ModuleType("ultralytics")
            fake_ultralytics.YOLO = FakeYOLO

            stdout_buf = io.StringIO()
            stderr_buf = io.StringIO()
            with patch.dict(sys.modules, {"ultralytics": fake_ultralytics}):
                with patch.object(
                    pose_train,
                    "check_ollama_vram",
                    return_value=pose_train.VramCheckResult(
                        ollama_available=True,
                        loaded_models=(),
                        warmup_off_exists=True,
                        messages=("[INFO] `ollama ps` は空です（VRAM 競合なし）。",),
                    ),
                ):
                    with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
                        rc = pose_train.main(
                            [
                                "--data",
                                str(data_yaml),
                                "--weights",
                                "yolo11n-pose.pt",
                                "--epochs",
                                "3",
                                "--imgsz",
                                "512",
                                "--batch",
                                "4",
                                "--device",
                                "cpu",
                                "--project",
                                str(project_dir),
                                "--name",
                                run_name,
                                "--out-onnx",
                                str(out_onnx),
                            ]
                        )

            self.assertEqual(rc, 0)
            self.assertTrue(out_onnx.is_file())
            self.assertEqual(out_onnx.read_bytes(), fake_onnx_bytes)

            init_calls = [val for kind, val in calls if kind == "init"]
            self.assertEqual(init_calls[0], "yolo11n-pose.pt")
            self.assertTrue(str(init_calls[1]).endswith("best.pt"))

            train_calls = [val for kind, val in calls if kind == "train"]
            self.assertEqual(len(train_calls), 1)
            self.assertEqual(train_calls[0]["fliplr"], 0.0)
            self.assertEqual(train_calls[0]["epochs"], 3)
            self.assertEqual(train_calls[0]["imgsz"], 512)
            self.assertEqual(train_calls[0]["batch"], 4)
            self.assertEqual(train_calls[0]["device"], "cpu")

            export_calls = [val for kind, val in calls if kind == "export"]
            self.assertEqual(len(export_calls), 1)
            self.assertEqual(
                export_calls[0],
                {
                    "format": "onnx",
                    "imgsz": 512,
                    "opset": 17,
                    "dynamic": False,
                    "simplify": False,
                },
            )


class TestOllamaVramCheck(unittest.TestCase):
    def test_warns_when_ollama_has_loaded_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / ".jev-warmup-off"
            fake_proc = types.SimpleNamespace(
                returncode=0,
                stdout=(
                    "NAME                       ID              SIZE      PROCESSOR    UNTIL\n"
                    "qwen3-vl:4b-instruct       abcd1234        4.2 GB    100% GPU     23 hours from now\n"
                ),
                stderr="",
            )
            with patch("tools.pose_train.train.shutil.which", return_value="ollama"):
                with patch("tools.pose_train.train.subprocess.run", return_value=fake_proc):
                    res = pose_train.check_ollama_vram(warmup_off_path=marker)

            self.assertTrue(res.ollama_available)
            self.assertEqual(res.loaded_models, ("qwen3-vl:4b-instruct",))
            self.assertFalse(res.warmup_off_exists)
            joined = "\n".join(res.messages)
            self.assertIn("ollama stop qwen3-vl:4b-instruct", joined)
            self.assertIn("8GB VRAM", joined)
            self.assertIn(".jev-warmup-off", joined)

    def test_handles_missing_ollama_gracefully(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / ".jev-warmup-off"
            marker.write_text("", encoding="utf-8")
            with patch("tools.pose_train.train.shutil.which", return_value=None):
                res = pose_train.check_ollama_vram(warmup_off_path=marker)

            self.assertFalse(res.ollama_available)
            self.assertEqual(res.loaded_models, ())
            self.assertTrue(res.warmup_off_exists)
            self.assertTrue(any("ollama ps" in m for m in res.messages))


if __name__ == "__main__":
    unittest.main()
