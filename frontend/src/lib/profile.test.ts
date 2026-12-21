import { expect, it } from "vitest";
import { bestBelief } from "./profile";

it("names the strongest belief, and says so when there is none to name", () => {
  expect(bestBelief({ mcq: { mean: 0.4 }, short: { mean: 0.7 } })).toBe(
    bestBelief({ short: { mean: 0.7 } }),
  );
  expect(bestBelief({})).toBe("too early to say");
  expect(bestBelief({ short: { mean: null } })).toBe("too early to say");
});
