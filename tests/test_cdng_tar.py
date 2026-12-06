"""Offline unit tests for CDNG2Tar4LTFS."""
from __future__ import annotations

import importlib
import sys
import tarfile
import types
from pathlib import Path

import pytest


def _install_qt_and_media_stubs() -> None:
    """Install lightweight stubs for PySide6, numpy, rawpy, and Pillow if absent."""
    if "numpy" not in sys.modules:
        np_mod = types.ModuleType("numpy")
        np_mod.uint8 = "uint8"
        sys.modules["numpy"] = np_mod

    if "rawpy" not in sys.modules:
        rawpy_mod = types.ModuleType("rawpy")
        rawpy_mod.imread = lambda path: None
        sys.modules["rawpy"] = rawpy_mod

    if "PIL" not in sys.modules:
        pil_mod = types.ModuleType("PIL")
        image_mod = types.ModuleType("PIL.Image")
        image_mod.fromarray = lambda arr: arr
        pil_mod.Image = image_mod
        sys.modules["PIL"] = pil_mod
        sys.modules["PIL.Image"] = image_mod

    if "PySide6" not in sys.modules:
        pyside = types.ModuleType("PySide6")
        qtcore = types.ModuleType("PySide6.QtCore")
        qtwidgets = types.ModuleType("PySide6.QtWidgets")

        class _BoundSignal:
            def __init__(self) -> None:
                self._callbacks = []

            def connect(self, fn) -> None:
                self._callbacks.append(fn)

            def emit(self, *args) -> None:
                for fn in list(self._callbacks):
                    fn(*args)

        class Signal:
            def __init__(self, *args) -> None:
                self._attr_name = None

            def __set_name__(self, owner, name) -> None:
                self._attr_name = f"_sig_{name}"

            def __get__(self, instance, owner=None):
                if instance is None:
                    return self
                sig = instance.__dict__.get(self._attr_name)
                if sig is None:
                    sig = _BoundSignal()
                    instance.__dict__[self._attr_name] = sig
                return sig

        class QObject:
            def __init__(self, parent=None) -> None:
                pass

            def deleteLater(self) -> None:
                pass

        class QThread(QObject):
            _current = None

            @classmethod
            def currentThread(cls):
                return cls._current

            def isInterruptionRequested(self) -> bool:
                return False

            def isRunning(self) -> bool:
                return False

            def requestInterruption(self) -> None:
                pass

            def quit(self) -> None:
                pass

            def wait(self, msecs: int = -1) -> bool:
                return True

        class Qt:
            class ItemDataRole:
                UserRole = 0

        class QWidget:
            def __init__(self, parent=None) -> None:
                pass

            def setWindowTitle(self, title: str) -> None:
                pass

            def setLayout(self, layout) -> None:
                pass

            def closeEvent(self, event) -> None:
                pass

        class _StubWidget(QWidget):
            def __init__(self, *args, **kwargs) -> None:
                super().__init__()
                self.clicked = _BoundSignal()

            def setReadOnly(self, val: bool) -> None:
                pass

            def setEnabled(self, val: bool) -> None:
                pass

            def setText(self, val: str) -> None:
                pass

            def clear(self) -> None:
                pass

            def append(self, val: str) -> None:
                pass

            def addWidget(self, widget) -> None:
                pass

            def addItem(self, item) -> None:
                pass

            def count(self) -> int:
                return 0

        class QListWidgetItem:
            def __init__(self, text: str = "") -> None:
                self.text = text
                self._data = {}

            def setData(self, role, value) -> None:
                self._data[role] = value

            def data(self, role):
                return self._data.get(role)

        class QMessageBox:
            warning = staticmethod(lambda *a, **kw: None)
            information = staticmethod(lambda *a, **kw: None)
            critical = staticmethod(lambda *a, **kw: None)

        class QFileDialog:
            getExistingDirectory = staticmethod(lambda *a, **kw: "")

        qtcore.QObject = QObject
        qtcore.Qt = Qt
        qtcore.QThread = QThread
        qtcore.Signal = Signal

        qtwidgets.QApplication = _StubWidget
        qtwidgets.QFileDialog = QFileDialog
        qtwidgets.QLabel = _StubWidget
        qtwidgets.QListWidget = _StubWidget
        qtwidgets.QListWidgetItem = QListWidgetItem
        qtwidgets.QMessageBox = QMessageBox
        qtwidgets.QPushButton = _StubWidget
        qtwidgets.QTextEdit = _StubWidget
        qtwidgets.QVBoxLayout = _StubWidget
        qtwidgets.QWidget = QWidget

        pyside.QtCore = qtcore
        pyside.QtWidgets = qtwidgets
        sys.modules["PySide6"] = pyside
        sys.modules["PySide6.QtCore"] = qtcore
        sys.modules["PySide6.QtWidgets"] = qtwidgets


