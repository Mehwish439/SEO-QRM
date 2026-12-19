import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Audience } from "../pages/SeoStrategy";

describe("Search Console audience (Stage 2)", () => {
  it("shows the market share, countries and devices", () => {
    render(<Audience market="United States" a={{ available: true, start: "2026-09-08", end: "2026-12-15", market_share: 0.82, market_share_note: null,
      countries: [{ key: "USA", share: 0.82 }, { key: "IND", share: 0.06 }], devices: [{ key: "DESKTOP", share: 0.7 }, { key: "MOBILE", share: 0.3 }] }} />);
    const el = screen.getByTestId("gsc-audience");
    expect(el.textContent).toContain("United States 82");
    expect(el.textContent).toContain("USA 82");
    expect(el.textContent).toContain("MOBILE 30");
  });
  it("says Not available with the reason instead of showing 0", () => {
    render(<Audience market="United States" a={{ available: false, reason: "The Search Console property also covers other projects on this host." }} />);
    const el = screen.getByTestId("gsc-audience");
    expect(el.textContent).toContain("Not available");
    expect(el.textContent).toContain("also covers other projects");
    expect(el.textContent).not.toMatch(/\b0%/);
  });
});