import { describe, expect, it } from "vitest";
import { withoutRepeats } from "./passages";

const passage = (id: string, text: string, section: string | null = "Leave", page: number | null = null) => ({
  chunk_id: id,
  section,
  page,
  text,
});

const first = "Staff record their hours each Friday. A manager signs them off on Monday.";
const second = "A manager signs them off on Monday. Late hours are paid the month after.";

describe("withoutRepeats", () => {
  it("takes the repeated words off the start of the later passage", () => {
    const out = withoutRepeats([passage("a", first), passage("b", second)], null);
    expect(out.map((p) => p.text)).toEqual([first, "Late hours are paid the month after."]);
  });

  it("keeps the cited passage whole and trims the one before it", () => {
    const out = withoutRepeats([passage("a", first), passage("b", second)], "b");
    expect(out.map((p) => p.text)).toEqual(["Staff record their hours each Friday.", second]);
  });

  it("leaves passages under different headings or pages alone", () => {
    expect(withoutRepeats([passage("a", first), passage("b", second, "Pay")], null)[1]!.text).toBe(second);
    expect(withoutRepeats([passage("a", first, null, 1), passage("b", second, null, 2)], null)[1]!.text).toBe(second);
  });

  it("does not treat a shared word or number as a repeat", () => {
    const out = withoutRepeats([passage("a", "The limit is 12"), passage("b", "12 days are allowed")], null);
    expect(out[1]!.text).toBe("12 days are allowed");
  });

  it("works through a run of passages", () => {
    const third = "Late hours are paid the month after. Ask payroll about anything older.";
    const out = withoutRepeats([passage("a", first), passage("b", second), passage("c", third)], "b");
    expect(out.map((p) => p.text)).toEqual([
      "Staff record their hours each Friday.",
      second,
      "Ask payroll about anything older.",
    ]);
  });
});
