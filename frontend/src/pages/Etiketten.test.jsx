import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { describe, expect, it, vi } from "vitest";
import { makeItem } from "../test/fixtures";
import { code39 } from "./code39";
import Etiketten from "./Etiketten";

vi.mock("../api/client", () => ({ api: { listInventory: vi.fn() } }));
const { api } = await import("../api/client");

describe("code39", () => {
  it("setzt Start/Stopp und fuenf Striche je Zeichen", () => {
    const code = code39("L-0042");
    expect(code.bars).toHaveLength(8 * 5);
    // Je Zeichen drei breite (3) und sechs schmale Elemente, dazu sieben Luecken.
    expect(code.width).toBe(8 * 15 + 7);
  });

  it("weist nicht darstellbare Zeichen zurueck", () => {
    expect(code39("L-0042ä")).toBeNull();
  });
});

describe("Etiketten", () => {
  it("druckt die gewaehlten Posten", async () => {
    window.print = vi.fn();
    api.listInventory.mockResolvedValue([makeItem({ id: 43 }), makeItem({ id: 42 })]);
    render(
      <QueryClientProvider client={new QueryClient()}>
        <Etiketten />
      </QueryClientProvider>,
    );
    expect(await screen.findByRole("img", { name: "Barcode L-0042" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("checkbox", { name: "L-0043" }));
    await userEvent.click(screen.getByRole("button", { name: "1 drucken" }));
    expect(window.print).toHaveBeenCalledTimes(1);

    await userEvent.click(screen.getByRole("button", { name: "Keine" }));
    expect(screen.getByRole("button", { name: "0 drucken" })).toBeDisabled();
  });
});
