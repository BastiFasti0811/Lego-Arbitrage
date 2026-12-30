import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import ListingManager from "../components/ListingManager";
import GooglePhotosModal from "../components/GooglePhotosModal";
import PhotoFirstModal from "../components/PhotoFirstModal";
import InventoryAddDialog from "../components/inventory/InventoryAddDialog";
import InventoryDetail, { InventorySellDialog } from "../components/inventory/InventoryDetail";
import InventoryFilters from "../components/inventory/InventoryFilters";
import InventoryHeader from "../components/inventory/InventoryHeader";
import InventoryList from "../components/inventory/InventoryList";
import {
  createLocalPhotoEntries,
  emptyAddForm,
  locationKey,
  locationLabel,
  revokeLocalPhotoEntries,
} from "../components/inventory/inventoryFormat";
import { useToast } from "../components/toastContext";
import { filterInventory, prepareListingWithToast } from "./listingPrep";

// Inventar als Verkaufs-Cockpit: Seite haelt Zustand, Abfragen und Mutationen;
// Darstellung in components/inventory (Kopf, Filter, Liste, Dialoge).

export default function Inventar() {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [sellModal, setSellModal] = useState(null);
  const [sellPrice, setSellPrice] = useState("");
  const [sellDate, setSellDate] = useState(new Date().toISOString().split("T")[0]);
  const [sellPlatform, setSellPlatform] = useState("");
  const [addModal, setAddModal] = useState(false);
  const [photoFirstModal, setPhotoFirstModal] = useState(false);
  // Rueckkehr vom Google-Login: ?gfotos=verbunden|fehler oeffnet den Dialog wieder.
  const [googlePhotos, setGooglePhotos] = useState(() => {
    const value = new URLSearchParams(window.location.search).get("gfotos");
    return value ? { result: value } : null;
  });
  useEffect(() => {
    if (!googlePhotos?.result) return;
    const url = new URL(window.location.href);
    url.searchParams.delete("gfotos");
    window.history.replaceState(window.history.state, "", url);
  }, [googlePhotos]);
  // Direktlink von der Startseite: ?posten=12 oeffnet die Anzeigen des Postens.
  const [linkedId, setLinkedId] = useState(
    () => Number(new URLSearchParams(window.location.search).get("posten")) || null,
  );
  useEffect(() => {
    const url = new URL(window.location.href);
    if (!url.searchParams.has("posten")) return;
    url.searchParams.delete("posten");
    window.history.replaceState(window.history.state, "", url);
  }, []);
  const [editModal, setEditModal] = useState(null);
  const [editForm, setEditForm] = useState({});
  const [lookupLoading, setLookupLoading] = useState(false);
  const [duplicates, setDuplicates] = useState([]);
  const [addForm, setAddForm] = useState(emptyAddForm());
  const [listingItem, setListingItem] = useState(null);
  const [typeFilter, setTypeFilter] = useState("");
  const [groupFilter, setGroupFilter] = useState("");
  const [listingFilter, setListingFilter] = useState("");
  const [photoFilter, setPhotoFilter] = useState("");
  const [locationFilter, setLocationFilter] = useState("");
  const [search, setSearch] = useState("");
  const [preparingId, setPreparingId] = useState(null);
  const [addPhotoEntries, setAddPhotoEntries] = useState([]);
  const [editPhotoEntries, setEditPhotoEntries] = useState([]);
  const [editRemovedPhotoIds, setEditRemovedPhotoIds] = useState([]);
  const addPhotoEntriesRef = useRef([]);
  const editPhotoEntriesRef = useRef([]);

  useEffect(() => {
    addPhotoEntriesRef.current = addPhotoEntries;
  }, [addPhotoEntries]);

  useEffect(() => {
    editPhotoEntriesRef.current = editPhotoEntries;
  }, [editPhotoEntries]);

  useEffect(() => () => {
    revokeLocalPhotoEntries(addPhotoEntriesRef.current);
    revokeLocalPhotoEntries(editPhotoEntriesRef.current);
  }, []);

  const { data: platforms = [] } = useQuery({ queryKey: ["platforms"], queryFn: api.listPlatforms });
  const { data: productGroups = [] } = useQuery({ queryKey: ["productGroups"], queryFn: api.listProductGroups });
  const { data: summary } = useQuery({ queryKey: ["portfolio"], queryFn: api.portfolioSummary });
  // Unter ["portfolio", ...]: jede Invalidierung des Portfolios zieht den Zielstand mit.
  const { data: goalProgress } = useQuery({ queryKey: ["portfolio", "goals"], queryFn: api.goalProgress });
  // Ebenso das Cockpit: Inserat vorbereiten, Einstell-Auftraege und Fotos laden es neu.
  const { data: cockpit } = useQuery({ queryKey: ["portfolio", "cockpit"], queryFn: api.salesCockpit });
  const { data: items, isLoading } = useQuery({
    queryKey: ["inventory", typeFilter, groupFilter],
    queryFn: () =>
      api.listInventory({
        status: "HOLDING",
        // Backend-Default sind 100 Zeilen; ohne Limit fallen die aeltesten Posten still weg.
        limit: 500,
        ...(typeFilter && { item_type: typeFilter }),
        ...(groupFilter && { product_group: groupFilter }),
      }),
  });

  function closeAddModal() {
    revokeLocalPhotoEntries(addPhotoEntries);
    setAddPhotoEntries([]);
    setAddForm(emptyAddForm());
    setAddModal(false);
    setDuplicates([]);
  }

  function closeEditModal() {
    revokeLocalPhotoEntries(editPhotoEntries);
    setEditPhotoEntries([]);
    setEditRemovedPhotoIds([]);
    setEditModal(null);
    setEditForm({});
  }

  function appendAddPhotos(fileList) {
    if (fileList?.length) setAddPhotoEntries((prev) => [...prev, ...createLocalPhotoEntries(fileList)]);
  }

  function appendEditPhotos(fileList) {
    if (fileList?.length) setEditPhotoEntries((prev) => [...prev, ...createLocalPhotoEntries(fileList)]);
  }

  function removeLocalPhoto(setter, photoId) {
    setter((prev) => {
      const removed = prev.find((entry) => entry.id === photoId);
      if (removed) {
        URL.revokeObjectURL(removed.previewUrl);
      }
      return prev.filter((entry) => entry.id !== photoId);
    });
  }

  const sellMutation = useMutation({
    mutationFn: ({ id, data }) => api.sellInventory(id, data),
    onSuccess: (response) => {
      setSellModal(null);
      setSellPrice("");
      queryClient.invalidateQueries({ queryKey: ["inventory"] });
      queryClient.invalidateQueries({ queryKey: ["portfolio"] });
      queryClient.invalidateQueries({ queryKey: ["history"] });
      const stillOpen = (response?.listings || []).some((x) => x.status === "ACTIVE" || x.status === "PAUSED");
      if (stillOpen) {
        setListingItem(response);
      }
    },
  });

  const splitMutation = useMutation({
    mutationFn: (id) => api.splitInventory(id, 1),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["inventory"] });
      queryClient.invalidateQueries({ queryKey: ["portfolio", "cockpit"] });
    },
  });

  const revalueMutation = useMutation({
    mutationFn: (id) => api.revalueItem(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["inventory"] });
      queryClient.invalidateQueries({ queryKey: ["portfolio", "cockpit"] });
    },
  });

  const deleteMutation = useMutation({
    mutationFn: (id) => api.deleteInventory(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["inventory"] });
      queryClient.invalidateQueries({ queryKey: ["portfolio"] });
    },
  });

  // Neue Fotoliste vom Server in Liste und offenen Bearbeiten-Dialog uebernehmen.
  const applyPhotos = (itemId, photos) => {
    queryClient.setQueryData(["inventory"], (current) => {
      if (!Array.isArray(current)) return current;
      return current.map((item) => (item.id === itemId ? { ...item, photos } : item));
    });
    setEditModal((prev) => (prev && prev.id === itemId ? { ...prev, photos } : prev));
    queryClient.invalidateQueries({ queryKey: ["inventory"] });
    // Der Server zieht den Bildhinweis in den Entwurfstexten nach.
    queryClient.invalidateQueries({ queryKey: ["listings", itemId] });
  };

  const makePrimaryPhotoMutation = useMutation({
    mutationFn: ({ itemId, photoId }) => api.makePrimaryInventoryPhoto(itemId, photoId),
    onSuccess: (photos, { itemId }) => applyPhotos(itemId, photos),
  });

  const editMutation = useMutation({
    mutationFn: async ({ id, data, photoFiles, deletedPhotoIds }) => {
      const updated = await api.updateInventory(id, data);
      for (const photoId of deletedPhotoIds) {
        await api.deleteInventoryPhoto(id, photoId);
      }
      if (photoFiles.length > 0) {
        await api.uploadInventoryPhotos(id, photoFiles);
      }
      return updated;
    },
    onSuccess: (_, { id }) => {
      closeEditModal();
      queryClient.invalidateQueries({ queryKey: ["inventory"] });
      queryClient.invalidateQueries({ queryKey: ["listings", id] });
      queryClient.invalidateQueries({ queryKey: ["portfolio"] });
      queryClient.invalidateQueries({ queryKey: ["history"] });
    },
  });

  const addMutation = useMutation({
    mutationFn: async ({ photoFiles, ...data }) => {
      const item = await api.addInventory(data);
      if (photoFiles.length > 0) {
        await api.uploadInventoryPhotos(item.id, photoFiles);
      }
      return item;
    },
    onSuccess: () => {
      closeAddModal();
      queryClient.invalidateQueries({ queryKey: ["inventory"] });
      queryClient.invalidateQueries({ queryKey: ["portfolio"] });
    },
  });

  const handleSell = () => {
    if (!sellModal || !sellPrice) return;
    sellMutation.mutate({
      id: sellModal.id,
      data: { sell_price: parseFloat(sellPrice), sell_date: sellDate, sell_platform: sellPlatform || null },
    });
  };

  const handleSetNumberChange = async (setNumber) => {
    setAddForm((prev) => ({ ...prev, set_number: setNumber }));
    if (/^\d{4,6}$/.test(setNumber.trim())) {
      setLookupLoading(true);
      try {
        const info = await api.lookupSet(setNumber.trim());
        if (info.found) {
          setAddForm((prev) => ({
            ...prev,
            set_name: info.set_name || prev.set_name,
            theme: info.theme || prev.theme,
          }));
        }
      } catch {
        // User can fill data manually.
      } finally {
        setLookupLoading(false);
      }
    }
  };

  // Both resets below run only from a plain click handler, never from
  // inside a mutation's own onSuccess: resetting a mutation from within its
  // own hook-level onSuccess is reentrant and silently drops the pending
  // success notification (confirmed against the installed query-core: the
  // per-call onSuccess never fires and status ends at "idle" instead of
  // "success"). closeAddModal()/closeEditModal() are each called from their
  // own mutation's onSuccess, so the resets belong here on open instead —
  // every fresh modal then starts clean regardless of how the previous one
  // ended, without touching a mutation while it is still mid-dispatch.
  function openAddModal() {
    addMutation.reset();
    setAddModal(true);
  }

  const openEdit = (item) => {
    closeEditModal();
    editMutation.reset();
    setEditModal(item);
    setEditForm({
      set_name: item.set_name,
      theme: item.theme || "",
      product_group: item.product_group || "",
      search_query: item.search_query || "",
      buy_price: item.buy_price != null ? String(item.buy_price) : "",
      buy_shipping: String(item.buy_shipping),
      buy_date: item.buy_date,
      buy_platform: item.buy_platform || "",
      buy_url: item.buy_url || "",
      reference_url: item.reference_url || "",
      image_url: item.image_url || "",
      condition: item.condition,
      quantity: String(item.quantity || 1),
      notes: item.notes || "",
      location_box: item.location_box || "",
      location_slot: item.location_slot || "",
    });
  };

  const handleEdit = (e) => {
    e.preventDefault();
    editMutation.mutate({
      id: editModal.id,
      data: {
        set_name: editForm.set_name,
        // Warengruppe ist bei Lego-Artikeln Invariante ("Lego", siehe CONTEXT.md) - den Key
        // fuer Lego gar nicht senden, dann laesst exclude_unset den gespeicherten Wert in Ruhe.
        // Bei GENERIC nie explizit null schicken (Backend lehnt das ab): leeres Feld -> undefined
        // weglassen statt null senden.
        product_group:
          editModal.item_type === "GENERIC" ? editForm.product_group.trim() || undefined : undefined,
        search_query: editForm.search_query || null,
        theme: editForm.theme || null,
        buy_price: editForm.buy_price === "" ? null : Number(editForm.buy_price),
        buy_shipping: parseFloat(editForm.buy_shipping || "0"),
        buy_date: editForm.buy_date,
        buy_platform: editForm.buy_platform || null,
        buy_url: editForm.buy_url || null,
        reference_url: editForm.reference_url || null,
        image_url: editForm.image_url || null,
        condition: editForm.condition,
        quantity: parseInt(editForm.quantity || "1", 10),
        notes: editForm.notes || null,
        location_box: editForm.location_box || null,
        location_slot: editForm.location_slot || null,
      },
      photoFiles: editPhotoEntries.map((entry) => entry.file),
      deletedPhotoIds: editRemovedPhotoIds,
    });
  };

  const handleAdd = (e) => {
    e.preventDefault();
    addMutation.mutate({
      ...addForm,
      buy_price: addForm.buy_price === "" ? null : Number(addForm.buy_price),
      buy_shipping: parseFloat(addForm.buy_shipping || "0"),
      quantity: parseInt(addForm.quantity || "1", 10),
      buy_url: addForm.buy_url || null,
      image_url: addForm.image_url || null,
      notes: addForm.notes || null,
      location_box: addForm.location_box || null,
      location_slot: addForm.location_slot || null,
      photoFiles: addPhotoEntries.map((entry) => entry.file),
    });
  };

  // "Menge erhoehen" trifft bevorzugt die Dublette am eingegebenen Lagerort,
  // sonst eine ohne Lagerort (der Ort wird dann nachgetragen), sonst die neueste.
  // Verglichen wird die vereinheitlichte Kiste samt Fach ("kiste 3" = "B03").
  const enteredLocationKey = locationKey(addForm);
  const duplicateTarget =
    duplicates.length === 0
      ? null
      : (enteredLocationKey && duplicates.find((d) => locationKey(d) === enteredLocationKey)) ||
        (enteredLocationKey && duplicates.find((d) => !locationKey(d))) ||
        duplicates[0];
  // Der Zielposten liegt woanders: sein Lagerort bleibt, das muss der Hinweis sagen.
  const addStorageLocationConflict =
    !!duplicateTarget &&
    enteredLocationKey !== "" &&
    locationKey(duplicateTarget) !== "" &&
    locationKey(duplicateTarget) !== enteredLocationKey;

  const openListingItem = listingItem || (linkedId && items?.find((x) => x.id === linkedId));

  const visibleItems = filterInventory(items, { listingFilter, photoFilter, locationFilter, search });
  const filtersActive = listingFilter !== "" || photoFilter !== "" || locationFilter !== "" || search.trim() !== "";

  // Sprung aus dem Cockpit: alle Filter neu setzen, sonst zeigt die Liste
  // weniger Posten als die Kachel zaehlt (Review #54).
  const showOnly = ({ type = "", photo = "", listing = "", location = "" }) => {
    setTypeFilter(type);
    setGroupFilter("");
    setListingFilter(listing);
    setPhotoFilter(photo);
    setLocationFilter(location);
    setSearch("");
  };

  // "Naechste 3": derselbe Weg wie "Verkaufen > Inserat vorbereiten" am Posten.
  // Danach faellt der Posten aus der Liste (er hat jetzt einen Entwurf).
  const prepareCandidate = async (candidate) => {
    setPreparingId(candidate.item_id);
    try {
      if (await prepareListingWithToast(candidate.item_id, "KLEINANZEIGEN", toast)) {
        queryClient.invalidateQueries({ queryKey: ["inventory"] });
        queryClient.invalidateQueries({ queryKey: ["portfolio"] });
        const item = (items || []).find((x) => x.id === candidate.item_id);
        if (item) setListingItem(item);
        else toast.info("Entwurf liegt unter „Bereit zum Einstellen“ — der Posten ist gerade herausgefiltert");
      }
    } finally {
      setPreparingId(null);
    }
  };

  return (
    <div>
      <InventoryHeader
        summary={summary}
        goalProgress={goalProgress}
        cockpit={cockpit}
        onPhotoFirst={() => setPhotoFirstModal(true)}
        onGooglePhotos={() => setGooglePhotos({ result: null })}
        onAdd={openAddModal}
        onShowWithoutPhoto={() => showOnly({ type: "LEGO", photo: "without" })}
        onShowWithoutLocation={() => showOnly({ location: "without" })}
        onShowReady={() => showOnly({ listing: "ready" })}
        onPrepareCandidate={prepareCandidate}
        preparingId={preparingId}
      />

      {linkedId && items && !openListingItem && (
        <p role="status" className="mb-4 bg-bg-card border border-border rounded-xl p-4 text-sm text-text-secondary">
          Der verlinkte Posten ist nicht mehr im Bestand.
        </p>
      )}

      <InventoryFilters
        typeFilter={typeFilter}
        setTypeFilter={setTypeFilter}
        groupFilter={groupFilter}
        setGroupFilter={setGroupFilter}
        listingFilter={listingFilter}
        setListingFilter={setListingFilter}
        photoFilter={photoFilter}
        setPhotoFilter={setPhotoFilter}
        locationFilter={locationFilter}
        setLocationFilter={setLocationFilter}
        search={search}
        setSearch={setSearch}
        productGroups={productGroups}
        totalCount={items?.length ?? 0}
        visibleCount={visibleItems.length}
      />

      <InventoryList
        items={items}
        visibleItems={visibleItems}
        isLoading={isLoading}
        filtersActive={filtersActive}
        onResetFilters={() => { setListingFilter(""); setPhotoFilter(""); setLocationFilter(""); setSearch(""); }}
        onEdit={openEdit}
        onPrepared={(item) => {
          queryClient.invalidateQueries({ queryKey: ["inventory"] });
          queryClient.invalidateQueries({ queryKey: ["portfolio", "cockpit"] });
          setListingItem(item);
        }}
        onMarkSold={(item) => { setSellModal(item); setSellPrice(""); setSellPlatform(""); }}
        onOpenListings={setListingItem}
        onDelete={(item) => deleteMutation.mutate(item.id)}
        revalueMutation={revalueMutation}
        splitMutation={splitMutation}
      />

      {sellModal && (
        <InventorySellDialog
          sellModal={sellModal}
          setSellModal={setSellModal}
          sellPrice={sellPrice}
          setSellPrice={setSellPrice}
          sellDate={sellDate}
          setSellDate={setSellDate}
          sellPlatform={sellPlatform}
          setSellPlatform={setSellPlatform}
          handleSell={handleSell}
          sellMutation={sellMutation}
        />
      )}

      {editModal && (
        <InventoryDetail
          editModal={editModal}
          editForm={editForm}
          setEditForm={setEditForm}
          handleEdit={handleEdit}
          productGroups={productGroups}
          platforms={platforms}
          editRemovedPhotoIds={editRemovedPhotoIds}
          setEditRemovedPhotoIds={setEditRemovedPhotoIds}
          makePrimaryPhotoMutation={makePrimaryPhotoMutation}
          onPhotosChanged={(photos) => applyPhotos(editModal.id, photos)}
          editPhotoEntries={editPhotoEntries}
          appendEditPhotos={appendEditPhotos}
          removeLocalPhoto={removeLocalPhoto}
          setEditPhotoEntries={setEditPhotoEntries}
          closeEditModal={closeEditModal}
          editMutation={editMutation}
        />
      )}

      {addModal && (
        <InventoryAddDialog
          productGroups={productGroups}
          platforms={platforms}
          removeLocalPhoto={removeLocalPhoto}
          editMutation={editMutation}
          addForm={addForm}
          setAddForm={setAddForm}
          handleAdd={handleAdd}
          handleSetNumberChange={handleSetNumberChange}
          lookupLoading={lookupLoading}
          duplicates={duplicates}
          setDuplicates={setDuplicates}
          duplicateTarget={duplicateTarget}
          addStorageLocationConflict={addStorageLocationConflict}
          enteredLocation={locationLabel(addForm)}
          addPhotoEntries={addPhotoEntries}
          appendAddPhotos={appendAddPhotos}
          setAddPhotoEntries={setAddPhotoEntries}
          closeAddModal={closeAddModal}
          addMutation={addMutation}
        />
      )}

      {openListingItem && (
        <ListingManager
          item={openListingItem}
          onClose={() => {
            setListingItem(null);
            setLinkedId(null);
          }}
          onChanged={() => {
            queryClient.invalidateQueries({ queryKey: ["inventory"] });
            queryClient.invalidateQueries({ queryKey: ["portfolio"] });
          }}
        />
      )}

      {googlePhotos && (
        <GooglePhotosModal connectResult={googlePhotos.result} onClose={() => setGooglePhotos(null)} />
      )}

      {photoFirstModal && (
        <PhotoFirstModal
          onClose={() => setPhotoFirstModal(false)}
          onCreated={() => {
            setPhotoFirstModal(false);
            queryClient.invalidateQueries({ queryKey: ["inventory"] });
            queryClient.invalidateQueries({ queryKey: ["productGroups"] });
            queryClient.invalidateQueries({ queryKey: ["portfolio", "cockpit"] });
          }}
        />
      )}
    </div>
  );
}
