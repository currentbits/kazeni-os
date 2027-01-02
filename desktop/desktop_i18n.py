"""Language for the customisation pilot, independent of the system locale."""

import os
from pathlib import Path
import stat
import tempfile


def preference():
    folder = Path(os.environ.get("XDG_CONFIG_HOME", ""))
    if not folder.is_absolute():
        folder = Path.home() / ".config"
    return folder / "kazeni" / "interface-language"


def read_language():
    try:
        with open(preference(), "rb", opener=lambda path, flags: os.open(
                path, flags | os.O_NONBLOCK | os.O_NOFOLLOW)) as source:
            if stat.S_ISREG(os.fstat(source.fileno()).st_mode) and source.read(4) == b"nl\n":
                return "nl"
    except OSError:
        pass
    return "en"


def save_language(language):
    if language not in ("en", "nl"):
        raise ValueError("Unsupported interface language")
    path = preference()
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        try:
            handle.write((language + "\n").encode())
            handle.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


# Keep the language of an open dialog stable until Settings is reopened.
LANGUAGE = read_language()


def tr(message):
    return DUTCH.get(message, message) if LANGUAGE == "nl" else message


DUTCH = {
    "Extensions": "Uitbreidingen",
    "Appearance": "Uiterlijk",
    "Language": "Taal",
    "Theme gallery and bar…": "Themagalerij en balk…",
    "Theme gallery and bar": "Themagalerij en balk",
    "Try for 15 seconds": "15 seconden proberen",
    "Keep": "Behouden",
    "Revert": "Terugzetten",
    "Close": "Sluiten",
    "Cancel": "Annuleren",
    "Edit copy…": "Kopie bewerken…",
    "Clock": "Klok",
    "System load": "Systeembelasting",
    "Queue widget": "Wachtrijwidget",
    "Move up": "Omhoog",
    "Move down": "Omlaag",
    "Restore defaults": "Standaardwaarden herstellen",
    "Optional bar items": "Optionele balkonderdelen",
    "Desktop profile": "Bureaubladprofiel",
    "Export profile…": "Profiel exporteren…",
    "Import profile…": "Profiel importeren…",
    "Undo import…": "Import ongedaan maken…",
    "Edit shell colours…": "Shellkleuren bewerken…",
    "Edit shell colours": "Shellkleuren bewerken",
    "Interface language": "Taal van de interface",
    "Save language": "Taal opslaan",
    "Reopen Settings to use this language.": "Open Instellingen opnieuw om deze taal te gebruiken.",
    "Could not save your language.": "Kan de taal niet opslaan.",
    "This pilot covers customisation and extensions. Keyboard and region stay unchanged.":
        "Deze proefversie vertaalt de aanpassingen en uitbreidingen. Toetsenbord en regio blijven gelijk.",
}

DUTCH.update({
    "Theme": "Thema",
    "Current appearance": "Huidig uiterlijk",
    "Starting preview…": "Voorbeeld starten…",
    "Preview ended.": "Voorbeeld beëindigd.",
    "Use in preview": "Gebruiken in voorbeeld",
    "New terminal": "Nieuwe terminal",
    "These settings already match.": "Deze instellingen zijn al gelijk.",
    "Reverting in {seconds} s": "Terugzetten over {seconds} s",
    "Defaults are ready to try. Kitsu will be visible with standard motion.":
        "Probeer de standaardinstellingen. Kitsu wordt zichtbaar met normale beweging.",
    "Preview unavailable. Close and reopen the gallery to refresh.":
        "Voorbeeld niet beschikbaar. Sluit de galerij en open deze opnieuw.",
    "Could not confirm the changes. Reopen the gallery to check.":
        "Kan de wijzigingen niet bevestigen. Open de galerij opnieuw ter controle.",
    "Colour edits affect the shell. New terminals use the built-in theme unless you have your own colours.":
        "Kleurwijzigingen gelden voor de shell. Nieuwe terminals gebruiken het ingebouwde thema of je eigen kleuren.",
    "The queue appears only with a permitted widget. Recording, sharing and approval controls stay available.":
        "De wachtrij vereist een toegestane widget. Bediening voor opname, delen en goedkeuring blijft beschikbaar.",
})