_install_qt_and_media_stubs()
cdng_tar_gui = importlib.import_module("cdng_tar_gui")


class TestSanitization:
    def test_sanitize_ltfs_component_strips_and_replaces_forbidden_chars(self):
        cleaned = cdng_tar_gui.sanitize_ltfs_component("  A001:C001\\sub*?\x00\n  ")
        assert cleaned == "A001_C001_sub___"
        assert "\\" not in cleaned
        assert not any(c in cdng_tar_gui.FORBIDDEN_CHARS for c in cleaned)

    def test_sanitize_ltfs_component_rejects_empty_or_dots(self):
        for bad in ("", "   ", ".", ".."):
            with pytest.raises(ValueError):
                cdng_tar_gui.sanitize_ltfs_component(bad)

    def test_sanitize_arcname_validates_relative_length_not_host_length(self, tmp_path):
        deep_host = tmp_path / ("host_segment_" * 16)  # > 200 chars host path
        clip_dir = deep_host / "A001_C001"
        file_path = clip_dir / "frame_0001.dng"
        assert len(str(file_path)) > cdng_tar_gui.MAX_PATH_LENGTH

        arcname = cdng_tar_gui.ensure_safe_path(file_path, base=deep_host)
        assert arcname == "A001_C001/frame_0001.dng"
        assert len(arcname) < cdng_tar_gui.MAX_PATH_LENGTH

    def test_sanitize_arcname_rejects_overlong_relative_arcname(self):
        long_rel = Path("clip") / ("x" * (cdng_tar_gui.MAX_PATH_LENGTH + 5) + ".dng")
        with pytest.raises(ValueError, match="exceeds"):
            cdng_tar_gui.sanitize_arcname(long_rel)

    def test_sanitize_arcname_removes_backslashes_and_control_chars(self):
        arc = cdng_tar_gui.sanitize_arcname(" clip:1 /sub\\dir/file\x07.dng ")
        assert arc == "clip_1/sub_dir/file_.dng"

    def test_sanitize_arcname_rejects_absolute_paths_for_str_and_path(self):
        for bad in (Path("/etc/passwd"), "/etc/passwd", " /etc/passwd"):
            with pytest.raises(ValueError, match="relative"):
                cdng_tar_gui.sanitize_arcname(bad)


