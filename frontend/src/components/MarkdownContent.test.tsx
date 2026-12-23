import "@testing-library/jest-dom/vitest";
import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { MarkdownContent } from "./MarkdownContent";

const SAMPLE_REPORT = `## Disk Report — daydreamerhp (Windows)

**\`Get-PSDrive -PSProvider FileSystem\`** results:

| Drive | Used | Free | Total |
|-------|------|------|-------|
| **C:** | 144.82 GB | 92.34 GB | 237.16 GB |

### Summary in GB
- **C: drive (system drive)** — the only user-visible drive:
  - **Total capacity: ~237.16 GB**
  - **Used: ~144.82 GB** (~61%)

Check [docs](https://example.com) and ignore <script>alert(1)</script>.`;

describe("MarkdownContent", () => {
  it("renders GFM headings, tables, inline code, nested lists, and safe links", () => {
    const { container } = render(<MarkdownContent text={SAMPLE_REPORT} />);

    expect(screen.getByRole("heading", { level: 2 })).toHaveTextContent(
      "Disk Report — daydreamerhp (Windows)",
    );
    expect(screen.getByRole("heading", { level: 3 })).toHaveTextContent("Summary in GB");

    // GFM table rendered inside scrollable wrapper
    const table = container.querySelector(".md-table-wrap table");
    expect(table).not.toBeNull();
    expect(table?.querySelectorAll("th").length).toBe(4);
    expect(table?.textContent).toContain("144.82 GB");
    expect(table?.textContent).toContain("237.16 GB");

    // Bold + inline code rendered as semantic elements
    const codeEl = container.querySelector("strong code");
    expect(codeEl?.textContent).toBe("Get-PSDrive -PSProvider FileSystem");

    // Nested list rendered properly
    expect(container.querySelectorAll("ul ul li").length).toBe(2);

    // Links open safely in new tab; raw <script> tags are NOT executed as HTML
    const link = screen.getByRole("link", { name: "docs" });
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
    expect(container.querySelector("script")).toBeNull();
  });
});
