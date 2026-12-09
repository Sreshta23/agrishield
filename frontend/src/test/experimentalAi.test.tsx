import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { Assessment } from "../api/types";
import { ExperimentalAiBox } from "../pages/claimPanels";

const withAi = (ai: unknown) => ({ metrics: { parameters: ai ? { experimental_ai: ai } : {} } }) as unknown as Assessment;

describe("experimental AI comparison box", () => {
  it("is absent when no experimental layer was produced", () => {
    const { container } = render(<ExperimentalAiBox assessment={withAi(null)} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("labels the result as experimental and unapproved", () => {
    render(
      <ExperimentalAiBox
        assessment={withAi({
          status: "ok",
          model: "unet-resnet50-preview@pilot",
          approval_status: "pending_client_review",
          notice: "EXPERIMENTAL: not validated or approved; comparison only, not evidence.",
          affected_area_m2: 250_000,
          affected_fraction: 0.4,
          test_samples: 14,
          test_metrics: { f1: 0.72 },
        })}
      />,
    );
    const box = screen.getByRole("region", { name: "Experimental AI comparison" });
    expect(box).toHaveTextContent("not evidence, not validated");
    expect(box).toHaveTextContent("pending client review");
    expect(box).toHaveTextContent("40%");
    expect(box).toHaveTextContent("only 14 tiles");
  });

  it("explains a failed AI layer without affecting the assessment", () => {
    render(<ExperimentalAiBox assessment={withAi({ status: "failed", model: "m", approval_status: "x", notice: "n", error_type: "RuntimeError" })} />);
    expect(screen.getByText(/could not be produced \(RuntimeError\)/)).toBeInTheDocument();
  });
});
