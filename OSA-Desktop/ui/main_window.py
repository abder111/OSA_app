# ─────────────────────────────────────────────────────────────
# main_window.py — OSA Industrial Control Center (dock workspaces)
# ─────────────────────────────────────────────────────────────

import os
import sys
import time
import traceback
from pathlib import Path

import cv2
from PyQt6.QtCore import Qt, QTimer, pyqtSlot
from PyQt6.QtGui import QAction, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QStatusBar,
    QToolBar,
    QVBoxLayout,
    QWidget,
    QDockWidget,
    QProgressBar,
    QCheckBox,
    QSpinBox,
)

sys.path.append(str(Path(__file__).resolve().parent.parent.parent))

from core.app_state import AppState, PipelineState, SourceType, ROIRecord
from core.event_bus import EventBus
from core import session_manager

from workers.pipeline_worker import PipelineWorker
from ui.styles import COLORS
from ui.sidebar import SidebarPanel
from ui.viewer import SplitCompareViewer, HUDOverlay, CompareMode
from ui.widgets import (
    GradientHeader,
    MetricCard,
    StockTable,
    StaticReportCanvas,
    ToastManager,
    LogConsole,
)
from ui.command_palette import CommandPalette
from ui.error_banner import ErrorBanner
from ui.timeline_widget import VideoTimeline
from ui.performance_panel import PerformancePanel
from ui.report_panel import ReportPanel


