import assert from "assert";
import { add } from "../solution";

export const tests = [
  ["adds positives", () => assert.strictEqual(add(1, 2), 3)],
];
