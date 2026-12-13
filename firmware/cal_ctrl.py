# cal_ctrl.py — Orquestación de la calibración en el ESP32-S3.
# Une el motor puro (calibration.py) con el hardware: persistencia en flash,
# estabilidad del arma, comandos USB (0xBB 0x05–0x0A) y ESPNow (0xCB),
# mapeo HID y los paquetes de estado hacia el host (0xAC) y el C3 (0xCA).
#
# Flujo típico desde la pantallita C3:
#   C3 0xCB START_5 → S3 entra en CAPTURE (LED cian, válvula y clic HID
#   bloqueados, cursor HID fijo en el objetivo) → el operador alinea la mira
#   → C3 0xCB CONFIRM (solo con el arma quieta) → … → OK: se guarda
#   calibration.json y el cursor pasa a seguir el modelo calibrado.

import time
import config
import calibration as cal

_model = None
_sess = None
_stab = None
_last_tick = 0
_state_key = None          # (state, step, error) para detectar cambios
_state_t = 0               # ticks_ms del último cambio de estado
_notify_t = 0              # ticks_ms del último cambio a comunicar (incluye PROBAR)
_mon_prev = False
_monitor_until = 0
_c3_style = 0              # estilo de munición del C3 (fijado por la app)
_last_c3 = 0
_last_host = 0
_cpr_hi = {config.CMD_CAL_CPR_H_HI: 0, config.CMD_CAL_CPR_V_HI: 0}
_prev_s3 = False


def _load_c3_style():
    try:
        with open(config.C3_STYLE_FILE) as f:
            return int(f.read().strip()) % 3
    except (OSError, ValueError):
        return 0


def _save_c3_style():
    try:
        with open(config.C3_STYLE_FILE, "w") as f:
            f.write(str(_c3_style))
    except OSError as e:
        print("[cal] No se pudo guardar el estilo:", e)


def init():
    global _model, _sess, _stab, _last_tick, _state_t, _c3_style, _notify_t
    _c3_style = _load_c3_style()          # el S3 es la fuente de verdad del estilo
    _model = cal.CalibrationModel(config.ENC_H_CPR, config.ENC_V_CPR,
                                  config.CAL_DEFAULT_MODEL,
                                  config.CAL_EDGE_FRAC)
    if cal.load(_model, config.CAL_FILE):
        print("[cal] calibration.json cargado (%s, %d pts, calibrado=%s)" % (
            cal.MODEL_NAMES[_model.model], _model.npoints, _model.calibrated))
    else:
        print("[cal] Sin calibración guardada: mapeo HID legado.")
    _sess = cal.CalSession(_model)
    _stab = cal.Stability()
    _last_tick = _state_t = _notify_t = time.ticks_ms()


def _save():
    try:
        cal.save(_model, config.CAL_FILE)
    except OSError as e:
        print("[cal] No se pudo guardar:", e)


def active():
    return _sess is not None and _sess.active


def _monitor(now):
    return time.ticks_diff(_monitor_until, now) > 0


# ── Comandos (USB y ESPNow comparten códigos) ───────────────────────────
def handle(cmd, arg, enc_h, enc_v):
    """Procesa un comando de calibración. Retorna True si era uno."""
    global _monitor_until, _c3_style
    if cmd == config.CMD_CAL_ACTION:
        if arg == cal.ACT_MONITOR_ON:
            _monitor_until = time.ticks_add(time.ticks_ms(),
                                            config.CAL_MONITOR_MS)
        elif arg == cal.ACT_MONITOR_OFF:
            _monitor_until = time.ticks_ms()
        else:
            _sess.action(arg, enc_h, enc_v, _stab.stable)
            if _sess.state == cal.ST_OK:
                _save()
        return True
    if cmd == config.CMD_CAL_MODEL:
        _model.set_model(arg)
        _save()
        return True
    if cmd == config.CMD_C3_STYLE:
        new = arg % 3
        if new != _c3_style:
            _c3_style = new
            _save_c3_style()
        return True
    if cmd in _cpr_hi:
        _cpr_hi[cmd] = arg
        return True
    if cmd == config.CMD_CAL_CPR_H_LO:
        cpr = (_cpr_hi[config.CMD_CAL_CPR_H_HI] << 8) | arg
        if cpr > 0:
            _model.set_cpr(cpr_h=cpr)
            _save()
        return True
    if cmd == config.CMD_CAL_CPR_V_LO:
        cpr = (_cpr_hi[config.CMD_CAL_CPR_V_HI] << 8) | arg
        if cpr > 0:
            _model.set_cpr(cpr_v=cpr)
            _save()
        return True
    return False


