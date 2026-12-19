# StoreAppHelper

[简体中文](../README.md) · [English](README.en.md) · [日本語](README.ja.md) · Français · [Deutsch](README.de.md) · [Русский](README.ru.md)

StoreAppHelper est un outil portable pour Windows 10 et 11 x64. Il permet de rechercher des applications dans le Microsoft Store, de télécharger les paquets compatibles et d’utiliser Windows pour installer ou mettre à jour des fichiers `.appx`, `.msix`, `.appxbundle` et `.msixbundle`.

## Prise en main

Téléchargez le ZIP pour Windows x64. Extrayez l’archive et lancez `StoreAppHelper.exe`. La version portable inclut l’environnement d’exécution Python. Le menu **Langue**, en haut de la fenêtre, propose le chinois simplifié, l’anglais, le japonais, le français, l’allemand et le russe. Le changement s’applique immédiatement et le choix est mémorisé. [Dernière version](https://github.com/1822056414/StoreAppHelper/releases/latest)

1. **Rechercher un paquet en ligne.** Dans l’onglet en ligne, saisissez le nom d’une application, l’adresse de sa fiche Microsoft Store ou un Product ID de 12 caractères. Pour une recherche par nom, vérifiez l’éditeur avant de sélectionner un résultat et de récupérer ses liens de téléchargement.
2. **Choisir un paquet.** Vérifiez la version et l’architecture, puis sélectionnez le paquet principal. Vous pouvez le télécharger seul ou le télécharger et l’installer. Retail correspond au canal stable. Pour une autre architecture, seul le téléchargement est possible.
3. **Installer un paquet local.** Ouvrez le paquet principal, puis vérifiez sa version et ses dépendances. StoreAppHelper recherche les dépendances dans le même dossier. Vous pouvez également ajouter des fichiers ou des dossiers manuellement.

L’installation utilise `Add-AppxPackage` dans Windows PowerShell pour le compte utilisateur courant. Windows vérifie la signature du paquet. En cas d’erreur `0x80073D02`, fermez les applications concernées et réessayez. Vous pouvez aussi enregistrer votre travail, activer l’option de fermeture forcée et la confirmer. D’autres applications qui utilisent une dépendance partagée peuvent se fermer.

## Téléchargement parallèle et reprise

Dans le menu **Paramètres de téléchargement**, choisissez une limite de 4, 8 ou 16 connexions parallèles. La valeur par défaut est 4. Le réglage s’applique à la session en cours, pour les téléchargements depuis les résultats de recherche et les liens HTTPS de Microsoft collés dans l’assistant.

Lorsque le serveur Microsoft accepte les requêtes par plages d’octets, l’assistant attribue le segment suivant dès qu’une connexion se libère. Plusieurs connexions peuvent utiliser la même route. Le nombre de connexions utilisées dépend de la taille du paquet et des segments restants. Si le serveur limite les téléchargements simultanés, essayez une limite plus basse. Si le serveur ne prend pas en charge les requêtes par plages, l’assistant utilise un téléchargement classique.

En cas d’échec ou d’annulation, relancez le téléchargement du même paquet en gardant le même dossier de destination. Si un lien du Store expire, l’assistant tente de l’actualiser une fois. En cas d’échec, récupérez de nouveaux liens et choisissez la même version et la même architecture. L’assistant reprend le téléchargement s’il peut confirmer qu’il s’agit du même fichier. Il vérifie la taille du fichier complet et la somme de contrôle lorsqu’elle est disponible.

Les segments conservés pour une reprise se trouvent dans le sous-dossier `.storeapphelper-resume` du dossier de destination. Fermez l’assistant avant de supprimer ce sous-dossier pour abandonner les reprises en attente.

## Routes de téléchargement

Après avoir récupéré les liens du paquet ou importé des résultats HTML, sélectionnez le paquet principal et cliquez sur **Route de téléchargement…**. Gardez l’option par défaut **Automatique (recommandé)** ou choisissez une route Microsoft dans la liste, puis cliquez sur **Utiliser cette route**. La liste indique le protocole, l’hôte et l’adresse de connexion.

Le choix manuel s’applique au paquet principal pour la session en cours. Le choix reste automatique pour les dépendances. Si la route choisie devient indisponible, cliquez sur **Actualiser les routes** et choisissez une autre route ou revenez au mode automatique.

### Mode automatique

Plusieurs routes peuvent servir à télécharger différents segments en même temps si leurs sommes de contrôle et leurs segments de test sont identiques. Si vous choisissez une route manuellement, toutes les connexions parallèles l’utilisent.

L’assistant demande de petits segments pour comparer les chemins de téléchargement Microsoft et privilégie ceux qui obtiennent les meilleurs résultats sur la connexion actuelle. Il peut comparer des URL Microsoft qui correspondent au même paquet et à la même somme de contrôle. Pour un téléchargement HTTPS, les autres chemins utilisent aussi HTTPS. Avec une connexion directe, il peut aussi tester jusqu’à deux adresses IP publiques renvoyées par le DNS du système pour le même nom d’hôte Microsoft. Les téléchargements qui utilisent le proxy du système continuent de passer par ce proxy.

En cas de panne temporaire, l’assistant essaie un autre chemin disponible. Il reprend le téléchargement si les segments enregistrés peuvent être vérifiés. Si un seul chemin est disponible, le téléchargement suit la procédure habituelle. Les tests de vitesse contactent uniquement les adresses de téléchargement Microsoft et s’effectuent sur la connexion actuelle de l’appareil. La recherche dans le Store utilise toujours le catalogue pour la Chine.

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
