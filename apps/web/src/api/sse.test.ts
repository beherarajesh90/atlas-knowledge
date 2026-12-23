import { describe, expect, it } from "vitest";
import { parseBlock } from "./sse";

describe("parseBlock", () => {
  it("reads an event and its JSON data", () => {
    expect(parseBlock('event: delta\ndata: {"text":"Hi"}')).toEqual({ event: "delta", data: { text: "Hi" } });
  });

  it("joins data split over several lines", () => {
    expect(parseBlock('event: done\ndata: {"a":\ndata: 1}')).toEqual({ event: "done", data: { a: 1 } });
  });

  it("skips keep-alive comments", () => {
    expect(parseBlock(": keep-alive")).toBeNull();
    expect(parseBlock(': keep-alive\nevent: status\ndata: {"state":"generating"}')).toEqual({
      event: "status",
      data: { state: "generating" },
    });
  });

  it("ignores blocks that are incomplete or not JSON", () => {
    expect(parseBlock("event: delta")).toBeNull();
    expect(parseBlock("data: {}")).toBeNull();
    expect(parseBlock("event: delta\ndata: not json")).toBeNull();
  });
});
