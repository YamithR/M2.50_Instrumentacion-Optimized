"use strict";
const test = require("node:test");
const assert = require("node:assert");
const { apply, resolve, clamp, overlaps, COLS, FOLDED_H } = require("../src/layout.js");

const noOverlap = (items) => {
  const list = Object.values(items).map((i) => ({ ...i, h: i.folded ? FOLDED_H : i.h }));
  list.forEach((a, i) => list.slice(i + 1).forEach((b) => assert.ok(!overlaps(a, b), JSON.stringify([a, b]))));
};

test("el panel movido no se mueve; los que pisa bajan", () => {
  const out = resolve({ a: { x: 0, y: 0, w: 8, h: 10 }, b: { x: 0, y: 10, w: 8, h: 10 }, c: { x: 8, y: 0, w: 8, h: 10 } }, "b");
  noOverlap(out);
  const moved = resolve({ ...out, b: { x: 4, y: 2, w: 8, h: 10 } }, "b");
  assert.deepStrictEqual([moved.b.x, moved.b.y], [4, 2]);
  noOverlap(moved);
});

test("los huecos se respetan (colocación libre)", () => {
  const out = resolve({ a: { x: 0, y: 0, w: 4, h: 10 }, b: { x: 12, y: 30, w: 4, h: 10 } });
  assert.strictEqual(out.b.y, 30);
});

test("un panel plegado solo ocupa la cabecera", () => {
  const out = resolve({ a: { x: 0, y: 0, w: 8, h: 40, folded: true }, b: { x: 0, y: FOLDED_H, w: 8, h: 10 } });
  assert.strictEqual(out.b.y, FOLDED_H);
});

test("los límites de tamaño y columnas se aplican", () => {
  const c = clamp({ x: 30, y: -4, w: 1, h: 2 }, { w: 5, h: 10 });
  assert.deepStrictEqual([c.x, c.y, c.w, c.h], [COLS - 5, 0, 5, 10]);
});

test("mover no cambia el tamano; cada asa cambia solo su eje", () => {
  const o = { x: 2, y: 3, w: 8, h: 20 };
  assert.deepStrictEqual(apply(o, "move", 4, 5), { x: 6, y: 8, w: 8, h: 20 });
  assert.deepStrictEqual(apply(o, "e", 4, 5), { ...o, w: 12 });
  assert.deepStrictEqual(apply(o, "s", 4, 5), { ...o, h: 25 });
  assert.deepStrictEqual(apply(o, "se", 4, 5), { ...o, w: 12, h: 25 });
  assert.strictEqual(apply(o, "e", 100, 0).w, COLS - o.x);
});
