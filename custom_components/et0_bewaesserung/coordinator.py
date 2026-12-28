"""DataUpdateCoordinator für die ET0-Bewässerungsintegration."""

from __future__ import annotations

import logging
from datetime import date, timedelta

from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.config_entries import ConfigEntry
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_change,
)
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

from .const import (
    DOMAIN,
    STORAGE_VERSION,
    STORAGE_KEY,
    CONF_TEMP_MAX_ENTITY,
    CONF_TEMP_MIN_ENTITY,
    CONF_HUMIDITY_MEAN_ENTITY,
    CONF_WIND_MEAN_ENTITY,
    CONF_PV_YIELD_ENTITY,
    CONF_WEATHER_ENTITY,
    CONF_LATITUDE,
    CONF_ELEVATION,
    CONF_KWP,
    CONF_PERFORMANCE_RATIO,
    CONF_PV_TILT,
    DEFAULT_PV_TILT,
    CONF_PV_AZIMUTH,
    DEFAULT_PV_AZIMUTH,
    CONF_UPDATE_TIME,
    DEFAULT_UPDATE_TIME,
    ALBEDO,
    SUBENTRY_TYPE_ZONE,
    CONF_ZONE_NAME,
    CONF_ZONE_KC,
    CONF_ZONE_DRIP_RATE,
    CONF_ZONE_MIN_DAYS,
    CONF_ZONE_MIN_DEFICIT_MM,
    CONF_ZONE_FIELD_CAPACITY,
    CONF_ZONE_IRRIGATION_EFFICIENCY,
    DEFAULT_ZONE_KC,
    DEFAULT_ZONE_DRIP_RATE,
    DEFAULT_ZONE_MIN_DAYS,
    DEFAULT_ZONE_MIN_DEFICIT_MM,
    DEFAULT_ZONE_FIELD_CAPACITY,
    DEFICIT_FLOOR_RATIO,
    DEFAULT_ZONE_IRRIGATION_EFFICIENCY,
    ZONE_RUNTIME_KEYS,
    CONF_RAIN_SKIP_ENABLED,
    CONF_RAIN_SKIP_THRESHOLD,
    DEFAULT_RAIN_SKIP_ENABLED,
    DEFAULT_RAIN_SKIP_THRESHOLD,
    CONF_RAIN_SENSOR,
    CONF_RAIN_EFFECTIVENESS,
    DEFAULT_RAIN_EFFECTIVENESS,
    RETRY_DELAY_MINUTES,
    MAX_RETRIES,
    DIAGNOSE_MODE,
    FALLBACK_MAX_AGE_HOURS,
    START_WAIT_MINUTES,
    CONF_FROST_LOOKAHEAD_DAYS,
    DEFAULT_FROST_LOOKAHEAD_DAYS,
    CONF_FROST_THRESHOLD,
    DEFAULT_FROST_THRESHOLD,
    CONF_SPRING_EARLIEST_DATE,
    CONF_SPRING_LATEST_DATE,
    DEFAULT_SPRING_EARLIEST_DATE,
    DEFAULT_SPRING_LATEST_DATE,
)
from .et0 import calculate_et0, calculate_etc
from .entscheidung import entscheide_zonen
from .health import MAX_HOURS_WITHOUT_CALC, evaluate_health
from .saison import forecast_complete, in_spring_window

_LOGGER = logging.getLogger(__name__)


