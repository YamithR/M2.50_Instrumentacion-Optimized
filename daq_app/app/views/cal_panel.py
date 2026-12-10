# cal_panel.py — Panel de calibración de puntería (columna izquierda).
#   · Estado (badge) y vista previa 2D del cursor (u, w) con los objetivos
#   · Calibrar 5 pts / 3 pts / Centrar · Fijar / Atrás / Cancelar
#   · Modelo Lineal / Tangencial y CPR H / V (cuentas por vuelta)
# Emite cal_command(cmd, arg); la ventana lo enruta al ESP32-S3 (USB) o al
# simulador.

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QComboBox, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QPushButton,
    QSpinBox, QVBoxLayout, QWidget,
)

from .. import calibration as cal
from ..connection.protocol import CalState

_ASPECT = 16 / 9


class AimPreview(QWidget):
    """Monitor 16:9 con los objetivos de calibración y el cursor (u, w)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(220, 124)
        self._st = CalState()
        self._blink = False
        t = QTimer(self)
        t.setInterval(350)
        t.timeout.connect(self._tick)
        t.start()

    def _tick(self):
        self._blink = not self._blink
        if self._st.active:
            self.update()

    def set_state(self, st: CalState):
        self._st = st
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w = self.width() - 8
        h = w / _ASPECT
        if h > self.height() - 8:
            h = self.height() - 8
            w = h * _ASPECT
        r = QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)
        p.setPen(QPen(QColor("#888"), 1, Qt.DashLine))
        p.setBrush(QBrush(QColor("#151515")))
        p.drawRect(r)

        def pt(u, v):
            return QPointF(r.left() + (u + 1) / 2 * r.width(),
                           r.top() + (v + 1) / 2 * r.height())

        st = self._st
        if st.active and st.n in cal.TARGETS:
            for i, (tu, tw) in enumerate(cal.TARGETS[st.n]):
                c = pt(tu * cal.EDGE_FRAC, tw * cal.EDGE_FRAC)
                if i < st.step:
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor("#1D9E75"))
                    p.drawEllipse(c, 4, 4)
                elif i == st.step:
                    p.setBrush(Qt.NoBrush)
                    p.setPen(QPen(QColor("#EF9F27") if self._blink
                                  else QColor("#7a5310"), 2))
                    p.drawEllipse(c, 9, 9)
                else:
                    p.setBrush(Qt.NoBrush)
                    p.setPen(QPen(QColor("#666"), 1))
                    p.drawEllipse(c, 5, 5)
        if st.calibrated or st.active:
            c = pt(max(-1.0, min(1.0, st.u)), max(-1.0, min(1.0, st.w)))
            p.setPen(QPen(QColor("#4da3ff"), 1))
            p.drawLine(QPointF(c.x(), r.top()), QPointF(c.x(), r.bottom()))
            p.drawLine(QPointF(r.left(), c.y()), QPointF(r.right(), c.y()))
            p.setPen(QPen(QColor("#4da3ff"), 2))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(c, 6, 6)
        else:
            p.setPen(QColor("#aaa"))
            p.drawText(r, Qt.AlignCenter,
                       "Sin calibrar: mapeo fijo ±1000/±500")
        p.end()


class CalPanel(QGroupBox):
    cal_command = Signal(int, int)        # (cmd, arg) del protocolo 0x05–0x06
    cpr_requested = Signal(str, int)      # ("h"|"v", cuentas por vuelta)

    def __init__(self, parent=None):
        super().__init__("CALIBRACIÓN DE PUNTERÍA", parent)
        lay = QVBoxLayout(self)

        self._badge = QLabel()
        self._badge.setTextFormat(Qt.RichText)
        lay.addWidget(self._badge)

        self.preview = AimPreview()
        lay.addWidget(self.preview)

        self._info = QLabel("enc H/V: —   residuo: —")
        self._info.setStyleSheet("color:#888;font-size:11px;")
        lay.addWidget(self._info)

        grid = QGridLayout()
        self._btns = {}
        for i, (key, text, act) in enumerate((
                ("p5", "Calibrar 5 pts", cal.ACT_START_5),
                ("p3", "Calibrar 3 pts", cal.ACT_START_3),
                ("ce", "Centrar (1 pt)", cal.ACT_START_CENTER),
                ("fx", "Fijar punto", cal.ACT_CONFIRM),
                ("bk", "◀ Atrás", cal.ACT_BACK),
                ("cx", "✕ Cancelar", cal.ACT_CANCEL))):
            b = QPushButton(text)
            b.clicked.connect(lambda _=False, a=act: self._action(a))
            grid.addWidget(b, i // 3, i % 3)
            self._btns[key] = b
        lay.addLayout(grid)

        row = QHBoxLayout()
        row.addWidget(QLabel("Modelo:"))
        self._model = QComboBox()
        self._model.addItems(["Lineal", "Tangencial"])
        self._model.setCurrentIndex(1)
        self._model.activated.connect(
            lambda i: self.cal_command.emit(cal.CMD_CAL_MODEL, i))
        row.addWidget(self._model)
        lay.addLayout(row)

        row = QHBoxLayout()
        self._cpr_h = QSpinBox(minimum=8, maximum=65535, value=2400)
        self._cpr_v = QSpinBox(minimum=8, maximum=65535, value=2400)
        btn_cpr = QPushButton("Aplicar CPR")
        btn_cpr.clicked.connect(self._apply_cpr)
        row.addWidget(QLabel("CPR H"))
        row.addWidget(self._cpr_h)
        row.addWidget(QLabel("V"))
        row.addWidget(self._cpr_v)
        row.addWidget(btn_cpr)
        lay.addLayout(row)

        self._cpr_dirty = False
        self._cpr_h.valueChanged.connect(self._mark_dirty)
        self._cpr_v.valueChanged.connect(self._mark_dirty)
        self.set_state(CalState())

    # ── Acciones ────────────────────────────────────────────────────────
    def _action(self, act: int):
        self.cal_command.emit(cal.CMD_CAL_ACTION, act)

    def _mark_dirty(self, _v=None):
        self._cpr_dirty = True

    def _apply_cpr(self):
        self.cpr_requested.emit("h", self._cpr_h.value())
        self.cpr_requested.emit("v", self._cpr_v.value())
        self._cpr_dirty = False

    # ── Estado ──────────────────────────────────────────────────────────
    def set_state(self, st: CalState):
        self.preview.set_state(st)
        model = "TAN" if st.model_tan else "LIN"
        if st.active:
            txt = (f"Calibrando · paso {st.step + 1}/{st.n} · "
                   f"<b>{st.target_name}</b> · "
                   + ("<span style='color:#1D9E75'>estable ✓</span>"
                      if st.stable else
                      "<span style='color:#EF9F27'>moviendo…</span>"))
            bg = "#0b3d4a"
        elif st.state == cal.ST_ERR:
            txt = f"Error: {cal.ERR_TEXT[st.error].capitalize()}"
            bg = "#5a1d1d"
        elif st.state == cal.ST_OK:
            txt = f"Calibración aceptada · {model}"
            bg = "#1e4d16"
        elif st.calibrated:
            txt = f"Calibrado · {model}"
            bg = "#1e4d16"
        else:
            txt = f"Sin calibrar · modelo {model}"
            bg = "#5a4410"
        self._badge.setText(
            f"<div style='background:{bg};color:#eee;padding:4px 8px;"
            f"border-radius:4px'>{txt}</div>")
        self._info.setText(
            f"enc H/V: {st.enc_h:+d} / {st.enc_v:+d}   u,w: {st.u:+.2f} "
            f"{st.w:+.2f}   residuo: {st.residual:.2f} %")
        for k in ("fx", "bk", "cx"):
            self._btns[k].setEnabled(st.active)
        self._btns["fx"].setEnabled(st.active and st.stable)
        if self._model.currentIndex() != int(st.model_tan):
            self._model.setCurrentIndex(int(st.model_tan))
        if not self._cpr_dirty:
            for spin, v in ((self._cpr_h, st.cpr_h), (self._cpr_v, st.cpr_v)):
                if v and spin.value() != v:
                    spin.blockSignals(True)
                    spin.setValue(v)
                    spin.blockSignals(False)