# ── Tick 50 Hz ─────────────────────────────────────────────────────────
def tick(enc_h, enc_v, s3, now):
    """Estabilidad, confirmación opcional por S3 y fin del resultado."""
    global _last_tick, _state_key, _state_t, _prev_s3, _notify_t, _mon_prev
    _stab.update(enc_h, enc_v, time.ticks_diff(now, _last_tick))
    _last_tick = now

    if (config.CAL_ALLOW_S3_CONFIRM and _sess.active
            and s3 and not _prev_s3):
        handle(config.CMD_CAL_ACTION, cal.ACT_CONFIRM, enc_h, enc_v)
    _prev_s3 = s3

    mon = _monitor(now)
    if mon != _mon_prev:
        _mon_prev = mon
        _notify_t = now
    key = (_sess.state, _sess.step, _sess.error)
    if key != _state_key:
        _state_key = key
        _state_t = _notify_t = now
    elif (_sess.state in (cal.ST_OK, cal.ST_ERR)
          and time.ticks_diff(now, _state_t) > config.CAL_RESULT_HOLD_MS):
        _sess.cancel()                       # vuelve a IDLE


def hid_xy(enc_h, enc_v):
    """Mapper para hid_mouse: objetivo durante la captura, modelo
    calibrado después, None sin calibración (mapeo legado)."""
    uw = _sess.cursor_norm(enc_h, enc_v)
    if uw is None:
        return None
    return cal.norm_to_hid(uw[0], uw[1])


# ── Flags y paquetes ───────────────────────────────────────────────────
def frame_flags():
    """Bits 5–7 del frame 0xAA: cal_active, modelo TAN, calibrado.
    CIL no cabe aquí: el modelo completo viaja en 0xAC (F_CIL)."""
    return ((0x20 if _sess.active else 0)
            | (0x40 if _model.model == cal.MODEL_TANGENTIAL else 0)
            | (0x80 if _model.calibrated else 0))


def espnow_flags():
    """Bits 1–6 del paquete de munición al C3: activa, calibrado, TAN, CIL
    y estilo de munición (bits 5–6)."""
    return ((0x02 if _sess.active else 0)
            | (0x04 if _model.calibrated else 0)
            | (0x08 if _model.model == cal.MODEL_TANGENTIAL else 0)
            | (0x10 if _model.model == cal.MODEL_CYLINDRICAL else 0)
            | cal.style_flags(_c3_style))


def c3_packet(enc_h, enc_v, now):
    """Paquete 0xCA para el C3 a 10 Hz mientras haya algo que mostrar
    (captura, resultado reciente o PROBAR) e inmediato si cambia algo. Tras
    un cambio (incluido el fin de PROBAR) se insiste 500 ms."""
    global _last_c3
    busy = (_sess.state != cal.ST_IDLE or _monitor(now)
            or time.ticks_diff(now, _notify_t) < 500)
    if not busy:
        return None
    if (time.ticks_diff(now, _last_c3) < config.CAL_STATE_PERIOD_MS
            and _notify_t != now):
        return None
    _last_c3 = now
    return cal.pack_c3_state(_sess, enc_h, enc_v, _stab.stable, _monitor(now))


def host_packet(enc_h, enc_v, now):
    """Frame 0xAC para daq_app a 10 Hz (siempre, en modo USB)."""
    global _last_host
    if (time.ticks_diff(now, _last_host) < config.CAL_STATE_PERIOD_MS
            and _notify_t != now):
        return None
    _last_host = now
    return cal.pack_host_state(_sess, enc_h, enc_v, _stab.stable,
                               _monitor(now))