class Et0Coordinator(DataUpdateCoordinator):
    """Koordiniert die tägliche ET0-Berechnung und die Wasserbilanz je Zone."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(hass, _LOGGER, name=DOMAIN, update_interval=None)
        self.entry = entry
        # Wird in __init__.py.async_setup_entry gesetzt, BEVOR die
        # Plattformen geladen werden - dort wird auch das Hauptgerät
        # explizit angelegt. Zonen-Entities nutzen diese ID als
        # via_device_id.
        self.main_device_id: str | None = None
        self._store = Store(hass, STORAGE_VERSION, f"{STORAGE_KEY}_{entry.entry_id}")
        # --- Datenmodell (seit v1.4.0, ersetzt die additive Buchung + Tages-Sperre) ---
        # Global: _season_et0_carry/_today_et0 bilden KEINE Bilanz mehr,
        #          sondern die reine kumulierte ET0-Verdunstung seit
        #          Saisonstart (Statistik). Zurückgesetzt nur beim
        #          Saisonwechsel - die Bewässerung nutzt ausschließlich die
        #          zonenspezifischen Werte unten.
        # Zonen: carry = aufgelaufenes Defizit ABGESCHLOSSENER Tage, abzüglich
        #          Bewässerung. Das ist die Basis für die morgendliche Bewässerung.
        # today  = ETc minus Niederschlag des LAUFENDEN Tages. Wird bei jeder
        #          Berechnung ÜBERSCHRIEBEN, nie addiert -> beliebig oft
        #          wiederholbar ohne Verfälschung (idempotent). Genau deshalb
        #          ist keine Tages-Sperre mehr nötig.
        # current_day = auf welchen Kalendertag sich "today" bezieht. Beim
        #          Tageswechsel wandert today in carry (Rollover).
        self._season_et0_carry = 0.0
        self._today_et0 = 0.0
        self._zone_carry: dict[str, float] = {}
        self._zone_today: dict[str, float] = {}
        # Betriebswerte je Zone, die über number-Entities verstellt werden
        # (Mindestdefizit, Mindestabstand). Form: {zone_id: {key: wert}}.
        # Gehört dem Coordinator und nicht der Entity, weil die Werte schon
        # beim ersten Lauf gebraucht werden - der läuft in
        # async_setup_entry, BEVOR die Plattformen geladen sind. Dasselbe
        # Muster wie beim Saison-Schalter: der Zustand liegt im Store, die
        # Entity ist nur die Bedienoberfläche dafür.
        self._zone_runtime: dict[str, dict[str, float]] = {}
        self._current_day: str | None = None
        self._last_known_values: dict[str, dict] = {}
        self._fallback_used_this_run: set[str] = set()
        self._last_watered: dict[str, dict] = {}
        self._season_active: bool = True
        self._equipment_stored: bool = False
        self._frost_warning_active: bool = False
        self._spring_ready_active: bool = False
        self._unsub_time = None
        self._unsub_retry = None
        self._unsub_rollover = None
        self._last_success: str | None = None
        self._last_day_gap: int = 1
        # Fehlertext, wenn der letzte TAGESLAUF nach allen Versuchen
        # gescheitert ist. Bleibt bis zur nächsten erfolgreichen Berechnung.
        self._daily_run_error: str | None = None
        # Konfigurierte Messquellen, die in Folge komplett ausgefallen sind
        # (kein Live-Wert UND kein brauchbarer Cache) und deshalb durch eine
        # fachlich schlechtere Ersatzquelle vertreten werden. Gezählt wird
        # NUR im Tageslauf: Neustarts und manuelle Läufe sagen nichts
        # darüber, wie lange eine Quelle schon ausfällt.
        # Form: {"niederschlag": {"count": 2, "entity_id": ..., "ersatz": ...}}
        self._source_degraded: dict[str, dict] = {}
        self._health: dict = {"status": "ok", "issues": []}
        self._known_issue_ids: set[str] = set()
        # Regen-/Frost-Skip: HEUTE ist der über den Rollover fixierte,
        # stabile Wert (bleibt für den ganzen Tag gleich, egal ob eine Zone
        # morgens oder abends gießt). MORGEN wird bei jeder Berechnung frisch
        # ermittelt und übernimmt beim nächsten Tageswechsel die Rolle von
        # HEUTE - exakt dasselbe Prinzip wie carry/today bei der Bilanz.
        self._rain_skip_today: bool = False
        self._rain_skip_tomorrow: bool = False
        self._frost_skip_today: bool = False
        self._frost_skip_tomorrow: bool = False
        # --- Startphase (siehe async_start) ---
        # Solange True, ist noch keine Berechnung seit dem Laden versucht.
        self._waiting_for_sources: bool = True
        # Der Tageslauf fiel in die Startphase und wird danach nachgeholt.
        self._daily_run_pending: bool = False
        self._is_start_run: bool = False
        self._is_daily_run: bool = False
        self._unsub_started = None
        self._unsub_sources = None
        self._unsub_wait_timeout = None

    async def async_setup(self) -> None:
        """Lädt gespeicherte Werte und registriert den täglichen Trigger."""
        stored = await self._store.async_load()
        if stored:
            self._last_known_values = stored.get("last_known_values", {})
            self._last_watered = {
                str(k): v for k, v in stored.get("last_watered", {}).items()
            }
            self._last_success = stored.get("last_success")
            self._last_day_gap = stored.get("last_day_gap", 1)
            self._daily_run_error = stored.get("daily_run_error")
            self._source_degraded = stored.get("source_degraded", {})
            self._season_active = stored.get("season_active", True)
            self._equipment_stored = stored.get("equipment_stored", False)
            self._frost_warning_active = stored.get("frost_warning_active", False)
            self._spring_ready_active = stored.get("spring_ready_active", False)
            self._rain_skip_today = stored.get("rain_skip_today", False)
            self._rain_skip_tomorrow = stored.get("rain_skip_tomorrow", False)
            self._frost_skip_today = stored.get("frost_skip_today", False)
            self._frost_skip_tomorrow = stored.get("frost_skip_tomorrow", False)

            # --- Format-Erkennung über drei Storage-Generationen ---
            # v1.5.0+ : season_et0_carry / zone_carry
            # v1.4.0  : carry_deficit    / zone_carry   (nur umbenannt!)
            # <=v1.3.x: deficit          / zone_deficits (additives Altformat)
            # Wichtig: v1.4.0 und v1.5.0 unterscheiden sich NUR im Namen des
            # globalen Schlüssels - die Zonendaten liegen in beiden unter
            # "zone_carry". Wer das übersieht, verliert beim Update genau
            # diese Zonendaten (Bug in 1.5.0/1.6.0, hier behoben).
            self._season_et0_carry = stored.get("season_et0_carry", 0.0)
            self._today_et0 = stored.get("today_et0", 0.0)
            self._zone_carry = {
                str(k): v for k, v in stored.get("zone_carry", {}).items()
            }
            self._zone_today = {
                str(k): v for k, v in stored.get("zone_today", {}).items()
            }
            self._zone_runtime = {
                str(k): dict(v)
                for k, v in stored.get("zone_runtime", {}).items()
            }
            self._current_day = stored.get("current_day")

        update_time = self._get_config(CONF_UPDATE_TIME, DEFAULT_UPDATE_TIME)
        # Robust gegen "HH:MM" (z.B. von einem Zeit-Picker ohne Sekunden) und
        # "HH:MM:SS" - Sekunden fehlen einfach auf 0 ergänzen.
        time_parts = str(update_time).split(":")
        h = int(time_parts[0])
        m = int(time_parts[1])
        s = int(time_parts[2]) if len(time_parts) > 2 else 0

        if DIAGNOSE_MODE:
            _LOGGER.warning(
                "ET0 Bewässerung läuft im DIAGNOSE-MODUS: stündlich zu Minute "
                ":%02d:%02d statt nur einmal täglich um %s. Zum Zurückstellen "
                "DIAGNOSE_MODE in const.py auf False setzen!",
                m,
                s,
                update_time,
            )
            self._unsub_time = async_track_time_change(
                self.hass, self._handle_scheduled_update, minute=m, second=s
            )
        else:
            self._unsub_time = async_track_time_change(
                self.hass, self._handle_scheduled_update, hour=h, minute=m, second=s
            )

        # --- Mitternachts-Rollover ---
        # ZWINGEND nötig: Ohne diesen Timer wandert der Beitrag des
        # abgelaufenen Tages erst beim NÄCHSTEN Berechnungslauf (23:09) nach
        # carry - die Bewässerung um ~5 Uhr würde bis dahin mit einem einen
        # Tag alten Defizit arbeiten. Läuft kurz nach Mitternacht, damit die
        # Gieß-Automation am Morgen den aktuellen Wert vorfindet.
        self._unsub_rollover = async_track_time_change(
            self.hass, self._handle_midnight_rollover, hour=0, minute=0, second=30
        )

    @callback
    def _handle_midnight_rollover(self, now) -> None:
        self.hass.async_create_task(self._async_do_midnight_rollover())

    async def _async_do_midnight_rollover(self) -> None:
        """Schiebt den Tagesbeitrag nach carry und aktualisiert die Sensoren.

        Bewusst OHNE Neuberechnung: Um Mitternacht steht der PV-Ertrag auf 0,
        eine ET0-Berechnung würde hier unbrauchbare Werte liefern. Es werden
        nur die vorhandenen Werte umgebucht.
        """
        if self._rollover_if_needed():
            await self._persist()
            # Sensoren mit dem umgebuchten Stand aktualisieren, ohne die
            # ET0-Werte neu zu berechnen
            if self.data:
                new_data = dict(self.data)
                # Die gestrige Prognose für "morgen" ist jetzt die für heute.
                new_data["forecast_precip_today_mm"] = new_data.get(
                    "forecast_precip_tomorrow_mm"
                )
                new_data["forecast_precip_tomorrow_mm"] = None
                self.async_set_updated_data(self._apply_balance(new_data))

    # ------------------------------------------------------------------
    # Startphase
    # ------------------------------------------------------------------
    # Beim Laden der Integration ist HA mitten im Hochfahren. Template-
    # Sensoren (z.B. sensor.regen_24h) stehen bis EVENT_HOMEASSISTANT_START
    # auf "unknown", egal in welcher Reihenfolge die Integrationen laden -
    # after_dependencies hilft dagegen nicht. Bis 2.2.1 wurde trotzdem sofort
    # gerechnet: Warnungen im Log, Ersatzwerte in der Bilanz, und nach drei
    # Neustarts eine Reparaturmeldung über eine völlig gesunde Quelle.
    #
    # Deshalb: gespeicherten Stand anzeigen, auf HA und die Quellen warten,
    # dann genau einmal rechnen.

    async def async_start(self) -> None:
        """Stellt den gespeicherten Stand her - vor dem Laden der Plattformen.

        Holt auch einen verpassten Tageswechsel nach. Das darf nicht an der
        Berechnung hängen: Fehlt nachts der PV-Ertrag, scheitert sie, und die
        Bewässerung am Morgen würde mit dem Defizit von vorgestern arbeiten.
        """
        if self._rollover_if_needed():
            await self._persist()
        self.async_set_updated_data(self._build_stored_result())

        # Neuladen im laufenden Betrieb (z.B. nach einer Optionsänderung):
        # Sind alle Quellen da, gibt es nichts abzuwarten.
        if self.hass.state is CoreState.running and not self._missing_sources():
            self._waiting_for_sources = False
            await self._run_start_calculation()

    @callback
    def async_wait_for_sources(self) -> None:
        """Startet das Warten auf die Quellen - nach dem Laden der Plattformen."""
        if self._waiting_for_sources:
            self._unsub_started = async_at_started(self.hass, self._handle_started)

    @callback
    def _handle_started(self, _hass: HomeAssistant) -> None:
        # Einmal-Listener, ab hier von HA selbst entfernt.
        self._unsub_started = None
        self._unsub_sources = async_track_state_change_event(
            self.hass, self._source_entities(), self._handle_source_change
        )
        self._unsub_wait_timeout = async_call_later(
            self.hass, START_WAIT_MINUTES * 60, self._handle_wait_timeout
        )
        self._handle_source_change()

    @callback
    def _handle_source_change(self, _event=None) -> None:
        if self._missing_sources():
            return
        self._stop_waiting()
        self.hass.async_create_task(self._run_start_calculation())

    @callback
    def _handle_wait_timeout(self, _now) -> None:
        """Wartezeit abgelaufen: mit dem rechnen, was da ist.

        Der Listener auf die Quellen bleibt aktiv, damit einmal nachgerechnet
        wird, sobald auch die letzte liefert.
        """
        self._unsub_wait_timeout = None
        self._waiting_for_sources = False
        _LOGGER.info(
            "%s Minuten nach dem Start fehlen noch Quellen (%s) - rechne mit "
            "den verfügbaren Werten",
            START_WAIT_MINUTES,
            ", ".join(self._missing_sources()),
        )
        self.hass.async_create_task(self._run_start_calculation())

    @callback
    def _stop_waiting(self) -> None:
        self._waiting_for_sources = False
        for name in ("_unsub_started", "_unsub_sources", "_unsub_wait_timeout"):
            if unsub := getattr(self, name):
                unsub()
                setattr(self, name, None)

    async def _run_start_calculation(self) -> None:
        if self._daily_run_pending:
            self._daily_run_pending = False
            await self._run_scheduled_with_retry(attempt=1)
            return
        self._is_start_run = True
        try:
            await self.async_refresh()
        finally:
            self._is_start_run = False

    def _source_entities(self) -> list[str]:
        """Alle konfigurierten Eingangs-Entities."""
        return [
            entity_id
            for key in (
                CONF_TEMP_MAX_ENTITY,
                CONF_TEMP_MIN_ENTITY,
                CONF_HUMIDITY_MEAN_ENTITY,
                CONF_WIND_MEAN_ENTITY,
                CONF_PV_YIELD_ENTITY,
                CONF_RAIN_SENSOR,
                CONF_WEATHER_ENTITY,
            )
            if (entity_id := self._get_config(key))
        ]

    def _missing_sources(self) -> list[str]:
        """Konfigurierte Quellen, die gerade keinen Wert liefern."""
        missing = []
        for entity_id in self._source_entities():
            state = self.hass.states.get(entity_id)
            if state is None or state.state in ("unknown", "unavailable"):
                missing.append(entity_id)
        return missing

    # ------------------------------------------------------------------
    # Bilanz -> Anzeige und Freigabe
    # ------------------------------------------------------------------

    def _stored_state_is_fresh(self) -> bool:
        """Darf nach dem gespeicherten Stand gegossen werden?

        Defizit und Skips sind persistiert und genau die Werte, mit denen
        auch der normale Mitternachts-Rollover arbeitet. Älter als ein
        Tageslauf dürfen sie aber nicht sein. Das Datum wird zusätzlich
        geprüft, weil der Skip für "morgen" nur einen Tag weit reicht.
        """
        last = dt_util.parse_datetime(self._last_success or "")
        if last is None:
            return False
        now = dt_util.now()
        return (
            now - last <= timedelta(hours=MAX_HOURS_WITHOUT_CALC)
            and (now.date() - last.astimezone(now.tzinfo).date()).days <= 1
        )

    def _zone_balance(self, zone: dict, release: bool = True) -> dict:
        """Defizit, Freigabe und Dauer einer Zone aus dem aktuellen Zustand.

        EINZIGE Stelle, an der die Gieß-Freigabe entsteht - für Berechnung,
        Rollover, Start und Rückmeldung nach dem Gießen.
        release=False sperrt unabhängig von der Bilanz.
        """
        zid = zone["id"]
        # Basis fürs Gießen = abgeschlossene Tage. Der laufende Tag ist erst
        # am Abend vollständig und fließt beim Rollover ein.
        carry = self._zone_carry.get(zid, 0.0)
        today = self._zone_today.get(zid, 0.0)
        min_interval_ok, days_since = self._min_interval_status(
            zid, zone["min_days"]
        )
        min_deficit_ok = carry >= zone["min_deficit_mm"]
        # Die Saison gehört in DIESE Freigabe, nicht nur in die Bedingungen
        # der Dispatcher-Automation: Die Berechnung läuft während der Pause
        # weiter, und ein automation.trigger ohne skip_condition würde einer
        # Freigabe bei abgeschalteter Saison folgen.
        allowed = (
            release
            and self._season_active
            and not self._rain_skip_today
            and not self._frost_skip_today
            and min_interval_ok
            and min_deficit_ok
        )
        # Auszubringende BRUTTO-Menge: Ein Teil erreicht die Wurzelzone nie
        # (Windabdrift, Verdunstung, ungleiche Verteilung). Um X mm zu
        # decken, muss X / Wirkungsgrad ausgebracht werden.
        efficiency = zone["irrigation_efficiency"]
        gross_mm = max(carry, 0.0) / (efficiency if efficiency > 0 else 1.0)
        watered = self._last_watered.get(zid, {})
        return {
            "name": zone["name"],
            "deficit": round(carry, 2),
            "gross_mm": round(gross_mm, 2),
            "deficit_running": round(
                max(carry + today, self._deficit_floor(zid)), 2
            ),
            "today_contribution_mm": round(today, 2),
            "duration_min": (
                round(gross_mm / zone["drip_rate"], 1)
                if allowed and zone["drip_rate"] > 0
                else 0.0
            ),
            "rain_skip": self._rain_skip_today,
            "frost_skip": self._frost_skip_today,
            "min_interval_ok": min_interval_ok,
            "days_since_watered": days_since,
            "min_deficit_ok": min_deficit_ok,
            "watering_allowed": allowed,
            "last_watered_timestamp": watered.get("timestamp"),
            "last_watered_amount_mm": watered.get("amount_mm"),
        }

    def _apply_balance(self, data: dict) -> dict:
        """Zieht Bilanz, Saison und Skips in ein vorhandenes Ergebnis nach.

        Für alle Änderungen OHNE neue Berechnung. Wichtig, weil eine
        Neuberechnung scheitern kann (nachts fehlt der PV-Ertrag): Ohne
        diesen Schritt stünde eine gerade gegossene Zone weiter auf
        "erlaubt".
        """
        from_store = data.get("et0") is None
        release = not from_store or self._stored_state_is_fresh()
        data.update(
            {
                "season_et0_sum": round(
                    self._season_et0_carry + self._today_et0, 2
                ),
                "today_contribution_global": round(self._today_et0, 2),
                "current_day": self._current_day,
                "rain_expected": self._rain_skip_today,
                "frost_imminent": self._frost_skip_today,
                "rain_skip_tomorrow": self._rain_skip_tomorrow,
                "frost_skip_tomorrow": self._frost_skip_tomorrow,
                "season_active": self._season_active,
                "equipment_stored": self._equipment_stored,
                "frost_warning_active": self._frost_warning_active,
                "spring_ready_active": self._spring_ready_active,
                "release_possible": release,
            }
        )
        old_zones = data.get("zones") or {}
        data["zones"] = {
            zone["id"]: {
                "etc": None,
                **old_zones.get(zone["id"], {}),
                **self._zone_balance(zone, release),
            }
            for zone in self.get_zone_definitions()
        }
        return self._apply_zone_decisions(data)

    @callback
    def _publish_balance(self) -> None:
        if self.data:
            self.async_set_updated_data(self._apply_balance(dict(self.data)))

    def async_unload(self) -> None:
        self._stop_waiting()
        if self._unsub_time:
            self._unsub_time()
        if self._unsub_retry:
            self._unsub_retry()
        if self._unsub_rollover:
            self._unsub_rollover()

    @callback
    def _handle_scheduled_update(self, now) -> None:
        if self._waiting_for_sources:
            # HA fährt gerade hoch - der Tageslauf folgt, sobald die Quellen
            # da sind, statt mit Ersatzwerten einen Ausfall zu zählen.
            self._daily_run_pending = True
            return
        self.hass.async_create_task(self._run_scheduled_with_retry(attempt=1))

    async def _run_scheduled_with_retry(self, attempt: int) -> None:
        """Führt den geplanten Tageslauf aus und versucht es bei Fehlern erneut.

        Ohne das würde z.B. ein HA-Neustart genau um 23:30 (Update, Stromausfall)
        dazu führen, dass eine Quelle kurzzeitig 'unavailable' ist, die Berechnung
        fehlschlägt und der ganze Tag stillschweigend ausgelassen wird.
        """
        self._is_daily_run = True
        try:
            await self.async_refresh()
        finally:
            self._is_daily_run = False
        if self.last_update_success:
            _LOGGER.info(
                "Planmäßige ET0-Berechnung erfolgreich (Versuch %s) - "
                "ET0=%.2f mm, Niederschlagsquelle=%s",
                attempt,
                (self.data or {}).get("et0", -1),
                (self.data or {}).get("precipitation_source", "?"),
            )
            return

        if attempt >= MAX_RETRIES:
            _LOGGER.error(
                "ET0-Berechnung nach %s Versuchen weiterhin fehlgeschlagen - "
                "heutiger Lauf wird ausgelassen. Ursache: %s",
                attempt,
                self.last_exception,
            )
            self._daily_run_error = str(self.last_exception)
            await self._persist()
            if self.data:
                data = dict(self.data)
                self._evaluate_health(data)
                self.async_set_updated_data(data)
            return

        _LOGGER.warning(
            "ET0-Berechnung fehlgeschlagen (Versuch %s/%s) - nächster Versuch in "
            "%s Minuten. Ursache: %s",
            attempt,
            MAX_RETRIES,
            RETRY_DELAY_MINUTES,
            self.last_exception,
        )

        async def _retry(_now) -> None:
            await self._run_scheduled_with_retry(attempt + 1)

        self._unsub_retry = async_call_later(
            self.hass, RETRY_DELAY_MINUTES * 60, _retry
        )

    def _get_config(self, key: str, default=None):
        """Liest eine Einstellung des HAUPT-Eintrags.

        Options haben Vorrang vor data, damit spätere Änderungen über
        "Konfigurieren" greifen. Zonen-Einstellungen laufen NICHT hierüber,
        die stehen seit v2.0.0 in den jeweiligen Subentries (siehe
        get_zone_definitions).
        """
        return self.entry.options.get(key, self.entry.data.get(key, default))

    async def _persist(self) -> None:
        """Speichert den kompletten persistenten Zustand an einer Stelle."""
        await self._store.async_save(
            {
                "season_et0_carry": self._season_et0_carry,
                "today_et0": self._today_et0,
                "zone_carry": self._zone_carry,
                "zone_today": self._zone_today,
                "zone_runtime": self._zone_runtime,
                "current_day": self._current_day,
                "last_known_values": self._last_known_values,
                "last_watered": self._last_watered,
                "last_success": self._last_success,
                "last_day_gap": self._last_day_gap,
                "daily_run_error": self._daily_run_error,
                "source_degraded": self._source_degraded,
                "season_active": self._season_active,
                "equipment_stored": self._equipment_stored,
                "frost_warning_active": self._frost_warning_active,
                "spring_ready_active": self._spring_ready_active,
                "rain_skip_today": self._rain_skip_today,
                "rain_skip_tomorrow": self._rain_skip_tomorrow,
                "frost_skip_today": self._frost_skip_today,
                "frost_skip_tomorrow": self._frost_skip_tomorrow,
            }
        )

    def _rollover_if_needed(self) -> bool:
        """Schiebt beim Tageswechsel "today" nach "carry".

        Wird bei JEDER Berechnung aufgerufen (nicht per Timer), damit ein
        verpasster Mitternachts-Zeitpunkt - z.B. weil HA gerade neu startete,
        ein Update lief oder der Strom weg war - beim nächsten Lauf
        automatisch nachgeholt wird. Genau dieses Ausfallrisiko war der
        Hauptkritikpunkt am reinen Timer-Ansatz.
        """
        today_iso = date.today().isoformat()
        if self._current_day == today_iso:
            return False

        if self._current_day is not None:
            # Wie viele Tage liegen zwischen dem letzten gebuchten Tag und
            # heute? 1 = normal, >1 = Buchungslücke (HA war aus, Timer fehlte)
            try:
                prev = date.fromisoformat(self._current_day)
                self._last_day_gap = max((date.today() - prev).days, 1)
            except (ValueError, TypeError):
                self._last_day_gap = 1
            self._season_et0_carry = self._season_et0_carry + self._today_et0
            # Obergrenze = nutzbare Feldkapazität der Wurzelzone. Mehr Wasser
            # als das kann der Boden nicht halten - ein darüber hinaus
            # aufgelaufenes Defizit würde eine Bewässerungsmenge fordern, die
            # größtenteils unterhalb der Wurzeln versickert. Ohne Deckel wächst
            # das Defizit z.B. über einen Urlaub unbegrenzt weiter.
            capacities = {
                z["id"]: z["field_capacity_mm"]
                for z in self.get_zone_definitions()
            }
            for idx, val in self._zone_today.items():
                neu = self._zone_carry.get(idx, 0.0) + val
                cap = capacities.get(idx)
                if cap is not None and neu > cap:
                    _LOGGER.info(
                        "Zone %s: Defizit auf Feldkapazität begrenzt "
                        "(%.2f -> %.2f mm)",
                        idx,
                        neu,
                        cap,
                    )
                    neu = cap
                self._zone_carry[idx] = max(neu, self._deficit_floor(idx))
            _LOGGER.info(
                "Tageswechsel %s -> %s: today (%.2f mm) nach carry übernommen "
                "(neu: %.2f mm)",
                self._current_day,
                today_iso,
                self._today_et0,
                self._season_et0_carry,
            )

            # Regen-/Frost-Skip: die für "morgen" (= jetzt heute) ermittelte
            # Einschätzung wird übernommen und bleibt bis zum nächsten
            # Tageswechsel stabil - unabhängig davon, ob eine Zone morgens
            # oder abends gießt. Automationen fragen ausschließlich "heute" ab.
            self._rain_skip_today = self._rain_skip_tomorrow
            self._frost_skip_today = self._frost_skip_tomorrow
            # Für den neuen "morgen" ist noch nichts ermittelt. Ohne das
            # Zurücksetzen würde der alte Wert bei ausbleibender Vorhersage
            # einen Tag zu weit wandern.
            self._rain_skip_tomorrow = False
            self._frost_skip_tomorrow = False

        self._today_et0 = 0.0
        self._zone_today = {}
        self._current_day = today_iso
        return True

    def _deficit_floor(self, zone_id: str) -> float:
        """Untergrenze des Defizits einer Zone (negativer Wert, in mm).

        Leitet sich aus der zonenspezifischen Feldkapazität ab statt aus einer
        festen Konstante: Ein tonhaltiger Boden kann mehr Reserve halten als
        ein sandiger. Verhindert, dass ein Starkregen die Bilanz so weit ins
        Minus zieht, dass tagelang nicht gegossen wird, obwohl der Boden real
        längst wieder abgetrocknet ist.
        """
        for zone in self.get_zone_definitions():
            if zone["id"] == zone_id:
                return -zone["field_capacity_mm"] * DEFICIT_FLOOR_RATIO
        return -DEFAULT_ZONE_FIELD_CAPACITY * DEFICIT_FLOOR_RATIO

    def get_zone_definitions(self) -> list[dict]:
        """Liefert alle konfigurierten Zonen aus den Config-Subentries.

        Jede Zone ist ein eigener Subentry; die Subentry-ID dient als
        stabiler Schlüssel für Bilanz, Speicherung und Entity-IDs. Anders
        als beim früheren indexbasierten Ansatz bleibt die Zuordnung auch
        dann korrekt, wenn Zonen zwischendurch entfernt werden.

        Das ist die EINZIGE Stelle, an der Zonenwerte aufgelöst werden -
        inklusive der über number-Entities verstellbaren Betriebswerte
        (Mindestdefizit, Mindestabstand). Alles andere im Coordinator liest
        hier und rechnet nicht selbst nach; sonst gäbe es wieder zwei
        Wahrheiten für denselben Wert.
        """
        zones = []
        for subentry_id, subentry in self.entry.subentries.items():
            if subentry.subentry_type != SUBENTRY_TYPE_ZONE:
                continue
            data = subentry.data
            name = (data.get(CONF_ZONE_NAME) or "").strip()
            if not name:
                continue
            runtime = self._zone_runtime.get(subentry_id, {})
            zones.append(
                {
                    "id": subentry_id,
                    "name": name,
                    "kc": float(data.get(CONF_ZONE_KC, DEFAULT_ZONE_KC)),
                    "drip_rate": float(
                        data.get(CONF_ZONE_DRIP_RATE, DEFAULT_ZONE_DRIP_RATE)
                    ),
                    # Betriebswert, falls gesetzt - sonst der Startwert aus
                    # dem Subentry (Zonen aus der Zeit vor v2.2.0) und
                    # zuletzt der Integrations-Default.
                    "min_days": int(
                        runtime.get(
                            CONF_ZONE_MIN_DAYS,
                            data.get(CONF_ZONE_MIN_DAYS, DEFAULT_ZONE_MIN_DAYS),
                        )
                    ),
                    "min_deficit_mm": float(
                        runtime.get(
                            CONF_ZONE_MIN_DEFICIT_MM,
                            data.get(
                                CONF_ZONE_MIN_DEFICIT_MM,
                                DEFAULT_ZONE_MIN_DEFICIT_MM,
                            ),
                        )
                    ),
                    "field_capacity_mm": float(
                        data.get(CONF_ZONE_FIELD_CAPACITY, DEFAULT_ZONE_FIELD_CAPACITY)
                    ),
                    "irrigation_efficiency": float(
                        data.get(
                            CONF_ZONE_IRRIGATION_EFFICIENCY,
                            DEFAULT_ZONE_IRRIGATION_EFFICIENCY,
                        )
                    ),
                }
            )
        return zones

    async def async_set_zone_runtime(
        self, zone_id: str, key: str, value: float
    ) -> None:
        """Setzt einen über eine number-Entity verstellbaren Betriebswert.

        Gültige Schlüssel stehen in ZONE_RUNTIME_KEYS. Nach dem Setzen wird
        sofort neu bewertet, damit Defizit-Freigabe und Entscheidung im
        Dashboard unmittelbar zur neuen Schwelle passen - eine Schwelle, die
        erst am nächsten Abend wirkt, wäre beim Justieren nicht beurteilbar.
        """
        if key not in ZONE_RUNTIME_KEYS:
            raise ValueError(f"Unbekannter Betriebswert: {key}")
        self._zone_runtime.setdefault(zone_id, {})[key] = float(value)
        await self._persist()
        self._publish_balance()
        await self.async_request_refresh()

    def get_zone_runtime(self, zone_id: str, key: str):
        """Aktuell aufgelöster Betriebswert einer Zone (für die number-Entity)."""
        for zone in self.get_zone_definitions():
            if zone["id"] != zone_id:
                continue
            return {
                CONF_ZONE_MIN_DEFICIT_MM: zone["min_deficit_mm"],
                CONF_ZONE_MIN_DAYS: zone["min_days"],
            }.get(key)
        return None

    def _zonen_config(self) -> dict[str, dict]:
        """Zonenwerte in der Form, die entscheidung.entscheide_zonen erwartet."""
        return {
            zone["id"]: {
                "name": zone["name"],
                "min_days": zone["min_days"],
                "min_deficit_mm": zone["min_deficit_mm"],
            }
            for zone in self.get_zone_definitions()
        }

    def _letzte_bewaesserung(self) -> dict[str, dict]:
        """Letzte Bewässerung je Zone mit GEPARSTEM Zeitstempel.

        Das Parsen passiert hier, damit entscheidung.py ohne
        Home-Assistant-Abhängigkeiten auskommt.
        """
        result: dict[str, dict] = {}
        now = dt_util.now()
        for zone_id, info in self._last_watered.items():
            moment = dt_util.parse_datetime(info.get("timestamp") or "")
            result[zone_id] = {
                "timestamp": (
                    moment.astimezone(now.tzinfo) if moment is not None else None
                ),
                "amount_mm": info.get("amount_mm"),
            }
        return result

    def _apply_zone_decisions(self, data: dict) -> dict:
        """Ergänzt ein Ergebnis-Dict um die Zonenentscheidungen.

        Wird aus allen drei Wegen aufgerufen, auf denen sich coordinator.data
        ändern kann - Berechnung, Rollover/Rückmeldung und Start -, damit
        die Prioritätskette an genau einer Stelle steht und alle drei Wege
        garantiert dieselbe Aussage liefern.
        """
        data["zone_decisions"] = entscheide_zonen(
            now=dt_util.now(),
            season_active=bool(data.get("season_active", True)),
            equipment_stored=bool(data.get("equipment_stored", False)),
            # Ohne Berechnung seit dem Start UND ohne ausreichend frischen
            # gespeicherten Stand ist jede Aussage über heute geraten: Die
            # Zone bekommt UNBEKANNT statt einer plausibel klingenden,
            # falschen Begründung.
            berechnung_fehlt=not data.get("release_possible", True),
            regen_prognose_mm=data.get("forecast_precip_today_mm"),
            zonen=data.get("zones") or {},
            zonen_config=self._zonen_config(),
            letzte_bewaesserung=self._letzte_bewaesserung(),
        )
        return data

    def _min_interval_status(self, zone_id: str, min_days: int) -> tuple[bool, int | None]:
        """Prüft den Mindestabstand seit der letzten Bewässerung dieser Zone.

        Gibt (mindestabstand_erfuellt, tage_seit_letzter_bewaesserung) zurück.
        Noch nie bewässert -> Abstand gilt als erfüllt (kein künstliches
        Warten vor der allerersten Bewässerung).
        """
        watered_info = self._last_watered.get(zone_id)
        if not watered_info or not watered_info.get("timestamp"):
            return True, None

        last_dt = dt_util.parse_datetime(watered_info["timestamp"])
        if last_dt is None:
            return True, None

        now = dt_util.now()
        days_since = (now.date() - last_dt.astimezone(now.tzinfo).date()).days
        return days_since >= min_days, days_since

    def _get_float_state(self, entity_id: str, daily_reset: bool = False) -> float:
        """Liest eine Entity als float, mit Fallback auf den letzten bekannten Wert.

        daily_reset=True kennzeichnet Tages-Zähler (z.B. PV-Ertrag heute), die
        um Mitternacht auf 0 zurückspringen. Für solche Entities darf der
        Fallback NICHT über eine Mitternachtsgrenze hinweg verwendet werden -
        der Wert von gestern Abend sagt nichts über heute aus und würde sonst
        fälschlich als "heutiger Ertrag" durchgereicht.
        """
        state = self.hass.states.get(entity_id)
        now = dt_util.now()

        value: float | None = None
        problem: str | None = None

        if state is None:
            problem = "nicht gefunden"
        elif state.state in ("unknown", "unavailable", None):
            problem = f"state={state.state}"
        else:
            try:
                value = float(state.state)
            except ValueError:
                problem = f"nicht-numerischer Zustand {state.state!r}"

        if problem is None:
            # Erfolgreich gelesen -> als "letzten bekannten Wert" merken
            self._last_known_values[entity_id] = {
                "value": value,
                "timestamp": now.isoformat(),
            }
            return value

        # Kurz nach dem Start sind fehlende Quellen erwartbar (nachts z.B. der
        # PV-Ertrag) - dann nur informieren, nicht warnen.
        level = logging.INFO if self._is_start_run else logging.WARNING

        # --- Live-Wert nicht nutzbar -> Fallback auf letzten bekannten Wert ---
        cached = self._last_known_values.get(entity_id)
        if cached:
            cached_time = dt_util.parse_datetime(cached["timestamp"])
            if cached_time is not None:
                age_hours = (now - cached_time).total_seconds() / 3600
                same_day = cached_time.astimezone(now.tzinfo).date() == now.date()

                fallback_ok = age_hours <= FALLBACK_MAX_AGE_HOURS
                if daily_reset:
                    fallback_ok = fallback_ok and same_day

                if fallback_ok:
                    self._fallback_used_this_run.add(entity_id)
                    _LOGGER.log(
                        level,
                        "Entity %s aktuell nicht nutzbar (%s) - verwende letzten "
                        "bekannten Wert %.3f von %s (Alter: %.1fh)",
                        entity_id,
                        problem,
                        cached["value"],
                        cached["timestamp"],
                        age_hours,
                    )
                    return cached["value"]
                if daily_reset and not same_day:
                    _LOGGER.log(
                        level,
                        "Diagnose: %s nicht nutzbar (%s) - Fallback-Wert stammt "
                        "von gestern (Tages-Zähler, %s) und wird NICHT verwendet",
                        entity_id,
                        problem,
                        cached["timestamp"],
                    )

        # Kein brauchbarer Fallback vorhanden -> wie bisher fehlschlagen
        _LOGGER.log(
            level,
            "Diagnose: %s nicht nutzbar (%s) und kein aktueller Fallback-Wert "
            "vorhanden (Prüfzeitpunkt=%s)",
            entity_id,
            problem,
            now.isoformat(),
        )
        raise HomeAssistantError(
            f"Entity {entity_id} liefert keinen gültigen Wert ({problem}) "
            "und es existiert kein ausreichend aktueller Fallback-Wert"
        )

    async def _get_forecast_precipitation(
        self, weather_entity: str, target_date: date
    ) -> float | None:
        """Vorhergesagter/prognostizierter Tagesniederschlag (mm) für target_date.

        Wird für zwei Zwecke genutzt:
        - target_date = morgen  -> Regen-Skip (soll morgen gegossen werden?)
        - target_date = heute   -> Niederschlagsabzug in der Tagesbilanz

        Gibt None zurück, wenn die Abfrage fehlschlägt oder der Tag nicht
        enthalten ist. None heißt "unbekannt", nicht "trocken" - der ET0-Lauf
        darf daran nie scheitern, aber auch keinen Skip löschen.
        """
        try:
            response = await self.hass.services.async_call(
                "weather",
                "get_forecasts",
                service_data={"type": "daily"},
                target={"entity_id": weather_entity},
                blocking=True,
                return_response=True,
            )
        except Exception as err:  # noqa: BLE001 - bewusst breit, siehe Docstring
            _LOGGER.warning("Regenvorhersage konnte nicht abgerufen werden: %s", err)
            return None

        forecasts = (response or {}).get(weather_entity, {}).get("forecast", [])
        target_iso = target_date.isoformat()

        total: float | None = None
        for entry in forecasts:
            entry_date = str(entry.get("datetime", ""))[:10]
            if entry_date == target_iso:
                total = (total or 0.0) + float(entry.get("precipitation") or 0.0)
        return total

    async def _get_forecast_min_temp_for(
        self, weather_entity: str, target_date: date
    ) -> float | None:
        """Tiefsttemperatur (°C) für einen konkreten Tag, None wenn unbekannt."""
        try:
            response = await self.hass.services.async_call(
                "weather",
                "get_forecasts",
                service_data={"type": "daily"},
                target={"entity_id": weather_entity},
                blocking=True,
                return_response=True,
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Frost-Vorhersage nicht abrufbar: %s", err)
            return None

        target_iso = target_date.isoformat()
        for entry in (response or {}).get(weather_entity, {}).get("forecast", []):
            if str(entry.get("datetime", ""))[:10] == target_iso:
                low = entry.get("templow")
                return float(low) if low is not None else None
        return None

    async def _get_forecast_min_temps(
        self, weather_entity: str, days: int
    ) -> dict[date, float]:
        """Tiefsttemperaturen (°C) der kommenden `days` Tage (inkl. heute), je Datum.

        Gibt ein leeres Dict zurück, wenn die Abfrage fehlschlägt - der
        ET0-Lauf darf daran nie scheitern. ACHTUNG: Leer heißt "unbekannt",
        nicht "kein Frost". Ob die Vorhersage das Fenster vollständig
        abdeckt, prüft saison.forecast_complete() anhand der Schlüssel.
        """
        try:
            response = await self.hass.services.async_call(
                "weather",
                "get_forecasts",
                service_data={"type": "daily"},
                target={"entity_id": weather_entity},
                blocking=True,
                return_response=True,
            )
        except Exception as err:  # noqa: BLE001 - siehe Docstring
            _LOGGER.warning("Frost-Vorhersage konnte nicht abgerufen werden: %s", err)
            return {}

        forecasts = (response or {}).get(weather_entity, {}).get("forecast", [])
        today = date.today()
        cutoff = today + timedelta(days=days)

        temps: dict[date, float] = {}
        for entry in forecasts:
            entry_date_str = str(entry.get("datetime", ""))[:10]
            try:
                entry_date = date.fromisoformat(entry_date_str)
            except ValueError:
                continue
            if today <= entry_date <= cutoff and entry.get("templow") is not None:
                low = float(entry["templow"])
                # Mehrere Einträge je Tag (manche Dienste): der tiefste zählt.
                temps[entry_date] = min(low, temps.get(entry_date, low))
        return temps

    async def _async_update_data(self) -> dict:
        """Wrapper um die eigentliche Berechnung.

        Übersetzt fehlende/ungültige Eingangsquellen in UpdateFailed statt
        einer allgemeinen Exception. Das ist wichtig, weil der Coordinator
        UpdateFailed als normalen, vorübergehenden Fehlschlag behandelt:
        die zuletzt erfolgreich berechneten Werte bleiben erhalten, die
        Entitäten verschwinden nicht, und beim nächsten Lauf wird es erneut
        versucht.

        Ausnahme ist die Berechnung nach dem Start: Dass sie scheitert, ist
        nachts der Normalfall (kein PV-Ertrag). Der gespeicherte Stand steht
        dann bereits in self.data und bleibt gültig - kein Fehler, nur die
        Gesundheitsprüfung wird jetzt scharf geschaltet.
        """
        try:
            return await self._async_calculate()
        except UpdateFailed:
            raise
        except HomeAssistantError as err:
            if self._is_start_run and self.data and self.data.get("et0") is None:
                _LOGGER.info(
                    "Berechnung nach dem Start noch nicht möglich (%s) - es "
                    "gilt weiter der gespeicherte Stand",
                    err,
                )
                return self._build_stored_result()
            raise UpdateFailed(str(err)) from err

    def _build_stored_result(self) -> dict:
        """Ergebnis rein aus dem persistierten Zustand, ohne Berechnung.

        Tagesaktuelle Größen (ET0, Rs, Niederschlag) bleiben leer - die
        kennen wir ohne Berechnung nicht. Bilanz, Skips und Saison dagegen
        stammen aus dem eigenen Store und sind so gut wie nach dem
        Mitternachts-Rollover. Gegossen werden darf danach nur, solange die
        letzte Berechnung frisch ist (siehe _stored_state_is_fresh).
        """
        data = self._apply_balance(
            {
                "et0": None,
                "rs": None,
                "rs_poa": None,
                "transposition_factor": None,
                "rn": None,
                "tmean": None,
                "u2": None,
                "precipitation": None,
                "precipitation_raw": None,
                "precipitation_source": "keine",
                "forecast_precip_mm": None,
                "forecast_precip_today_mm": None,
                "forecast_precip_tomorrow_mm": None,
                "fallback_used": [],
            }
        )
        self._evaluate_health(data)
        return data

    def _evaluate_health(self, data: dict) -> None:
        """Bewertet den Systemzustand und trägt ihn in das Ergebnis ein."""
        health = evaluate_health(
            now=dt_util.now(),
            last_success=dt_util.parse_datetime(self._last_success or ""),
            current_day=self._current_day,
            day_gap=self._last_day_gap,
            et0=data.get("et0"),
            calc_date=date.today(),
            season_active=self._season_active,
            degraded_sources=self._source_degraded,
            daily_run=self._is_daily_run,
            daily_run_error=self._daily_run_error,
            starting=self._waiting_for_sources,
        )
        self._health = health
        data["health_status"] = health["status"]
        data["health_issues"] = health["issues"]
        data["degraded_sources"] = sorted(self._source_degraded)
        self._sync_repair_issues()

    async def _async_calculate(self) -> dict:
        self._fallback_used_this_run = set()

        # Momentaufnahme ALLER Eingangs-Entities, bevor einzeln geprüft wird -
        # damit bei einem Fehlschlag nicht nur die eine zuerst scheiternde
        # Entity sichtbar ist, sondern das Gesamtbild zum exakten Zeitpunkt.
        input_entities = {
            "temp_max": self._get_config(CONF_TEMP_MAX_ENTITY),
            "temp_min": self._get_config(CONF_TEMP_MIN_ENTITY),
            "humidity_mean": self._get_config(CONF_HUMIDITY_MEAN_ENTITY),
            "wind_mean": self._get_config(CONF_WIND_MEAN_ENTITY),
            "pv_yield": self._get_config(CONF_PV_YIELD_ENTITY),
        }
        snapshot = {
            label: (self.hass.states.get(eid).state if self.hass.states.get(eid) else "FEHLT")
            for label, eid in input_entities.items()
        }
        _LOGGER.debug(
            "Momentaufnahme Eingangswerte um %s: %s",
            dt_util.now().isoformat(),
            snapshot,
        )

        tmax = self._get_float_state(input_entities["temp_max"])
        tmin = self._get_float_state(input_entities["temp_min"])
        rh_mean = self._get_float_state(input_entities["humidity_mean"])
        wind_mean = self._get_float_state(input_entities["wind_mean"])
        pv_yield = self._get_float_state(input_entities["pv_yield"], daily_reset=True)

        kwp = float(self._get_config(CONF_KWP))
        pr = float(self._get_config(CONF_PERFORMANCE_RATIO))
        latitude = float(self._get_config(CONF_LATITUDE, self.hass.config.latitude))
        elevation = float(self._get_config(CONF_ELEVATION, self.hass.config.elevation))

        result = calculate_et0(
            tmax=tmax,
            tmin=tmin,
            rh_mean=rh_mean,
            wind_mean_kmh=wind_mean,
            pv_yield_kwh=pv_yield,
            kwp=kwp,
            performance_ratio=pr,
            latitude=latitude,
            elevation=elevation,
            albedo=ALBEDO,
            tilt=float(self._get_config(CONF_PV_TILT, DEFAULT_PV_TILT)),
            azimuth=float(self._get_config(CONF_PV_AZIMUTH, DEFAULT_PV_AZIMUTH)),
        )

        # --- Niederschlag des HEUTIGEN Tages für die Bilanz ---
        # Priorität: gemessener Wert (eigene Wetterstation) > Tagessumme aus
        # der Vorhersage. Der frühere Ansatz las das "precipitation"-Attribut
        # der weather-Entity - das ist aber ein Momentan-/Prognosewert des
        # aktuellen Intervalls, kein Tagesniederschlag: ein Gewitter um 15 Uhr
        # war um 23 Uhr längst nicht mehr sichtbar und fehlte in der Bilanz.
        weather_entity = self._get_config(CONF_WEATHER_ENTITY)
        rain_sensor = self._get_config(CONF_RAIN_SENSOR)
        rain_effectiveness = float(
            self._get_config(CONF_RAIN_EFFECTIVENESS, DEFAULT_RAIN_EFFECTIVENESS)
        )

        # Verpassten Tageswechsel nachholen, BEVOR die Skips neu ermittelt
        # werden - der Rollover überschreibt "heute" mit dem alten "morgen".
        self._rollover_if_needed()

        precipitation_raw = 0.0
        precipitation_source = "keine"
        # True nur, wenn eine Messquelle KONFIGURIERT ist und komplett
        # ausfällt. Ein Treffer über den Cache zählt hier nicht - den meldet
        # bereits die Fallback-Streak-Prüfung.
        rain_sensor_degraded = False
        if rain_sensor:
            try:
                # WICHTIG: kein daily_reset=True hier! Das Flag ist für
                # Mitternachts-Zähler (PV-Ertrag) gedacht und verbietet dort
                # zurecht einen Fallback über die Tagesgrenze hinweg. Der
                # DWD-Regensensor ist aber ein ROLLIERENDES 24h-Fenster, kein
                # Mitternachts-Zähler - ein wenige Stunden alter Fallback
                # bleibt auch über Mitternacht hinweg sinnvoll. Mit
                # daily_reset=True hätte ein kurzer Ausfall des Sensors kurz
                # vor der abendlichen Berechnung den Fallback fälschlich
                # verworfen, sobald der gecachte Wert noch vom Vortag war.
                precipitation_raw = self._get_float_state(rain_sensor)
                precipitation_source = "gemessen"
            except HomeAssistantError as err:
                rain_sensor_degraded = True
                _LOGGER.warning(
                    "Regen-Messsensor %s nicht nutzbar (%s) - weiche auf die "
                    "Vorhersage aus",
                    rain_sensor,
                    err,
                )
        if precipitation_source == "keine" and weather_entity:
            forecast_mm = await self._get_forecast_precipitation(
                weather_entity, date.today()
            )
            if forecast_mm is not None:
                precipitation_raw = forecast_mm
                precipitation_source = "prognose"

        # Wirksamkeitsfaktor: nicht jeder mm Regen erreicht die Wurzelzone
        # (Oberflächenabfluss bei Starkregen).
        precipitation = precipitation_raw * rain_effectiveness

        # --- Vorausschauender Regen-Skip: HEUTE und MORGEN getrennt ---
        # "heute" ist der über den Rollover fixierte, für den ganzen Tag
        # stabile Wert (siehe _rollover_if_needed) - Automationen fragen NUR
        # diesen ab, unabhängig davon ob morgens oder abends gegossen wird.
        # "morgen" wird bei jeder Berechnung frisch ermittelt und übernimmt
        # beim nächsten Tageswechsel die Rolle von "heute".
        rain_skip_enabled = bool(
            self._get_config(CONF_RAIN_SKIP_ENABLED, DEFAULT_RAIN_SKIP_ENABLED)
        )
        rain_skip_threshold = float(
            self._get_config(CONF_RAIN_SKIP_THRESHOLD, DEFAULT_RAIN_SKIP_THRESHOLD)
        )
        # Ohne Vorhersage bleibt der gespeicherte Skip stehen: Er gilt für
        # genau diesen Tag, und "unbekannt" ist kein Grund, ihn aufzuheben.
        forecast_precip_today_mm: float | None = None
        forecast_precip_tomorrow_mm: float | None = None
        if not rain_skip_enabled:
            self._rain_skip_today = False
            self._rain_skip_tomorrow = False
        elif weather_entity:
            forecast_precip_today_mm = await self._get_forecast_precipitation(
                weather_entity, date.today()
            )
            forecast_precip_tomorrow_mm = await self._get_forecast_precipitation(
                weather_entity, date.today() + timedelta(days=1)
            )
            if forecast_precip_today_mm is not None:
                self._rain_skip_today = (
                    forecast_precip_today_mm >= rain_skip_threshold
                )
            if forecast_precip_tomorrow_mm is not None:
                self._rain_skip_tomorrow = (
                    forecast_precip_tomorrow_mm >= rain_skip_threshold
                )

        # --- Frost-/Frühjahrs-Erkennung (unabhängig von der Tages-Sperre,
        #     läuft bei jedem Lauf, damit die Warnung so früh wie möglich
        #     kommt) ---
        frost_lookahead = int(
            self._get_config(CONF_FROST_LOOKAHEAD_DAYS, DEFAULT_FROST_LOOKAHEAD_DAYS)
        )
        frost_threshold = float(
            self._get_config(CONF_FROST_THRESHOLD, DEFAULT_FROST_THRESHOLD)
        )
        spring_earliest = self._get_config(
            CONF_SPRING_EARLIEST_DATE, DEFAULT_SPRING_EARLIEST_DATE
        )
        spring_latest = self._get_config(
            CONF_SPRING_LATEST_DATE, DEFAULT_SPRING_LATEST_DATE
        )

        # Drei Zustände statt zwei: Frost / kein Frost / UNBEKANNT. Bis 2.2.0
        # ergab ein gescheiterter Abruf eine leere Liste und any([]) = False,
        # also "kein Frost" - siehe saison.forecast_complete().
        frost_forecast = False
        frost_forecast_valid = False
        if weather_entity:
            min_temps = await self._get_forecast_min_temps(
                weather_entity, frost_lookahead
            )
            frost_forecast = any(
                t <= frost_threshold for t in min_temps.values()
            )
            # Frost in einer lückenhaften Vorhersage ist trotzdem Frost;
            # gültig im Sinne von "frostfrei" ist nur eine vollständige.
            frost_forecast_valid = frost_forecast or forecast_complete(
                set(min_temps), date.today(), frost_lookahead
            )

            # Frostschutz WÄHREND der Saison, getrennt nach HEUTE/MORGEN wie
            # beim Regen-Skip (siehe dort für die Begründung). Der obige
            # frost_forecast dient einem anderen Zweck (Equipment-Abbau,
            # mehrtägige Vorwarnzeit) und bleibt unverändert.
            temp_today = await self._get_forecast_min_temp_for(
                weather_entity, date.today()
            )
            temp_tomorrow = await self._get_forecast_min_temp_for(
                weather_entity, date.today() + timedelta(days=1)
            )
            if temp_today is not None:
                self._frost_skip_today = temp_today <= frost_threshold
            if temp_tomorrow is not None:
                self._frost_skip_tomorrow = temp_tomorrow <= frost_threshold

        if not frost_forecast_valid and weather_entity:
            _LOGGER.warning(
                "Frost-Vorhersage für die nächsten %s Tage unvollständig - "
                "keine Aussage über Frost möglich",
                frost_lookahead,
            )

        # Herbst: Saison läuft noch, Equipment noch nicht verstaut, Frost kommt
        if self._season_active and not self._equipment_stored and frost_forecast:
            if not self._frost_warning_active:
                _LOGGER.warning(
                    "Frost innerhalb der nächsten %s Tage erwartet (Schwelle %s°C) "
                    "- Equipment-Abbau erforderlich",
                    frost_lookahead,
                    frost_threshold,
                )
            self._frost_warning_active = True

        # Frühjahr: Saison pausiert, Equipment noch verstaut, Datum im
        # Frühjahrsfenster und eine VOLLSTÄNDIGE Vorhersage ohne Frost.
        # Bis 2.2.0 war das Datum ein Textvergleich ohne Ende ("11-06" >=
        # "03-01"), die Erinnerung kam damit auch im Herbst - siehe saison.py.
        in_spring = in_spring_window(date.today(), spring_earliest, spring_latest)
        if not in_spring and self._spring_ready_active:
            # Außerhalb des Fensters gibt es kein "Frühjahr bereit". Das
            # Flag ist sticky gegen schwankendes WETTER, nicht gegen den
            # Kalender. Heilt nebenbei eine Fehlmeldung aus 2.2.0.
            _LOGGER.info(
                "Frühjahrs-Erinnerung zurückgesetzt: heute liegt außerhalb "
                "des Fensters %s bis %s",
                spring_earliest,
                spring_latest,
            )
            self._spring_ready_active = False
        if (
            not self._season_active
            and self._equipment_stored
            and in_spring
            and frost_forecast_valid
            and not frost_forecast
        ):
            if not self._spring_ready_active:
                _LOGGER.warning(
                    "Frühjahrsbedingungen erfüllt (%s bis %s, kein Frost in %s "
                    "Tagen) - Equipment-Wiederaufbau möglich",
                    spring_earliest,
                    spring_latest,
                    frost_lookahead,
                )
            self._spring_ready_active = True

        # --- IDEMPOTENTE Berechnung: "today" wird ÜBERSCHRIEBEN, nie addiert.
        #     Dadurch ist beliebig häufiges Neuberechnen am selben Tag
        #     unschädlich - eine Tages-Sperre ist nicht mehr nötig. ---
        self._today_et0 = result["et0"]

        etc_by_zone: dict[str, dict] = {}
        for zone in self.get_zone_definitions():
            etc = calculate_etc(result["et0"], zone["kc"])
            self._zone_today[zone["id"]] = etc - precipitation
            etc_by_zone[zone["id"]] = {"etc": etc}

        def _mm(value: float | None) -> float | None:
            return None if value is None else round(value, 1)

        result["precipitation"] = round(precipitation, 2)
        result["precipitation_raw"] = round(precipitation_raw, 2)
        result["precipitation_source"] = precipitation_source
        result["forecast_precip_mm"] = _mm(forecast_precip_tomorrow_mm)
        result["forecast_precip_today_mm"] = _mm(forecast_precip_today_mm)
        result["forecast_precip_tomorrow_mm"] = _mm(forecast_precip_tomorrow_mm)
        result["zones"] = etc_by_zone
        result["fallback_used"] = sorted(self._fallback_used_this_run)
        result["frost_forecast_valid"] = frost_forecast_valid
        result["spring_window_active"] = in_spring

        # --- Degradierte Messquellen fortschreiben ---
        # Ein einzelner Aussetzer verschwindet beim nächsten Lauf mit
        # Messwert wieder, ein Dauerzustand wächst - aber nur im Tageslauf.
        # Ist keine Messquelle konfiguriert, wird der Eintrag entfernt -
        # Prognosebetrieb ist dann der gewollte Normalfall.
        if not (rain_sensor and rain_sensor_degraded):
            self._source_degraded.pop("niederschlag", None)
        elif self._is_daily_run:
            self._source_degraded["niederschlag"] = {
                "count": self._source_degraded.get("niederschlag", {}).get(
                    "count", 0
                )
                + 1,
                "entity_id": rain_sensor,
                "ersatz": "die Wettervorhersage",
            }

        self._last_success = dt_util.now().isoformat()

        self._daily_run_error = None
        await self._persist()

        self._evaluate_health(result)
        return self._apply_balance(result)

    def _sync_repair_issues(self) -> None:
        """Spiegelt die Befunde in die HA-Reparaturen-Ansicht.

        Repair Issues sind der von Home Assistant vorgesehene Weg, damit eine
        Integration auf Probleme aufmerksam macht: prominent sichtbar, aber
        nicht aufdringlich wie eine Push-Nachricht - und sie verschwinden
        automatisch wieder, sobald das Problem behoben ist.
        """
        active_codes = set()
        for issue in self._health["issues"]:
            code = issue["code"]
            issue_id = f"{self.entry.entry_id}_{code}"
            active_codes.add(issue_id)
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue_id,
                is_fixable=False,
                severity=(
                    ir.IssueSeverity.ERROR
                    if issue["severity"] == "fehler"
                    else ir.IssueSeverity.WARNING
                ),
                translation_key="health_generic",
                translation_placeholders={"details": issue["message"]},
            )

        # Behobene Befunde wieder entfernen
        for issue_id in list(self._known_issue_ids - active_codes):
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
        self._known_issue_ids = active_codes

    async def async_reset_deficit(
        self, zone_id: str | None = None, amount_mm: float | None = None
    ) -> None:
        """Setzt die Wasserbilanz zurück - global (None) oder für eine einzelne Zone.

        Wird eine einzelne Zone mit `amount_mm` zurückgemeldet (der
        Normalfall nach echtem Gießen durch eine Automation), wird diese
        tatsächlich abgegebene Menge vom Defizit ABGEZOGEN statt das
        Defizit hart auf 0 zu setzen. Das ist wichtig für dosisbasierte
        Systeme (z.B. Aiper mit nur 3/6/13mm verfügbar): Bei einem Defizit
        von 4,2mm und einer gewählten Dosis von 3mm bleiben korrekt 1,2mm
        Restdefizit stehen, statt fälschlich verloren zu gehen. Für
        laufzeitbasierte Systeme, die exakt die angeforderte Menge liefern
        (z.B. Tropfschlauch), ergibt das ohnehin dasselbe wie ein Reset auf 0.

        Wird `amount_mm` NICHT angegeben (z.B. manueller Admin-Reset ohne
        genaue Mengenangabe), bleibt das alte Verhalten (hart auf 0) erhalten.

        Ein globaler Reset (zone_id=None, z.B. zur Fehlerkorrektur oder
        beim Saisonwechsel) zählt NICHT als "gegossen" und setzt weiterhin
        immer hart auf 0 - inklusive des laufenden Tages.
        """
        if zone_id is None:
            self._season_et0_carry = 0.0
            self._today_et0 = 0.0
            self._zone_carry = {k: 0.0 for k in self._zone_carry}
            self._zone_today = {}
        else:
            # Bewässerung reduziert die Basis abgeschlossener Tage (carry) -
            # das ist der Wert, auf dem die Gieß-Entscheidung beruht.
            if amount_mm is not None:
                current = self._zone_carry.get(zone_id, 0.0)
                self._zone_carry[zone_id] = max(
                    current - amount_mm, self._deficit_floor(zone_id)
                )
            else:
                self._zone_carry[zone_id] = 0.0
            self._last_watered[zone_id] = {
                "timestamp": dt_util.now().isoformat(),
                "amount_mm": amount_mm,
            }
        await self._persist()
        self._publish_balance()
        await self.async_request_refresh()

    async def async_set_season_active(self, active: bool) -> None:
        """Schaltet die Bewässerungssaison manuell an/aus (switch.gartensaison_aktiv).

        Setzt IMMER die komplette Bilanz zurück (Referenz + alle Zonen,
        carry UND laufender Tag), damit weder ein künstlicher Rückstau über
        die Pause anwächst, noch beim Reaktivieren sofort ein riesiger
        Nachhol-Gießschub ausgelöst wird. Rührt bewusst NICHT an
        equipment_stored/frost_warning_active/spring_ready_active - das sind
        unabhängige Angelegenheiten, die nur über async_set_equipment_stored
        gesteuert werden.
        """
        self._season_active = active
        self._season_et0_carry = 0.0
        self._today_et0 = 0.0
        self._zone_carry = {k: 0.0 for k in self._zone_carry}
        self._zone_today = {}
        await self._persist()
        # Saisonwechsel sofort in die angezeigten Daten übernehmen, statt nur
        # auf die Neuberechnung zu warten: async_request_refresh ist
        # entprellt und kann scheitern (nachts ist der PV-Ertragssensor
        # regelmäßig leer). Ohne das würde das Dashboard nach dem Abschalten
        # der Saison weiter "läuft" behaupten - genau die Art Aussage, die
        # das Vertrauen in die Anzeige kostet.
        self._publish_balance()
        await self.async_request_refresh()

    async def async_set_equipment_stored(self, stored: bool) -> None:
        """Bestätigt, dass das Bewässerungs-Equipment verstaut/aufgebaut wurde.

        Verkettet automatisch mit der Saison: "verstaut" schaltet die Saison
        aus, "aufgebaut" schaltet sie wieder an. Löscht außerdem die jeweils
        zugehörige "sticky" Erinnerungs-Flag, damit die tägliche Nachfrage
        aufhört, bis der nächste Zyklus (nächster Herbst/Frühling) wieder
        eine neue Anfrage auslöst.
        """
        self._equipment_stored = stored
        if stored:
            self._frost_warning_active = False
        else:
            self._spring_ready_active = False
        await self.async_set_season_active(not stored)