DUTCH.update({
    "Added permissions": "Nieuwe rechten",
    "All extensions are disabled.": "Alle uitbreidingen zijn uitgeschakeld.",
    "Allow extensions": "Uitbreidingen toestaan",
    "Allow local job counts?": "Lokale taakaantallen toestaan?",
    "Allow this widget to show the number of running and queued jobs in the current local project?":
        "Mag deze widget het aantal actieve en wachtende taken in het huidige lokale project weergeven?",
    "Compatible Kazeni versions": "Geschikte Kazeni-versies",
    "Could not read or save extension data.": "Kan uitbreidingsgegevens niet lezen of opslaan.",
    "Disable": "Uitschakelen",
    "Disable all extensions": "Alle uitbreidingen uitschakelen",
    "Disable all extensions to hide widgets and stop their data feeds.":
        "Schakel alle uitbreidingen uit om widgets te verbergen en de gegevensstroom te stoppen.",
    "Disabled · access allowed": "Uitgeschakeld · toegang verleend",
    "Disabled · access required": "Uitgeschakeld · toegang nodig",
    "Enable": "Inschakelen",
    "Enabled": "Ingeschakeld",
    "Extension recovery": "Uitbreidingen herstellen",
    "Extensions are unavailable on disposable agent desktops.": "Uitbreidingen zijn niet beschikbaar op tijdelijke agentdesktops.",
    "Inspect example": "Voorbeeld bekijken",
    "Inspect installed": "Details bekijken",
    "Inspect, install and manage signed desktop widgets.": "Bekijk, installeer en beheer ondertekende bureaubladwidgets.",
    "Install": "Installeren",
    "Install or update": "Installeren of bijwerken",
    "Install update": "Update installeren",
    "Installed version {version}": "Geïnstalleerde versie {version}",
    "Installed widget": "Geïnstalleerde widget",
    "Kazeni widgets (*.kazeni-widget);;All files (*)": "Kazeni-widgets (*.kazeni-widget);;Alle bestanden (*)",
    "Local running and queued job counts": "Aantal actieve en wachtende lokale taken",
    "None": "Geen",
    "Offline examples": "Offline voorbeelden",
    "Open widget bundle": "Widgetpakket openen",
    "Open widget bundle…": "Widgetpakket openen…",
    "Publisher": "Uitgever",
    "Read the clipboard": "Klembord lezen",
    "Remove": "Verwijderen",
    "Remove widget?": "Widget verwijderen?",
    "Removed permissions": "Vervallen rechten",
    "Requested permissions": "Gevraagde rechten",
    "Requested permissions are unchanged.": "De gevraagde rechten zijn ongewijzigd.",
    "Reset damaged extension state": "Beschadigde instellingen herstellen",
    "Reset extension state?": "Uitbreidingen opnieuw instellen?",
    "Review signed widget": "Ondertekende widget controleren",
    "Revoke access": "Toegang intrekken",
    "Roll back": "Vorige versie",
    "Signing identity": "Ondertekenaar",
    "Signing key SHA-256": "SHA-256 van de sleutel",
    "Remove it before installing a new example. You’ll be asked for access again.":
        "Verwijder de widget voor je een nieuw voorbeeld installeert. Je moet opnieuw toestemming geven.",
    "The installed widget could not be verified.": "De geïnstalleerde widget kon niet worden geverifieerd.",
    "The saved extension state could not be read.": "De instellingen van de uitbreidingen zijn onleesbaar.",
    "The widget stays disabled until you enable it and allow access.": "De widget blijft uit totdat je deze inschakelt en toegang geeft.",
    "There is no installed widget.": "Er is geen widget geïnstalleerd.",
    "This clears the saved widget versions and permission choices.": "Hiermee wis je opgeslagen widgetversies en rechten.",
    "This removes the installed widget and its rollback copy.": "Hiermee verwijder je de widget en de vorige versie.",
    "This session started without extensions.": "Deze sessie is zonder uitbreidingen gestart.",
    "Version {version}": "Versie {version}",
    "Widget version": "Widgetversie",
    "{minimum} up to {before} (exclusive)": "{minimum} tot {before} (exclusief)",
    "This widget requests unsupported permissions.": "Deze widget vraagt rechten die niet worden ondersteund.",
    "This widget uses unsupported controls.": "Deze widget gebruikt niet-ondersteunde onderdelen.",
    "This widget is incompatible with this version of Kazeni.": "Deze widget werkt niet met deze Kazeni-versie.",
    "Job queue v1": "Taakwachtrij v1",
    "Job queue v2": "Taakwachtrij v2",
    "Job queue update requesting clipboard access": "Update voor de taakwachtrij met toegang tot het klembord",
    "Accent": "Accent",
    "Accent contrast  {ratio:.1f} to 1": "Accentcontrast  {ratio:.1f} op 1",
    "After": "Straks",
    "Apply built-in shortcuts": "Ingebouwde sneltoetsen toepassen",
    "Apply colours": "Kleuren toepassen",
    "Apply profile": "Profiel toepassen",
    "Applying this profile replaces the previous undo point.": "Dit profiel vervangt het vorige herstelpunt voor import.",
    "Bar items": "Balkonderdelen",
    "Bottom": "Onder",
    "Choose a new file or an existing Kazeni desktop profile.": "Kies een nieuw bestand of een bestaand Kazeni-bureaubladprofiel.",
    "Choose colour": "Kleur kiezen",
    "Choose {setting} colour": "Kleur kiezen voor {setting}",
    "Choose…": "Kiezen…",
    "Continue to save": "Verder naar opslaan",
    "Could not complete the profile change. Reopen Appearance to check recovery.": "Profielwijziging niet voltooid. Open Uiterlijk opnieuw om het herstel te controleren.",
    "Could not confirm the change. Review the current appearance and try again.": "Wijziging niet bevestigd. Controleer het uiterlijk en probeer het opnieuw.",
    "Could not open this profile.": "Kan dit profiel niet openen.",
    "Could not read the desktop profile or finish recovery.": "Kan het profiel niet lezen of het herstel niet voltooien.",
    "Could not read the selected settings for export.": "Kan de gekozen instellingen niet lezen voor export.",
    "Could not save this profile. Choose a writable file.": "Opslaan mislukt. Kies een schrijfbaar bestand.",
    "Current": "Nu",
    "Custom colours apply to the shell. Apps and the lock screen keep the built-in theme.": "Eigen kleuren gelden voor de shell. Apps en het vergrendelscherm behouden het ingebouwde thema.",
    "Desktop profile applied.": "Bureaubladprofiel toegepast.",
    "Desktop profile change recovered.": "Profielwijziging hersteld.",
    "Desktop profile exported.": "Bureaubladprofiel geëxporteerd.",
    "Desktop settings changed. Review the current settings and try again.": "De instellingen zijn gewijzigd. Controleer ze en probeer het opnieuw.",
    "Dock": "Dock",
    "Dock auto-hide": "Dock automatisch verbergen",
    "Dock icon size": "Pictogramgrootte in dock",
    "Dock position": "Dockpositie",
    "Dock settings are unavailable and will be skipped.": "Dockinstellingen zijn niet beschikbaar en worden overgeslagen.",
    "Enter six hex digits after #, for example #ffb17a.": "Voer zes hexadecimale cijfers in na #, zoals #ffb17a.",
    "Export desktop profile": "Bureaubladprofiel exporteren",
    "Follow theme": "Thema volgen",
    "Hidden": "Verborgen",
    "Import desktop profile": "Bureaubladprofiel importeren",
    "Import undone.": "Import ongedaan gemaakt.",
    "Include custom keys for built-in shortcuts": "Eigen toetsen voor ingebouwde sneltoetsen opnemen",
    "Interrupted profile change rolled back where it was still applied.": "De onderbroken wijziging is teruggedraaid waar deze nog actief was.",
    "Invalid or incompatible desktop profile. Nothing changed.": "Ongeldig of ongeschikt profiel. Er is niets gewijzigd.",
    "Just now": "Zojuist",
    "Kazeni desktop profile (*.json)": "Kazeni-bureaubladprofiel (*.json)",
    "Kitsu": "Kitsu",
    "Large": "Groot",
    "Later changes stay in place.": "Latere wijzigingen blijven behouden.",
    "Left": "Links",
    "Local job counts": "Aantal lokale taken",
    "Medium": "Normaal",
    "Motion": "Beweging",
    "No imported changes remain to undo.": "Er zijn geen geïmporteerde wijzigingen meer om terug te draaien.",
    "Notifications": "Meldingen",
    "Off": "Uit",
    "On": "Aan",
    "Pinned apps stay with this desktop.": "Vastgemaakte apps blijven op dit bureaublad.",
    "Reduced": "Verminderd",
    "Review desktop profile": "Bureaubladprofiel controleren",
    "Review previous settings": "Vorige instellingen controleren",
    "Right": "Rechts",
    "Setting": "Instelling",
    "Share appearance, bar and dock settings. Pinned apps stay on this desktop.": "Deel het uiterlijk, de balk en het dock. Vastgemaakte apps blijven op dit bureaublad.",
    "Share desktop settings": "Bureaubladinstellingen delen",
    "Shell preview with the {wallpaper} wallpaper": "Shellvoorbeeld met achtergrond {wallpaper}",
    "Shortcut bindings cannot be checked right now and will be skipped.": "Sneltoetsen zijn nu niet te controleren en worden overgeslagen.",
    "Sign in to an updated desktop to use profiles.": "Meld je aan op een bijgewerkt bureaublad om profielen te gebruiken.",
    "Skipped": "Overgeslagen",
    "Skipped · {keys} is in use": "Overgeslagen · {keys} is in gebruik",
    "Small": "Klein",
    "Standard": "Standaard",
    "Surface": "Oppervlak",
    "The desktop returned different settings. Review the current appearance.": "De instellingen wijken af. Controleer het huidige uiterlijk.",
    "This shell does not support portable bar settings.": "Deze shell ondersteunt geen overdraagbare balkinstellingen.",
    "Unavailable": "Niet beschikbaar",
    "Undo import": "Import ongedaan maken",
    "Use a dark surface with at least 4.5 to 1 contrast for the accent and text.": "Kies een donkere achtergrond met minimaal 4,5 op 1 contrast voor accent en tekst.",
    "Use {theme} colours": "Kleuren van {theme} gebruiken",
    "Visible": "Zichtbaar",
    "Wallpaper": "Achtergrond",
    "Your desktop is ready": "Je bureaublad is klaar",
    "{setting} hex colour": "Hexkleur voor {setting}",
    "{theme} with custom colours": "{theme} met eigen kleuren",
    "{theme} · Share appearance, bar and dock settings. Shortcuts are optional.": "{theme} · Deel uiterlijk, balk en dock. Sneltoetsen zijn optioneel.",
    "Shell colours updated.": "Shellkleuren bijgewerkt.",
    "Theme and wallpaper": "Thema en achtergrond",
})

DUTCH.update({
    "Built-in": "Ingebouwd",
    "Custom": "Aangepast",
    "Jobs": "Taken",
    "Load": "Belasting",
    "Shell colours": "Shellkleuren",
})
