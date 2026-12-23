import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { useToast } from "../toastContext";
import { BOX_ICON, locationLabel } from "./inventoryFormat";

// Pickzeilen: verkauft (eBay-Abgleich oder von Hand), aber noch nicht verschickt.
// "Verschickt" schliesst die Zeile und gibt den Lagerplatz frei.
export default function PickList() {
  const queryClient = useQueryClient();
  const toast = useToast();
  // Unter ["portfolio", ...]: jeder Verkauf invalidiert das Portfolio und damit auch diese Liste.
  const { data: picks = [], isError } = useQuery({ queryKey: ["portfolio", "picks"], queryFn: api.listPicks });
  const ship = useMutation({
    mutationFn: (pick) => api.shipInventory(pick.id),
    onSuccess: (_result, pick) => {
      const place = pick.location_box ? `, ${locationLabel(pick)} ist frei` : "";
      toast.success(`${pick.sku ?? pick.set_name} verschickt${place}`);
    },
    onError: (err) => toast.error(`Nicht als verschickt markiert: ${err.message}`),
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: ["portfolio"] });
      queryClient.invalidateQueries({ queryKey: ["history"] });
    },
  });

  if (isError) {
    return <p role="alert" className="text-no-go text-sm mb-6">Pickliste konnte nicht geladen werden.</p>;
  }
  if (picks.length === 0) return null;
  return (
    <section aria-labelledby="picks-heading" className="bg-bg-card border border-lego-yellow/50 rounded-xl px-4 py-3 mb-6">
      <h2 id="picks-heading" className="text-text-primary text-sm font-bold mb-2">
        {BOX_ICON} Verkauft, noch zu verschicken ({picks.length})
      </h2>
      <ul className="divide-y divide-border/50">
        {picks.map((pick) => (
          <li key={pick.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 py-2">
            <span className="font-[family-name:var(--font-mono)] text-sm font-semibold text-lego-yellow">{pick.sku ?? "ohne SKU"}</span>
            <span className="text-text-primary text-sm flex-1 min-w-[10rem]">
              {pick.quantity > 1 && `${pick.quantity}× `}
              {pick.set_number && `${pick.set_number} `}
              {pick.set_name}
              {pick.sell_platform && <span className="text-text-muted text-xs"> · {pick.sell_platform}</span>}
            </span>
            <span className={`font-[family-name:var(--font-mono)] text-sm font-bold ${pick.location_box ? "text-text-primary" : "text-no-go"}`}>
              {locationLabel(pick) ?? "Lagerort fehlt"}
            </span>
            <button
              type="button"
              onClick={() => ship.mutate(pick)}
              disabled={ship.isPending}
              aria-label={`Verschickt: ${pick.sku ?? ""} ${pick.set_name}`}
              className="text-xs px-3 py-1.5 rounded-lg font-bold bg-go-star text-black disabled:opacity-60"
            >
              Verschickt
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}
