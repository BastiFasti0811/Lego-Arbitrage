import { useMutation, useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import { isOfficialPhoto } from "../../pages/listingPrep";

// Holt das offizielle Set-Bild als Zusatzbild. Nur mit eingerichtetem Katalog
// und fuer Lego-Sets mit Setnummer sichtbar.
export default function OfficialImageButton({ item, onLoaded }) {
  const isLegoSet = item.item_type === "LEGO" && !!item.set_number;
  const { data: status } = useQuery({
    queryKey: ["catalog-status"],
    queryFn: api.catalogStatus,
    staleTime: 5 * 60 * 1000,
    enabled: isLegoSet,
  });
  const load = useMutation({ mutationFn: () => api.addOfficialImage(item.id), onSuccess: onLoaded });
  if (!isLegoSet || !status?.configured) return null;

  const hasOfficial = (item.photos || []).some(isOfficialPhoto);
  return (
    <div className="space-y-1">
      <button
        type="button"
        onClick={() => load.mutate()}
        disabled={load.isPending}
        className="text-xs text-lego-yellow hover:text-lego-yellow/80 transition-colors disabled:opacity-50"
      >
        {load.isPending ? "Offizielles Bild wird geladen …" : hasOfficial ? "Offizielles Bild neu laden" : "+ Offizielles Bild laden"}
      </button>
      <p className="text-text-muted text-xs">
        Zusatzbild hinter den eigenen Fotos, im Anzeigentext gekennzeichnet. Bei gebrauchten Sets geht es nicht an eBay.
      </p>
      {load.isError && <p role="alert" className="text-no-go text-xs">{load.error.message}</p>}
    </div>
  );
}
