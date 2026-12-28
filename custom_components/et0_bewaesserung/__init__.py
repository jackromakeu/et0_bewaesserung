"""Lokale Integration: ET0-basierte Bewässerungssteuerung."""

from __future__ import annotations

import unicodedata

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr

from .const import DOMAIN
from .coordinator import Et0Coordinator

PLATFORMS = [
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.NUMBER,
]

RESET_DEFICIT_SCHEMA = vol.Schema(
    {
        vol.Optional("zone"): cv.string,
        vol.Optional("amount_mm"): vol.Coerce(float),
    }
)

EQUIPMENT_STATUS_SCHEMA = vol.Schema({vol.Required("verstaut"): cv.boolean})


def _normalize(text: str) -> str:
    """Unicode-normalisiert (NFC) einen Namen für sicheren Vergleich.

    Umlaute wie "ä" können auf zwei binär unterschiedliche Arten kodiert
    sein (vorkomponiert vs. Basiszeichen + Kombinationszeichen) - beide
    sehen identisch aus, sind aber mit "==" nicht gleich. Je nachdem, ob
    ein Name über die UI, ein YAML-Editor oder ein anderes Gerät
    eingegeben wurde, kann das variieren. Normalisierung vor dem
    Vergleich macht den Zonen-Namensabgleich robust dagegen.
    """
    return unicodedata.normalize("NFC", text).strip()


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    coordinator = Et0Coordinator(hass, entry)
    await coordinator.async_setup()
    # BEWUSST kein async_config_entry_first_refresh(): Eine vorübergehend
    # fehlende Quelle darf nicht die ganze Integration am Laden hindern.
    # Angezeigt wird zuerst der gespeicherte Stand, gerechnet wird, sobald
    # HA läuft und die Quellen liefern (siehe coordinator.async_start).
    await coordinator.async_start()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator

    # Hauptgerät EXPLIZIT anlegen, statt es implizit über die erste Entity
    # entstehen zu lassen. Grund: Die Zonen-Geräte müssen sich per
    # via_device_id an dieses Gerät hängen (via_device ist seit HA 2026.8
    # deprecated, siehe unten) - dafür brauchen wir die tatsächliche
    # Registry-ID VOR dem Laden der Plattformen. Laut offizieller
    # Dokumentation ist das der empfohlene Weg, wenn man das via-Gerät
    # selbst erzeugt: .id direkt aus async_get_or_create() übernehmen,
    # statt es hinterher per Lookup zu suchen (und damit ein Race-Risiko
    # einzugehen, falls die Zonen-Entities zuerst verarbeitet würden).
    device_registry = dr.async_get(hass)
    main_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, entry.entry_id)},
        name=entry.title,
        manufacturer="Lokale ET0-Integration",
    )
    coordinator.main_device_id = main_device.id

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.async_wait_for_sources()
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    async def handle_recalculate(call: ServiceCall) -> None:
        await coordinator.async_refresh()
        if not coordinator.last_update_success:
            raise HomeAssistantError(
                f"ET0-Neuberechnung fehlgeschlagen: {coordinator.last_exception}"
            )

    async def handle_reset_deficit(call: ServiceCall) -> None:
        zone_name = call.data.get("zone")
        amount_mm = call.data.get("amount_mm")
        zone_id = None
        if zone_name:
            zone_name_norm = _normalize(zone_name)
            for zone in coordinator.get_zone_definitions():
                if _normalize(zone["name"]) == zone_name_norm:
                    zone_id = zone["id"]
                    break
            else:
                raise HomeAssistantError(f"Zone '{zone_name}' nicht gefunden")
        await coordinator.async_reset_deficit(zone_id, amount_mm=amount_mm)

    hass.services.async_register(DOMAIN, "recalculate", handle_recalculate)
    hass.services.async_register(
        DOMAIN, "reset_deficit", handle_reset_deficit, schema=RESET_DEFICIT_SCHEMA
    )

    async def handle_equipment_status(call: ServiceCall) -> None:
        await coordinator.async_set_equipment_stored(call.data["verstaut"])

    hass.services.async_register(
        DOMAIN,
        "equipment_status_setzen",
        handle_equipment_status,
        schema=EQUIPMENT_STATUS_SCHEMA,
    )

    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    coordinator: Et0Coordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.async_unload()
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        hass.data[DOMAIN].pop(entry.entry_id)
    return unloaded
