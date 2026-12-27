import { describe, expect, it } from "vitest";
import { describeStep } from "./trace";

const step = (tool: string, detail = "", found: number | null = null, n: number | null = null) => ({
  tool,
  detail,
  found,
  n,
});

describe("describeStep", () => {
  it("says what was searched and what came of it", () => {
    expect(describeStep(step("search", "Heron team", 2))).toBe("Searched for “Heron team”, 2 new passages");
    expect(describeStep(step("search", "Heron team", 0))).toBe("Searched for “Heron team”, nothing new");
  });
  it("points at a source when the step was about one", () => {
    expect(describeStep(step("read_more", "Heron charter", 1, 3))).toBe("Read on around source 3, 1 new passage");
    expect(describeStep(step("read_more", "Heron charter", 1))).toBe("Read on around “Heron charter”, 1 new passage");
  });
  it("says when research stopped short or failed", () => {
    expect(describeStep(step("limit", "time"))).toMatch(/time limit/);
    expect(describeStep(step("failed"))).toMatch(/one search/);
  });
});
