import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ApiError } from "../api/client";
import { ErrorBanner, Pager, StatusBadge } from "../components/ui";

describe("ui components", () => {
  it("shows an accessible error with the request reference and no raw details", () => {
    render(<ErrorBanner error={new ApiError(500, "internal_error", "An unexpected error occurred.", "req-42", { secret: "x" })} />);
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("An unexpected error occurred.");
    expect(alert).toHaveTextContent("req-42");
    expect(alert).not.toHaveTextContent("secret");
  });

  it("renders status text, not colour alone", () => {
    render(<StatusBadge status="under_review" />);
    expect(screen.getByText("under review")).toBeInTheDocument();
  });

  it("hides pager for a single page", () => {
    const { container } = render(<Pager page={1} pageSize={25} total={3} onPage={() => {}} />);
    expect(container).toBeEmptyDOMElement();
  });
});
