"""Drag-and-drop SLAP2 experiment browser and viewer launcher (pynaviz + napari)."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from collections import Counter
from typing import Dict, List, Optional, Sequence

from ..datafile import DataFile
from ..datarecorder import discover_recorder_files
from ..multidatafiles import MultiDataFiles


def _recording_group_stem(dat_path: str) -> str:
    """Return canonical grouping key for a ``.dat`` file (collapsing ``-CYCLE*`` siblings)."""
    base_dir, fname = os.path.split(os.path.abspath(dat_path))
    stem = os.path.splitext(fname)[0]
    group_stem = re.sub(r"-CYCLE-?\d+$", "", stem, flags=re.IGNORECASE)
    return os.path.join(base_dir, group_stem)


def _find_ref_stacks_in_dir(directory: str) -> List[str]:
    if not directory or not os.path.isdir(directory):
        return []
    tifs = [
        os.path.join(directory, f)
        for f in sorted(os.listdir(directory))
        if f.lower().endswith((".tif", ".tiff"))
    ]
    return tifs


def discover_experiment_files(paths: Sequence[str], max_depth: int = 2) -> List[Dict[str, object]]:
    """Discover SLAP2 ``.dat`` recordings from dropped files or folders.

    Collapses ``-CYCLE*.dat`` siblings into one entry and auto-pairs matching
    Data Recorder ``.h5`` files and ``.tif`` reference stacks in the same folder.
    """
    dat_files: List[str] = []
    for raw in paths:
        p = os.path.abspath(os.fspath(raw))
        if os.path.isfile(p) and p.lower().endswith(".dat"):
            dat_files.append(p)
        elif os.path.isdir(p):
            base_depth = p.rstrip(os.sep).count(os.sep)
            for root, dirs, files in os.walk(p):
                cur_depth = root.rstrip(os.sep).count(os.sep) - base_depth
                if cur_depth >= max_depth:
                    dirs[:] = []
                for f in sorted(files):
                    if f.lower().endswith(".dat"):
                        dat_files.append(os.path.join(root, f))

    # Group -CYCLE*.dat siblings together
    grouped: Dict[str, List[str]] = {}
    for df_path in sorted(set(dat_files)):
        key = _recording_group_stem(df_path)
        grouped.setdefault(key, []).append(df_path)

    entries: List[Dict[str, object]] = []
    for key, files in grouped.items():
        rep = files[0]
        rec_dir = os.path.dirname(rep)
        entries.append(
            {
                "path": rep,
                "label": os.path.basename(key) + (f" ({len(files)} cycle files)" if len(files) > 1 else ""),
                "is_multifile": len(files) > 1,
                "cycle_files": files,
                "recorder_files": discover_recorder_files(rep),
                "ref_stacks": _find_ref_stacks_in_dir(rec_dir),
            }
        )
    return entries


def load_slap2_recording(dat_path: str):
    """Load a ``.dat`` path as ``MultiDataFiles`` if sibling cycle files exist, else ``DataFile``."""
    base_dir, fname = os.path.split(os.path.abspath(dat_path))
    stem = os.path.splitext(fname)[0]
    if re.search(r"-CYCLE-?\d+$", stem, flags=re.IGNORECASE):
        return MultiDataFiles(dat_path)
    return DataFile(dat_path)


def summarize_recording(dat_path: str) -> Dict[str, object]:
    """Fast metadata-only preview of a SLAP2 recording (no trace extraction)."""
    obj = load_slap2_recording(dat_path)
    rois = getattr(getattr(obj.metaData, "AcquisitionContainer", None), "ROIs", [])
    mode_counts = Counter(str(getattr(r, "imageMode", "Unknown")) for r in rois)
    type_counts = Counter(str(getattr(r, "roiType", "Unknown")) for r in rois)

    fast_zs = getattr(obj, "fastZs", None)
    ac = getattr(obj.metaData, "AcquisitionContainer", None)
    if fast_zs is None or len(fast_zs) == 0:
        n_z = 1
    elif not getattr(ac, "newFormat", False) and len(fast_zs) > 1:
        n_z = len(fast_zs) - 1
    else:
        n_z = len(fast_zs)

    sub_files = getattr(obj, "hDataFiles", [obj])
    total_bytes = sum(
        os.path.getsize(df.datFileName) for df in sub_files if os.path.isfile(df.datFileName)
    )

    return {
        "path": os.path.abspath(dat_path),
        "filename": os.path.basename(dat_path),
        "is_multifile": isinstance(obj, MultiDataFiles),
        "num_files": len(sub_files),
        "num_cycles": int(obj.numCycles),
        "lines_per_cycle": int(obj.header.get("linesPerCycle", 0)),
        "num_channels": int(obj.header.get("numChannels", 1)),
        "num_rois": len(rois),
        "roi_modes": dict(mode_counts),
        "roi_types": dict(type_counts),
        "num_z_planes": int(n_z),
        "acq_duration_s": float(getattr(obj.metaData, "acqDuration_s", float("nan"))),
        "file_size_mb": total_bytes / (1024.0 * 1024.0),
        "recorder_files": discover_recorder_files(dat_path),
        "ref_stacks": _find_ref_stacks_in_dir(os.path.dirname(os.path.abspath(dat_path))),
    }


def _launch_viewer_subprocess(
    mode: str,
    dat_path: str,
    channel: int = 1,
    normalize: str = "minmax",
    downsample: int = 2,
    ref_stack: Optional[str] = None,
    ref_opacity: float = 0.35,
    recorder: Optional[str] = None,
) -> subprocess.Popen:
    """Spawn ``pynaviz`` or ``napari`` in an isolated subprocess (avoids Qt binding clashes)."""
    cmd = [
        sys.executable,
        "-m",
        "slap2_utils.dataviewer.launcher",
        "--mode",
        mode,
        "--dat",
        dat_path,
        "--channel",
        str(channel),
        "--normalize",
        normalize,
        "--downsample",
        str(downsample),
        "--ref-opacity",
        f"{ref_opacity:.2f}",
    ]
    if ref_stack:
        cmd.extend(["--ref-stack", ref_stack])
    if recorder:
        cmd.extend(["--recorder", recorder])
    return subprocess.Popen(cmd)


def launch_gui(initial_paths: Optional[Sequence[str]] = None) -> int:
    """Run the drag-and-drop SLAP2 Experiment Browser & Viewer Launcher."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import (
        QApplication,
        QComboBox,
        QFileDialog,
        QFormLayout,
        QGroupBox,
        QHBoxLayout,
        QLabel,
        QListWidget,
        QListWidgetItem,
        QMainWindow,
        QMessageBox,
        QPushButton,
        QSlider,
        QSplitter,
        QTextEdit,
        QVBoxLayout,
        QWidget,
    )

    class SLAP2LauncherWindow(QMainWindow):
        def __init__(self, startup_paths: Optional[Sequence[str]] = None):
            super().__init__()
            self.setWindowTitle("SLAP2 Experiment Browser & Viewer Launcher")
            self.resize(920, 560)
            self.setAcceptDrops(True)

            self._entries: Dict[str, Dict[str, object]] = {}
            self._active_procs: List[subprocess.Popen] = []

            splitter = QSplitter(Qt.Orientation.Horizontal)

            # --- Left panel: Recording list + Add buttons ---
            left_widget = QWidget()
            left_layout = QVBoxLayout(left_widget)
            drop_hint = QLabel("Drop .dat files or experiment folders here")
            drop_hint.setStyleSheet("color: #666; font-style: italic;")
            left_layout.addWidget(drop_hint)

            self.file_list = QListWidget()
            self.file_list.currentItemChanged.connect(self._on_selection_changed)
            left_layout.addWidget(self.file_list)

            btn_row = QHBoxLayout()
            add_file_btn = QPushButton("Add .dat File(s)")
            add_file_btn.clicked.connect(self._browse_files)
            add_dir_btn = QPushButton("Add Folder")
            add_dir_btn.clicked.connect(self._browse_folder)
            clear_btn = QPushButton("Clear")
            clear_btn.clicked.connect(self._clear_list)
            btn_row.addWidget(add_file_btn)
            btn_row.addWidget(add_dir_btn)
            btn_row.addWidget(clear_btn)
            left_layout.addLayout(btn_row)

            # --- Right panel: Metadata preview + Viewer controls ---
            right_widget = QWidget()
            right_layout = QVBoxLayout(right_widget)

            preview_group = QGroupBox("Recording Preview")
            preview_layout = QVBoxLayout(preview_group)
            self.preview_text = QTextEdit()
            self.preview_text.setReadOnly(True)
            self.preview_text.setPlaceholderText("Select a recording to inspect metadata...")
            preview_layout.addWidget(self.preview_text)
            right_layout.addWidget(preview_group, stretch=2)

            opts_group = QGroupBox("Viewer Options")
            form = QFormLayout(opts_group)

            self.channel_combo = QComboBox()
            self.channel_combo.addItem("Channel 1", 1)
            form.addRow("Channel:", self.channel_combo)

            self.norm_combo = QComboBox()
            for m in ("minmax", "dff", "zscore", "none"):
                self.norm_combo.addItem(m, m)
            form.addRow("Intensity Norm:", self.norm_combo)

            self.ds_combo = QComboBox()
            for factor in (1, 2, 4):
                self.ds_combo.addItem(f"{factor}x", factor)
            self.ds_combo.setCurrentIndex(1)  # default 2x
            form.addRow("Spatial Downsample:", self.ds_combo)

            # Reference stack picker + ghost opacity
            ref_row = QHBoxLayout()
            self.ref_combo = QComboBox()
            self.ref_combo.addItem("(None)", None)
            ref_browse = QPushButton("Browse…")
            ref_browse.clicked.connect(self._browse_ref_stack)
            ref_row.addWidget(self.ref_combo, stretch=1)
            ref_row.addWidget(ref_browse)
            form.addRow("Reference Stack (.tif):", ref_row)

            op_row = QHBoxLayout()
            self.opacity_slider = QSlider(Qt.Orientation.Horizontal)
            self.opacity_slider.setRange(5, 100)
            self.opacity_slider.setValue(35)
            self.opacity_label = QLabel("35%")
            self.opacity_slider.valueChanged.connect(
                lambda v: self.opacity_label.setText(f"{v}%")
            )
            op_row.addWidget(self.opacity_slider, stretch=1)
            op_row.addWidget(self.opacity_label)
            form.addRow("Ghost Stack Opacity:", op_row)

            # Data Recorder picker
            rec_row = QHBoxLayout()
            self.rec_combo = QComboBox()
            self.rec_combo.addItem("(None)", None)
            rec_browse = QPushButton("Browse…")
            rec_browse.clicked.connect(self._browse_recorder)
            rec_row.addWidget(self.rec_combo, stretch=1)
            rec_row.addWidget(rec_browse)
            form.addRow("Data Recorder (.h5):", rec_row)

            right_layout.addWidget(opts_group)

            # Launch buttons
            launch_row = QHBoxLayout()
            self.pynaviz_btn = QPushButton("Open in Pynaviz (GPU Traces + 2D Movie)")
            self.pynaviz_btn.setMinimumHeight(40)
            self.pynaviz_btn.clicked.connect(lambda: self._launch("pynaviz"))
            self.napari_btn = QPushButton("Open in Napari (3D/4D Volume + Ghost Stack)")
            self.napari_btn.setMinimumHeight(40)
            self.napari_btn.clicked.connect(lambda: self._launch("napari"))
            launch_row.addWidget(self.pynaviz_btn)
            launch_row.addWidget(self.napari_btn)
            right_layout.addLayout(launch_row)

            splitter.addWidget(left_widget)
            splitter.addWidget(right_widget)
            splitter.setSizes([320, 600])
            self.setCentralWidget(splitter)

            if startup_paths:
                self.add_paths(startup_paths)

        def dragEnterEvent(self, event):
            if event.mimeData().hasUrls():
                event.acceptProposedAction()

        def dropEvent(self, event):
            urls = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
            if urls:
                self.add_paths(urls)

        def add_paths(self, paths: Sequence[str]):
            # Also handle dropped .tif or .h5 directly into the option combos
            for p in paths:
                if os.path.isfile(p) and p.lower().endswith((".tif", ".tiff")):
                    self._add_combo_item(self.ref_combo, p, select=True)
                elif os.path.isfile(p) and p.lower().endswith(".h5"):
                    self._add_combo_item(self.rec_combo, p, select=True)

            entries = discover_experiment_files(paths)
            for entry in entries:
                path = str(entry["path"])
                if path in self._entries:
                    continue
                self._entries[path] = entry
                item = QListWidgetItem(str(entry["label"]))
                item.setData(Qt.ItemDataRole.UserRole, path)
                self.file_list.addItem(item)
            if self.file_list.count() > 0 and self.file_list.currentRow() < 0:
                self.file_list.setCurrentRow(0)

        def _add_combo_item(self, combo: QComboBox, path: str, select: bool = False):
            for i in range(combo.count()):
                if combo.itemData(i) == path:
                    if select:
                        combo.setCurrentIndex(i)
                    return
            combo.addItem(os.path.basename(path), path)
            if select:
                combo.setCurrentIndex(combo.count() - 1)

        def _browse_files(self):
            files, _ = QFileDialog.getOpenFileNames(
                self, "Select SLAP2 Data Files", "", "SLAP2 Binary (*.dat)"
            )
            if files:
                self.add_paths(files)

        def _browse_folder(self):
            folder = QFileDialog.getExistingDirectory(self, "Select Experiment Folder")
            if folder:
                self.add_paths([folder])

        def _browse_ref_stack(self):
            path, _ = QFileDialog.getOpenFileName(
                self, "Select Reference Stack", "", "TIFF Stack (*.tif *.tiff)"
            )
            if path:
                self._add_combo_item(self.ref_combo, path, select=True)

        def _browse_recorder(self):
            path, _ = QFileDialog.getOpenFileName(
                self, "Select Data Recorder File", "", "Data Recorder (*.h5)"
            )
            if path:
                self._add_combo_item(self.rec_combo, path, select=True)

        def _clear_list(self):
            self._entries.clear()
            self.file_list.clear()
            self.preview_text.clear()

        def _on_selection_changed(self, current, _previous):
            if current is None:
                return
            dat_path = current.data(Qt.ItemDataRole.UserRole)
            try:
                info = summarize_recording(dat_path)
            except Exception as exc:
                self.preview_text.setPlainText(f"Failed to read metadata:\n{exc}")
                return

            modes_str = ", ".join(f"{k}: {v}" for k, v in info["roi_modes"].items()) or "None"
            types_str = ", ".join(f"{k}: {v}" for k, v in info["roi_types"].items()) or "None"
            lines = [
                f"File: {info['filename']}",
                f"Path: {info['path']}",
                f"Size: {info['file_size_mb']:.1f} MB ({info['num_files']} file(s))",
                f"Cycles: {info['num_cycles']}  |  Lines/cycle: {info['lines_per_cycle']}  |  Channels: {info['num_channels']}",
                f"ROIs: {info['num_rois']} ({modes_str}; {types_str})",
                f"Z-planes: {info['num_z_planes']}  |  Duration: {info['acq_duration_s']:.2f} s",
                f"Paired Data Recorder .h5: {len(info['recorder_files'])}",
                f"Folder Reference .tif: {len(info['ref_stacks'])}",
            ]
            self.preview_text.setPlainText("\n".join(lines))

            # Update channels
            self.channel_combo.clear()
            for ch in range(1, max(1, int(info["num_channels"])) + 1):
                self.channel_combo.addItem(f"Channel {ch}", ch)

            # Populate paired reference stacks
            self.ref_combo.clear()
            self.ref_combo.addItem("(None)", None)
            for tif in info["ref_stacks"]:
                self._add_combo_item(self.ref_combo, tif, select=False)
            if info["ref_stacks"]:
                self.ref_combo.setCurrentIndex(1)

            # Populate paired Data Recorder files
            self.rec_combo.clear()
            self.rec_combo.addItem("(None)", None)
            for h5 in info["recorder_files"]:
                self._add_combo_item(self.rec_combo, h5, select=False)
            if info["recorder_files"]:
                self.rec_combo.setCurrentIndex(1)

        def _launch(self, mode: str):
            current = self.file_list.currentItem()
            if current is None:
                QMessageBox.information(self, "No Recording Selected", "Drop or add a .dat file first.")
                return
            dat_path = current.data(Qt.ItemDataRole.UserRole)
            proc = _launch_viewer_subprocess(
                mode=mode,
                dat_path=dat_path,
                channel=int(self.channel_combo.currentData() or 1),
                normalize=str(self.norm_combo.currentData() or "minmax"),
                downsample=int(self.ds_combo.currentData() or 2),
                ref_stack=self.ref_combo.currentData(),
                ref_opacity=self.opacity_slider.value() / 100.0,
                recorder=self.rec_combo.currentData(),
            )
            self._active_procs.append(proc)

    app = QApplication.instance() or QApplication(sys.argv)
    win = SLAP2LauncherWindow(startup_paths=initial_paths)
    win.show()
    return app.exec()


