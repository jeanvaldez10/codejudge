const assert = require("assert");
const solution = require("../solution.js");

exports.tests = [
  ["adds positives", () => assert.strictEqual(solution.add(1, 2), 3)],
  ["adds negatives", () => assert.strictEqual(solution.add(-4, 1), -3)],
];
