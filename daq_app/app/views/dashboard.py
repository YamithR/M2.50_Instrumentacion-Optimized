# dashboard.py — Vista principal de datos en vivo:
# columna izquierda (sensores + válvula + balas) y derecha (gráficas).

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from ..connection.protocol import CalState, Frame
from .ammo_panel import AmmoPanel
from .cal_panel import CalPanel
from .charts_view import ChartsView
from .sensors_panel import SensorsPanel


class Dashboard(QWidget):
    pulse_requested = Signal(int)     # duración en ms del pulso manual
    cal_command = Signal(int, int)    # (cmd, arg) de calibración
    cpr_requested = Signal(str, int)  # ("h"|"v", CPR)

    def __init__(self, parent=None):
        super().__init__(parent)
        root = QHBoxLayout(self)

        left = QVBoxLayout()
        self.sensors = SensorsPanel()
        self.ammo = AmmoPanel()
        self.ammo.pulse_requested.connect(self.pulse_requested)
        self.cal = CalPanel()
        self.cal.cal_command.connect(self.cal_command)
        self.cal.cpr_requested.connect(self.cpr_requested)
        left.addWidget(self.sensors)
        left.addWidget(self.ammo)
        left.addWidget(self.cal)
        left.addStretch()

        self.charts = ChartsView()

        root.addLayout(left, stretch=1)
        root.addWidget(self.charts, stretch=3)

    def update_frame(self, f: Frame):
        self.sensors.update_frame(f)
        self.ammo.update_frame(f)
        self.charts.update_frame(f)

    def update_cal(self, st: CalState):
        self.cal.set_state(st)
        self.charts.set_cpr(st.cpr_h, st.cpr_v)

    def clear(self):
        self.charts.clear()
