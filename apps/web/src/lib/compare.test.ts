import { describe, expect, it } from "vitest";
import { verdict } from "./compare";

describe("verdict", () => {
  it("calls a higher pass rate better and a lower one worse", () => {
    expect(verdict(0.88, 1, "higher").text).toBe("better");
    expect(verdict(1, 0.88, "higher").text).toBe("worse");
  });

  it("reads lower as better for errors and timings", () => {
    expect(verdict(3, 0, "lower").text).toBe("better");
    expect(verdict(0, 2, "lower").text).toBe("worse");
  });

  it("treats equal values and missing values as the same", () => {
    expect(verdict(0.5, 0.5, "higher").text).toBe("same");
    expect(verdict(undefined, 1, "higher").text).toBe("same");
    expect(verdict(1, null, "lower").text).toBe("same");
  });

  it("ignores small timing differences but not large ones", () => {
    expect(verdict(1000, 1100, "lower", 0.15).text).toBe("about the same");
    expect(verdict(1000, 1500, "lower", 0.15).text).toBe("worse");
    expect(verdict(1000, 600, "lower", 0.15).text).toBe("better");
  });

  it("never excuses a leak, which has no tolerance", () => {
    expect(verdict(0, 1, "lower").text).toBe("worse");
  });
});
