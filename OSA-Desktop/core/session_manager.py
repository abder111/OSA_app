"""Persist and restore sessions (layout, ROI, config snapshot, detections)."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from PyQt6.QtCore import QByteArray, QSettings
from PyQt6.QtWidgets import QMainWindow

from core.app_state import AppState, ROIRecord, SourceType


def sessions_root(base: Path) -> Path:
    p = base / "sessions"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _serialize_state(state: AppState) -> Dict[str, Any]:
    return {
        "source_type": state.current_source.name,
        "source_path": state.source_path,
        "rois": [{"name": r.name, "box": [r.x1, r.y1, r.x2, r.y2]} for r in state.rois],
        "active_roi_preset": state.active_roi_preset,
        "workspace_index": state.current_workspace_index,
        "viewer_compare_mode": state.viewer_compare_mode,
        "heatmap_enabled": state.heatmap_enabled,
        "focus_mode": state.focus_mode,
    }


def _deserialize_state(data: Dict[str, Any], state: AppState) -> None:
    try:
        state.current_source = SourceType[data.get("source_type", "NONE")]
    except KeyError:
        state.current_source = SourceType.NONE
    state.source_path = data.get("source_path", "") or ""
    state.rois = [
        ROIRecord(
            name=r.get("name", f"ROI{i}"),
            x1=int(r["box"][0]),
            y1=int(r["box"][1]),
            x2=int(r["box"][2]),
            y2=int(r["box"][3]),
        )
        for i, r in enumerate(data.get("rois", []))
    ]
    state.active_roi_preset = data.get("active_roi_preset", "")
    state.current_workspace_index = int(data.get("workspace_index", 0))
    state.viewer_compare_mode = data.get("viewer_compare_mode", "slider")
    state.heatmap_enabled = bool(data.get("heatmap_enabled", False))
    state.focus_mode = bool(data.get("focus_mode", False))


def save_session(
    base_dir: Path,
    state: AppState,
    config: dict,
    main_window: QMainWindow,
    detections_payload: Optional[dict] = None,
) -> Path:
    """Write session folder with state.json, config.yaml copy, layout.dat, optional results.json."""
    root = sessions_root(base_dir)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    folder = root / f"session_{stamp}"
    folder.mkdir(parents=True, exist_ok=True)

    payload = {
        "saved_at": datetime.now().isoformat(),
        "state": _serialize_state(state),
    }
    (folder / "state.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")

    try:
        import yaml

        (folder / "config_snapshot.yaml").write_text(
            yaml.safe_dump(config, sort_keys=False), encoding="utf-8"
        )
    except Exception:
        (folder / "config_snapshot.yaml").write_text("{}", encoding="utf-8")

    if detections_payload is not None:
        (folder / "detections.json").write_text(
            json.dumps(detections_payload, default=str, indent=2), encoding="utf-8"
        )

    geom = main_window.saveState()
    with open(folder / "layout.dat", "wb") as f:
        f.write(bytes(geom))

    # Pointer to last session for auto-load
    (root / "last_session.txt").write_text(str(folder), encoding="utf-8")
    return folder


def load_last_session_path(base_dir: Path) -> Optional[Path]:
    root = base_dir / "sessions"
    last = root / "last_session.txt"
    if not last.exists():
        return None
    p = Path(last.read_text(encoding="utf-8").strip())
    return p if p.is_dir() else None


def load_session_state(folder: Path, state: AppState) -> None:
    path = folder / "state.json"
    if not path.exists():
        return
    data = json.loads(path.read_text(encoding="utf-8"))
    _deserialize_state(data.get("state", {}), state)


def restore_window_layout(main_window: QMainWindow, folder: Path) -> bool:
    layout_file = folder / "layout.dat"
    if not layout_file.exists():
        return False
    data = layout_file.read_bytes()
    return main_window.restoreState(QByteArray(data))


def settings_for_app(base_dir: Path) -> QSettings:
    return QSettings(str(base_dir / "osa_desktop.ini"), QSettings.Format.IniFormat)
