"""Application configuration using Pydantic Settings."""

from datetime import date
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Central configuration — all values from .env or environment variables."""

    # ── App ──────────────────────────────────────────────
    app_name: str = "LEGO Arbitrage System"
    app_version: str = "0.2.0"
    # Git-Commit des laufenden Images. scripts/deploy-prod.sh setzt GIT_SHA
    # beim Build (Build-Arg -> ENV im Image); /health meldet ihn als Version,
    # damit nach einem Deploy pruefbar ist, ob der neue Stand wirklich laeuft.
    # Leer (lokal, Tests): /health faellt auf app_version zurueck.
    git_sha: str = ""
    debug: bool = False
    log_level: str = "INFO"
    auto_create_tables_on_startup: bool = False

    # ── Database ─────────────────────────────────────────
    database_url: str = Field(
        default="postgresql+asyncpg://lego:lego_secret@localhost:5432/lego_arbitrage",
        description="Async PostgreSQL connection string",
    )
    database_url_sync: str = Field(
        default="postgresql+psycopg://lego:lego_secret@localhost:5432/lego_arbitrage",
        description="Sync PostgreSQL connection string (for Alembic)",
    )
    database_pool_size: int = 5
    database_max_overflow: int = 10

    # ── Redis ────────────────────────────────────────────
    redis_url: str = "redis://localhost:6379/0"
    cache_ttl_seconds: int = 14400  # 4 hours

    # ── Scraper Settings ─────────────────────────────────
    scraper_delay_min: float = 2.0  # Min seconds between requests
    scraper_delay_max: float = 5.0  # Max seconds between requests
    scraper_max_retries: int = 3
    scraper_timeout: int = 30  # seconds
    proxy_url: str | None = None  # e.g. http://user:pass@proxy:port
    use_stealth_mode: bool = True
    # Detailseiten pro Set und Quelle. Die Angebotsliste kostet einen
    # Request, jede Detailseite einen weiteren — bei einem gaengigen Set
    # sind das schnell dutzende, alle 6 h, mal Watchlist. 0 hebt den
    # Deckel auf (Notausstieg, nicht der Normalfall).
    scraper_detail_max_per_set: int = 10

    # ── eBay Settings ────────────────────────────────────
    ebay_sold_lookback_days: int = 60
    ebay_outlier_threshold: float = 0.30  # ±30% from median
    ebay_min_sold_items: int = 5  # Minimum sold items for reliable data

    # ── eBay Sell API (eigene Inserate, Nachtrag ADR 0002 vom 02.11.2026) ──
    # Alles NUR aus backend/.env (0600), nie aus app_settings, Repo oder Tickets.
    # Ablauf und Einrichtung: docs/ebay.md. Ohne Client-ID, Secret und
    # Refresh-Token ist die Anbindung aus; die App zeigt dann keinen Knopf.
    ebay_environment: str = Field(default="sandbox", pattern=r"^(sandbox|production)$")
    # Schreib-Schalter, unabhaengig von der Umgebung: Solange er an ist, baut und
    # loggt die App nur die Daten. Auch ausgeschaltet geht ein Schreibzugriff nur
    # mit Bestaetigung je Aktion raus (`EbayClient.guard_write`).
    ebay_dry_run: bool = True
    ebay_client_id: str | None = None
    ebay_client_secret: str | None = None
    # RuName ("eBay Redirect URL name") aus dem Developer-Portal, kein Secret.
    ebay_runame: str | None = None
    ebay_refresh_token: str | None = None
    ebay_marketplace_id: str = "EBAY_DE"
    # Lagerort fuer die Inventory API (Pflicht fuer publishOffer). Nur PLZ und
    # Ort, keine Strasse: eBay zeigt den Artikelstandort oeffentlich an.
    ebay_location_key: str = "lego-arbitrage"
    ebay_location_postal_code: str | None = None
    ebay_location_city: str | None = None
    # Geschaeftsrichtlinien. Leer = beim Einstellen per Name suchen
    # (`ebay_policy_name`), angelegt von `python -m app.tools.ebay_setup policies`.
    ebay_fulfillment_policy_id: str | None = None
    ebay_payment_policy_id: str | None = None
    ebay_return_policy_id: str | None = None
    ebay_policy_name: str = "Lego-Arbitrage"
    # Was der Kaeufer laut angelegter Versand-Richtlinie zahlt (DHL Paket, Inland).
    # Was der Versand kostet, rechnet app/services/shipping.py aus der Preistabelle.
    ebay_shipping_cost: float = 6.99
    # eBay-Kategorie "LEGO Komplettsets & Packs" (gleiche ID auf .de und .com).
    ebay_lego_category_id: str = "19006"
    # Verkaufsabgleich: wie weit getOrders beim ersten Lauf zurueckschaut und
    # wie lange beendete Angebote noch auf spaete Bestellungen geprueft werden.
    ebay_order_lookback_days: int = 30

    # ── Market Analysis ──────────────────────────────────
    # Source weights for market consensus price
    weight_ebay_sold: float = 0.40
    weight_brickeconomy: float = 0.30
    weight_idealo: float = 0.20
    weight_brickmerge: float = 0.10
    # Ohne Wirkung, absichtlich behalten: EBAY_ACTIVE steht in
    # EXCLUDED_FROM_CONSENSUS und erreicht den Konsens gar nicht mehr, weil es
    # Angebotspreise misst statt Verkaeufe. Das Feld bleibt trotzdem stehen,
    # weil `Settings` auf `extra="forbid"` steht: ein WEIGHT_EBAY_ACTIVE in
    # einer .env wuerde den Start sonst mit einem ValidationError abbrechen.
    # (Ein app_settings-Eintrag koennte das nicht — die Tabelle wird nirgends
    # gegen diese Klasse validiert.)
    weight_ebay_active: float = 0.15
    # Price divergence warning threshold
    price_divergence_warning: float = 0.20  # 20%

    # ── eBay Fee Structure (Germany, 2026) ───────────────
    # Nur fuer Deal-Bewertung und realisierten Gewinn. Die Kosten-Untergrenze
    # nimmt die Gebuehren des Verkaufsmodus (app/services/sales_mode.py).
    ebay_provision_rate: float = 0.129  # 12.9%
    ebay_provision_fixed: float = 0.35  # €
    ebay_payment_rate: float = 0.019  # 1.9%
    ebay_payment_fixed: float = 0.35  # €
    catawiki_buyer_fee_rate: float = 0.09  # 9%
    catawiki_buyer_fee_fixed: float = 3.0  # EUR

    # ── Shipping Cost Matrix (€) ─────────────────────────
    shipping_small: float = 6.50  # <30cm
    shipping_medium: float = 12.50  # 30-50cm
    shipping_large: float = 21.50  # 50-70cm
    shipping_xlarge: float = 32.50  # >70cm

    # ── ROI Thresholds by Category ───────────────────────
    min_roi_fresh: float = 30.0  # 0-1 years
    min_roi_sweet_spot: float = 15.0  # 2-4 years
    min_roi_established: float = 12.0  # 5-7 years
    min_roi_vintage: float = 20.0  # 8-11 years
    min_roi_legacy: float = 25.0  # 12+ years

    # ── Risk Score Limits ────────────────────────────────
    max_risk_score_go: int = 6  # Max risk for GO recommendation
    max_risk_score_go_star: int = 5  # Max risk for GO ⭐

    # ── KI-Anbindung (Foto-Analyse + Anzeigentexte) ──────
    # Key NUR aus .env, nie aus app_settings
    ai_provider: str = "claude"
    ai_model: str = "claude-opus-5"
    anthropic_api_key: str | None = None

    # ── AI Agent (Phase 3) ───────────────────────────────
    anthropic_model_analysis: str = "claude-sonnet-4-20250514"
    anthropic_model_simple: str = "claude-haiku-4-5-20251001"
    ai_monthly_budget_eur: float = 100.0

    # ── Telegram Bot ─────────────────────────────────────
    # Token NUR aus backend/.env, nie aus app_settings (#46).
    telegram_bot_token: str | None = None
    telegram_chat_id: str | None = None
    telegram_alert_on_go_only: bool = True
    # Knöpfe "Gekauft"/"Abgelehnt" im Deal-Alert: der API-Prozess holt die
    # Klicks per getUpdates ab (Webhook bräuchte HTTPS von außen). Aus, wenn ein
    # anderer Dienst denselben Bot abfragt, sonst antwortet Telegram 409.
    telegram_callback_polling: bool = True
    # Adresse, unter der das Handy die App erreicht, z. B. http://victus.<tailnet>.ts.net/lego.
    # Ohne sie fehlt im Alert der Knopf "Im Checker öffnen".
    app_public_url: str | None = None

    # ── Ziele (Memory projekt-ziel, Stand 20.10.2026) ───
    # Zaehler in App, Wochen-Digest und Laufprotokoll rechnen dagegen.
    goal_listed: int = 30  # Lego-Posten inseriert
    goal_sold: int = 15  # Lego-Posten verkauft
    goal_deals_per_week: int = 3  # gepruefte, kaufbare Deals
    goal_deadline: date = date(2026, 12, 1)

    # ── Email Notifications ──────────────────────────────
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_user: str | None = None
    smtp_password: str | None = None
    notification_email: str | None = None

    # ── Zugaenge fuer Scans (#46) ────────────────────────
    # NUR aus backend/.env, nie aus app_settings (app/runtime_settings.py).
    catawiki_cookie_header: str | None = None
    bricklink_cookie_header: str | None = None
    # Gemeinsames Token mit dem Catawiki-Heimscanner, mindestens 24 Zeichen.
    remote_scan_token: str | None = None

    # ── Dashboard Auth ─────────────────────────────────────
    dashboard_password: str | None = None
    session_secret: str | None = None
    session_cookie_secure: bool = True
    session_cookie_samesite: str = "lax"
    # Prod laeuft unter /lego auf demselben Host wie andere Apps: dort
    # SESSION_COOKIE_PATH=/lego, sonst geht das Cookie an jede App des Hosts.
    # Der Browser vergleicht mit dem Pfad, den er aufruft (/lego/api/...);
    # dass Caddy das Praefix vor dem Backend abschneidet, spielt keine Rolle.
    session_cookie_path: str = Field(default="/", pattern=r"^/[^;\s]*$")
    # Fremde Origins, die die API mit Cookie aufrufen duerfen (CORS) und deren
    # schreibende Aufrufe der Origin-Guard durchlaesst (app/security/origin_guard.py).
    # Kommagetrennt, z. B. "https://lego.example.org". Leer = nur der eigene
    # Origin: Prod liefert Frontend und API unter demselben Origin aus, lokal
    # leitet der Vite-Dev-Server /api weiter (auch same-origin).
    cors_allowed_origins: str = ""

    # ── Media / Uploads ─────────────────────────────────
    media_root: Path = Path("data")
    inventory_photo_max_count: int = 8
    inventory_photo_max_bytes: int = 8 * 1024 * 1024
    inventory_photo_max_dimension: int = 1600
    inventory_photo_jpeg_quality: int = 82

    # ── Katalog (Ticket #53, docs/rebrickable.md) ───────
    # Key NUR aus backend/.env. Ohne Key antwortet der Mock mit drei Sets und
    # die App zeigt keinen Knopf fuer das offizielle Bild.
    rebrickable_api_key: str | None = None

    # ── Google-Fotos-Picker (Ticket #42, Anleitung docs/google-fotos-picker.md) ──
    # Client-ID und -Secret legt Sebastian in der Google Cloud Console an; sie
    # stehen nur in backend/.env (0600). Ohne beide bleibt die Funktion aus.
    google_photos_client_id: str | None = None
    google_photos_client_secret: str | None = None
    # Muss exakt so beim OAuth-Client eingetragen sein. Google erlaubt fuer
    # Web-Clients ohne HTTPS nur localhost, keine LAN-IP.
    google_photos_redirect_uri: str = "http://localhost/lego/api/google-photos/auth/callback"
    # Wohin der Browser nach der Anmeldung zurueckspringt (Frontend-Pfad).
    google_photos_return_path: str = Field(default="/lego/inventar", pattern=r"^/([^/\s]\S*)?$")
    # Eingang/neu im Container (docker-compose.prod.yml bindet ihn ein) und der
    # Ledger der schon geladenen Google-IDs (unter MEDIA_ROOT, nicht im Eingang).
    eingang_neu_dir: Path | None = None

    # ── Scheduling ───────────────────────────────────────
    scrape_interval_hours: int = 6  # How often to run full scrape
    analysis_interval_minutes: int = 30  # How often to analyze new offers

    # ── Pipeline Health Monitoring ───────────────────────
    heartbeat_enabled: bool = True  # Run the hourly pipeline-health watchdog
    heartbeat_realert_hours: int = 6  # Min hours between repeat alerts per task

    model_config = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "case_sensitive": False,
        "hide_input_in_errors": True,  # Fehlertexte nennen den Schluessel, nicht den Wert
    }

    @property
    def cors_origin_list(self) -> list[str]:
        """CORS_ALLOWED_ORIGINS als Liste, ohne Leereintraege und Schraegstrich am Ende."""
        return [o.strip().rstrip("/") for o in self.cors_allowed_origins.split(",") if o.strip()]

    @property
    def build_version(self) -> str:
        """Version fuer /health und /: der Git-SHA des Images, sonst app_version."""
        return self.git_sha.strip() or self.app_version


# Felder mit Zugangsdaten. Ihre Werte schwaerzt app/logging_setup.py in jeder
# Logzeile; tests/test_secret_settings.py haelt die Liste vollstaendig.
SECRET_FIELDS = (
    "telegram_bot_token",
    "catawiki_cookie_header",
    "bricklink_cookie_header",
    "remote_scan_token",
    "ebay_client_secret",
    "ebay_refresh_token",
    "anthropic_api_key",
    "rebrickable_api_key",
    "google_photos_client_secret",
    "smtp_password",
    "dashboard_password",
    "session_secret",
)


# Singleton
settings = Settings()
