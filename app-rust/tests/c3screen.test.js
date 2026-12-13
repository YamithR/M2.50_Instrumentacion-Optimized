// La réplica de la app debe producir, píxel a píxel, lo mismo que el firmware.
// Datos: tests/golden/c3_screen.json (tests/golden/gen_c3_golden.py).
"use strict";
const test = require("node:test");
const assert = require("node:assert");
const crypto = require("node:crypto");
const path = require("node:path");
const C3 = require("../src/c3screen.js");
const golden = require(path.join(__dirname, "../../tests/golden/c3_screen.json"));

const sha = (frame) => crypto.createHash("sha1")
  .update(Buffer.from(frame.px.buffer, frame.px.byteOffset, frame.px.byteLength)).digest("hex");

function parseCal(b) {
  return {
    state: b[1], n: b[2] >> 4, step: b[2] & 0x0f, flags: b[3],
    enc_h: b.readInt16BE(4), enc_v: b.readInt16BE(6),
    u: b.readInt16BE(8) / 10000, w: b.readInt16BE(10) / 10000,
    error: b[12], residual: b[13] / 10,
  };
}

/** Lo mismo que hace el backend Rust con el estado de 35 B del C3. */
function parseStatus(hex) {
  const b = Buffer.from(hex, "hex");
  const bits = b[5];
  return {
    scr: b[3], style: b[4], have_data: !!(bits & 1), link_ok: !!(bits & 2),
    reloading: !!(bits & 4), cal_flags: b[6], cur: b.readUInt16BE(7), mx: b.readUInt16BE(9),
    fire_ms: b.readUInt16BE(11), reload_ms: b.readUInt16BE(13), rpm: b.readUInt16BE(15),
    shots: b.readUInt16BE(17), cal: bits & 8 ? parseCal(b.subarray(19, 34)) : null,
  };
}

for (const sc of golden.scenarios) {
  test(`espejo del C3 físico: ${sc.name}`, () => {
    const screen = new C3.Screen();
    sc.steps.forEach((s, i) => {
      screen.apply(parseStatus(s.status), s.now);
      assert.strictEqual(sha(screen.render(s.now)), s.sha1,
        `paso ${i} (${s.kind}, t=${s.now}, pantalla ${s.scr})`);
    });
  });

  test(`simulador (C3 emulado): ${sc.name}`, () => {
    const emu = new C3.Emulator();
    emu.style = parseStatus(sc.steps[0].status).style;
    const screen = new C3.Screen();
    sc.steps.forEach((s, i) => {
      if (s.kind === "ammo") { emu.onAmmo(s.args[0], s.args[1], s.args[2], s.now); emu.setLink(true); }
      else if (s.kind === "cal") { emu.onCal(parseCal(Buffer.from(s.cal_raw, "hex")), s.now); emu.setLink(true); }
      else if (s.kind === "lost") emu.setLink(false);
      emu.step(s.now);
      assert.strictEqual(emu.scr, s.scr, `paso ${i}: pantalla`);
      screen.apply(emu.state(s.now), s.now);
      assert.strictEqual(sha(screen.render(s.now)), s.sha1, `paso ${i} (${s.kind}, t=${s.now})`);
    });
  });
}
