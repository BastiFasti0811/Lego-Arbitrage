import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, expect, it, vi } from "vitest";
import { ToastProvider } from "../components/Toast";
import { active } from "../test/fixtures";
import Anpassungen from "./Anpassungen";

vi.mock("../api/client", () => ({ api: { dueAdjustments: vi.fn(), endListing: vi.fn() } }));
const { api } = await import("../api/client");

afterEach(() => vi.unstubAllGlobals());

function renderPage(client = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
  render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <Anpassungen />
      </ToastProvider>
    </QueryClientProvider>,
  );
}

it.each([
  ["🔴 Doppelt verkauft: 75192 Millennium Falcon (eBay-Bestellung 12-34567-89012)", /Doppelt verkauft/],
  [null, "Anzeige als beendet markiert"],
])("meldet nach dem Beenden einer Restanzeige, was der eBay-Abgleich fand (%s)", async (syncMessage, shown) => {
  const listing = active("EBAY");
  api.dueAdjustments.mockResolvedValue({
    sold_leftovers: [{ item_id: 21, item_label: "75192 Millennium Falcon", days_online: 3, listing }],
  });
  api.endListing.mockResolvedValue({ ...listing, status: "ENDED", sync_message: syncMessage });
  renderPage();

  await userEvent.click(await screen.findByRole("button", { name: "Gelöscht – beenden" }));

  expect(await screen.findByRole("status")).toHaveTextContent(shown);
  expect(api.endListing).toHaveBeenCalledWith(21, listing.id, undefined); // von Hand eingestellt: keine Rückfrage
});

it("zieht ein API-Angebot erst nach der Bestätigung zurück (#49)", async () => {
  const listing = { ...active("EBAY"), via_ebay_api: true };
  api.endListing.mockReset().mockResolvedValue({ ...listing, status: "ENDED" });
  api.dueAdjustments.mockResolvedValue({ sold_leftovers: [{ item_id: 21, item_label: "75192", listing }] });
  const confirm = vi.fn().mockReturnValueOnce(false).mockReturnValue(true);
  vi.stubGlobal("confirm", confirm);
  renderPage();
  const button = await screen.findByRole("button", { name: "Auf eBay beenden" });

  await userEvent.click(button);
  expect(api.endListing).not.toHaveBeenCalled();

  await userEvent.click(button);
  expect(api.endListing).toHaveBeenCalledWith(21, listing.id, true);
});

it("nennt den Grund ohne Senkung und den Stand der Automatik (#48)", async () => {
  const entry = (id, block) => ({ item_id: id, item_label: `Posten ${id}`, floor: 61.99, block, listing: { ...active("EBAY"), id } });
  api.dueAdjustments.mockResolvedValue({
    blocked: [entry(1, "NO_PURCHASE_PRICE"), entry(2, "INTEREST")],
    auto_pricing: { enabled: true, confirmed: 3, required: 20, active: false },
  });
  renderPage();

  expect(await screen.findByText(/Einkaufspreis fehlt/)).toBeInTheDocument();
  expect(screen.getByText(/Aufrufe oder Beobachter vorhanden/)).toBeInTheDocument();
  expect(screen.getByText("Automatik wartet: 3 von 20 Vorschlägen bestätigt.")).toBeInTheDocument();
});

it("scrollt beim Direktlink einmal zum Eintrag, auch wenn er erst nachgeladen wird (#50)", async () => {
  const scroll = vi.fn();
  Element.prototype.scrollIntoView = scroll;
  window.history.replaceState(null, "", "/anpassungen#listing-2");
  const leftovers = { sold_leftovers: [{ item_id: 21, item_label: "75192", listing: active("EBAY") }] };
  api.dueAdjustments.mockResolvedValue(leftovers);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.setQueryData(["dueAdjustments"], {}, { updatedAt: 1 }); // alter Cache ohne den Eintrag
  renderPage(client);

  await screen.findByText("75192");
  expect(scroll).toHaveBeenCalledTimes(1);
  await act(() => client.invalidateQueries());
  expect(scroll).toHaveBeenCalledTimes(1);

  delete Element.prototype.scrollIntoView;
  window.history.replaceState(null, "", "/");
});
