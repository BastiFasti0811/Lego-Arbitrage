import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, expect, it, vi } from "vitest";
import { ToastProvider } from "../components/Toast";
import { makeItem } from "../test/fixtures";
import History from "./History";

vi.mock("../api/client", () => ({ api: { inventoryHistory: vi.fn(), sendEbayTracking: vi.fn() } }));

const { api } = await import("../api/client");

afterEach(() => vi.unstubAllGlobals());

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

it("meldet die Sendungsnummer nur bei Posten, die über die eBay-API verkauft sind (#49)", async () => {
  api.inventoryHistory.mockResolvedValue([
    makeItem({ id: 21, set_name: "Falke", ebay_tracking_listing_id: 5 }),
    makeItem({ id: 22, set_name: "Burg", ebay_tracking_listing_id: null }),
  ]);
  api.sendEbayTracking.mockResolvedValue({ status: "uploaded", order_id: "12-3", tracking_number: "JD01" });
  vi.stubGlobal("confirm", () => true);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ToastProvider>
        <History />
      </ToastProvider>
    </QueryClientProvider>,
  );

  await userEvent.type(await screen.findByLabelText("Sendungsnummer*"), "JD01"); // genau ein Formular
  await userEvent.click(screen.getByRole("button", { name: "An eBay melden" }));

  expect(await screen.findByRole("status")).toHaveTextContent("Bestellung 12-3 an eBay gemeldet");
  expect(api.sendEbayTracking).toHaveBeenCalledWith(
    21, 5, { tracking_number: "JD01", carrier: "DHL", order_id: null }, true,
  );
});