def _main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="SLAP2 Experiment Browser & Viewer Launcher")
    parser.add_argument("paths", nargs="*", help="Optional .dat files or folders to preload")
    parser.add_argument("--mode", choices=("launcher", "pynaviz", "napari"), default="launcher")
    parser.add_argument("--dat", default=None, help="Path to SLAP2 .dat file (for pynaviz/napari mode)")
    parser.add_argument("--channel", type=int, default=1)
    parser.add_argument("--normalize", default="minmax")
    parser.add_argument("--downsample", type=int, default=2)
    parser.add_argument("--ref-stack", default=None)
    parser.add_argument("--ref-opacity", type=float, default=0.35)
    parser.add_argument("--recorder", default=None)
    args = parser.parse_args(argv)

    if args.mode == "launcher":
        return launch_gui(initial_paths=args.paths)

    if not args.dat:
        parser.error("--dat is required when --mode is 'pynaviz' or 'napari'")

    df = load_slap2_recording(args.dat)
    if args.mode == "pynaviz":
        from .pynaviz_viewer import view_traces

        view_traces(
            df,
            chIdx=args.channel,
            recorder=args.recorder,
            roi_movie_normalize=args.normalize,
            roi_movie_downsample=args.downsample,
        )
        return 0

    from .napari_viewer import view_rois_3d

    view_rois_3d(
        df,
        chIdx=args.channel,
        ref_stack=args.ref_stack,
        ref_opacity=args.ref_opacity,
        normalize=args.normalize,
        downsample_spatial=args.downsample,
    )
    return 0


if __name__ == "__main__":
    sys.exit(_main())
