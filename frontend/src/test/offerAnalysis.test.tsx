import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { CompetitorFacts } from "../components/competitorReview";

describe("Saved competitor records", () => {
  it("show the company category, location confidence, verification, last check and what it offers compared with you", () => {
    render(<CompetitorFacts comp={{ domain: "flamingoagency.com", kind: "Direct", category_label: "Direct competitor", geo_confidence: "high",
      verification: "verified on its own website", checked_at: "2026-12-21T12:00:00", status: "active", source: "keyword_research", location: "Chicago, IL",
      services: ["SEO", "Website Design"], found_via: ["expertise.com"],
      evidence: { services: [{ service: "SEO", strength: "strong", where: [{ field: "title", text: "SEO Chicago" }] }], location: { match: "local", value: "Chicago, IL", source: "address on its website" }, business: ["a phone number"] },
      analysis: { services_offered: ["SEO", "WordPress Development"], shared_with_you: ["SEO"], not_offered_by_you: [{ name: "WordPress Development", url: "https://x/" }],
        important_pages: ["https://www.flamingoagency.com/"], content_topics: ["Chicago web design"], metrics: "Traffic, rankings, search volume and backlinks are not available." } }} />);
    expect(screen.getByText("Direct competitor")).toBeTruthy();
    expect(screen.getByText("location high")).toBeTruthy();
    expect(screen.getByText(/checked 2026-12-21/)).toBeTruthy();
    fireEvent.click(screen.getByText("Compared with you"));
    expect(screen.getByTestId("offer-analysis").textContent).toContain("Offered by it, not by you: WordPress Development");
    fireEvent.click(screen.getByText("Evidence from its website"));
    expect(screen.getByText(/Found through: expertise.com/)).toBeTruthy();
  });
});
