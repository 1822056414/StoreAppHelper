# StoreAppHelper

[简体中文](../README.md) · English · [日本語](README.ja.md) · [Français](README.fr.md) · [Deutsch](README.de.md) · [Русский](README.ru.md)

StoreAppHelper is a portable tool for Windows 10 and 11 x64. Search the Microsoft Store, download supported packages, and use Windows to install or update `.appx`, `.msix`, `.appxbundle`, and `.msixbundle` files.

## Getting started

Download the Windows x64 ZIP, extract it, and run `StoreAppHelper.exe`. The portable build includes the Python runtime. Use the **Language** menu at the top of the window to switch between Simplified Chinese, English, Japanese, French, German, and Russian. The change takes effect immediately and your selection is saved. [Latest release](https://github.com/1822056414/StoreAppHelper/releases/latest)

1. **Find a package online.** On the online tab, enter an app name, a Microsoft Store product URL, or a 12-character Product ID. For a name search, check the publisher before choosing a result and retrieving its download links.
2. **Choose a package.** Check the version and architecture, select the main package, then download it or download and install it. Retail is the stable channel. Packages for a different architecture are available for download only.
3. **Install a local package.** Open the main package and review the version and dependencies. StoreAppHelper checks its folder for dependencies. You can also add dependency files or folders manually.

Deployment uses Windows PowerShell’s `Add-AppxPackage` for the current user. Windows validates the package signature. For error `0x80073D02`, close the affected apps and try again, or save your work and confirm the force-close option. Other apps using a shared dependency may also close.

## Parallel downloads and resuming

Open the **Download settings** menu and set the parallel connection limit to 4, 8, or 16. The default is 4. This setting applies to the current session for downloads from lookup results and pasted Microsoft HTTPS links.

When the Microsoft server supports byte ranges, the assistant assigns a new segment whenever a connection finishes one. A single route can carry parallel connections. The actual connection count depends on the package size and the number of segments left to download. Try a lower limit if the server throttles concurrent downloads. The assistant uses a regular download when the server does not support ranges.

After a failure or cancellation, start the same package download again and use the same save location. If a Store link expires, the assistant tries to refresh it once. If that fails, retrieve fresh links and select the same version and architecture. The assistant resumes when it can identify the file as the same one. It checks the completed file’s length and any available checksum.

Unfinished segments are cached in the `.storeapphelper-resume` folder inside the save location. Close the assistant before deleting that folder to discard pending downloads.

## Download routes

After retrieving package links or importing HTML results, select the main package and click **Download route…**. Keep the default **Automatic (recommended)** or select a Microsoft route from the list, then click **Use this route**. The list shows the protocol, host, and connection address.

A manual choice applies to that main package in the current session. Dependencies still use automatic routes. If the selected route becomes unavailable, click **Refresh routes** and choose another route or switch back to automatic.

### Automatic mode

The assistant can download different segments over multiple routes when their package checksums and test segments match. In manual mode, all parallel connections use the selected route.

The assistant requests small byte ranges to compare Microsoft download routes and favors routes that performed better on the current connection. It can compare Microsoft URLs for the same package and checksum. Alternatives for an HTTPS download also use HTTPS. For direct connections it can also test up to two public IP addresses that system DNS returns for the same Microsoft hostname. Downloads using the system proxy continue through that proxy.

If the active route fails temporarily, the assistant tries an available alternative and resumes when the saved chunks can be verified. A single available route uses the regular download flow. Speed tests contact only Microsoft download addresses and use measurements from the device’s current connection. Store searches still use the catalog for China.

## Online services and compatibility

- Name search sends the text you enter to the Microsoft Store catalog for China in Simplified Chinese. The Store supplies app names and descriptions. Some EXE/MSI entries direct you to the official Store product page. Paid, region-restricted, or organization-managed apps may require appropriate entitlements or another installation method.
- Online package lookup sends the selected Product ID and channel to the third-party service [store.rg-adguard.net](https://store.rg-adguard.net/). Package files come from Microsoft download domains. If the service asks for browser verification, complete it and import the saved results page as HTML, or paste Microsoft HTTPS download links.
- Logs are stored in `%LOCALAPPDATA%\StoreAppHelper\Logs`. The log keeps the original Windows diagnostics to help troubleshoot deployment errors.

## Run from source

On Windows, install Python 3.10 or later with Tkinter and run the following from the repository root.

```powershell
python source\app.py
python -m unittest discover -s source -v
```

To build the portable Windows x64 executable, use 64-bit Python 3.12.

```powershell
py -3.12 -m pip install PyInstaller==6.22.3
py -3.12 build.py
```

The build creates `dist/StoreAppHelper.exe`.

Copyright © 2026 1822056414. All rights reserved. [Copyright notice](../COPYRIGHT.md)
