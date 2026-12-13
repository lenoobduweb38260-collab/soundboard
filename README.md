# 🔊 WT Soundboard Auto

**Quand tu tires dans War Thunder, ton char recharge… et ton micro joue tout seul un son
de la nation que tu joues.** Tes coéquipiers l'entendent, en plus de ta voix.

Ça marche avec **GeForce Now** et avec le jeu installé sur le PC.

---

## ⬇️ Télécharger

👉 **[Télécharger WTSoundboard.exe](https://github.com/lenoobduweb38260-collab/soundboard/releases/latest/download/WTSoundboard.exe)**

Mets-le dans un dossier à toi, par exemple `Documents\WTSoundboard`, puis double-clique dessus.

> Si Windows affiche « Windows a protégé votre ordinateur », clique sur
> **Informations complémentaires**, puis **Exécuter quand même**. Ce message
> apparaît pour tous les programmes qui ne sont pas signés.

---

## 🚀 La première fois (5 minutes)

L'appli te guide : sur l'écran d'**Accueil**, chaque étape affiche ✅ quand elle est prête.

### 1. Installer le « faux micro » (VB-Cable)

- Clique sur **Télécharger VB-Cable** dans l'appli, installe-le, puis **redémarre le PC**.
- Dans **War Thunder** (Options → Voix) ou dans **Discord**, choisis **`CABLE Output`** comme micro.
- Avec **GeForce Now** : clic droit sur le haut-parleur en bas à droite de Windows →
  **Paramètres du son** → **Entrée** → choisis **`CABLE Output`**.

L'appli trouve toute seule le faux micro et ton vrai micro. Ta voix continue de passer normalement.

### 2. Mettre tes sons (sur GitHub)

1. Dans l'appli, clique sur **➕ Ajouter des sons sur GitHub**. La page GitHub s'ouvre
   directement dans le dossier de ta nation.
2. Glisse tes fichiers (mp3, wav, ogg) dans la page, puis clique sur le bouton vert
   **Commit changes**.
3. Dans l'appli, clique sur **🔄 Récupérer les sons**. Ensuite, c'est automatique à chaque
   démarrage de l'appli.

Les dossiers de nation sur GitHub sont dans `sounds/` :

| Dossier | Nation | | Dossier | Nation |
|---|---|---|---|---|
| `usa` | États-Unis | | `china` | Chine |
| `germany` | Allemagne | | `italy` | Italie |
| `ussr` | URSS | | `france` | France |
| `uk` | Royaume-Uni | | `sweden` | Suède |
| `japan` | Japon | | `israel` | Israël |
| `common` | toutes les nations (secours) | | | |

Exemple : `sounds/germany/reload/nachladen.mp3`

### 3. Choisir ta nation

- **Jeu installé sur le PC** : laisse **🤖 Auto**, le jeu donne la nation tout seul.
- **GeForce Now** : clique sur ta nation avant la bataille. En jeu, **F10** passe à la nation suivante.

### 4. Jouer !

Lance une bataille et tire : le son part juste après le tir. Les sons ne partent qu'en
bataille, pas au hangar.

---

## ⌨️ Touches

| Touche | Ce qu'elle fait |
|---|---|
| **F8** | Jouer un son tout de suite |
| **F9** | Pause / reprise |
| **F10** | Nation suivante |
| F7 | Capture d'écran (réglages avancés seulement) |

---

## 😕 Ça ne marche pas ?

| Problème | Solution |
|---|---|
| Mes potes ne m'entendent plus | Onglet **Réglages audio** : vérifie **Mon micro**, puis clique **Appliquer**. |
| Le son ne part jamais | Sur l'Accueil, l'étape 4 indique-t-elle « En bataille : non » alors que tu joues ? Dans l'onglet **Détection**, décoche **Jouer seulement en bataille**. |
| Trop de sons | Onglet **Réglages audio** : augmente le **délai entre deux sons**, ou baisse la **chance de jouer**. |
| Je parle en push-to-talk | Onglet **Réglages audio** : indique ta touche, l'appli l'appuiera pendant le son. |
| Les touches F8, F9… ne marchent pas en jeu | Lance l'appli en administrateur (clic droit → Exécuter en tant qu'administrateur). |
| « Impossible de joindre GitHub » | Vérifie ta connexion internet. Les sons déjà récupérés marchent quand même. |

---

## 🛠️ Pour aller plus loin (facultatif)

L'onglet **Détection** peut aussi reconnaître des éléments à l'écran :

- **l'indicateur de rechargement**, pour que le son parte au début du rechargement plutôt qu'au clic ;
- **le drapeau de ta nation**, pour que la nation change toute seule avec GeForce Now ;
- **la minimap**, pour savoir à coup sûr si tu es en bataille.

Pour ça, appuie sur **F7** en jeu, puis clique **Nouveau modèle depuis la capture** et entoure
l'élément avec la souris. Dans la liste, le **Score** doit dépasser le **Seuil** quand l'élément
est visible, et rester en dessous le reste du temps.

L'appli ne modifie pas le jeu : elle lit l'écran (comme un logiciel d'enregistrement) et
l'API locale que War Thunder fournit lui-même.

<details>
<summary>Développeurs</summary>

```
pip install -r requirements.txt pytest
python -m pytest -q
python run.py
```

Chaque envoi sur GitHub recompile l'exe (GitHub Actions) et met à jour le lien de
téléchargement. Ajouter des sons ne recompile rien.

Code dans `wt_soundboard/` :

- `engine.py` : détection ;
- `audio.py` : micro virtuel ;
- `sync.py` : sons GitHub ;
- `gamestate.py` : en bataille ou non ;
- `screen.py` : reconnaissance d'images ;
- `gui.py` : interface.
</details>
