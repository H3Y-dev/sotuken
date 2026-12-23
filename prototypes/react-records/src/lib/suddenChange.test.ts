import { describe, expect, it } from "vitest";
import { isSuddenChange } from "./suddenChange";

describe("前回値との差", () => {
  it("目盛り幅の20%以上を急変とする", () => {
    expect(isSuddenChange(20, 40, [0, 100])).toBe(true);
    expect(isSuddenChange(20, 0, [0, 100])).toBe(true);
    expect(isSuddenChange(20, 39.9, [0, 100])).toBe(false);
  });
  it("目盛り範囲や値がない場合は警告しない", () => {
    expect(isSuddenChange(10, 40, null)).toBe(false);
    expect(isSuddenChange(10, 40, [1, 1])).toBe(false);
    expect(isSuddenChange(null, 40, [0, 100])).toBe(false);
  });
});
