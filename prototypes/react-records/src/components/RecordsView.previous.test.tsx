import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { Reading } from "@/api/types";
import { RecordsView } from "./RecordsView";

const row: Reading = {
  id: "1", reading_id: null, device_name: "圧力計", device_id: "A", captured_at: "2026-11-01T00:00:00+09:00",
  timestamp: null, received_at: null, value: 0.3, previous_value: 0.1 + 0.000123456, scale: [0, 10], unit: "MPa",
  status: "ok", stage: "done", confidence: null, failure_stage: null, inspection_id: null, inspection_name: null,
  route_id: null, image_id: null, overlay_image_id: null,
};

describe("前回値と差の桁", () => {
  it("formatValue で丸める", () => {
    const html = renderToStaticMarkup(
      <RecordsView rows={[row]} total={1} knownDevices={[]} knownInspections={[]}
        filters={{ inspection: "all", device: "all", start: "", end: "" }} onFiltersChange={() => {}}
        onRefresh={() => {}} loading={false} autoRefresh={false} onAutoRefreshChange={() => {}}
        updatedAt="" onSelectReading={() => {}} />,
    );
    expect(html).toContain("前回 0.10 ／ 差 0.20");
  });
});
