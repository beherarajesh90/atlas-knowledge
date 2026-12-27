import { describe, expect, it } from "vitest";
import { findPassage, type Span } from "./match";

/** The marked words, joined with "|" where they are apart. */
const marked = (items: string[], spans: Span[] | null) => spans?.map((s) => items[s.item]!.slice(s.start, s.end)).join("|") ?? null;

const PAGE = [
  "Staff handbook",
  "4. Annual leave",
  "Full-time staff get 25 days of paid leave each calendar year.",
  "Up to 5 days carry over into the next year.",
  "5. Sick leave",
  "Tell your manager before 10:00 on the first day.",
];

describe("findPassage", () => {
  it("finds a passage whose lines were joined differently", () => {
    const passage = "Full-time staff get 25 days of paid\nleave each calendar year. Up to 5 days carry over into the next year.";
    expect(marked(PAGE, findPassage(PAGE, passage))).toBe(`${PAGE[2]}|${PAGE[3]}`);
  });

  it("marks only the part of a line that the passage holds", () => {
    const items = ["Some words before. The office closes at six in the evening. Some words after."];
    expect(marked(items, findPassage(items, "The office closes at six in the evening."))).toBe("The office closes at six in the evening.");
  });

  it("treats a ligature as its letters and ignores soft hyphens", () => {
    const items = ["The ﬁnance ofﬁce ﬁles the conﬁr\u00admation each Friday."];
    expect(marked(items, findPassage(items, "The finance office files the confirmation each Friday."))).toBe(items[0]);
  });

  it("finds a passage split around a running header", () => {
    const items = ["Full-time staff get 25 days of paid leave", "Contoso confidential, page 3", "each calendar year, pro rata for part time."];
    const passage = "Full-time staff get 25 days of paid leave\neach calendar year, pro rata for part time.";
    expect(marked(items, findPassage(items, passage))).toBe(`${items[0]}|${items[2]}`);
  });

  it("uses the surrounding words to pick between two copies of a sentence", () => {
    const items = ["Keys rotate every ninety days.", "Database access needs a ticket.", "Keys rotate every ninety days.", "Laptop disks must be encrypted."];
    const passage = "Keys rotate every ninety days.\nLaptop disks must be encrypted.";
    expect(findPassage(items, passage)?.map((s) => s.item)).toEqual([2, 3]);
  });

  it("marks a table block whose heading came from an earlier page", () => {
    const items = ["North 2024 1,200 14% 88", "South 2024 1,310 9% 91", "East 2024 990 11% 79", "West 2024 1,020 12% 85"];
    const passage = ["Regional results", ...items].join("\n");
    expect(findPassage(items, passage)?.map((s) => s.item)).toEqual([0, 1, 2, 3]);
  });

  it("marks nothing when a table's rows are only found in scattered pieces", () => {
    const items = ["North region 2024 units 1,200 growth 14%", "Other text in between these rows, quite long.", "South region 2024 units 1,310 growth 9%"];
    const passage = "Results\nNorth region 2024 units 1,200 growth 14%\nSouth region 2024 units 1,310 growth 9%";
    expect(findPassage(items, passage)).toBeNull();
  });

  it("marks nothing when under half of the passage is there", () => {
    const passage = `${PAGE[5]} ${"And a great deal more that this page has never said anywhere at all. ".repeat(2)}`;
    expect(findPassage(PAGE, passage)).toBeNull();
  });

  it("needs a short passage in full", () => {
    expect(marked(PAGE, findPassage(PAGE, "5. Sick leave"))).toBe("5. Sick leave");
    expect(findPassage(PAGE, "5. Sick pay")).toBeNull();
    expect(findPassage(PAGE, "  ")).toBeNull();
  });
});

describe("findPassage limits", () => {
  it("does not mark a short passage that could be in two places, or is only a few characters", () => {
    expect(findPassage(["Page 14 of 20"], "4")).toBeNull();
    expect(findPassage(["Total: approved", "Total: approved"], "Total: approved")).toBeNull();
  });

  it("gives up on a page too dense to search without freezing the tab", () => {
    const dense = ["The office closes at six in the evening.", "x".repeat(70_000)];
    expect(findPassage(dense, "The office closes at six in the evening.")).toBeNull();
  });
});
