/** The compact-layout helpers fold or shorten content; none of them may drop it. */
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { AiText, BadgeList, Details, Input, Select, StatStrip, useShowMore } from "../components/ui";

function List({ n, limit }: { n: number; limit: number }) {
  const items = Array.from({ length: n }, (_, i) => `row ${i + 1}`);
  const { visible, toggle } = useShowMore(items, limit);
  return <div><ul>{visible.map((x) => <li key={x}>{x}</li>)}</ul>{toggle}</div>;
}

describe("compact layout helpers", () => {
  it("Details keeps its content in the document while closed and opens on click", () => {
    const { container } = render(<Details summary="Why it matters"><p>Full explanation</p></Details>);
    const details = container.querySelector("details")!;
    expect(details.open).toBe(false);
    expect(screen.getByText("Full explanation")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Why it matters"));
    expect(details.open).toBe(true);
  });

  it("useShowMore shows the first rows and reveals every row on demand", () => {
    render(<List n={12} limit={5} />);
    expect(screen.getAllByRole("listitem")).toHaveLength(5);
    fireEvent.click(screen.getByRole("button", { name: "Show all 12" }));
    expect(screen.getAllByRole("listitem")).toHaveLength(12);
    fireEvent.click(screen.getByRole("button", { name: "Show fewer" }));
    expect(screen.getAllByRole("listitem")).toHaveLength(5);
  });

  it("useShowMore adds no toggle when everything fits", () => {
    render(<List n={3} limit={5} />);
    expect(screen.getAllByRole("listitem")).toHaveLength(3);
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("BadgeList folds extra labels into +N, lists them in the tooltip and expands", () => {
    render(<BadgeList items={["A", "B", "C", "https://schema.org/D"]} max={2} label={(t) => t.replace(/^https?:\/\//, "")} />);
    expect(screen.getByText("A")).toBeInTheDocument();
    expect(screen.queryByText("C")).toBeNull();
    const more = screen.getByRole("button", { name: "+2" });
    expect(more).toHaveAttribute("title", "C, schema.org/D");
    fireEvent.click(more);
    expect(screen.getByText("C")).toBeInTheDocument();
    expect(screen.getByText("schema.org/D")).toHaveAttribute("title", "https://schema.org/D"); // full value kept
  });

  it("StatStrip renders every figure with its label", () => {
    render(<StatStrip items={[{ label: "Keywords", value: "501" }, { label: "Missing search volume", value: "Not available" }]} />);
    expect(screen.getByText("Keywords").nextSibling).toHaveTextContent("501");
    expect(screen.getByText("Not available")).toBeInTheDocument();
  });

  it("AiText folds long AI output but keeps all of it, and leaves short output alone", () => {
    const long = Array.from({ length: 14 }, (_, i) => `Line ${i + 1} of the analysis.`).join("\n");
    const { rerender } = render(<AiText text={long} />);
    expect(screen.getByText(/Line 14 of the analysis/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Show full text" }));
    expect(screen.getByRole("button", { name: "Show less" })).toBeInTheDocument();
    rerender(<AiText text="Short answer." />);
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("an explicit width or height on a field replaces the full-width default", () => {
    render(<><Select aria-label="narrow" className="h-8 w-auto"><option>x</option></Select><Input aria-label="wide" /></>);
    const narrow = screen.getByLabelText("narrow");
    expect(narrow.className).not.toMatch(/\bw-full\b/);
    expect(narrow.className).not.toMatch(/\bh-9\b/);
    expect(screen.getByLabelText("wide").className).toMatch(/\bw-full\b/);
  });
});
