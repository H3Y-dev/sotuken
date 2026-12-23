import { describe, expect, it } from "vitest";
import { judge } from "../gauge/judge";
import { toMeter } from "../gauge/model";
import { adoptedValue, statusLabelOf, toHistoryCsv } from "./records";
import type { InspectionMeter, Reading } from "../api/types";

const reading = { id: "1", value: 0, device_name: "a", status: "ok" } as Reading;

const row: InspectionMeter = {
  key: "device:A", seq: 1, off_route: false, device_id: "A", name: "圧力計", unit: "MPa",
  scale: [0, 10], tolerance: [2, 8], stage: 4, value: null, read_status: "failed", corrected_value: 9,
  sources: [], photos: 1, captured_at: null, image_id: null, overlay_image_id: null,
};

describe("採用値", () => {
  it("訂正値を判定に使い、失敗にしない", () => {
    const m = toMeter(row);
    expect([m.value, m.status]).toEqual([9, "ok"]);
    expect(judge(m)).toMatchObject({ kind: "ok", outOfTolerance: true });
    expect(judge(toMeter({ ...row, corrected_value: 20 })).reasons).toContain("目盛り範囲の外");
    expect(judge(toMeter({ ...row, corrected_value: null })).kind).toBe("fail");
  });
  it("記録一覧でも訂正値を採用する", () => {
    expect(adoptedValue(3, "ok", 0)).toBe(0);
    expect(adoptedValue(3, "failed", null)).toBeNull();
    expect(statusLabelOf({ device_name: "圧力計", status: "failed", corrected_value: 5 })).toBe("正常");
  });
  it("CSVは数値型の負の値に ' を付けず、文字列は防ぐ", () => {
    const csv = toHistoryCsv([{ ...reading, value: -1.5, device_name: "-cmd" }]);
    expect(csv).toContain('"-1.5"');
    expect(csv).toContain(`"'-cmd"`);
  });
});
