"use strict";
const test = require("node:test");
const assert = require("node:assert");
const M = require("../src/map3d.js");

const fov = { h: 0.5, v: 0.3 };
const near = (a, b, e = 1e-9) => assert.ok(Math.abs(a - b) < e, `${a} != ${b}`);

test("TAN: las esquinas caen en un plano a los semiángulos pedidos", () => {
  const p = M.surfacePoint(M.TAN, 1, 1, fov);
  near(p[2], 1);
  near(Math.atan2(p[0], p[2]), 0.5);
  near(Math.atan2(p[1], p[2]), 0.3);
});

test("CIL: radio constante y arco lineal en u", () => {
  for (const u of [-1, -0.5, 0.25, 1]) {
    const p = M.surfacePoint(M.CIL, u, 0.4, fov);
    near(Math.hypot(p[0], p[2]), 1);
    near(Math.atan2(p[0], p[2]), u * 0.5);
  }
});

test("desde el arma el plano TAN se ve sin deformar", () => {
  const cam = M.camera(M.GUN_VIEW);
  const q = (u, w) => M.project(cam, M.surfacePoint(M.TAN, u, w, fov));
  near(q(1, -1)[0], q(1, 1)[0]);              // borde derecho vertical
  near(q(-1, 1)[1], q(1, 1)[1]);              // borde inferior horizontal
  near(q(0, 0)[0], 0);
  assert.ok(q(1, 1)[0] > 0 && q(1, 1)[1] > 0, "u a la derecha, w hacia abajo");
});

test("el asistente da los semiángulos de la superficie, en TAN y en CIL", () => {
  const cpr = 2400, k = cpr / (2 * Math.PI), e = 0.96, H = 0.55, V = 0.32;
  for (const model of [M.TAN, M.CIL]) {
    const pts = [[0, 0], [-e, -e], [e, -e], [e, e], [-e, e]].map(([u, w]) => {
      const p = M.surfacePoint(model, u, w, { h: H, v: V });
      return [Math.round(Math.atan2(p[0], p[2]) * k), Math.round(Math.atan2(p[1], Math.hypot(p[0], p[2])) * k)];
    });
    const m = M.fovFromCapture(pts, cpr, cpr, e, model);
    near(m.h, H, 0.01);
    near(m.v, V, 0.01);
  }
  assert.strictEqual(M.fovFromCapture([[0, 0]], cpr, cpr, e, M.TAN), null);
});