class MainWindow(QMainWindow):
    """Dock-based control center; workers emit through EventBus."""

    def __init__(self, config):
        super().__init__()
        self.config = config
        self.app_state = AppState()
        self.bus = EventBus()
        self.worker = None
        self.pipeline_ready = False
        self.current_results = None
        self.video_frames = []
        self.current_frame_idx = 0
        self._last_frame_time = time.time()
        self._fps = 0.0
        self._frame_markers = []
        self._base_dir = Path(__file__).resolve().parent.parent

        self._setup_window()
        self._build_ui()
        self._wire_bus()
        self._register_shortcuts()

        self.toasts = ToastManager(self)

        QTimer.singleShot(400, self._auto_init_pipeline)
        QTimer.singleShot(600, self._try_restore_session)

    # ── Window chrome ───────────────────────────────────────

    def _setup_window(self):
        self.setWindowTitle("OSA Control Center")
        self.resize(1480, 920)
        self.setMinimumSize(1100, 720)

        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self.progress_bar = QProgressBar()
        self.progress_bar.setFixedWidth(220)
        self.progress_bar.setFixedHeight(6)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setVisible(False)
        self.status_bar.addPermanentWidget(self.progress_bar)

        self.setDockNestingEnabled(True)
        self.setCorner(Qt.Corner.BottomLeftCorner, Qt.DockWidgetArea.LeftDockWidgetArea)

    def _build_ui(self):
        wrap = QWidget()
        root = QVBoxLayout(wrap)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.header = GradientHeader()
        root.addWidget(self.header)

        self.error_banner = ErrorBanner()
        self.error_banner.retry_clicked.connect(self._retry_last_action)
        self.error_banner.clear_clicked.connect(self._clear_error_state)
        root.addWidget(self.error_banner)

        self.setCentralWidget(wrap)

        self._build_toolbar()
        self._build_workspaces()
        self._build_docks()

        inner = QVBoxLayout()
        inner.setContentsMargins(12, 0, 12, 12)
        inner.setSpacing(8)
        inner.addWidget(self.main_stack, stretch=1)
        wrap.layout().addLayout(inner)

        self._update_header_state()

    def _build_toolbar(self):
        tb = QToolBar("Transport")
        tb.setMovable(False)
        tb.setFloatable(False)
        tb.setIconSize(tb.iconSize())
        self.addToolBar(tb)

        self.act_start = QAction("▶  Start", self)
        self.act_start.triggered.connect(self._on_start_clicked)
        tb.addAction(self.act_start)

        self.act_pause = QAction("⏸  Pause", self)
        self.act_pause.setEnabled(False)
        self.act_pause.triggered.connect(self._on_pause_clicked)
        tb.addAction(self.act_pause)

        self.act_stop = QAction("⏹  Stop", self)
        self.act_stop.setEnabled(False)
        self.act_stop.triggered.connect(self._on_stop_clicked)
        tb.addAction(self.act_stop)

        tb.addSeparator()

        ws_label = QLabel("  Workspace ")
        ws_label.setStyleSheet(f"color:{COLORS['text_secondary']};")
        tb.addWidget(ws_label)
        self.combo_workspace = QComboBox()
        self.combo_workspace.addItems(
            ["Image Inspection", "Video Monitoring", "Live Camera (future)"]
        )
        self.combo_workspace.currentIndexChanged.connect(self._on_workspace_changed)
        tb.addWidget(self.combo_workspace)

        tb.addSeparator()

        self.btn_palette = QPushButton("Command… ⌘K")
        self.btn_palette.setProperty("class", "secondary")
        self.btn_palette.clicked.connect(self._open_command_palette)
        tb.addWidget(self.btn_palette)

    def _build_workspaces(self):
        self.main_stack = QStackedWidget()

        # Image workspace
        self.ws_image = QWidget()
        il = QVBoxLayout(self.ws_image)
        il.setContentsMargins(0, 0, 0, 0)
        il.setSpacing(8)

        ctrl = QHBoxLayout()
        ctrl.setSpacing(8)
        self.btn_load_image = QPushButton("Load image")
        self.btn_load_image.clicked.connect(self._on_load_image)
        self.btn_analyze = QPushButton("Analyze")
        self.btn_analyze.clicked.connect(self._on_analyze_image)
        self.btn_roi = QPushButton("Draw ROI")
        self.btn_roi.setProperty("class", "secondary")
        self.btn_roi.clicked.connect(self._on_roi_mode)
        self.btn_heatmap = QPushButton("Heatmap")
        self.btn_heatmap.setCheckable(True)
        self.btn_heatmap.setProperty("class", "secondary")
        self.btn_heatmap.toggled.connect(self._on_heatmap_toggle)
        self.combo_compare = QComboBox()
        self.combo_compare.addItems(["Slider compare", "Side-by-side", "A/B toggle"])
        self.combo_compare.currentIndexChanged.connect(self._on_compare_changed)
        self.chk_focus = QCheckBox("Focus mode")
        self.chk_focus.toggled.connect(self._on_focus_toggle)
        self.btn_reset_view = QPushButton("Reset view")
        self.btn_reset_view.setProperty("class", "secondary")
        self.btn_reset_view.clicked.connect(lambda: self.img_viewer.reset_view())
        self.btn_clear_roi = QPushButton("Clear ROIs")
        self.btn_clear_roi.setProperty("class", "secondary")
        self.btn_clear_roi.clicked.connect(self._on_clear_rois)

        for w in (
            self.btn_load_image,
            self.btn_analyze,
            self.btn_roi,
            self.btn_heatmap,
        ):
            ctrl.addWidget(w)
        ctrl.addWidget(self.combo_compare)
        ctrl.addWidget(self.chk_focus)
        ctrl.addWidget(self.btn_reset_view)
        ctrl.addWidget(self.btn_clear_roi)
        ctrl.addStretch()
        il.addLayout(ctrl)

        self.img_viewer = SplitCompareViewer()
        self.img_viewer.detection_clicked.connect(self._on_image_detection_clicked)
        self.img_viewer.roi_drawn.connect(self._on_roi_drawn)
        self.img_viewer.roi_list_changed.connect(self._on_roi_list_changed)
        il.addWidget(self.img_viewer, stretch=1)

        self.img_hud = HUDOverlay(self.img_viewer)
        self.img_hud.setParent(self.img_viewer)
        self.img_hud.move(8, 8)
        self.img_hud.setVisible(False)

        self.main_stack.addWidget(self.ws_image)

        # Video workspace
        self.ws_video = QWidget()
        vl = QVBoxLayout(self.ws_video)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(8)

        vctrl = QHBoxLayout()
        self.btn_load_video = QPushButton("Load video")
        self.btn_load_video.clicked.connect(self._on_load_video)
        self.input_rtsp = QLineEdit()
        self.input_rtsp.setPlaceholderText("rtsp://…")
        self.btn_rtsp = QPushButton("Set RTSP")
        self.btn_rtsp.setProperty("class", "secondary")
        self.btn_rtsp.clicked.connect(self._on_connect_rtsp)
        self.spin_interval = QSpinBox()
        self.spin_interval.setRange(1, 60)
        self.spin_interval.setValue(5)
        self.spin_max = QSpinBox()
        self.spin_max.setRange(1, 200)
        self.spin_max.setValue(10)
        self.combo_mode = QComboBox()
        self.combo_mode.addItems(["Frame-by-Frame", "Trend Analysis"])
        self.btn_run_video = QPushButton("Run analysis")
        self.btn_run_video.clicked.connect(self._on_analyze_video)
        self.btn_clear_video = QPushButton("Clear")
        self.btn_clear_video.setProperty("class", "secondary")
        self.btn_clear_video.clicked.connect(self._on_clear_video)

        vctrl.addWidget(self.btn_load_video)
        vctrl.addWidget(self.input_rtsp)
        vctrl.addWidget(self.btn_rtsp)
        vctrl.addWidget(QLabel("Interval"))
        vctrl.addWidget(self.spin_interval)
        vctrl.addWidget(QLabel("Max frames"))
        vctrl.addWidget(self.spin_max)
        vctrl.addWidget(self.combo_mode)
        vctrl.addWidget(self.btn_run_video)
        vctrl.addWidget(self.btn_clear_video)
        vctrl.addStretch()
        vl.addLayout(vctrl)

        self.vid_viewer = SplitCompareViewer()
        self.vid_viewer.enable_split(False)
        self.vid_viewer.detection_clicked.connect(self._on_image_detection_clicked)
        vl.addWidget(self.vid_viewer, stretch=1)

        self.vid_hud = HUDOverlay(self.vid_viewer)
        self.vid_hud.setParent(self.vid_viewer)
        self.vid_hud.move(8, 8)
        self.vid_hud.setVisible(False)

        self.video_timeline = VideoTimeline()
        self.video_timeline.frame_changed.connect(self._on_timeline_frame)
        vl.addWidget(self.video_timeline)

        self.main_stack.addWidget(self.ws_video)

        # Live placeholder
        self.ws_live = QWidget()
        ll = QVBoxLayout(self.ws_live)
        ph = QLabel("Live Camera workspace — multi-stream grid ready.")
        ph.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ph.setStyleSheet(f"color:{COLORS['text_muted']}; font-size: 14px; padding:40px;")
        ll.addWidget(ph)
        self.main_stack.addWidget(self.ws_live)

    def _build_docks(self):
        # Configuration (left)
        self.dock_config = QDockWidget("Configuration", self)
        self.dock_config.setObjectName("dock_config")
        self.sidebar = SidebarPanel(self.config)
        self.sidebar.initialize_requested.connect(self._on_initialize_pipeline_config)
        self.dock_config.setWidget(self.sidebar)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.dock_config)

        # Metrics + performance (left, tabbed)
        self.dock_metrics = QDockWidget("Metrics & performance", self)
        self.dock_metrics.setObjectName("dock_metrics")
        met = QWidget()
        ml = QVBoxLayout(met)
        ml.setSpacing(8)
        ml.setContentsMargins(8, 8, 8, 8)
        self.card_total = MetricCard("📦", "Total products", "—", COLORS["accent_start"])
        self.card_missing = MetricCard("⚠️", "Missing", "—", COLORS["danger"])
        self.card_stock = MetricCard("📈", "Overall stock", "—", COLORS["success"])
        for c in (self.card_total, self.card_missing, self.card_stock):
            ml.addWidget(c)
        self.perf_panel = PerformancePanel()
        ml.addWidget(self.perf_panel)
        self.dock_metrics.setWidget(met)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.dock_metrics)
        self.tabifyDockWidget(self.dock_config, self.dock_metrics)
        self.dock_config.raise_()

        # Inventory + report (right)
        self.dock_inventory = QDockWidget("Inventory & report", self)
        self.dock_inventory.setObjectName("dock_inventory")
        inv_split = QSplitter(Qt.Orientation.Vertical)
        self.img_table = StockTable()
        self.img_table.cellClicked.connect(self._on_table_row_clicked)
        self.img_table.itemEntered.connect(self._on_table_hover)
        inv_split.addWidget(self.img_table)
        self.report_panel = ReportPanel()
        inv_split.addWidget(self.report_panel)
        inv_split.setStretchFactor(0, 3)
        inv_split.setStretchFactor(1, 2)
        self.dock_inventory.setWidget(inv_split)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock_inventory)

        # Log (bottom)
        self.dock_log = QDockWidget("Log console", self)
        self.dock_log.setObjectName("dock_log")
        self.log_console = LogConsole()
        self.dock_log.setWidget(self.log_console)
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self.dock_log)

        # Video timeline dock (hidden by default; also embedded in workspace)
        self.dock_timeline = QDockWidget("Timeline", self)
        self.dock_timeline.setObjectName("dock_timeline")
        self.dock_timeline.setVisible(False)

        # Chart for image results (compact — single chart, not many gauges)
        self.img_chart = StaticReportCanvas(width=6, height=2.4, dpi=96)
        self.img_chart.setVisible(False)
        # Attach chart into metrics dock (compact single chart)
        met_widget = self.dock_metrics.widget()
        met_lay = met_widget.layout()
        if met_lay is not None:
            met_lay.addWidget(self.img_chart)

    def _wire_bus(self):
        self.bus.frame_updated.connect(self._on_bus_frame)
        self.bus.detections_updated.connect(self._on_bus_detections)
        self.bus.pipeline_status_changed.connect(self._on_bus_pipeline_state)
        self.bus.error_occurred.connect(self._on_bus_error)

    def _register_shortcuts(self):
        QShortcut(QKeySequence("Ctrl+K"), self, activated=self._open_command_palette)
        QShortcut(QKeySequence("Meta+K"), self, activated=self._open_command_palette)
        QShortcut(QKeySequence("Ctrl+E"), self, activated=self._export_quick)
        QShortcut(QKeySequence("Meta+E"), self, activated=self._export_quick)
        QShortcut(QKeySequence(Qt.Key.Key_Space), self, activated=self._toggle_video_play)
        QShortcut(QKeySequence(Qt.Key.Key_Left), self, activated=lambda: self._nudge_frame(-1))
        QShortcut(QKeySequence(Qt.Key.Key_Right), self, activated=lambda: self._nudge_frame(1))

    # ── Event bus handlers ────────────────────────────────────

    @pyqtSlot(object)
    def _on_bus_frame(self, payload):
        self.current_results = payload
        self.app_state.last_results = payload

    @pyqtSlot(list, list)
    def _on_bus_detections(self, dets, voids):
        self.app_state.detections = list(dets or [])
        self.app_state.void_detections = list(voids or [])

    @pyqtSlot(object)
    def _on_bus_pipeline_state(self, state: PipelineState):
        self.app_state.set_pipeline(state)
        self._update_header_state()

    @pyqtSlot(str)
    def _on_bus_error(self, msg: str):
        self.error_banner.show_error(msg)

    # ── Pipeline state machine ──────────────────────────────

    def _set_pipeline_state(self, state: PipelineState, err: str = ""):
        self.app_state.set_pipeline(state, err)
        self.bus.pipeline_status_changed.emit(state)
        if state == PipelineState.ERROR and err:
            self.bus.error_occurred.emit(err)
        self._update_transport_buttons()
        self._update_header_state()

    def _update_transport_buttons(self):
        st = self.app_state.pipeline_state
        self.act_start.setEnabled(st not in (PipelineState.LOADING, PipelineState.RUNNING))
        self.act_pause.setEnabled(st == PipelineState.RUNNING)
        self.act_stop.setEnabled(st in (PipelineState.RUNNING, PipelineState.PAUSED))

    def _update_header_state(self):
        st = self.app_state.pipeline_state.name
        ws = self.combo_workspace.currentText() if hasattr(self, "combo_workspace") else ""
        self.header.set_state(st, ws)

    def _on_start_clicked(self):
        if not self.pipeline_ready:
            self._on_initialize_pipeline_config(self._gather_config_from_sidebar())
            return
        if self.app_state.pipeline_state == PipelineState.PAUSED:
            self._resume_processing()
            return
        if self.main_stack.currentIndex() == 0:
            self._on_analyze_image()
        elif self.main_stack.currentIndex() == 1:
            self._on_analyze_video()

    def _on_pause_clicked(self):
        if self.worker and self.worker.isRunning():
            self.worker.stop()
            self.worker = None
        self._set_pipeline_state(PipelineState.PAUSED)

    def _on_stop_clicked(self):
        if self.worker and self.worker.isRunning():
            self.worker.stop()
            self.worker = None
        self.progress_bar.setVisible(False)
        self._set_pipeline_state(PipelineState.READY if self.pipeline_ready else PipelineState.IDLE)

    def _retry_last_action(self):
        self.error_banner.setVisible(False)
        self._on_start_clicked()

    def _clear_error_state(self):
        self.app_state.last_error = ""
        self._set_pipeline_state(PipelineState.READY if self.pipeline_ready else PipelineState.IDLE)

    def _gather_config_from_sidebar(self):
        class_text = self.sidebar.input_classes.text()
        class_names = [n.strip() for n in class_text.split(",") if n.strip()]
        return {
            "models": {
                "yolo_product": self.sidebar.input_yolo.text(),
                "cnn_class": self.sidebar.input_cnn.text(),
                "yolo_void": self.sidebar.input_void.text(),
            },
            "class_names": class_names,
            "thresholds": {
                "confidence": self.sidebar.slider_conf.value() / 100.0,
                "void_confidence": self.sidebar.slider_void.value() / 100.0,
            },
            "ui": self.config.get("ui", {}),
        }

    def _auto_init_pipeline(self):
        self._on_initialize_pipeline_config(self._gather_config_from_sidebar())

    def _on_initialize_pipeline_config(self, config):
        self.config = config
        self._set_pipeline_state(PipelineState.LOADING)
        self.sidebar.btn_init.setEnabled(False)
        self.sidebar.set_status("⏳ Initializing…")
        self.log_console.log("Pipeline initialization started", "info")
        QApplication.processEvents()

        try:
            from utils.path_utils import resolve_path

            paths = {
                "YOLO": resolve_path(config["models"]["yolo_product"]),
                "CNN": resolve_path(config["models"]["cnn_class"]),
                "Void": resolve_path(config["models"]["yolo_void"]),
            }
            missing = [f"{k}: {v}" for k, v in paths.items() if not v.exists()]
            if missing:
                msg = "Missing models: " + ", ".join(missing)
                self.sidebar.set_status(msg, is_error=True)
                self.log_console.log(msg, "error")
                self._set_pipeline_state(PipelineState.ERROR, msg)
                self.sidebar.btn_init.setEnabled(True)
                return

            self.pipeline_ready = True
            self.sidebar.set_status("✅ Pipeline ready")
            self.log_console.log("Pipeline initialized", "info")
            self.toasts.show_toast("Pipeline ready", "✅")
            self._set_pipeline_state(PipelineState.READY)
        except Exception as e:
            self.sidebar.set_status(f"❌ {e}", is_error=True)
            self.log_console.log(f"Pipeline error: {e}", "error")
            traceback.print_exc()
            self._set_pipeline_state(PipelineState.ERROR, str(e))
        finally:
            self.sidebar.btn_init.setEnabled(True)

    # ── Media actions ───────────────────────────────────────

    def _on_load_image(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Open Image", "", "Images (*.png *.jpg *.jpeg *.bmp)"
        )
        if not path:
            return
        self.app_state.current_source = SourceType.IMAGE
        self.app_state.source_path = path
        raw = cv2.imread(path)
        self.img_viewer.set_images(raw, None)
        self.img_viewer.enable_split(False)
        self.statusBar().showMessage(os.path.basename(path))
        self.log_console.log(f"Image loaded: {os.path.basename(path)}", "info")

    def _on_analyze_image(self):
        path = self.app_state.source_path
        if not path or not self.pipeline_ready:
            self.statusBar().showMessage("Load an image and ensure pipeline is ready")
            return
        self._start_processing(path, is_rtsp=False)

    def _on_roi_mode(self):
        self.img_viewer.enable_roi_mode(True)
        self.log_console.log("ROI drawing mode", "info")

    def _on_roi_drawn(self, coords):
        self.log_console.log(f"ROI: {coords}", "info")
        name = f"ROI{len(self.app_state.rois) + 1}"
        self.app_state.rois.append(
            ROIRecord(name, coords[0], coords[1], coords[2], coords[3])
        )

    def _on_roi_list_changed(self, rects):
        self.app_state.rois = [
            ROIRecord(f"ROI{i+1}", r[0], r[1], r[2], r[3]) for i, r in enumerate(rects)
        ]

    def _on_clear_rois(self):
        self.img_viewer.clear_roi()
        self.app_state.rois.clear()

    def _on_heatmap_toggle(self, checked):
        self.img_viewer.toggle_heatmap(checked)
        self.app_state.heatmap_enabled = checked
        self.log_console.log(f"Heatmap {'on' if checked else 'off'}", "info")

    def _on_compare_changed(self, idx):
        modes = (CompareMode.SLIDER, CompareMode.SIDE_BY_SIDE, CompareMode.TOGGLE_AB)
        self.img_viewer.set_compare_mode(modes[idx])
        self.app_state.viewer_compare_mode = ("slider", "side", "toggle")[idx]

    def _on_focus_toggle(self, on: bool):
        self.app_state.focus_mode = on
        self.img_viewer.set_focus_mode(on)

    def _on_image_detection_clicked(self, idx: int):
        self.app_state.selected_detection_index = idx
        self.img_table.selectRow(idx)
        self.img_table.scrollToItem(self.img_table.item(idx, 0))
        self.img_viewer.highlight_detection(idx)

    def _on_table_row_clicked(self, row, col):
        self.img_viewer.flash_detection(row)
        self.img_viewer.highlight_detection(row)

    def _on_table_hover(self, item):
        if item is None:
            return
        self.img_viewer.highlight_detection(item.row())

    def _on_load_video(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Open Video", "", "Video (*.mp4 *.avi *.mov *.mkv)"
        )
        if path:
            self.app_state.current_source = SourceType.VIDEO
            self.app_state.source_path = path
            self.log_console.log(f"Video: {os.path.basename(path)}", "info")

    def _on_connect_rtsp(self):
        url = self.input_rtsp.text().strip()
        if url:
            self.app_state.current_source = SourceType.RTSP
            self.app_state.source_path = url
            self.log_console.log("RTSP URL set", "info")

    def _on_analyze_video(self):
        path = self.app_state.source_path
        if not path or not self.pipeline_ready:
            return
        self.video_frames.clear()
        self.current_frame_idx = 0
        self._frame_markers = []
        self.video_timeline.set_frame_count(0)
        is_rtsp = path.startswith("rtsp://")
        self._start_processing(path, is_rtsp=is_rtsp)

    def _on_clear_video(self):
        self.video_frames.clear()
        self.video_timeline.set_frame_count(0)
        self.vid_hud.setVisible(False)

    def _resume_processing(self):
        self._on_analyze_video() if self.main_stack.currentIndex() == 1 else self._on_analyze_image()

    def _start_processing(self, path, is_rtsp=False):
        if self.worker and self.worker.isRunning():
            self.worker.stop()
        self.worker = PipelineWorker(media_path=path, config=self.config, is_rtsp=is_rtsp)
        self.worker.started_processing.connect(self._worker_started)
        self.worker.frame_processed.connect(self._worker_frame)
        self.worker.finished_processing.connect(self._worker_finished)
        self.worker.error_occurred.connect(self._worker_error)
        self._last_frame_time = time.time()
        self._set_pipeline_state(PipelineState.RUNNING)
        self.worker.start()
        self.log_console.log(f"Processing started: {os.path.basename(str(path))}", "info")

    def _worker_started(self):
        self.progress_bar.setVisible(True)
        self.progress_bar.setRange(0, 0)

    @pyqtSlot(dict)
    def _worker_frame(self, results):
        now = time.time()
        dt = now - self._last_frame_time
        self._fps = 1.0 / dt if dt > 0 else 0.0
        self._last_frame_time = now

        device = results.get("device", "CPU")
        lat = float(results.get("inference_time_ms", 0))
        self.app_state.device = device
        self.perf_panel.set_device(device)
        self.perf_panel.push_sample(self._fps, lat)

        self.bus.frame_updated.emit(results)
        dets = results.get("product_detections", [])
        voids = results.get("void_detections", [])
        self.bus.detections_updated.emit(dets, voids)

        path = self.app_state.source_path.lower()
        is_image = self.app_state.current_source == SourceType.IMAGE and path.endswith(
            (".jpg", ".jpeg", ".png", ".bmp")
        )

        if is_image:
            self._display_image_results(results)
        else:
            self._display_video_frame(results)

    def _worker_finished(self):
        self.progress_bar.setVisible(False)
        self._set_pipeline_state(PipelineState.READY)
        self.log_console.log("Processing finished", "info")
        self.toasts.show_toast("Analysis complete", "✅")

    def _worker_error(self, msg: str):
        self.progress_bar.setVisible(False)
        self.log_console.log(f"Error: {msg}", "error")
        self._set_pipeline_state(PipelineState.ERROR, msg)

    def _display_image_results(self, results):
        raw = results.get("raw_image")
        ann = results.get("image")
        self.img_viewer.set_images(raw, ann)
        self.img_viewer.enable_split(True)
        dets = results.get("product_detections", [])
        voids = results.get("void_detections", [])
        self.img_viewer.set_detections(dets, voids)

        lat = results.get("inference_time_ms", 0)
        dev = results.get("device", "CPU")
        self.img_hud.update_stats(fps=self._fps, latency_ms=lat, device=dev)
        self.img_hud.setVisible(True)
        self.img_hud.move(self.img_viewer.width() - self.img_hud.width() - 8, 8)

        summary = results.get("summary", {})
        self.card_total.set_value(summary.get("total_products_detected", 0))
        self.card_missing.set_value(summary.get("estimated_missing_products", 0))
        pct = summary.get("overall_stock_percentage", 0)
        self.card_stock.set_value(f"{pct:.1f}%")

        self.img_chart.plot_summary(summary)
        self.img_chart.setVisible(True)

        sl = summary.get("stock_levels", {})
        if sl:
            self.img_table.load_data(sl)
        self.report_panel.set_results(results)

        self.log_console.log(
            f"Image: {summary.get('total_products_detected', 0)} products · {pct:.1f}% stock",
            "info",
        )

    def _display_video_frame(self, results):
        idx = len(self.video_frames)
        results["frame_number"] = idx + 1
        self.video_frames.append(results)

        summary = results.get("summary", {})
        pct = summary.get("overall_stock_percentage", 0)
        missing = summary.get("estimated_missing_products", 0)
        tag = "missing" if missing > 0 else ("anomaly" if pct < 70 else "")
        self._frame_markers.append(tag)

        self.video_timeline.set_frame_count(len(self.video_frames))
        self.video_timeline.set_markers(self._frame_markers)
        self.video_timeline.set_value(idx)

        ann = results.get("image")
        if ann is not None:
            self.vid_viewer.set_images(None, ann)
        self.vid_viewer.set_detections(
            results.get("product_detections", []), results.get("void_detections", [])
        )

        self.vid_hud.update_stats(
            fps=self._fps,
            latency_ms=results.get("inference_time_ms", 0),
            device=results.get("device", "CPU"),
        )
        self.vid_hud.setVisible(True)

        s = summary
        self.card_total.set_value(s.get("total_products_detected", 0))
        self.card_missing.set_value(s.get("estimated_missing_products", 0))
        self.card_stock.set_value(f"{s.get('overall_stock_percentage', 0):.1f}%")

        sl = s.get("stock_levels", {})
        if sl:
            self.img_table.load_data(sl)
        self.report_panel.set_results(results)

        if self.combo_mode.currentText() == "Trend Analysis":
            pass  # trend chart could be added next to perf panel

    def _on_timeline_frame(self, idx: int):
        self._show_video_frame_at(idx)

    def _show_video_frame_at(self, idx: int):
        if idx < 0 or idx >= len(self.video_frames):
            return
        self.current_frame_idx = idx
        r = self.video_frames[idx]
        ann = r.get("image")
        if ann is not None:
            self.vid_viewer.set_images(None, ann)
        self.vid_viewer.set_detections(
            r.get("product_detections", []), r.get("void_detections", [])
        )
        self.vid_hud.update_stats(
            fps=self._fps,
            latency_ms=r.get("inference_time_ms", 0),
            device=r.get("device", "CPU"),
        )
        s = r.get("summary", {})
        self.card_total.set_value(s.get("total_products_detected", 0))
        self.card_missing.set_value(s.get("estimated_missing_products", 0))
        self.card_stock.set_value(f"{s.get('overall_stock_percentage', 0):.1f}%")
        sl = s.get("stock_levels", {})
        if sl:
            self.img_table.load_data(sl)
        self.report_panel.set_results(r)

    def _nudge_frame(self, delta: int):
        if self.main_stack.currentIndex() != 1 or not self.video_frames:
            return
        self._show_video_frame_at(self.current_frame_idx + delta)

    def _toggle_video_play(self):
        if self.main_stack.currentIndex() != 1:
            return
        if self.app_state.pipeline_state == PipelineState.RUNNING:
            self._on_pause_clicked()
        else:
            self._resume_processing()

    def _on_workspace_changed(self, idx: int):
        self.app_state.current_workspace_index = idx
        self.main_stack.setCurrentIndex(idx)
        self.img_chart.setVisible(idx == 0)
        self._update_header_state()

    def _open_command_palette(self):
        actions = [
            ("Load image", self._on_load_image),
            ("Start / run analysis", self._on_start_clicked),
            ("Open report export (PDF)", lambda: self.report_panel._export_pdf()),
            ("Toggle log dock", lambda: self.dock_log.setVisible(not self.dock_log.isVisible())),
            ("Toggle inventory dock", lambda: self.dock_inventory.setVisible(not self.dock_inventory.isVisible())),
            ("Toggle metrics dock", lambda: self.dock_metrics.setVisible(not self.dock_metrics.isVisible())),
        ]
        dlg = CommandPalette(self, actions)
        dlg.set_actions(actions)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            dlg.run_chosen()

    def _export_quick(self):
        self.report_panel._export_pdf()

    def _try_restore_session(self):
        folder = session_manager.load_last_session_path(self._base_dir)
        if not folder:
            return
        try:
            session_manager.load_session_state(folder, self.app_state)
            self.combo_workspace.setCurrentIndex(self.app_state.current_workspace_index)
            if self.app_state.source_path and os.path.isfile(self.app_state.source_path):
                raw = cv2.imread(self.app_state.source_path)
                self.img_viewer.set_images(raw, None)
            rects = [r.to_list() for r in self.app_state.rois]
            if rects:
                self.img_viewer.set_roi_presets(rects)
            session_manager.restore_window_layout(self, folder)
            self.log_console.log(f"Restored session {folder.name}", "info")
        except Exception as e:
            self.log_console.log(f"Session restore skipped: {e}", "warning")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "img_hud"):
            self.img_hud.move(self.img_viewer.width() - self.img_hud.width() - 8, 8)

    def closeEvent(self, event):
        try:
            session_manager.save_session(
                self._base_dir,
                self.app_state,
                self.config,
                self,
                detections_payload=self.current_results,
            )
        except Exception as e:
            print("Session save:", e)
        if self.worker and self.worker.isRunning():
            self.worker.stop()
        super().closeEvent(event)