class TestTarPackager:
    def test_atomic_tar_generation_skips_symlinks_and_sanitizes_arcnames(self, tmp_path):
        long_host_root = tmp_path / ("very_long_mount_prefix_" * 10)
        clip = long_host_root / " Clip:01\\reel "
        nested = clip / "sub*dir"
        nested.mkdir(parents=True)
        dng = nested / "frame:1.dng"
        dng.write_bytes(b"DNGDATA")

        # Symlink file should be skipped (dereference=False)
        outside = tmp_path / "secret.txt"
        outside.write_text("do not archive", encoding="utf-8")
        (clip / "link.dng").symlink_to(outside)

        output_root = tmp_path / "out"
        packager = cdng_tar_gui.TarPackager([clip], output_root)
        tar_path = output_root / "Clip_01_reel.tar"
        packager._pack_directory(clip, tar_path)

        assert tar_path.exists()
        assert not tar_path.with_name(f".{tar_path.name}.part").exists()

        with tarfile.open(tar_path, "r") as tf:
            names = [m.name for m in tf.getmembers()]
        assert names == ["Clip_01_reel/sub_dir/frame_1.dng"]

    def test_atomic_tar_cleanup_on_failure(self, tmp_path, monkeypatch):
        clip = tmp_path / "CLIP_A"
        clip.mkdir()
        (clip / "a.dng").write_bytes(b"123")
        tar_path = tmp_path / "CLIP_A.tar"
        part_path = tar_path.with_name(f".{tar_path.name}.part")

        packager = cdng_tar_gui.TarPackager([clip], tmp_path)

        def boom(_tar_path):
            raise RuntimeError("validation failure")

        monkeypatch.setattr(packager, "_validate_tar", boom)
        with pytest.raises(RuntimeError, match="validation failure"):
            packager._pack_directory(clip, tar_path)

        assert not tar_path.exists()
        assert not part_path.exists()

    def test_recursive_nested_dng_screenshot_lookup(self, tmp_path, monkeypatch):
        clip = tmp_path / "CLIP_NESTED"
        (clip / "reel1" / "partA").mkdir(parents=True)
        (clip / "reel2").mkdir(parents=True)
        d1 = clip / "reel1" / "partA" / "0001.dng"
        d2 = clip / "reel1" / "partA" / "0002.dng"
        d3 = clip / "reel2" / "0003.dng"
        for f in (d1, d2, d3):
            f.write_bytes(b"DNG")

        saved_calls = []

        def fake_save(dng_path: Path, out_path: Path) -> None:
            saved_calls.append((dng_path, out_path))
            out_path.write_bytes(b"JPEG")

        packager = cdng_tar_gui.TarPackager([clip], tmp_path)
        monkeypatch.setattr(packager, "_save_dng_preview", fake_save)

        shots = packager._capture_screenshots(clip)
        assert len(shots) == 2
        assert [c[0] for c in saved_calls] == [d1, d2]
        assert shots == [
            tmp_path / "0001_screenshot1.jpg",
            tmp_path / "0002_screenshot2.jpg",
        ]
        assert all(s.exists() for s in shots)

    def test_run_emits_completed_with_sanitized_tar_name(self, tmp_path, monkeypatch):
        clip = tmp_path / "BAD:CLIP"
        (clip / "nested").mkdir(parents=True)
        (clip / "nested" / "f1.dng").write_bytes(b"DNG")

        packager = cdng_tar_gui.TarPackager([clip], tmp_path)
        monkeypatch.setattr(packager, "_save_dng_preview", lambda src, dst: dst.write_bytes(b"JPG"))

        completed = []
        failed = []
        packager.completed.connect(completed.append)
        packager.failed.connect(failed.append)
        packager.run()

        assert not failed
        assert len(completed) == 1
        assert len(completed[0]) == 1
        res = completed[0][0]
        assert res.tar_path == tmp_path / "BAD_CLIP.tar"
        assert res.tar_path.exists()
        assert len(res.screenshots) == 2

    def test_find_cdng_directories_skips_symlinks(self, tmp_path):
        real_dir = tmp_path / "REAL_CDNG"
        (real_dir / "nested").mkdir(parents=True)
        (real_dir / "nested" / "frame.dng").write_bytes(b"DNG")

        sym_dir = tmp_path / "SYM_CDNG"
        sym_dir.symlink_to(real_dir)

        found = cdng_tar_gui.find_cdng_directories(tmp_path)
        assert found == [real_dir]


class TestMainWindowCloseEvent:
    def test_close_event_waits_for_running_worker_thread(self):
        window = cdng_tar_gui.MainWindow()
        calls = []

        class FakeThread:
            def isRunning(self) -> bool:
                calls.append("isRunning")
                return True

            def requestInterruption(self) -> None:
                calls.append("requestInterruption")

            def quit(self) -> None:
                calls.append("quit")

            def wait(self) -> bool:
                calls.append("wait")
                return True

        class FakeEvent:
            def accept(self) -> None:
                calls.append("accept")

        window.pack_thread = FakeThread()
        window.closeEvent(FakeEvent())
        assert calls == ["isRunning", "requestInterruption", "quit", "wait"]
