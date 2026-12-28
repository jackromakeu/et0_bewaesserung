# Changelog

Alle nennenswerten Änderungen dieser Integration. Format lose angelehnt an [Keep a Changelog](https://keepachangelog.com/).

## [2.2.2]

### Fixed
- **Fehlalarm nach Neustarts.** Die Integration rechnete beim Laden, also mitten im HA-Start. Template-Sensoren wie `sensor.regen_24h` stehen dann noch auf `unknown`, unabhängig von der Ladereihenfolge. Jeder Neustart zählte als Ausfall der Quelle, der dritte in Folge erzeugte eine Reparaturmeldung. Jetzt gilt zuerst der gespeicherte Stand; gerechnet wird, sobald HA läuft und alle Quellen liefern, spätestens nach 5 Minuten.
- **Fehlende Vorhersage löschte den Regen- und Frost-Skip.** Ohne Vorhersage bleibt jetzt der gespeicherte Wert für den jeweiligen Tag stehen.
- **Verpasster Tageswechsel** wird schon beim Start nachgeholt, auch wenn die Berechnung scheitert (nachts ohne PV-Ertrag). Er läuft außerdem vor der Skip-Ermittlung; bisher konnte er den frischen Skip für heute mit dem für morgen überschreiben.
- `Regen erwartet` und die Prognose für heute wechseln jetzt um Mitternacht mit, nicht erst beim nächsten Tageslauf.
- Nach `reset_deficit` ist die Zone sofort nicht mehr freigegeben, auch wenn die anschließende Neuberechnung scheitert.
- Ein abgeschalteter Regen-Skip löscht einen noch gesetzten Skip.

### Changed
- **Nach einem Neustart darf nach dem gespeicherten Stand gegossen werden**, solange die letzte erfolgreiche Berechnung höchstens 26 h alt ist und von heute oder gestern stammt. Bisher blieb die Bewässerung bis zur nächsten Berechnung gesperrt.
- Ausfälle der Regenmessung zählen nur noch im Tageslauf.
- Neuer Befund `daily_run_failed`, wenn der Tageslauf nach allen Versuchen scheitert (nur bei aktiver Saison). Er ersetzt `persistent_fallback`: Ein Ersatzwert gilt höchstens 26 h, drei Tagesläufe in Folge damit waren nie möglich - die Meldung entstand nur durch Neustarts und manuelle Läufe.
- „ET0 unplausibel niedrig" wird nur nach dem Tageslauf geprüft; tagsüber ist der PV-Ertrag noch unvollständig.
- Der Befund `fallback_after_restart` entfällt.

### Migration
- Keine. Der Speicher wird unverändert übernommen, alte Fehlalarm-Zähler werden ignoriert.

## [2.2.1]

### Fixed
- **„Frühjahr bereit" meldete sich im Herbst.** Das Datum wurde als Text verglichen, ohne Ende: `"11-06" >= "03-01"` ist wahr. Gesperrt waren nur Januar und Februar; vom 1. März bis Silvester galt „Frühjahr erreicht". Nach dem Verstauen im Herbst reichten ein paar frostfreie Tage in der Vorhersage, und die Integration forderte zum Wiederaufbau auf – deren Bestätigung hätte die Saison eingeschaltet. Das Frühjahr ist jetzt ein Fenster `spring_earliest_date` bis `spring_latest_date` (neu, Standard `06-30`), verglichen als (Monat, Tag). Die Logik liegt HA-frei in `saison.py`.
- **Eine fehlende Vorhersage galt als frostfrei.** Ein gescheiterter Abruf lieferte eine leere Liste, `any([])` ist `False`. Im Frühjahr hieß das „kein Frost in Sicht", im Herbst blieb die Frostwarnung aus. Frostfrei ist jetzt nur eine Vorhersage, die jeden Tag von morgen bis zum Ende der Vorwarnzeit abdeckt; Frost in einer lückenhaften Vorhersage zählt weiter als Frost. Eine unvollständige Vorhersage erscheint im Log und als Attribut `vorhersage_vollstaendig` an beiden Equipment-Sensoren.

### Changed
- Das Frühjahrs-Flag bleibt sticky gegen schwankendes Wetter, **nicht** gegen den Kalender: Außerhalb des Fensters wird es gelöscht. Eine Fehlmeldung aus 2.2.0 verschwindet damit beim ersten Lauf nach dem Update von selbst – keine Bestätigung und kein Eingriff in `.storage` nötig.
- Bewusst ein festes Fenster und kein „nächster März nach dem Verstauen": Wird nach einem Spätfrost im April erneut verstaut, kommt die Erinnerung im selben Frühjahr wieder.
- Der Config Flow lehnt ein ungültiges oder über den Jahreswechsel laufendes Fenster ab.

### Migration
- Keine. Bestehende Einträge ohne `spring_latest_date` verwenden `06-30`.

## [2.2.0]

### Fixed
- **Die Saison fehlte in `watering_allowed`.** Die Freigabe setzte sich aus Regen-Skip, Frost-Skip, Mindestabstand und Mindestdefizit zusammen – `season_active` war nicht dabei. Abgesichert war das nur indirekt: `async_set_season_active` setzt die Bilanz auf null, und ohne Defizit ist `min_deficit_ok` falsch. Nur läuft die Berechnung während der Pause **weiter**, der Mitternachts-Rollover bucht jeden Tag nach `carry`, und nach wenigen Tagen ist das Mindestdefizit wieder erreicht. Ab diesem Punkt meldete die Integration bei abgeschalteter Saison eine Gieß-Freigabe mit einer Dauer größer null. Der Dispatcher fing das über seine eigene Bedingung ab – aber `automation.trigger` überspringt Bedingungen standardmäßig, und ein „Dispatcher jetzt ausführen" im Dashboard hätte damit bei ausgeschalteter Saison gegossen, im Extremfall bei Frost mit aufgebautem Equipment. Die Saison ist jetzt Teil der Freigabe selbst, in allen drei Wegen (Tageslauf, Rollover, Notbehelf).
- **Saison- und Equipment-Wechsel wirken sofort in der Anzeige.** `async_request_refresh` ist entprellt und kann scheitern (der PV-Ertragssensor ist nachts regelmäßig leer). Bis zur nächsten erfolgreichen Berechnung zeigte das Dashboard nach dem Abschalten der Saison weiter eine Gieß-Freigabe. Der neue Zustand wird jetzt direkt in `coordinator.data` übernommen, bevor die Neuberechnung angefordert wird.

### Added
- **`sensor.et0_bewaesserung_zonenentscheidungen`: die Gieß-Entscheidung samt Begründung, für alle Zonen in einer Entity.** Zustand ist die Anzahl der Zonen, die beim nächsten Lauf gegossen werden (numerisch, damit Lovelace Conditional Cards damit arbeiten können – `condition: template` gibt es dort nicht). Das Attribut `zonen` enthält je Zone `entscheidung` (`laeuft` · `wartet` · `sperre` · `ausgesetzt` · `pausiert` · `unbekannt`), `grund` im Klartext sowie Defizit, Schwelle, Dauer, Menge, letzten Lauf und die Hochrechnung, in wie vielen Tagen die Schwelle erreicht wird.
- Anlass: Die Prioritätskette Saison → Frost → Regen → Mindestabstand → Mindestdefizit existierte **zweimal** – als Jinja-Template im Lovelace-Markdown und implizit in den Bedingungen des Dispatchers. Zwei Kopien derselben Regel laufen auseinander, sobald eine angepasst wird. Die Kette liegt jetzt in `entscheidung.py`, wo die Schwellenwerte bekannt sind; das Dashboard zeigt sie nur noch an.
- `entscheidung.py` ist – wie `et0.py` und `health.py` – bewusst **frei von Home-Assistant-Abhängigkeiten**, damit die Kette isoliert testbar bleibt. Zeitstempel werden vom Coordinator geparst übergeben.
- Der Wert `unbekannt` (nicht im ursprünglichen Entwurf) deckt den Notbehelf nach einem Neustart ab: Ohne gültige Berechnung stünde eine Zone sonst auf `wartet` mit einer plausibel aussehenden, aber erratenen Begründung.
- `grund` ist so formuliert, dass der Text unverändert in eine Push-Nachricht oder eine TTS-Ansage passt – die Begründung wird einmal erzeugt und nicht pro Ausgabekanal neu.
- **Mindestdefizit und Mindestabstand sind `number`-Entitäten je Zone** (neue Plattform `number.py`) und keine Config-Flow-Felder mehr. Drei Gründe: (1) *Anzeige* – ohne den Schwellenwert als Entity kann ein Dashboard nur „Mindestdefizit erfüllt: nein" zeigen, mit ihm „2,1 von 3,0 mm", und eine Gauge-Skala bekommt erst damit einen Bezugspunkt. (2) *Justierung* – im Config Flow heißt Nachziehen: Optionen öffnen, speichern, Reload, mitten in der Saison ein Eingriff mit Reload-Risiko. (3) *Sichtbarkeit*, der eigentliche Punkt – eine im Config Flow verstellte Schwelle ist eine stille Änderung, die weder Recorder noch Logbuch sehen; drei Wochen später ist nicht mehr nachvollziehbar, warum eine Zone seltener läuft.
- Die Trennung folgt der Domänen-Aufteilung: Kc, Tropfrate, Feldkapazität und Wirkungsgrad **beschreiben die gebaute Zone** und bleiben im Formular; Mindestdefizit und Mindestabstand sind **Policy** und wandern an die Entity. Die beiden Felder stehen bewusst nicht an beiden Stellen – zwei bedienbare Wahrheiten für einen Wert wären genau der Fehler, den die Umstellung vermeidet.
- **Neue Gesundheitsprüfung: konfigurierte Messquelle dauerhaft nicht nutzbar.** Bisher gab es eine Lücke zwischen zwei Fehlerbildern. Liefert eine Quelle keinen Live-Wert, aber es existiert ein ausreichend aktueller zwischengespeicherter Wert, greift `_fallback_streaks` und meldet nach drei Läufen einen Fehler. Fällt die Quelle dagegen *komplett* aus - Entity nicht gefunden oder Cache zu alt -, wirft `_get_float_state` eine `HomeAssistantError`, die im Niederschlagszweig abgefangen wird und still auf die Wettervorhersage umschaltet. Dieser Fall landete in **keiner** Prüfung: kein Absturz, keine Meldung, nur eine dauerhaft ungenauere Bilanz. Sichtbar war er ausschließlich über das Attribut `niederschlag_quelle`.
- Dafür gibt es jetzt `_source_degraded` (persistiert unter dem Storage-Schlüssel `source_degraded`) und die Prüfung `source_degraded_<quelle>` in `health.py`. Sie meldet ab `MAX_SOURCE_DEGRADED_STREAK` (2) Läufen in Folge eine **Warnung** - nicht einen Fehler, weil die Prognose ein funktionierender Ersatzpfad ist und die Bewässerung weiterläuft, nur ungenauer. Zwei Läufe statt drei, weil eine DWD-Störung nach einem Tag vorbei ist, eine falsch gewordene Entity-ID aber nicht.
- Die Prüfung greift **nur**, wenn tatsächlich eine Messquelle konfiguriert ist. Ohne hinterlegten Sensor ist der Prognosebetrieb der vorgesehene Normalfall und darf nicht melden.
- Die Meldung nennt die betroffene Entity-ID und die häufigste Ursache (geänderte Entity-ID) im Klartext. Anlass war die Umbenennung der Sensoren in DWD Precipitation 2026.9.0: bestehende Entity-IDs bleiben dort zwar erhalten, eine Neuinstallation der Integration vergibt aber die neuen IDs - und genau dann wäre der Ausfall bisher unbemerkt geblieben.
- `degraded_sources` als neues Attribut des Systemzustands-Sensors.

### Migration
- **Bestehende Zonen behalten ihre Werte.** `min_deficit_mm` und `min_days` bleiben im Subentry stehen und dienen jetzt als Startwert: `get_zone_definitions()` nimmt den Betriebswert aus dem Store, falls gesetzt, sonst den Subentry-Wert, sonst den Integrations-Default. Beim Bearbeiten einer Zone werden die beiden Schlüssel ausdrücklich durchgeschrieben – ohne das fielen sie aus den Subentry-Daten, und eine Zone ohne bereits gesetzten Betriebswert würde still auf den Default zurückfallen.
- **Zwei neue Entitäten je Zone**, standardmäßig als `entity_category: config` eingeordnet (Geräteseite → Konfiguration). Sie werden vom Recorder aufgezeichnet – das ist der ganze Zweck.
- Das Dashboard braucht die Umstellung: siehe `bewaesserung_dashboard.yaml`. Alte `tap_action: call-service`-Aufrufe sind auf `perform-action` umgestellt, und alle Test-Buttons setzen jetzt `skip_condition: false`.

### Notes
- `evaluate_health()` hat einen neuen Keyword-Parameter `degraded_sources` mit Default `None`; bestehende Aufrufe und Tests bleiben gültig.
- Der neue Storage-Schlüssel wird beim Laden mit Default `{}` gelesen, ein Downgrade auf 2.1.x ist ohne Datenverlust möglich.
- Auch `zone_runtime` wird mit Default `{}` gelesen. Ein Downgrade auf 2.1.x lässt die Betriebswerte liegen und fällt auf die Subentry-Werte zurück – ohne Datenverlust, aber eine seit der Umstellung geänderte Schwelle wäre dann wieder der alte Wert.
- Die Prioritätskette hat mit `unbekannt` sechs statt der geplanten fünf Zustände. Wer `entscheidung` in einer Automation auswertet, sollte `unbekannt` wie `pausiert` behandeln: nicht gießen.

## [2.1.3]

### Fixed
- **`via_device` durch `via_device_id` ersetzt.** Home Assistant 2026.8 hat `DeviceInfo["via_device"]` (Identifier-Tupel) deprecated und ab 2027.8 entfernt es ganz - Identifier sind seit der Umstellung auf Config Subentries nur noch pro Config Entry eindeutig, ein Tupel zeigt daher nicht mehr zwingend auf genau ein Gerät. Betroffen waren die beiden Zonen-Geräte, die sich darüber mit dem Haupt-Gerät verknüpften.
- Das Hauptgerät wird jetzt **explizit** in `async_setup_entry` angelegt (statt implizit über die erste Entity), bevor die Plattformen geladen werden - die dabei zurückgegebene Registry-ID wird als `via_device_id` an die Zonen-Geräte weitergereicht. Das folgt der offiziellen Empfehlung für Integrationen, die ihr via-Gerät selbst erzeugen, und vermeidet die Race Condition, die bei einer nachträglichen ID-Suche entstehen könnte, falls Zonen-Entities vor dem Hauptgerät verarbeitet würden.

Ohne diesen Fix hätte ab Home Assistant 2027.8 die Verknüpfung zwischen Zonen-Geräten und Hauptgerät nicht mehr funktioniert; in mindestens einem bekannten Fall bei einer anderen Integration führte derselbe veraltete Aufruf bereits vorher dazu, dass eine Entity gar nicht erst angelegt wurde.

## [2.1.2]

### Fixed
- **2.1.1 löste die Verfügbarkeit nur für den Fall, dass bereits ein erfolgreicher Lauf stattgefunden hatte.** `coordinator.data` liegt nur im Arbeitsspeicher, nicht auf der Festplatte - nach jedem Neustart ist es zwingend `None`, bis die erste Berechnung durchläuft. Traf ausgerechnet der allererste Versuch nach dem Neustart eine nicht verfügbare Quelle (der PV-Ertragssensor ist nachts regelmäßig leer), blieb `data` leer und alle Entitäten zeigten weiterhin "nicht verfügbar" - der 2.1.1-Fix griff schlicht ins Leere, weil es noch keine "zuletzt erfolgreichen Werte" gab, auf die er sich hätte stützen können.
- Schlägt die allererste Berechnung nach einem Neustart fehl, baut die Integration jetzt einen **Notbehelf aus dem persistierten Zustand**: Die Bilanz jeder Zone (`carry`) sowie Saison-/Frost-/Equipment-Status sind uns ja bereits aus dem eigenen Store bekannt, unabhängig von einer frischen Berechnung. Tagesaktuelle Größen (ET0, Solarstrahlung, heutiger Niederschlag) bleiben dabei bewusst leer - die kennen wir ohne erfolgreiche Berechnung nicht. Aus demselben Grund wird `bewaesserung_erlaubt` in diesem Zustand immer auf `false` gesetzt: im Zweifel nichts gießen, statt auf Basis eines Notbehelfs zu handeln.
- Der Systemzustand-Sensor zeigt in diesem Fall `warnung` mit einem eigenen Hinweis, und eine entsprechende Reparaturen-Meldung wird erzeugt.

## [2.1.1]

### Fixed
- **Ein fehlgeschlagener Lauf setzte weiterhin alle Entitäten auf „nicht verfügbar"**, obwohl 2.1.0 bereits das harte Abbrechen behoben hatte. Ursache: `CoordinatorEntity` reicht standardmäßig `last_update_success` als Verfügbarkeit durch. Da die Berechnung nur einmal täglich läuft, hätte ein einzelner nächtlicher Ausfall des PV-Sensors das Dashboard bis zum nächsten erfolgreichen Lauf leergeräumt. Die Entitäten gelten jetzt als verfügbar, solange überhaupt Daten vorliegen – die zuletzt berechneten Werte bleiben sichtbar.
- **Saison-Schalter und „Jetzt neu berechnen" sind immer verfügbar.** Beide hängen nicht an den Wetter-Eingangsquellen, und gerade nach einem Fehlschlag muss man die Saison abschalten bzw. einen neuen Versuch auslösen können. Zuvor wären sie mit ausgegraut worden – ohne Weg zurück außer einem Reload.

Dass ein Lauf fehlschlug, bleibt weiterhin sichtbar: über den Sensor `Systemzustand`, die Reparaturen-Ansicht und den Zeitstempel der letzten Aktualisierung.

## [2.1.0]

### Fixed
- **Eine vorübergehend nicht verfügbare Eingangsquelle konnte die gesamte Integration am Laden hindern.** Schlug die erste Berechnung während der Einrichtung fehl, warf `async_config_entry_first_refresh()` ein `ConfigEntryNotReady` – die Integration wurde nicht eingerichtet und **alle** Entitäten verschwanden, statt dass nur ein Wert fehlte. Besonders ärgerlich, weil der PV-Ertragssensor nachts regelmäßig nicht verfügbar ist: Ein Neustart nach Mitternacht traf damit zuverlässig genau dieses Fenster. Die Einrichtung nutzt jetzt `async_refresh()` und lädt auch dann durch, wenn der erste Lauf scheitert; der nächste planmäßige oder manuelle Lauf versucht es erneut.
- **Fehlende Quellen werden jetzt als `UpdateFailed` gemeldet** statt als allgemeine `HomeAssistantError`. Der Coordinator behandelt das als normalen, vorübergehenden Fehlschlag: Die zuletzt erfolgreich berechneten Werte bleiben erhalten und die Entitäten verschwinden nicht. Zuvor protokollierte Home Assistant es als „Unexpected error fetching data".

## [2.0.0] – Zonen als Config-Subentries

**BREAKING CHANGE – Neueinrichtung erforderlich.** Diese Version bricht bewusst mit der bisherigen Struktur; eine automatische Migration gibt es nicht. Bestehende Entitäten, Entity-IDs und deren Historie gehen verloren. Der Umbau wurde bewusst zum Saisonende durchgeführt, wo ein Neustart nichts kostet.

### Changed
- **Jede Zone ist jetzt ein eigener Config-Subentry mit eigenem Gerät.** Statt bis zu drei Zonen in einer 21-Felder-Sammelliste gibt es „Zone hinzufügen" auf der Integrationsseite, und jeder Zonen-Dialog zeigt nur die sieben Felder dieser einen Zone.
  - Die Obergrenze `MAX_ZONES = 3` entfällt ersatzlos – beliebig viele Zonen möglich.
  - Zonen lassen sich einzeln hinzufügen, bearbeiten und entfernen, ohne die übrigen anzufassen.
- **Zonen werden intern über die Subentry-ID identifiziert statt über einen Index.** Das behebt ein latentes Problem des alten Modells: Beim Löschen einer Zone rutschten alle nachfolgenden im Index nach vorn und hätten die Bilanz der gelöschten Zone geerbt.
- Der Haupteintrag enthält nur noch die zonenunabhängigen Einstellungen (Wettersensoren, PV, Regen, Frost, Berechnungszeitpunkt).
- Zonen-Entitäten hängen an einem eigenen Gerät je Zone, verknüpft mit dem Haupt-Gerät. Das entspricht auch der HA-Vorgabe seit Juli 2026, nach der ein Gerät nur noch an genau einem Subentry hängen darf.

### Removed
- Migrationscode für die Storage-Formate vor v1.4.0 – durch den Neustart nicht mehr nötig, und damit auch die Fehlerquelle, die in v1.6.1 zum Datenverlust geführt hatte.

### Hinweis zur Umstellung
Nach dem Update: Integration entfernen, neu hinzufügen, allgemeine Einstellungen eintragen, dann jede Zone einzeln anlegen. Automationen, Skript und Dashboard müssen auf die neuen Entity-IDs angepasst werden.

## [1.13.0]

### Changed
- **Untergrenze des Defizits leitet sich jetzt aus der Feldkapazität ab** statt aus einer festen Konstante von −10 mm. Ein negatives Defizit bedeutet „Boden voller als der Zielzustand" – der Boden kann aber nicht beliebig viel speichern: Ist die Feldkapazität erreicht, läuft zusätzliches Wasser durch die Wurzelzone hindurch ab (Perkolation) und ist für die Pflanze verloren. Fachlich wäre 0 die exakte Grenze; der verbleibende kleine negative Puffer (15 % der Feldkapazität, `DEFICIT_FLOOR_RATIO`) bildet Messungenauigkeit und die Restreserve tieferer Bodenschichten ab.
  - Konkret bei 20 mm Feldkapazität: Untergrenze −3,0 mm statt bisher −10 mm. Sandboden (12 mm) → −1,8 mm, Ton (30 mm) → −4,5 mm.
  - **Praktischer Effekt:** Nach Starkregen kam die Bilanz bisher bis zu 10 mm ins Minus und brauchte anschließend mehrere Tage, um überhaupt wieder die Gieß-Schwelle zu erreichen – obwohl der Boden real längst abgetrocknet war. Die Verzögerung nach Regenphasen fällt jetzt geringer aus und passt sich der Bodenart an.
- Die `ET0 Saisonsumme` ist bewusst **nicht** betroffen: Sie ist eine reine Verdunstungsstatistik, keine Bilanz, und kennt daher keine Untergrenze.

## [1.12.0]

### Fixed
- **Regen-/Frost-Skip waren implizit auf reine Morgenbewässerung zugeschnitten.** Der bisherige `_next_watering_date()`-Ansatz (vor Mittag = heute, danach = morgen) ging fest davon aus, dass nur früh morgens gegossen wird. Bei einer abendlichen Gieß-Zone hätte eine tagsüber angestoßene Neuberechnung ab 12 Uhr fälschlich bereits den ÜBERNÄCHSTEN Tag bewertet und den Skip für den eigentlich noch bevorstehenden heutigen Abend falsch gesetzt oder aufgehoben.

### Changed
- **Regen- und Frost-Skip nach dem gleichen Prinzip wie die Bilanz (carry/today) neu aufgebaut**: `heute` ist der beim Mitternachts-Rollover fixierte, für den ganzen Tag stabile Wert - Automationen fragen ausschließlich diesen ab, unabhängig davon ob morgens oder abends gegossen wird. `morgen` wird bei jeder Berechnung frisch ermittelt und übernimmt beim nächsten Tageswechsel die Rolle von `heute`. `_next_watering_date()` entfällt ersatzlos.
- Neue Diagnose-Attribute an `ET0 Tagesreferenz`, `Niederschlag angerechnet` und `Regen erwartet`: `regen_prognose_heute_mm`/`_morgen_mm`, `regen_skip_aktiv_heute`/`_morgen`, `frost_skip_aktiv_heute`/`_morgen`.
- Attribut `regen_erwartet_morgen` in `regen_skip_aktiv_heute` umbenannt (Bedeutung hat sich geändert - zeigte vorher teils morgen, teils heute, jetzt eindeutig heute).

### Added
- **Neue Button-Entity `Jetzt neu berechnen`.** War bisher nur als Aktion in den Entwicklerwerkzeugen erreichbar. Seit dem idempotenten Datenmodell (v1.4.0) ist ein manueller Aufruf zu jeder Tages- und Nachtzeit unschädlich - jetzt auch als normale Dashboard-Kachel verfügbar.

## [1.11.2]

### Fixed
- **`daily_reset=True` war für den Regen-Messsensor semantisch falsch.** Dieses Flag ist für Mitternachts-Zähler gedacht (z.B. PV-Ertrag) und verbietet dort zurecht einen Fallback über die Tagesgrenze hinweg. Der DWD-Regensensor (`Precipitation last 24 hours`) ist aber ein **rollierendes** 24h-Fenster, kein Mitternachts-Zähler - ein wenige Stunden alter Fallback bleibt auch über Mitternacht hinweg sinnvoll. Mit `daily_reset=True` konnte ein kurzer, transienter Ausfall des Sensors (Radar-Datenlücke) kurz vor der abendlichen Berechnung dazu führen, dass ein eigentlich noch gültiger Fallback-Wert (unter der 26h-Grenze) zusätzlich verworfen wurde, sobald der letzte gecachte Erfolg zufällig vom Vortag stammte.

### Added
- **Erfolgs-Log für planmäßige Läufe.** Bisher wurde nur bei Fehlern geloggt - ein stiller Erfolg und ein stiller Ausfall (z.B. durch einen nicht registrierten Timer) waren dadurch im Protokoll nicht zu unterscheiden. Jeder erfolgreiche planmäßige Lauf schreibt jetzt eine Info-Zeile mit ET0-Wert und verwendeter Niederschlagsquelle.

## [1.11.1]

### Added
- **Eigenes Icon und Logo.** Seit Home Assistant 2026.3 können Custom-Integrationen ihre Brand-Bilder direkt mitliefern (Ordner `brand/`), ohne den Umweg über einen Pull Request ins zentrale `home-assistant/brands`-Repository. Lokale Bilder haben Vorrang vor dem CDN. Enthalten sind `icon.png`/`icon@2x.png` (256/512 px, quadratisch) und `logo.png`/`logo@2x.png` (Querformat). Motiv: Wassertropfen vor Sonne - die beiden Größen, aus denen sich die Evapotranspiration ergibt.

**Voraussetzung:** Home Assistant 2026.3 oder neuer. Bei älteren Versionen bleibt der graue Platzhalter, ohne dass etwas kaputtgeht.

## [1.11.0]

### Added
- **Neuer Sensor `Niederschlag angerechnet`** – zeigt die Regenmenge, die tatsächlich in die Wasserbilanz des Tages eingeflossen ist (nach Wirksamkeitsfaktor). Bisher war das nur als Attribut an `ET0 Saisonsumme` versteckt. Attribute: `quelle` (im Klartext, z.B. „Radar-Messung (DWD)" oder „Wettervorhersage"), `quelle_technisch`, `rohmenge_mm` (vor Wirksamkeitsfaktor) und `regen_prognose_morgen_mm`. Erleichtert das Nachvollziehen, ob eine gemessene oder prognostizierte Menge verrechnet wurde - und mit dem Verlauf lässt sich beides über die Zeit vergleichen.

## [1.10.1]

### Fixed
- **Regen-Skip und Frost-Skip bewerteten bei manueller Neuberechnung den falschen Tag.** Beide bezogen sich auf „morgen" bzw. „den ersten Vorschautag" relativ zum **Rechenzeitpunkt** statt auf den Tag, an dem tatsächlich gegossen wird. Ein manuelles `recalculate` in den frühen Morgenstunden – also kurz vor dem Gießen – bewertete dadurch bereits den übernächsten Tag und konnte einen aktiven Skip fälschlich aufheben (oder umgekehrt einen setzen). Beide Prüfungen richten sich jetzt am **nächsten Bewässerungsmorgen** aus: vor Mittag ist das der laufende Tag, danach der Folgetag. Der reguläre Abendlauf verhält sich unverändert.

## [1.10.0]

Beide Ergänzungen adressieren dieselbe Grundfrage: Die Bilanz rechnete bisher mit idealisierten Annahmen - unbegrenzt speicherfähiger Boden, verlustfreie Ausbringung. Beides führt zu Wasserverschwendung, also genau dem, was das System verhindern soll.

### Added
- **Nutzbare Feldkapazität pro Zone** (`field_capacity_mm`, Standard 20 mm). Obergrenze für das Defizit: Mehr Wasser als das kann die Wurzelzone nicht halten, alles darüber versickert ungenutzt in die Tiefe. Ohne diesen Deckel wuchs das Defizit z.B. über eine längere Abwesenheit unbegrenzt weiter und hätte anschließend eine Bewässerungsmenge gefordert, die größtenteils verloren gegangen wäre. Richtwerte: Sand 10–15, Lehm 20–30, Ton 25–35 mm.
- **Wirkungsgrad der Ausbringung pro Zone** (`irrigation_efficiency`, Standard 0,75 für Rasen/Sprinkler und 0,85 für Tropfschlauch). Sprinkler verlieren real 20–30 % durch Windabdrift, Verdunstung und ungleiche Verteilung. Um ein Defizit von X mm tatsächlich zu decken, müssen X ÷ Wirkungsgrad ausgebracht werden. Das schließt die Inkonsistenz zum bereits vorhandenen `rain_effectiveness`, der genau dieselbe Überlegung für Regen anstellt.
- Neues Attribut `auszubringen_brutto_mm` an `Bewässerungsdauer <Zone>` – die tatsächlich auszubringende Menge inklusive Verlusten. Die Bewässerungsdauer berücksichtigt sie automatisch; dosisbasierte Systeme (z.B. Aiper) sollten sie im Skript zur Dosis-Auswahl heranziehen.

### Hinweis
Die Defaults sind bewusst konservativ gewählt – allerdings in unterschiedliche Richtungen: Bei der Feldkapazität ist ein *niedriger* Wert vorsichtig (häufiger, kleiner gießen), beim Wirkungsgrad ein *niedriger* (mehr ausbringen). Beides zusammen führt zu häufigerem, kleinerem Gießen statt seltener großer Gaben.

## [1.9.0]

### Added
- **Frostschutz während der laufenden Saison.** Die bisherige Frostlogik diente ausschließlich dem Equipment-Abbau (mehrtägige Vorwarnzeit). Neu wird zusätzlich geprüft, ob für die **unmittelbar bevorstehende Nacht** Frost erwartet wird - in dem Fall wird die Bewässerung ausgesetzt, da nasses Laub bei Frost schädlicher ist als trockenes. Sichtbar als Attribut `frost_skip_aktiv` an `Bewässerungsdauer <Zone>`; fließt in `bewaesserung_erlaubt` ein, Automationen brauchen also keine Anpassung.

### Hinweis zur begleitenden Skript-Änderung (nicht Teil des Repos)
Das Bewässerungs-Skript hat eine **Erfolgskontrolle** erhalten. Bisher wurde `reset_deficit` bedingungslos nach dem Durchlauf aufgerufen - auch wenn `wait_for_trigger` in den Timeout lief. Ein Gerät, das wegen leerem Akku, fehlendem Wasserdruck oder Funkproblem gar nicht gießt, wurde dadurch als "erledigt" verbucht: die Bilanz sprang auf 0, der Rasen blieb trocken, das Dashboard zeigte grün. Das war die einzige Stelle im System, an der ein stiller Fehler unmittelbar Pflanzenschaden verursachen konnte.

Neu wird zweistufig geprüft (läuft das Gerät überhaupt an? endet es regulär?) und nur tatsächlich ausgebrachtes Wasser verbucht - bei nur einem funktionierenden Aiper entsprechend die halbe Dosis, bei Totalausfall gar keine Buchung. Zusätzlich geht eine Warnmeldung raus.

## [1.8.0] - Fehlererkennung

Die Fehler der letzten Versionen (Datenverlust bei der Storage-Migration, fehlender Mitternachts-Rollover, blockierendes Pflichtfeld) hatten eines gemeinsam: Sie passierten **still** und fielen erst Tage später zufällig auf. Diese Version ergänzt deshalb keine neue Funktion, sondern die Fähigkeit, solche Zustände selbst zu erkennen und zu melden.

### Added
- **Neues Modul `health.py`** mit den Prüfregeln als reine, testbare Funktionen. Bewusst konservativ ausgelegt: gemeldet wird nur, was physikalisch unmöglich oder eindeutig fehlerhaft ist - Fehlalarme sind schädlicher als eine nicht gemeldete Auffälligkeit, weil sie dazu führen, dass Meldungen generell ignoriert werden.
- **Vier Prüfungen:**
  - *Ausbleibende Berechnung* – länger als 26 h kein erfolgreicher Lauf (Retry erschöpft, Timer nicht registriert, Integration hängt).
  - *Buchungslücke* – beim Rollover wurden Tage übersprungen, deren Verdunstung fehlt jetzt in der Bilanz.
  - *ET0-Plausibilität* – jahreszeitabhängige Unter- und absolute Obergrenze (12 mm/Tag). Erkennt u.a. den Fall „Berechnung lief ohne vollständigen PV-Tagesertrag" (ET0 nahe 0 im Sommer).
  - *Dauerhafter Fallback* – eine Quelle läuft seit mehreren Läufen nur noch über den zwischengespeicherten Wert, ist also faktisch tot. Ein einzelner Aussetzer löst bewusst nichts aus.
- **Neuer Sensor `Systemzustand`** (`ok`/`warnung`/`fehler`) mit den Befunden als Attribut - für den täglichen Blick aufs Dashboard.
- **Repair Issues**: Befunde erscheinen zusätzlich unter Einstellungen → Reparaturen und verschwinden automatisch, sobald das Problem behoben ist. Bewusst passiv - aktive Push-Benachrichtigungen gehören in eine selbst gesteuerte Automation, nicht in die Integration.

### Bewusst nicht umgesetzt
- Ein Backup/Restore-Mechanismus der Konfiguration wurde erwogen und verworfen: Er hätte die realen Fehler nicht verhindert (der Datenverlust fiel erst Stunden später auf, ein automatisches Backup hätte den kaputten Stand womöglich schon überschrieben). Früherkennung adressiert die Ursache statt der Symptome.

## [1.7.2]

### Fixed
- **Optionale Entity-Felder liessen sich nicht leer lassen.** `rain_sensor_entity` (neu in 1.6.0) und `weather_entity` waren zwar als `vol.Optional` deklariert, hatten aber `default=""` - ein leerer String ist für den `EntitySelector` kein gültiger Wert, wodurch das Konfigurationsformular nicht mehr gespeichert werden konnte, solange kein Sensor ausgewählt war. Beide Felder verwenden jetzt `suggested_value` statt eines Defaults: Bleibt das Feld leer, fehlt der Schlüssel schlicht im Ergebnis - das korrekte Verhalten für ein optionales Feld.

## [1.7.1]

### Fixed
- **Bewässerung hinkte seit 1.4.0 einen Tag hinterher.** Beim Datenmodell-Umbau wurde zwar die Nachhol-Prüfung des Tageswechsels implementiert (`_rollover_if_needed`), aber der eigentliche **Mitternachts-Timer fehlte**. Da die Prüfung nur innerhalb der Berechnung lief und diese nur einmal täglich (23:09) stattfindet, wanderte der Tagesbeitrag erst ~23 Stunden zu spät nach `carry`. Die Gieß-Automation am Morgen las dadurch ein um einen Tag veraltetes Defizit - im Extremfall wurde gar nicht gegossen, obwohl Bedarf bestand.
- Neuer Timer um 00:00:30, der ausschließlich umbucht und die Sensoren aktualisiert - bewusst **ohne** ET0-Neuberechnung, da der PV-Ertrag um Mitternacht auf 0 steht und eine Berechnung dort unbrauchbare Werte liefern würde. Die Gieß-Freigabe (Mindestabstand/Mindestdefizit/Dauer) wird mit dem neuen `carry` direkt neu bewertet.

## [1.7.0]

### Added
- **Neigungskorrektur der PV-Strahlung (Modulebene → Horizontale).** Bisher wurde der aus dem PV-Ertrag abgeleitete Strahlungswert direkt als horizontale Globalstrahlung verwendet. Tatsächlich messen PV-Module aber die Einstrahlung auf die *geneigte* Modulebene, während FAO-56 die *horizontale* Fläche braucht - das war die größte systematische Fehlerquelle der Näherung (Überschätzung von ET0, im Winter/Übergang besonders deutlich).
  - Verfahren: Rb-Geometriefaktor nach Liu & Jordan (Tageswerte), Diffusanteil nach Erbs-Korrelation aus dem Clearness-Index, isotropes Himmelsmodell für Diffus- und Bodenreflexion. Da der Diffusanteil vom gesuchten Horizontalwert abhängt, wird iterativ gelöst.
  - Neue Konfigurationsfelder: **PV-Dachneigung** (Grad, Standard 35, `0` deaktiviert die Korrektur) und **PV-Ausrichtung** (0 = Süd, −90 = Ost, +90 = West).
  - Neue Diagnose-Attribute an `ET0 Tagesreferenz`: `rs_modulebene_mj_m2` (Rohwert vor Korrektur) und `neigungskorrektur_faktor`.
  - Größenordnung bei 35° Süd: Faktor ~1,02 im Hochsommer, ~1,13 im Frühjahr, ~1,17 im Herbst - bei Bewölkung unter 1, da dann der Diffusanteil dominiert und eine geneigte Fläche weniger Himmel sieht.

### Bekannte Grenzen
- Der Ansatz behandelt nur eine einzelne Modulfläche mit einheitlicher Neigung/Ausrichtung. Bei Ost-West-Anlagen oder mehreren unterschiedlich ausgerichteten Teilflächen ist die Korrektur nicht anwendbar (Feld auf `0` setzen).
- Der verbleibende Fehler der PV-Näherung (Performance Ratio als fester Sammelwert, Temperaturabhängigkeit des Modulwirkungsgrads, Verschmutzung) bleibt bestehen.

## [1.6.1]

### Fixed
- **Datenverlust beim Update von 1.4.0 auf 1.5.0/1.6.0**: In 1.5.0 wurde der Storage-Schlüssel `carry_deficit` zu `season_et0_carry` umbenannt - inklusive der Format-Erkennung beim Laden. Ein von 1.4.0 geschriebener Speicher wurde dadurch fälschlich als "ganz altes Format" eingestuft, worauf die Migration nach dem Schlüssel `zone_deficits` suchte, den 1.4.0 gar nicht mehr schrieb (dort: `zone_carry`). Ergebnis: **alle Zonen-Defizite wurden beim Update auf 0 zurückgesetzt.** Die Format-Erkennung berücksichtigt jetzt alle drei Storage-Generationen.

## [1.6.0]

### Fixed
- **Niederschlagsabzug war tageszeitabhängig zufällig und konzeptionell falsch.** Bisher wurde das `precipitation`-Attribut der weather-Entity gelesen - das ist aber ein Momentan-/Prognosewert des aktuellen Vorhersageintervalls, kein Tagesniederschlag. Ein Gewitter um 15 Uhr war beim Abendlauf um 23 Uhr längst nicht mehr sichtbar und fehlte damit vollständig in der Bilanz. Jetzt wird die **Tagessumme** über `weather.get_forecasts` ermittelt (dieselbe Mechanik wie beim Regen-Skip).

### Added
- **Optionaler Sensor für gemessenen Tagesniederschlag** (`rain_sensor_entity`): Ist er konfiguriert (z.B. von einer eigenen Wetterstation), hat er Vorrang vor der Vorhersage - gemessen schlägt prognostiziert. Fällt er aus, wird automatisch auf die Prognose zurückgegriffen. Behandelt wird er als Tageszähler (`daily_reset=True`), d.h. kein Fallback über Mitternacht hinweg.
- **Regen-Wirksamkeitsfaktor** (`rain_effectiveness`, Standard 1.0): Nicht jeder mm Regen erreicht die Wurzelzone - bei Starkregen fließt ein Teil oberflächlich ab. 1.0 rechnet Regen voll an (spart Wasser, gießt seltener), 0.7-0.8 ist die konservative Einstellung (gießt häufiger).
- Neue Diagnose-Attribute an `ET0 Saisonsumme`: `niederschlag_angerechnet_mm`, `niederschlag_roh_mm` und `niederschlag_quelle` (gemessen/prognose/keine) - macht auf einen Blick nachvollziehbar, woher der Regenwert kam.

## [1.5.0]

### Changed
- **`Bewässerungsdefizit` (global) → `ET0 Saisonsumme`**: Der globale Sensor war ein Überbleibsel aus der Zeit vor den Zonen. Er wurde von nichts mehr verwendet, aber auch von nichts mehr zurückgesetzt (Bewässerung reduziert nur die Zonen-Bilanzen) - und wuchs dadurch als vermeintliche "Bilanz" unbegrenzt an. Er zeigt jetzt ehrlich das, was er tatsächlich ist: die **kumulierte ET0-Verdunstung seit Saisonstart**. Kein Niederschlagsabzug, keine Bewässerungsverrechnung, Reset nur beim Saisonwechsel. `state_class` entsprechend auf `total` geändert.
- Für die Gieß-Entscheidung sind unverändert ausschließlich die zonenspezifischen Sensoren maßgeblich - an den Automationen ändert sich nichts.

### Migration
- Der bisherige globale Wert war eine (nie zurückgesetzte) Bilanz und lässt sich nicht sinnvoll in eine ET0-Summe umrechnen → die Saisonsumme startet einmalig sauber bei 0. Die Zonen-Defizite bleiben unverändert erhalten.
- **Hinweis:** Die Entity-ID bleibt aus Kompatibilitätsgründen unverändert (`..._bewasserungsdefizit`), nur der Anzeigename ändert sich. Wer die ID angleichen möchte, kann sie einmalig manuell über Einstellungen → Entitäten umbenennen.

## [1.4.0] - Datenmodell-Umbau: Tages-Sperre entfällt

Die bisherige Buchungslogik war **additiv** (`defizit += ETc`). Weil man bei einer Addition zwangsläufig verhindern muss, dass zweimal addiert wird, brauchte es eine "Tages-Sperre" - und die hat eine ganze Reihe von Folgeproblemen erzeugt (blockierte Korrekturen, verfälschte Werte durch Testläufe zur falschen Zeit, ein `force`-Flag als Krücke für die Krücke). Diese Version ersetzt das Fundament durch ein Modell, in dem die Berechnung **idempotent** ist.

### Changed
- **Neues Datenmodell `carry` + `today`**:
  - `carry` = aufgelaufenes Defizit **abgeschlossener** Tage, abzüglich Bewässerung → die Basis für die Gieß-Entscheidung.
  - `today` = ETc − Niederschlag des **laufenden** Tages → wird bei jeder Berechnung **überschrieben**, nie addiert.
  - Beim Tageswechsel wandert `today` per Rollover in `carry`.
- **Die Tages-Sperre entfällt ersatzlos.** Mehrfaches `recalculate` am selben Tag ist jetzt folgenlos, weil Überschreiben idempotent ist. Ein Testlauf zu einem ungünstigen Zeitpunkt (z.B. kurz nach Mitternacht mit PV-Ertrag=0) verfälscht die Bilanz nicht mehr dauerhaft - der reguläre Abendlauf überschreibt ihn einfach.
- **Rollover mit Nachhol-Prüfung** statt reinem Mitternachts-Timer: Der Tageswechsel wird bei jeder Berechnung geprüft und nachgeholt, falls er verpasst wurde (HA-Neustart, Update, Stromausfall um Mitternacht).
- Automatische **Migration** des bestehenden gespeicherten Zustands beim ersten Start (bereits gebuchter heutiger Beitrag wird korrekt herausgerechnet).

### Added
- Neuer Sensor **`Defizit laufend <Zone>`**: abgeschlossene Tage + laufender Tag. Bewegt sich im Tagesverlauf, im Gegensatz zum Gieß-Defizit, das nach dem morgendlichen Gießen bis zum Abend auf 0 steht (löst nebenbei das "toter Tacho"-Problem im Dashboard).
- Neue Attribute: `defizit_laufend_mm`, `laufender_tag`, `heutiger_beitrag_mm` an den jeweiligen Sensoren.

### Removed
- **`force`-Parameter des `recalculate`-Services** (eingeführt in 1.3.0) - durch die idempotente Berechnung ersatzlos überflüssig geworden.

## [1.3.1]

### Added
- **Diagnose-Transparenz für den Buchungs-Zustand**: `heute_bereits_gebucht` (= internes `last_processed_date`) und `heutiger_beitrag_mm`/`heutiger_beitrag_referenz_mm` sind jetzt als Attribute an `ET0 Tagesreferenz` (global) und `Bewässerungsdefizit <Zone>` (pro Zone) sichtbar. Bisher musste dieser interne Zustand mühsam aus Verlaufsgraphen rekonstruiert werden, was wiederholt zu falschen Annahmen bei der Fehlersuche geführt hat - jetzt direkt einsehbar.

## [1.3.0]

### Added
- **`recalculate`-Service um Feld `force` erweitert**: Löst gezielt die Tages-Sperre, indem die HEUTIGE (bereits erfolgte) Buchung rückgängig gemacht wird, bevor neu berechnet wird - ohne die Bilanz vorheriger Tage zu beeinflussen. Behebt eine echte Lücke: bisher gab es keinen Weg, eine fehlerhafte Buchung desselben Tages (z.B. ein Testlauf kurz nach Mitternacht mit PV-Ertrag=0, der eine viel zu niedrige ET0/ETc einbucht) zu korrigieren, außer bis zum nächsten Kalendertag zu warten oder einen globalen Reset zu machen (der auch andere Zonen/Tage mit zurücksetzt).
- Neue interne Coordinator-Methode `async_force_recalculate()` sowie das Tracking `_today_contribution`/`_today_contribution_global`, das sich merkt, wie viel eine Buchung tatsächlich zur Bilanz beigetragen hat (nicht nur ob gebucht wurde).

## [1.2.2]

### Fixed
- **Zonen-Reset mit `amount_mm` setzte das Defizit bisher hart auf 0**, statt die tatsächlich abgegebene Menge abzuziehen. Bei dosisbasierten Systemen mit nur diskreten Mengenstufen (z.B. Aiper: 3/6/13mm) führte das dazu, dass bei "nächstgelegener Dosis" ein Rest-Defizit fälschlich verschwand (z.B. 4,2mm Bedarf, 3mm geliefert → Bilanz zeigte 0 statt korrekt 1,2mm) bzw. bei Überdosierung ein Guthaben nicht erfasst wurde. `async_reset_deficit` zieht `amount_mm` jetzt vom aktuellen Defizit ab (Untergrenze -10mm, analog zur täglichen Fortschreibung) statt es zu überschreiben. Ohne `amount_mm`-Angabe bleibt das alte Verhalten (hart auf 0) für Abwärtskompatibilität erhalten.

## [1.2.1]

### Fixed
- Zonen-Namensvergleich in `reset_deficit` schlug fehl, obwohl der übergebene Name optisch exakt mit dem konfigurierten Zonennamen übereinstimmte ("Zone 'Sträucher' nicht gefunden"). Ursache: unterschiedliche Unicode-Normalisierung von Umlauten (NFC vs. NFD) je nach Eingabequelle (Config-UI vs. YAML-Editor). Der Vergleich normalisiert beide Seiten jetzt vor dem Abgleich (`unicodedata.normalize("NFC", ...)`, zusätzlich mit `.strip()`).

## [1.2.0]

### Added
- **Mindestdefizit pro Zone** (`min_deficit_mm`, Standard 1,5 mm). Verhindert Bewässerung bei nur geringfügigem Wasserbedarf. Konfigurierbar im Zonen-Schritt (0–20 mm).
- **Kombiniertes `bewaesserung_erlaubt`-Attribut** an `Bewässerungsdauer <Zone>`: fasst Regen-Skip, Mindestabstand und Mindestdefizit zu einem einzigen Flag zusammen - Automationen müssen jetzt nur noch eine statt drei Bedingungen prüfen.
- **Neue Binary-Sensor-Entitäten für die Fehlersuche** - machen die einzelnen Bausteine der Gieß-Entscheidung direkt auf dem Dashboard sichtbar, statt nur als Attribut verborgen zu sein:
  - `Mindestabstand erfüllt <Zone>` (pro Zone)
  - `Mindestdefizit erfüllt <Zone>` (pro Zone)
  - `Regen erwartet (Skip aktiv)` (global, inkl. Attribut mit der vorhergesagten Regenmenge)

### Changed
- `Bewässerungsdauer <Zone>` wird jetzt zusätzlich auf 0 gesetzt, wenn das konfigurierte Mindestdefizit noch nicht erreicht ist (bisher nur Regen-Skip und Mindestabstand).

## [1.1.0]

### Added
- **Mindestabstand zwischen Bewässerungen pro Zone** (`min_days`, Standard 1 Tag = bisheriges Verhalten unverändert). Verhindert zu häufiges, oberflächliches Gießen zugunsten selteneren, dafür tieferen Gießens (fördert Wurzelwachstum). Konfigurierbar im Zonen-Schritt des Einrichtungs-/Konfigurieren-Dialogs (1–14 Tage).
- Neue Attribute an `Bewässerungsdauer <Zone>`: `mindestabstand_erfuellt` (bool) und `tage_seit_letzter_bewaesserung`.
- Neue interne Coordinator-Methode `_min_interval_status()` zur Berechnung des Tagesabstands seit der letzten dokumentierten Bewässerung dieser Zone (basiert auf dem bereits vorhandenen "Zuletzt bewässert"-Zeitstempel).

### Changed
- `Bewässerungsdauer <Zone>` wird jetzt zusätzlich zum Regen-Skip auch dann auf 0 gesetzt, wenn der konfigurierte Mindestabstand seit der letzten Bewässerung noch nicht erreicht ist.

## [1.0.1]

### Fixed
- `after_dependencies: ["met"]` im Manifest ergänzt: verhindert eine mögliche Race Condition beim HA-Start, bei der die Wetter-Vorhersage-Abfrage (Regen-Skip, Frost-Erkennung) fehlschlägt, weil die met.no-Integration ihre Entity zum Zeitpunkt unseres ersten Laufs noch nicht bereitgestellt hat ("Service call requested response data but did not match any entities").

## [1.0.0] - Erster dokumentierter Stand

Die Integration ist iterativ aus einer einfachen YAML-Paket-Lösung heraus zu einer vollständigen Custom Component gewachsen. Diese erste Version fasst die gesamte bisherige Entwicklung zusammen.

### Added – Kernfunktion
- FAO-56 Penman-Monteith ET0-Berechnung (`et0.py`), Solarstrahlung näherungsweise aus dem PV-Tagesertrag abgeleitet statt über einen dedizierten Pyranometer-Sensor
- `DataUpdateCoordinator`-basierte Architektur mit persistenter Speicherung (`homeassistant.helpers.storage.Store`)
- Config Flow (2 Schritte: Allgemein + Zonen) mit Eingabe-Validierung der gewählten Entities vor dem Speichern
- Options Flow zur nachträglichen Anpassung aller Einstellungen

### Added – Zonen & Bewässerungslogik
- Bis zu 3 konfigurierbare Zonen mit individuellem Kc-Faktor und Tropfrate
- Pro-Zone-Sensoren: ETc, Bewässerungsdefizit, Bewässerungsdauer, Zuletzt bewässert (inkl. abgegebener Menge)
- Tages-Sperre: Bilanz wird pro Kalendertag nur einmal fortgeschrieben, unabhängig davon wie oft neu berechnet/neu gestartet wird
- Vorausschauender Regen-Skip über `weather.get_forecasts` (setzt `Bewässerungsdauer` bei erwarteten Niederschlag auf 0, ohne die Bilanz selbst zu beeinflussen)

### Added – Saison- & Frostmanagement
- `switch.gartensaison_aktiv` zum manuellen Pausieren der kompletten Logik (setzt bei jedem Umschalten die Bilanz zurück)
- Frost-Erkennung über die Tiefsttemperatur-Vorhersage (`binary_sensor.frost_erwartet...`, "sticky" bis Equipment-Abbau bestätigt)
- Frühjahrs-Erkennung anhand Kalenderdatum + fehlender Frost-Vorhersage (`binary_sensor.fruehjahr_bereit...`)
- Service `equipment_status_setzen`: verkettet die Bestätigung "Equipment verstaut/aufgebaut" automatisch mit dem Saison-Schalter

### Added – Ausfallsicherheit & Diagnose
- Retry-Mechanismus für den geplanten Tageslauf (bis zu 3 Versuche im 10-Minuten-Abstand)
- Fallback auf den letzten bekannten Wert bei kurzzeitig nicht verfügbaren Quellen (max. 26h)
- Tages-Zähler-Sonderfall (`daily_reset`): Fallback für den PV-Ertragssensor wird bewusst NICHT über eine Mitternachtsgrenze hinweg verwendet
- Ausführliche Diagnose-Logs (exakter Entity-Zustand, `last_exception` direkt in Retry-Meldungen, Momentaufnahme aller Eingangswerte)
- Temporärer `DIAGNOSE_MODE`-Schalter für stündliche statt tägliche Läufe während der Fehlersuche

### Fixed
- `NumberSelector`-Konfiguration mit `step < 0.001` führte zu einem stillen, unprotokollierten 400-Fehler beim Öffnen des Einrichtungsdialogs (HA-interne Validierungsregel)
- `OptionsFlow.__init__` mit manueller `self.config_entry`-Zuweisung crashte in aktuellen HA-Versionen (`config_entry` ist eine reine Property der Basisklasse)
- Zeit-Parsing (`update_time`) akzeptiert jetzt sowohl `HH:MM` als auch `HH:MM:SS` (ein Zeit-Picker ohne Sekunden lieferte nur 2 statt 3 Teile)
- Mehrfachzählung der Tagesbilanz bei wiederholten manuellen Neuberechnungen/Neustarts am selben Tag behoben (Tages-Sperre)
- `reset_deficit` löscht bei einem globalen Reset jetzt auch die Tages-Sperre selbst, damit direkt danach korrekt neu gebucht werden kann

### Known Issues / TODO
- Solarstrahlungs-Näherung berücksichtigt keine Dachneigung/-ausrichtung – für Bewässerungszwecke ausreichend, nicht wissenschaftlich exakt
- Performance Ratio muss einmalig gegen echte Referenzdaten kalibriert werden
- Tropfraten müssen pro Anlage manuell ermittelt werden
- `DIAGNOSE_MODE` steht in dieser Version auf `False` (Normalbetrieb) – während der PV-Sensor-Fehlersuche zeitweise auf `True`
