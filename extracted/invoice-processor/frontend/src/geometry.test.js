import test from "node:test";
import assert from "node:assert/strict";
import * as g from "./geometry.js";

const W = (text, x, y, w = 40, h = 20) => ({ text, bbox: [x, y, w, h] });

test("rectFromPoints normalises drag direction", () => {
  assert.deepEqual(g.rectFromPoints({ x: 50, y: 60 }, { x: 10, y: 20 }), [10, 20, 40, 40]);
});
test("pointInPolygon (triangle)", () => {
  const tri = [{ x: 0, y: 0 }, { x: 100, y: 0 }, { x: 0, y: 100 }];
  assert.equal(g.pointInPolygon({ x: 20, y: 20 }, tri), true);
  assert.equal(g.pointInPolygon({ x: 80, y: 80 }, tri), false);
});
test("lasso selects words by centre", () => {
  const words = [W("a", 0, 0), W("b", 100, 0), W("c", 300, 300)];
  const poly = [{ x: -10, y: -10 }, { x: 170, y: -10 }, { x: 170, y: 40 }, { x: -10, y: 40 }];
  assert.deepEqual(g.wordsInPolygon(words, poly).map((w) => w.text), ["a", "b"]);
  assert.deepEqual(g.wordsInPolygon(words, poly.slice(0, 2)), []); // <3 points
});
test("unionBox + textFromWords reading order", () => {
  const words = [W("World", 60, 0), W("Hello", 0, 2), W("Line2", 0, 40)];
  assert.equal(g.textFromWords(words), "Hello World, Line2");
  assert.deepEqual(g.unionBox(words.map((w) => w.bbox)), [0, 0, 100, 60]);
  assert.equal(g.unionBox([]), null);
});
test("resizeBox respects min size and handles", () => {
  assert.deepEqual(g.resizeBox([10, 10, 100, 50], "se", { x: 200, y: 100 }), [10, 10, 190, 90]);
  assert.deepEqual(g.resizeBox([10, 10, 100, 50], "nw", { x: 500, y: 500 }), [106, 56, 4, 4]);
});
test("hitHandle finds corners", () => {
  assert.equal(g.hitHandle([0, 0, 100, 100], { x: 99, y: 101 }, 5), "se");
  assert.equal(g.hitHandle([0, 0, 100, 100], { x: 50, y: 50 }, 5), null);
});

test("column dividers: hit and clamped move", () => {
  const edges = [100, 300, 500, 700], box = [100, 50, 600, 400];
  assert.equal(g.hitDivider(edges, box, { x: 303, y: 200 }, 6), 1);
  assert.equal(g.hitDivider(edges, box, { x: 100, y: 200 }, 6), -1);   // outer edge is not draggable
  assert.equal(g.hitDivider(edges, box, { x: 300, y: 900 }, 6), -1);   // outside table vertically
  assert.deepEqual(g.moveDivider(edges, 1, 900), [100, 492, 500, 700]); // can't cross the next divider
  assert.deepEqual(g.moveDivider(edges, 2, 50), [100, 300, 308, 700]);
});
