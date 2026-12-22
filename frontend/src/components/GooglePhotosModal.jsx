import { useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";

// Google-Fotos-Picker (Ticket #42): Fotos in Google Fotos auswaehlen, die App
// laedt die Originale nach Eingang/neu. Von dort uebernimmt /lego-eingang.
const MIN_POLL_SECONDS = 3;
const MAX_POLL_MINUTES = 30;

export default function GooglePhotosModal({ onClose, connectResult }) {
  const queryClient = useQueryClient();
  const { data: status, isLoading, error: statusError } = useQuery({
    queryKey: ["googlePhotos", "status"],
    queryFn: api.googlePhotosStatus,
  });
  const [busy, setBusy] = useState(false);
  const [waiting, setWaiting] = useState(false);
  const [error, setError] = useState(null);
  const [result, setResult] = useState(null);
  const [callbackUrl, setCallbackUrl] = useState("");
  const pollTimer = useRef(null);
  const pollDeadline = useRef(0);
  // Abbruch-Flag: clearTimeout erreicht einen Poll nicht, der gerade auf die
  // API wartet. Nach jedem await wird deshalb hier nachgesehen.
  const stopped = useRef(false);

  const stopPolling = () => {
    stopped.current = true;
    clearTimeout(pollTimer.current);
  };

  useEffect(() => () => stopPolling(), []);

  const refreshStatus = () => queryClient.invalidateQueries({ queryKey: ["googlePhotos", "status"] });

  const run = async (action) => {
    setBusy(true);
    setError(null);
    try {
      return await action();
    } catch (err) {
      setError(err.message);
      refreshStatus();
      return null;
    } finally {
      setBusy(false);
    }
  };

  const connect = () =>
    run(async () => {
      const { auth_url: authUrl } = await api.googlePhotosAuthStart();
      window.location.assign(authUrl);
    });

  const completeWithUrl = () =>
    run(async () => {
      await api.googlePhotosAuthComplete(callbackUrl);
      setCallbackUrl("");
      refreshStatus();
    });

  const importNow = () =>
    run(async () => {
      stopPolling();
      try {
        setResult(await api.googlePhotosImport());
      } finally {
        // Auch bei einem Fehler: sonst wartet der Dialog ewig und
        // "Offene Auswahl jetzt laden" bleibt verborgen.
        setWaiting(false);
        refreshStatus();
      }
    });

  const poll = async () => {
    try {
      const session = await api.googlePhotosPoll();
      if (stopped.current) return;
      if (session.media_items_set) {
        await importNow();
        return;
      }
      if (Date.now() > pollDeadline.current) {
        setWaiting(false);
        setError("Keine Auswahl nach 30 Minuten. Bitte neu starten.");
        return;
      }
      const seconds = Math.max(session.poll_interval_seconds || MIN_POLL_SECONDS, MIN_POLL_SECONDS);
      pollTimer.current = setTimeout(poll, seconds * 1000);
    } catch (err) {
      if (stopped.current) return;
      setWaiting(false);
      setError(err.message);
      refreshStatus();
    }
  };

  const startWaiting = () => {
    setWaiting(true);
    stopped.current = false;
    pollDeadline.current = Date.now() + MAX_POLL_MINUTES * 60 * 1000;
    clearTimeout(pollTimer.current);
    pollTimer.current = setTimeout(poll, MIN_POLL_SECONDS * 1000);
  };

  const pick = () =>
    run(async () => {
      // Fenster vor dem await oeffnen, sonst blockt der Popup-Blocker.
      const picker = window.open("about:blank", "_blank");
      try {
        const session = await api.googlePhotosCreateSession();
        if (picker) picker.location.href = session.picker_uri;
        else window.open(session.picker_uri, "_blank", "noopener");
        setResult(null);
        startWaiting();
        refreshStatus();
      } catch (err) {
        picker?.close();
        throw err;
      }
    });

  const cancel = () =>
    run(async () => {
      stopPolling();
      setWaiting(false);
      await api.googlePhotosCancel();
      refreshStatus();
    });

  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center md:items-center bg-black/60 backdrop-blur-sm overflow-y-auto p-4">
      <div className="bg-bg-card border border-border rounded-xl p-6 w-full max-w-xl my-6">
        <div className="flex items-center justify-between mb-4">
          <h2 className="text-lg font-bold text-text-primary">Fotos aus Google Fotos</h2>
          <button
            onClick={() => {
              stopPolling();
              onClose();
            }}
            className="text-text-secondary hover:text-text-primary text-sm">
            Schließen
          </button>
        </div>

        {connectResult === "fehler" && (
          <p className="text-red-400 text-sm mb-3">Die Anmeldung bei Google hat nicht geklappt. Bitte erneut verbinden.</p>
        )}
        {(error || statusError) && <p className="text-red-400 text-sm mb-3">{error || statusError.message}</p>}

        {isLoading && <p className="text-text-secondary text-sm">Lade Status …</p>}

        {status && !status.configured && (
          <p className="text-text-secondary text-sm">
            Google Fotos ist noch nicht eingerichtet. Die Anleitung steht in <code>docs/google-fotos-picker.md</code>.
          </p>
        )}

        {status?.configured && !status.eingang_ready && (
          <p className="text-text-secondary text-sm">
            Der Eingang-Ordner ist im API-Container nicht eingebunden (<code>EINGANG_NEU_DIR</code>).
          </p>
        )}

        {status?.configured && status.eingang_ready && !status.connected && (
          <div className="space-y-4">
            <p className="text-text-secondary text-sm">
              Die App braucht einmal je Stunde die Freigabe für die Fotoauswahl. Sie sieht nur die Fotos, die du im Picker
              auswählst.
            </p>
            <button
              onClick={connect}
              disabled={busy}
              className="bg-lego-blue text-white font-bold px-4 py-2 rounded-lg text-sm disabled:opacity-50"
            >
              Mit Google Fotos verbinden
            </button>
            <div className="border-t border-border pt-4">
              <p className="text-text-secondary text-xs mb-2">
                Nicht an victus? Dann endet die Anmeldung auf einer Fehlerseite unter <code>localhost</code>. Kopiere deren
                Adresse aus der Adresszeile hierher:
              </p>
              <div className="flex gap-2">
                <input
                  value={callbackUrl}
                  onChange={(e) => setCallbackUrl(e.target.value)}
                  placeholder="http://localhost/lego/api/google-photos/auth/callback?state=…&code=…"
                  className="flex-1 bg-bg-primary border border-border rounded-lg px-3 py-2 text-sm text-text-primary"
                />
                <button
                  onClick={completeWithUrl}
                  disabled={busy || callbackUrl.trim().length < 10}
                  className="bg-bg-primary border border-border px-3 py-2 rounded-lg text-sm text-text-primary disabled:opacity-50"
                >
                  Übernehmen
                </button>
              </div>
            </div>
          </div>
        )}

        {status?.configured && status.eingang_ready && status.connected && (
          <div className="space-y-4">
            {!waiting && (
              <button
                onClick={pick}
                disabled={busy}
                className="bg-lego-blue text-white font-bold px-4 py-2 rounded-lg text-sm disabled:opacity-50"
              >
                Fotos auswählen
              </button>
            )}
            {waiting && (
              <div className="space-y-2">
                <p className="text-text-primary text-sm">
                  Wähle im Google-Fotos-Tab die Bilder aus (je Set vorn, hinten, EAN) und tippe auf „Fertig“. Die App lädt
                  sie danach selbst.
                </p>
                <div className="flex gap-2">
                  {status.picker_uri && (
                    <a
                      href={status.picker_uri}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="bg-bg-primary border border-border px-3 py-2 rounded-lg text-sm text-text-primary"
                    >
                      Auswahl erneut öffnen
                    </a>
                  )}
                  <button onClick={cancel} disabled={busy} className="text-text-secondary text-sm px-3 py-2">
                    Abbrechen
                  </button>
                </div>
              </div>
            )}
            {!waiting && status.session_id && (!result || result.failed.length > 0) && (
              <button onClick={importNow} disabled={busy} className="text-lego-blue text-sm underline">
                Offene Auswahl jetzt laden
              </button>
            )}
            {busy && !waiting && <p className="text-text-secondary text-sm">Lade Fotos …</p>}
          </div>
        )}

        {result && (
          <div className="mt-4 bg-bg-primary border border-border rounded-lg p-3 text-sm text-text-primary space-y-1">
            <p>
              {result.downloaded} Foto{result.downloaded === 1 ? "" : "s"} in Eingang/neu geladen.
            </p>
            {result.duplicates > 0 && <p className="text-text-secondary">{result.duplicates} schon früher geladen, übersprungen.</p>}
            {result.skipped_videos > 0 && <p className="text-text-secondary">{result.skipped_videos} Videos ausgelassen.</p>}
            {result.unsupported?.length > 0 && (
              <p className="text-red-400">
                HEIC kann /lego-eingang nicht lesen: {result.unsupported.join(", ")}. Bitte als JPEG exportieren.
              </p>
            )}
            {result.failed.length > 0 && (
              <p className="text-red-400">
                Nicht geladen: {result.failed.join(", ")}. „Offene Auswahl jetzt laden“ holt den Rest.
              </p>
            )}
            {result.downloaded > 0 && <p className="text-text-secondary">Weiter mit /lego-eingang.</p>}
          </div>
        )}
      </div>
    </div>
  );
}
