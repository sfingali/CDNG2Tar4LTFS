"""CDNG to LTFS-friendly TAR GUI utility."""
from __future__ import annotations

import os
import tarfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import rawpy
from PIL import Image
from PySide6.QtCore import QObject, Qt, QThread, Signal
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

FORBIDDEN_CHARS = set(':*?"<>|\\/')
MAX_PATH_LENGTH = 200
SCREENSHOT_SUFFIXES = ("screenshot1", "screenshot2")


@dataclass
class PackResult:
    directory: Path
    tar_path: Path
    screenshots: list[Path]


def sanitize_ltfs_component(name: str) -> str:
    """Sanitize a single path component for LTFS compatibility."""
    stripped = name.strip()
    sanitized_chars: list[str] = []
    for char in stripped:
        if char in FORBIDDEN_CHARS or ord(char) < 32 or ord(char) == 127:
            sanitized_chars.append("_")
        else:
            sanitized_chars.append(char)
    cleaned = "".join(sanitized_chars).strip()
    if cleaned in ("", ".", ".."):
        raise ValueError(f"Invalid LTFS path component: {name!r}")
    return cleaned


def sanitize_arcname(relative_path: Path | str, max_length: int = MAX_PATH_LENGTH) -> str:
    """Build and validate a POSIX LTFS-safe TAR arcname from a relative path."""
    if isinstance(relative_path, Path):
        if relative_path.is_absolute():
            raise ValueError(f"TAR arcname must be relative: {relative_path}")
        raw_parts = [part for part in relative_path.parts if part not in ("", ".")]
    else:
        stripped = relative_path.lstrip()
        if stripped.startswith("/") or os.path.isabs(stripped):
            raise ValueError(f"TAR arcname must be relative: {relative_path}")
        raw_parts = [part for part in relative_path.split("/") if part not in ("", ".")]

    if not raw_parts:
        raise ValueError("TAR arcname cannot be empty")

    safe_parts = [sanitize_ltfs_component(part) for part in raw_parts]
    arcname = "/".join(safe_parts)
    if len(arcname) > max_length:
        raise ValueError(f"TAR arcname exceeds {max_length} characters: {arcname}")
    return arcname


def find_cdng_directories(root: Path) -> list[Path]:
    """Return sub-directories that contain at least one .dng file."""
    directories: list[Path] = []
    for entry in sorted(root.iterdir()):
        if entry.is_symlink() or not entry.is_dir():
            continue
        for child in entry.rglob("*"):
            if not child.is_symlink() and child.is_file() and child.suffix.lower() == ".dng":
                directories.append(entry)
                break
    return directories


def ensure_safe_path(path: Path, base: Path | None = None) -> str:
    """Validate and return an LTFS-safe relative arcname for *path*."""
    if base is not None:
        rel = path.relative_to(base)
    elif path.is_absolute():
        rel = Path(path.name)
    else:
        rel = path
    return sanitize_arcname(rel)


