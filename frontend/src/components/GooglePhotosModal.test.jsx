import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import GooglePhotosModal from "./GooglePhotosModal";

vi.mock("../api/client", () => ({
  api: {
    googlePhotosStatus: vi.fn(),
    googlePhotosAuthStart: vi.fn(),
    googlePhotosAuthComplete: vi.fn(),
    googlePhotosCreateSession: vi.fn(),
    googlePhotosPoll: vi.fn(),
    googlePhotosImport: vi.fn(),
    googlePhotosCancel: vi.fn(),
  },
}));

const { api } = await import("../api/client");

const READY = { configured: true, eingang_ready: true, connected: true, session_id: null, picker_uri: null, redirect_uri: "x" };

function renderModal(props = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <GooglePhotosModal onClose={() => {}} {...props} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("GooglePhotosModal", () => {
  it("verweist auf die Anleitung, solange nichts eingerichtet ist", async () => {
    api.googlePhotosStatus.mockResolvedValue({ ...READY, configured: false, connected: false });
    renderModal();
    expect(await screen.findByText(/docs\/google-fotos-picker.md/)).toBeInTheDocument();
  });

  it("nimmt die eingefuegte localhost-Adresse an", async () => {
    api.googlePhotosStatus.mockResolvedValue({ ...READY, connected: false });
    api.googlePhotosAuthComplete.mockResolvedValue(READY);
    renderModal();
    const input = await screen.findByPlaceholderText(/auth\/callback/);
    await userEvent.type(input, "http://localhost/lego/api/google-photos/auth/callback?state=s&code=c");
    await userEvent.click(screen.getByRole("button", { name: "Übernehmen" }));
    expect(api.googlePhotosAuthComplete).toHaveBeenCalledWith(
      "http://localhost/lego/api/google-photos/auth/callback?state=s&code=c",
    );
  });

  it("meldet einen gescheiterten Login", async () => {
    api.googlePhotosStatus.mockResolvedValue({ ...READY, connected: false });
    renderModal({ connectResult: "fehler" });
    expect(await screen.findByText(/Anmeldung bei Google hat nicht geklappt/)).toBeInTheDocument();
  });

  it("oeffnet den Picker, wartet auf die Auswahl und laedt dann", async () => {
    api.googlePhotosStatus.mockResolvedValue(READY);
    api.googlePhotosCreateSession.mockResolvedValue({ session_id: "s1", picker_uri: "https://photos.google.com/picker/s1/autoclose", media_items_set: false });
    api.googlePhotosPoll
      .mockResolvedValueOnce({ session_id: "s1", picker_uri: "u", media_items_set: false, poll_interval_seconds: 0.01 })
      .mockResolvedValueOnce({ session_id: "s1", picker_uri: "u", media_items_set: true });
    api.googlePhotosImport.mockResolvedValue({ downloaded: 3, files: ["a", "b", "c"], duplicates: 1, skipped_videos: 0, failed: [] });
    const tab = { location: { href: "" }, close: vi.fn() };
    const open = vi.spyOn(window, "open").mockReturnValue(tab);
    vi.useFakeTimers({ shouldAdvanceTime: true });

    renderModal();
    await userEvent.click(await screen.findByRole("button", { name: "Fotos auswählen" }));
    expect(open).toHaveBeenCalledWith("about:blank", "_blank");
    expect(tab.location.href).toBe("https://photos.google.com/picker/s1/autoclose");

    await vi.advanceTimersByTimeAsync(10000);
    await waitFor(() => expect(api.googlePhotosImport).toHaveBeenCalledTimes(1));
    expect(await screen.findByText(/3 Fotos in Eingang\/neu geladen/)).toBeInTheDocument();
    expect(screen.getByText(/1 schon früher geladen/)).toBeInTheDocument();
    open.mockRestore();
  });

  it("bietet nach einem Teilfehler das Nachladen an", async () => {
    api.googlePhotosStatus.mockResolvedValue({ ...READY, session_id: "s1", picker_uri: "u" });
    api.googlePhotosImport
      .mockResolvedValueOnce({ downloaded: 2, files: ["a", "b"], duplicates: 0, skipped_videos: 0, failed: ["c.jpg"], unsupported: [] })
      .mockResolvedValueOnce({ downloaded: 1, files: ["c"], duplicates: 2, skipped_videos: 0, failed: [], unsupported: [] });
    renderModal();
    await userEvent.click(await screen.findByRole("button", { name: "Offene Auswahl jetzt laden" }));
    expect(await screen.findByText(/Nicht geladen: c.jpg/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Offene Auswahl jetzt laden" }));
    expect(await screen.findByText(/1 Foto in Eingang\/neu geladen/)).toBeInTheDocument();
    expect(api.googlePhotosImport).toHaveBeenCalledTimes(2);
  });

  it("haengt nicht, wenn der Import mit Fehler antwortet", async () => {
    api.googlePhotosStatus.mockResolvedValue({ ...READY, session_id: "s1", picker_uri: "u" });
    api.googlePhotosCreateSession.mockResolvedValue({ session_id: "s1", picker_uri: "u", media_items_set: false });
    api.googlePhotosPoll.mockResolvedValue({ session_id: "s1", picker_uri: "u", media_items_set: true });
    api.googlePhotosImport.mockRejectedValueOnce(new Error("Google Fotos ist gerade nicht erreichbar."));
    const open = vi.spyOn(window, "open").mockReturnValue({ location: { href: "" }, close: vi.fn() });
    vi.useFakeTimers({ shouldAdvanceTime: true });
    renderModal();
    await userEvent.click(await screen.findByRole("button", { name: "Fotos auswählen" }));
    await vi.advanceTimersByTimeAsync(5000);
    expect(await screen.findByText(/nicht erreichbar/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Offene Auswahl jetzt laden" })).toBeInTheDocument();
    expect(screen.queryByText(/Wähle im Google-Fotos-Tab/)).not.toBeInTheDocument();
    open.mockRestore();
  });

  it("pollt nach dem Schliessen nicht weiter, auch wenn ein Poll unterwegs war", async () => {
    api.googlePhotosStatus.mockResolvedValue(READY);
    api.googlePhotosCreateSession.mockResolvedValue({ session_id: "s1", picker_uri: "u", media_items_set: false });
    let finishPoll;
    api.googlePhotosPoll.mockImplementation(() => new Promise((resolve) => { finishPoll = resolve; }));
    const open = vi.spyOn(window, "open").mockReturnValue({ location: { href: "" }, close: vi.fn() });
    const onClose = vi.fn();
    vi.useFakeTimers({ shouldAdvanceTime: true });
    renderModal({ onClose });
    await userEvent.click(await screen.findByRole("button", { name: "Fotos auswählen" }));
    await vi.advanceTimersByTimeAsync(5000);
    expect(api.googlePhotosPoll).toHaveBeenCalledTimes(1);
    await userEvent.click(screen.getByRole("button", { name: "Schließen" }));
    finishPoll({ session_id: "s1", picker_uri: "u", media_items_set: true });
    await vi.advanceTimersByTimeAsync(20000);
    expect(onClose).toHaveBeenCalled();
    expect(api.googlePhotosImport).not.toHaveBeenCalled();
    expect(api.googlePhotosPoll).toHaveBeenCalledTimes(1);
    open.mockRestore();
  });
});
