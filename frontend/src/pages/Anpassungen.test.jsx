import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { expect, it, vi } from "vitest";
import { ToastProvider } from "../components/Toast";
import { active } from "../test/fixtures";
import Anpassungen from "./Anpassungen";

vi.mock("../api/client", () => ({ api: { dueAdjustments: vi.fn(), endListing: vi.fn() } }));
const { api } = await import("../api/client");

it.each([
  ["🔴 Doppelt verkauft: 75192 Millennium Falcon (eBay-Bestellung 12-34567-89012)", /Doppelt verkauft/],
  [null, "Anzeige als beendet markiert"],
])("meldet nach dem Beenden einer Restanzeige, was der eBay-Abgleich fand (%s)", async (syncMessage, shown) => {
  const listing = active("EBAY");
  api.dueAdjustments.mockResolvedValue({
    sold_leftovers: [{ item_id: 21, item_label: "75192 Millennium Falcon", days_online: 3, listing }],
  });
  api.endListing.mockResolvedValue({ ...listing, status: "ENDED", sync_message: syncMessage });
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ToastProvider>
        <Anpassungen />
      </ToastProvider>
    </QueryClientProvider>,
  );

  await userEvent.click(await screen.findByRole("button", { name: "Gelöscht – beenden" }));

  expect(await screen.findByRole("status")).toHaveTextContent(shown);
  expect(api.endListing).toHaveBeenCalledWith(21, listing.id);
});
