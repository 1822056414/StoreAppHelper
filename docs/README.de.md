# StoreAppHelper

[简体中文](../README.md) · [English](README.en.md) · [日本語](README.ja.md) · [Français](README.fr.md) · Deutsch · [Русский](README.ru.md)

StoreAppHelper ist ein portables Werkzeug für Windows 10 und 11 x64. Es durchsucht den Microsoft Store, lädt unterstützte Pakete herunter und verwendet Windows zur Installation oder Aktualisierung von `.appx`-, `.msix`-, `.appxbundle`- und `.msixbundle`-Dateien.

## Erste Schritte

Laden Sie die ZIP-Datei für Windows x64 herunter. Entpacken Sie das Archiv und starten Sie `StoreAppHelper.exe`. Die portable Version enthält die Python-Laufzeitumgebung. Oben im Fenster können Sie im Menü **Sprache** zwischen vereinfachtem Chinesisch, Englisch, Japanisch, Französisch, Deutsch und Russisch wählen. Die Änderung gilt sofort und wird gespeichert. [Neueste Version](https://github.com/1822056414/StoreAppHelper/releases/latest)

1. **Paket online suchen.** Geben Sie im Online-Tab den App-Namen, die Produktseiten-URL des Microsoft Store oder eine 12-stellige Product ID ein. Prüfen Sie bei einer Namenssuche den Herausgeber, bevor Sie ein Ergebnis auswählen und die Downloadlinks abrufen.
2. **Paket auswählen.** Prüfen Sie Version und Architektur, wählen Sie das Hauptpaket und laden Sie es herunter oder installieren Sie es gleich mit. Retail ist der Kanal für stabile Versionen. Pakete für eine andere Architektur stehen nur zum Download bereit.
3. **Lokales Paket installieren.** Öffnen Sie das Hauptpaket und prüfen Sie Version und Abhängigkeiten. StoreAppHelper sucht im selben Ordner nach Abhängigkeiten. Sie können auch Dateien oder Ordner mit Abhängigkeiten hinzufügen.

Die Installation erfolgt mit `Add-AppxPackage` in Windows PowerShell für das aktuelle Benutzerkonto. Windows prüft die Paketsignatur. Wenn der Fehler `0x80073D02` auftritt, schließen Sie die betroffenen Apps und wiederholen Sie die Installation. Alternativ können Sie Ihre Arbeit speichern und das erzwungene Schließen aktivieren und bestätigen. Dabei können auch andere Apps geschlossen werden, die eine gemeinsame Abhängigkeit nutzen.

## Downloads parallel ausführen und fortsetzen

Im Menü **Downloadoptionen** können Sie die Obergrenze für parallele Verbindungen auf 4, 8 oder 16 setzen. Die Voreinstellung ist 4. Die Einstellung gilt für die aktuelle Sitzung und für Downloads über gefundene Paketlinks und eingefügte Microsoft-HTTPS-Links.

Unterstützt der Microsoft-Server Anfragen für Bytebereiche, weist der Assistent jeder frei werdenden Verbindung den nächsten Abschnitt zu. Eine Route kann mehrere parallele Verbindungen nutzen. Wie viele Verbindungen gleichzeitig genutzt werden, hängt von der Paketgröße und der Anzahl der verbleibenden Abschnitte ab. Wenn der Server gleichzeitige Downloads drosselt, versuchen Sie es mit einer niedrigeren Obergrenze. Ohne Unterstützung für Bytebereiche verwendet der Assistent einen normalen Download.

Starten Sie nach einem Fehler oder Abbruch den Download desselben Pakets im selben Zielordner erneut. Ist ein Store-Link abgelaufen, versucht der Assistent einmal, ihn zu aktualisieren. Schlägt das fehl, rufen Sie neue Links ab und wählen Sie dieselbe Version und Architektur. Der Assistent setzt den Download fort, wenn er die Datei eindeutig wiedererkennt. Nach Abschluss prüft er die Dateigröße und, sofern verfügbar, die Prüfsumme.

Teildaten für die spätere Fortsetzung liegen im Ordner `.storeapphelper-resume` innerhalb des Zielordners. Wenn Sie diese Daten verwerfen möchten, schließen Sie den Assistenten und löschen Sie den Ordner.

## Downloadrouten

Rufen Sie die Paketlinks ab oder importieren Sie die HTML-Ergebnisse. Wählen Sie danach das Hauptpaket und klicken Sie auf **Downloadroute…**. Behalten Sie die Voreinstellung **Automatisch (empfohlen)** bei oder wählen Sie eine Microsoft-Route aus der Liste. Klicken Sie anschließend auf **Diese Route verwenden**. Die Liste zeigt Protokoll, Host und Verbindungsadresse.

Die manuelle Auswahl gilt in der aktuellen Sitzung für das gewählte Hauptpaket. Routen für Abhängigkeiten werden weiterhin automatisch gewählt. Ist die manuell gewählte Route nicht mehr verfügbar, klicken Sie auf **Routen aktualisieren** und wählen Sie eine andere Route oder den Automatikmodus.

### Automatikmodus

Der Assistent kann unterschiedliche Abschnitte gleichzeitig über mehrere Routen laden, wenn Paketprüfsumme und Testabschnitte übereinstimmen. Bei manueller Auswahl verwenden alle parallelen Verbindungen die gewählte Route.

Der Assistent ruft kleine Bytebereiche ab, um Microsoft-Downloadrouten zu vergleichen. Er bevorzugt Routen, die über die aktuelle Verbindung besser abschneiden. Er kann Microsoft-URLs für dasselbe Paket und dieselbe Prüfsumme vergleichen. Bei HTTPS-Downloads verwenden auch die Alternativrouten HTTPS. Bei einer direkten Verbindung kann er auch bis zu zwei öffentliche IP-Adressen testen, die das System-DNS zum selben Microsoft-Hostnamen liefert. Downloads über den Systemproxy laufen weiterhin über diesen Proxy.

Bei einem vorübergehenden Ausfall versucht der Assistent eine verfügbare Alternative. Er setzt den Download fort, wenn die gespeicherten Teile überprüft werden können. Steht nur eine Route zur Verfügung, läuft der Download wie gewohnt. Geschwindigkeitstests kontaktieren ausschließlich Microsoft-Downloadadressen über die aktuelle Verbindung des Geräts. Die Store-Suche verwendet weiterhin den Katalog für China.

## Onlinedienste und Kompatibilität

- Bei der Namenssuche wird Ihre Eingabe an den Microsoft Store-Katalog für China in vereinfachtem Chinesisch gesendet. App-Namen und Beschreibungen stammen aus dem Store. Einige EXE/MSI-Einträge verweisen auf die offizielle Store-Produktseite. Kostenpflichtige, regional eingeschränkte oder von einer Organisation verwaltete Apps können eine Berechtigung oder eine andere Installationsmethode erfordern.
- Die Online-Paketsuche sendet die ausgewählte Product ID und den Kanal an den Drittanbieter [store.rg-adguard.net](https://store.rg-adguard.net/). Die Dateien stammen von Microsoft-Downloaddomains. Falls der Dienst eine Browserprüfung verlangt, führen Sie diese durch, speichern Sie die Ergebnisseite als HTML und importieren Sie sie. Sie können auch HTTPS-Downloadlinks von Microsoft einfügen.
- Protokolle werden unter `%LOCALAPPDATA%\StoreAppHelper\Logs` gespeichert. Sie enthalten die ursprünglichen Windows-Diagnosemeldungen zur Fehlersuche bei der Installation.

## Aus dem Quellcode starten

Installieren Sie unter Windows Python 3.10 oder neuer mit Tkinter und führen Sie diese Befehle im Stammverzeichnis des Repositorys aus.

```powershell
python source\app.py
python -m unittest discover -s source -v
```

Für die portable EXE für Windows x64 verwenden Sie die 64-Bit-Version von Python 3.12.

```powershell
py -3.12 -m pip install PyInstaller==6.22.3
py -3.12 build.py
```

Der Build erstellt `dist/StoreAppHelper.exe`.

Copyright © 2026 1822056414. Alle Rechte vorbehalten. [Urheberrechtshinweis](../COPYRIGHT.md)
