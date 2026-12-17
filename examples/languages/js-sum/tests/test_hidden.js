const assert = require("assert");
const solution = require("../solution.js");

exports.tests = [
  ["rejects NaN", () => assert.throws(() => solution.add(NaN, 1), TypeError)],
  ["rejects infinity", () => assert.throws(() => solution.add(1, Infinity), TypeError)],
];