class TarPackager(QObject):
    progress = Signal(str)
    completed = Signal(list)
    failed = Signal(str)

    def __init__(self, directories: Iterable[Path], output_root: Path) -> None:
        super().__init__()
        self.directories = list(directories)
        self.output_root = output_root

    def run(self) -> None:
        try:
            results: list[PackResult] = []
            for directory in self.directories:
                current_thread = QThread.currentThread()
                if current_thread is not None and current_thread.isInterruptionRequested():
                    self.progress.emit("Packing cancelled.")
                    break

                safe_dir_name = sanitize_ltfs_component(directory.name)
                if len(f"{safe_dir_name}.tar") > MAX_PATH_LENGTH:
                    raise ValueError(f"Output TAR filename exceeds {MAX_PATH_LENGTH} characters: {safe_dir_name}.tar")

                self.progress.emit(f"Packing {directory.name}...")
                tar_path = self.output_root / f"{safe_dir_name}.tar"
                self._pack_directory(directory, tar_path)

                self.progress.emit(f"Capturing screenshots for {directory.name}...")
                screenshots = self._capture_screenshots(directory)

                self.progress.emit(f"Validating {tar_path.name}...")
                self._validate_tar(tar_path)

                results.append(
                    PackResult(directory=directory, tar_path=tar_path, screenshots=screenshots)
                )
                self.progress.emit(f"Completed {tar_path.name}")
            self.completed.emit(results)
        except Exception as exc:  # noqa: BLE001  # pragma: no cover - surface via GUI
            self.failed.emit(str(exc))

    def _pack_directory(self, directory: Path, tar_path: Path) -> None:
        tar_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = tar_path.with_name(f".{tar_path.name}.part")
        safe_root = sanitize_ltfs_component(directory.name)
        seen_arcnames: set[str] = set()

        try:
            with tarfile.open(
                tmp_path,
                mode="w",
                format=tarfile.PAX_FORMAT,
                dereference=False,
                bufsize=tarfile.RECORDSIZE * 128,
            ) as tar:
                for path in sorted(directory.rglob("*")):
                    if path.is_symlink():
                        continue
                    rel = path.relative_to(directory)
                    arcname = sanitize_arcname(Path(safe_root, *rel.parts))
                    if path.is_dir():
                        continue
                    if not path.is_file():
                        continue
                    if arcname in seen_arcnames:
                        raise ValueError(f"Duplicate sanitized TAR arcname: {arcname}")
                    seen_arcnames.add(arcname)
                    tar.add(path, arcname=arcname, recursive=False)
            self._validate_tar(tmp_path)
            os.replace(tmp_path, tar_path)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise

    def _capture_screenshots(self, directory: Path) -> list[Path]:
        dng_files = sorted(
            path
            for path in directory.rglob("*")
            if not path.is_symlink() and path.is_file() and path.suffix.lower() == ".dng"
        )
        if not dng_files:
            self.progress.emit(f"No DNG files found in {directory.name}; skipped screenshots.")
            return []

        first = dng_files[0]
        second = dng_files[min(len(dng_files) - 1, len(dng_files) // 2)]
        chosen_files = [first, second]
        screenshots: list[Path] = []
        output_dir = directory.parent

        for index, dng_file in enumerate(chosen_files, start=1):
            safe_stem = sanitize_ltfs_component(dng_file.stem)
            screenshot_name = f"{safe_stem}_{SCREENSHOT_SUFFIXES[index - 1]}.jpg"
            screenshot_path = output_dir / screenshot_name
            self._save_dng_preview(dng_file, screenshot_path)
            screenshots.append(screenshot_path)
            self.progress.emit(f"Saved screenshot: {screenshot_path.name}")

        return screenshots

    @staticmethod
    def _save_dng_preview(dng_path: Path, output_path: Path) -> None:
        with rawpy.imread(str(dng_path)) as raw:
            rgb = raw.postprocess(
                use_camera_wb=True,
                no_auto_bright=False,
                output_bps=8,
            )
        if rgb.dtype != np.uint8:
            rgb = rgb.astype(np.uint8)
        image = Image.fromarray(rgb)
        image.save(output_path, format="JPEG", quality=90)

    def _validate_tar(self, tar_path: Path) -> None:
        with tarfile.open(tar_path, mode="r") as tar:
            for member in tar:
                if member.isdir():
                    continue
                if member.issym() or member.islnk():
                    raise ValueError(f"Tar archive must not contain links: {member.name}")
                if len(member.name) > MAX_PATH_LENGTH:
                    raise ValueError(f"Tar member exceeds path length: {member.name}")
                for part in member.name.split("/"):
                    if part != part.strip() or any(
                        char in FORBIDDEN_CHARS or ord(char) < 32 or ord(char) == 127
                        for char in part
                    ):
                        raise ValueError(f"Tar member has unsafe LTFS path: {member.name}")


class MainWindow(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("CDNG to LTFS TAR packer")
        self.root_label = QLabel("Select a root directory containing CDNG folders.")
        self.list_widget = QListWidget()
        self.log = QTextEdit()
        self.log.setReadOnly(True)

        self.choose_button = QPushButton("Choose root directory")
        self.choose_button.clicked.connect(self.choose_root)

        self.scan_button = QPushButton("Scan for CDNG folders")
        self.scan_button.clicked.connect(self.scan_directories)

        self.start_button = QPushButton("Start packing")
        self.start_button.clicked.connect(self.start_packing)
        self.start_button.setEnabled(False)

        layout = QVBoxLayout()
        layout.addWidget(self.root_label)
        layout.addWidget(self.choose_button)
        layout.addWidget(self.scan_button)
        layout.addWidget(QLabel("Detected CDNG directories:"))
        layout.addWidget(self.list_widget)
        layout.addWidget(self.start_button)
        layout.addWidget(QLabel("Progress log:"))
        layout.addWidget(self.log)
        self.setLayout(layout)

        self.root_path: Path | None = None
        self.pack_thread: QThread | None = None
        self.pack_worker: TarPackager | None = None

    def choose_root(self) -> None:
        directory = QFileDialog.getExistingDirectory(self, "Select root directory", os.getcwd())
        if directory:
            self.root_path = Path(directory)
            self.root_label.setText(f"Root: {self.root_path}")
            self.log.append(f"Selected root directory: {self.root_path}")
            self.list_widget.clear()
            self.start_button.setEnabled(False)

    def scan_directories(self) -> None:
        if not self.root_path:
            QMessageBox.warning(self, "No root directory", "Please choose a root directory first.")
            return
        self.list_widget.clear()
        directories = find_cdng_directories(self.root_path)
        if not directories:
            QMessageBox.information(self, "No CDNG directories", "No CDNG directories found in root.")
            self.start_button.setEnabled(False)
            return
        for directory in directories:
            item = QListWidgetItem(str(directory))
            item.setData(Qt.ItemDataRole.UserRole, str(directory))
            self.list_widget.addItem(item)
        self.start_button.setEnabled(True)
        self.log.append(f"Found {len(directories)} CDNG directories.")

    def start_packing(self) -> None:
        if not self.root_path:
            return
        directories = [
            Path(self.list_widget.item(i).data(Qt.ItemDataRole.UserRole))
            for i in range(self.list_widget.count())
        ]
        if not directories:
            QMessageBox.information(self, "Nothing to pack", "No directories to process.")
            return
        self.start_button.setEnabled(False)
        self.pack_thread = QThread()
        self.pack_worker = TarPackager(directories, self.root_path)
        self.pack_worker.moveToThread(self.pack_thread)
        self.pack_thread.started.connect(self.pack_worker.run)
        self.pack_worker.progress.connect(self.log.append)
        self.pack_worker.completed.connect(self._on_completed)
        self.pack_worker.failed.connect(self._on_failed)
        self.pack_worker.completed.connect(lambda _: self.pack_thread.quit())
        self.pack_worker.failed.connect(lambda _: self.pack_thread.quit())
        self.pack_thread.finished.connect(self._cleanup_worker)
        self.pack_thread.start()
        self.log.append("Started packing...")

    def _on_completed(self, results: list[PackResult]) -> None:
        tar_lines = [f"Created {result.tar_path}" for result in results]
        screenshot_lines = [
            f"Saved screenshots: {', '.join(str(path) for path in result.screenshots)}"
            for result in results
            if result.screenshots
        ]
        message = "\n".join(tar_lines + screenshot_lines)
        QMessageBox.information(self, "Packing completed", message)
        self.log.append("All directories packed successfully.")
        self.start_button.setEnabled(True)

    def _on_failed(self, error_message: str) -> None:
        QMessageBox.critical(self, "Packing failed", error_message)
        self.log.append(f"Error: {error_message}")
        self.start_button.setEnabled(True)

    def _cleanup_worker(self) -> None:
        if self.pack_worker:
            self.pack_worker.deleteLater()
            self.pack_worker = None
        if self.pack_thread:
            self.pack_thread.deleteLater()
            self.pack_thread = None

    def closeEvent(self, event) -> None:
        if self.pack_thread is not None and self.pack_thread.isRunning():
            self.pack_thread.requestInterruption()
            self.pack_thread.quit()
            self.pack_thread.wait()
        super().closeEvent(event)


def main() -> None:
    app = QApplication([])
    window = MainWindow()
    window.resize(800, 600)
    window.show()
    app.exec()


if __name__ == "__main__":
    main()
