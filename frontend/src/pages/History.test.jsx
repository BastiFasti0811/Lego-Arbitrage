import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { expect, it, vi } from "vitest";
import { makeItem } from "../test/fixtures";
import History from "./History";

vi.mock("../api/client", () => ({ api: { inventoryHistory: vi.fn() } }));

const { api } = await import("../api/client");

it("zeigt Kaufkosten aller Stuecke neben dem Gesamterloes", async () => {
  api.inventoryHistory.mockResolvedValue([
    makeItem({
      set_name: "Drache",
      quantity: 3,
      total_invested: 22,
      sell_price: 100,
      sell_date: "2026-12-01",
      realized_profit: 18.5,
      realized_roi_percent: 28,
    }),
  ]);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <History />
    </QueryClientProvider>,
  );

  expect(await screen.findByText(/^3 Stück: 66€ → 100€$/)).toBeInTheDocument();
});
