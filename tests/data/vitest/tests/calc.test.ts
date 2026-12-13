import { describe, expect, it } from "vitest";
import { double, triple } from "../calc";

describe("calc", () => {
  it("doubles", () => {
    expect(double(3)).toBe(6);
  });

  it("triples", () => {
    expect(triple(1)).toBe(3);
  });
});
