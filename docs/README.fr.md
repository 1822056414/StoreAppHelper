# StoreAppHelper

[简体中文](../README.md) · [English](README.en.md) · [日本語](README.ja.md) · Français · [Deutsch](README.de.md) · [Русский](README.ru.md)

StoreAppHelper est un outil portable pour Windows 10 et 11 x64. Il permet de rechercher des applications dans le Microsoft Store, de télécharger les paquets compatibles et d’utiliser Windows pour installer ou mettre à jour des fichiers `.appx`, `.msix`, `.appxbundle` et `.msixbundle`.

## Prise en main

Téléchargez le ZIP pour Windows x64. Extrayez l’archive et lancez `StoreAppHelper.exe`. La version portable inclut l’environnement d’exécution Python. Le menu **Langue**, en haut de la fenêtre, propose le chinois simplifié, l’anglais, le japonais, le français, l’allemand et le russe. Le changement s’applique immédiatement et le choix est mémorisé. [Dernière version](https://github.com/1822056414/StoreAppHelper/releases/latest)

1. **Rechercher un paquet en ligne.** Dans l’onglet en ligne, saisissez le nom d’une application, l’adresse de sa fiche Microsoft Store ou un Product ID de 12 caractères. Pour une recherche par nom, vérifiez l’éditeur avant de sélectionner un résultat et de récupérer ses liens de téléchargement.
2. **Choisir un paquet.** Vérifiez la version et l’architecture, puis sélectionnez le paquet principal. Vous pouvez le télécharger seul ou le télécharger et l’installer. Retail correspond au canal stable. Pour une autre architecture, seul le téléchargement est possible.
3. **Installer un paquet local.** Ouvrez le paquet principal, puis vérifiez sa version et ses dépendances. StoreAppHelper recherche les dépendances dans le même dossier. Vous pouvez également ajouter des fichiers ou des dossiers manuellement.

L’installation utilise `Add-AppxPackage` dans Windows PowerShell pour le compte utilisateur courant. Windows vérifie la signature du paquet. En cas d’erreur `0x80073D02`, fermez les applications concernées et réessayez. Vous pouvez aussi enregistrer votre travail, activer l’option de fermeture forcée et la confirmer. D’autres applications qui utilisent une dépendance partagée peuvent se fermer.

## Services en ligne et compatibilité

- La recherche par nom transmet votre saisie au catalogue Microsoft Store pour la Chine en chinois simplifié. Les noms et les descriptions proviennent du Store. Certaines entrées EXE/MSI renvoient vers la fiche officielle du Store. Les applications payantes, soumises à des restrictions régionales ou gérées par une organisation peuvent nécessiter des droits spécifiques ou une autre méthode d’installation.
- La recherche de paquets transmet le Product ID sélectionné et le canal au service tiers [store.rg-adguard.net](https://store.rg-adguard.net/). Les fichiers proviennent des domaines de téléchargement Microsoft. Si le service exige une vérification dans le navigateur, effectuez-la, enregistrez la page de résultats au format HTML et importez-la. Vous pouvez aussi coller des liens de téléchargement HTTPS de Microsoft.
- Les journaux sont enregistrés dans `%LOCALAPPDATA%\StoreAppHelper\Logs`. Les messages de diagnostic d’origine de Windows y figurent pour aider à résoudre les erreurs d’installation.

## Exécuter depuis le code source

Sous Windows, installez Python 3.10 ou une version ultérieure avec Tkinter, puis exécutez les commandes suivantes depuis la racine du dépôt.

```powershell
python source\app.py
python -m unittest discover -s source -v
```

Pour créer l’exécutable portable Windows x64, utilisez Python 3.12 en version 64 bits.

```powershell
py -3.12 -m pip install PyInstaller==6.22.3
py -3.12 build.py
```

L’exécutable est créé dans `dist/StoreAppHelper.exe`.

Copyright © 2026 1822056414. Tous droits réservés. [Mention de droit d’auteur](../COPYRIGHT.md)
