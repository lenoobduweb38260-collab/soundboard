# WT Soundboard Auto

Une soundboard War Thunder **automatique** : quand votre char recharge, votre micro diffuse
tout seul un son de la soundboard **de la nation que vous jouez**.

- Détection du rechargement **par lecture de l'écran** : marche avec **GeForce Now** et avec
  le jeu installé sur le PC.
- Détection de la nation :
  - jeu installé sur le PC → automatique via l'API locale officielle du jeu (`127.0.0.1:8111`),
    sans réglage ;
  - GeForce Now → reconnaissance du drapeau à l'écran (on le calibre une fois par nation).
- Le son est envoyé dans un **micro virtuel**, mélangé avec votre vrai micro : vos coéquipiers
  (chat vocal du jeu, Discord…) entendent votre voix et la soundboard.
- Push-to-talk : l'appli peut maintenir votre touche de PTT pendant le son.
- Retour casque, volumes, délai minimum entre deux sons, probabilité de jouer, raccourcis globaux.

> L'appli ne touche pas au jeu : elle lit seulement l'écran (comme un logiciel d'enregistrement)
> et l'API locale que le jeu met lui-même à disposition. Aucun son n'est fourni : vous mettez vos
> propres fichiers.

---

## 1. Installation (Windows)

**Option A : l'exécutable** — dans l'onglet *Actions* du dépôt GitHub, ouvrez le dernier build
« Build Windows » et téléchargez l'artefact `WTSoundboard-windows`. Dézippez-le où vous voulez,
puis lancez `WTSoundboard.exe`.

**Option B : avec Python** — installez [Python 3.10+](https://www.python.org/downloads/)
(cochez *Add to PATH*), puis double-cliquez sur `lancer.bat`. Le premier lancement installe
les dépendances.

Pour compiler l'exe vous-même : `build_exe.bat`, qui crée `dist\WTSoundboard.exe`.

## 2. Micro virtuel (obligatoire, une seule fois)

1. Installez **VB-Audio Virtual Cable** (gratuit) : <https://vb-audio.com/Cable/>, puis redémarrez.
2. Dans l'appli, onglet **Sons & audio** :
   - *Sortie vers le micro virtuel* : `CABLE Input (VB-Audio Virtual Cable)` ;
   - cochez *Renvoyer mon vrai micro…* et choisissez votre micro ;
   - *Casque* : votre casque, si vous voulez entendre les sons ;
   - cliquez **Appliquer**.
3. Dans **War Thunder** (Options → Voix), **Discord** ou autre, choisissez
   **`CABLE Output`** comme micro.
   - Avec GeForce Now, le jeu utilise le micro de Windows : dans *Paramètres Windows → Son →
     Entrée*, mettez `CABLE Output` comme périphérique par défaut. Dans l'appli, choisissez
     alors votre **vrai** micro dans *Mon micro*, et non « (par défaut) », sinon il y aurait
     de l'écho. L'appli refuse cette configuration et l'indique.
4. Si vous parlez en **push-to-talk**, renseignez la touche dans *Touche push-to-talk* :
   l'appli l'appuiera pendant chaque son.

Le bouton **▶ Tester un son** du tableau de bord joue un son (ou un bip) pour vérifier.

## 3. Vos sons

Rangez vos fichiers (`.wav`, `.ogg`, `.mp3`, `.flac`) à côté de l'appli :

```
sounds/
  usa/reload/       germany/reload/   ussr/reload/   uk/reload/     japan/reload/
  china/reload/     italy/reload/     france/reload/ sweden/reload/ israel/reload/
  common/reload/    ← utilisé si la nation n'a aucun son
```

Le son est tiré au hasard parmi ceux de la nation, et jamais deux fois le même d'affilée.
L'onglet **Bibliothèque** montre combien de sons sont trouvés pour chaque nation.

## 4. Calibration de la détection (5 minutes)

Tout se passe dans l'onglet **Détection**. On « montre » à l'appli un morceau d'écran, puis
elle le cherche en continu, une douzaine de fois par seconde.

### Rechargement

1. Lancez une bataille (ou une bataille d'essai, depuis le *Test Drive*).
2. Tirez, puis appuyez sur **F7** pendant le rechargement : l'appli fait une capture d'écran.
3. Dans l'appli : **➕ Nouveau modèle depuis la capture**. Tracez un rectangle serré autour de
   l'indicateur de rechargement : jauge ou cercle de progression, icône d'obus grisée,
   compte à rebours… Choisissez **« apparaît »** puis enregistrez.
4. Retournez en jeu et regardez la colonne **Score** : elle doit **dépasser le seuil** pendant
   le rechargement et **rester en dessous** le reste du temps. Ajustez le seuil si besoin
   (sélectionnez la ligne, réglez *Seuil*, puis *Appliquer le seuil*).

Variante : capturez un élément visible seulement quand le canon est **prêt**, et choisissez
**« disparaît »**.

**Sans calibration** : mode **Touche de tir**. Chaque tir lance un rechargement, donc le son
part juste après le clic gauche, avec le délai réglable.

### Nation (utile surtout avec GeForce Now)

Pour chaque nation que vous jouez : capturez l'écran (F7) quand son drapeau est visible,
par exemple au hangar dans l'onglet de la nation, ou sur la carte du véhicule. Ensuite
**Nouveau modèle** → type **Nation** → choisissez la nation. La nation détectée s'affiche
sur le tableau de bord et reste mémorisée pendant la bataille.

Le mode **Manuel** du tableau de bord, et la touche **F10** pour passer à la nation suivante,
servent de secours.

### Condition « en bataille » (conseillée)

Capturez un élément présent **seulement en bataille**, comme le cadre de la minimap, puis
choisissez le type **Condition**. Les sons ne partent alors qu'en bataille, ce qui évite les
déclenchements au hangar, surtout en mode *Touche de tir*.

> Les zones sont enregistrées en proportion de l'écran : si vous changez de résolution, les
> modèles sont redimensionnés automatiquement. Pour de meilleurs résultats, gardez la même
> résolution et la même taille d'interface qu'au moment de la calibration.

## 5. Raccourcis (modifiables)

| Touche | Action |
|---|---|
| F7 | Capture d'écran pour la calibration |
| F8 | Jouer un son tout de suite |
| F9 | Activer / mettre en pause |
| F10 | Nation suivante (passe en mode manuel) |

## 6. Problèmes fréquents

- **On ne m'entend plus** : vérifiez que *Renvoyer mon vrai micro* est coché, que le bon micro
  est choisi, et cliquez sur *Appliquer*.
- **Le son se déclenche tout le temps** : montez le seuil, ou augmentez *Images de
  confirmation* et le *Délai minimum entre deux sons*, ou ajoutez une *Condition en bataille*.
- **Le son ne se déclenche jamais** : baissez le seuil en vous aidant du score en direct.
  Vérifiez aussi l'*Écran du jeu* si vous avez plusieurs écrans, et que GeForce Now est bien
  sur cet écran.
- **Aucun son pour la nation** : l'onglet Bibliothèque indique quel dossier est vide.
- **Le jeu ou GeForce Now est lancé en administrateur** : lancez aussi l'appli en administrateur,
  sinon Windows bloque les raccourcis globaux.

## Développement

```
pip install -r requirements.txt pytest
python -m pytest -q
python run.py
```

Code : `wt_soundboard/`, avec `engine.py` (boucle de détection), `screen.py` (capture et
reconnaissance d'images), `audio.py` (mixage micro virtuel et casque), `wt_api.py` (API locale
du jeu) et `gui.py` (interface).
