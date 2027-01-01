"""Widgets communs de l'interface, utilisables tels quels par les pages.

    Card, WrapLabel, StatusDot, VuMeter, Slider, Waveform, KeyPicker, ScrollFrame, Tooltip,
    Toast / ToastHost, NationPicker, EventTabs, Dialog, ask_text, confirm, show_message,
    key_label, fr, cancel_timers

Tous suivent le thème (sombre / clair) et la taille de l'interface (``theme.px``).
Tout se passe dans le fil principal de Tk.
"""

from __future__ import annotations

import gc
import math
import re
import sys
import time
import tkinter as tk
from tkinter import ttk
from typing import Any, Callable

import numpy as np

from wt_soundboard.nations import NATIONS
from wt_soundboard.ui import flags, theme
from wt_soundboard.ui.theme import px

# libellés courts des événements (nations.EVENTS a des libellés longs)
EVENT_LABELS: dict[str, str] = {"reload": "Rechargement", "ready": "Canon prêt"}

KEY_LABELS: dict[str, str] = {
    "": "Aucune",
    "mouse_left": "Clic gauche", "mouse_right": "Clic droit", "mouse_middle": "Clic molette",
    "mouse_x1": "Bouton souris 4", "mouse_x2": "Bouton souris 5",
    "space": "Espace", "enter": "Entrée", "esc": "Échap", "tab": "Tab", "backspace": "Retour",
    "delete": "Suppr", "insert": "Inser", "home": "Début", "end": "Fin",
    "page_up": "Page préc.", "page_down": "Page suiv.", "caps_lock": "Verr. maj",
    "up": "Flèche haut", "down": "Flèche bas", "left": "Flèche gauche", "right": "Flèche droite",
    "shift": "Maj", "shift_l": "Maj gauche", "shift_r": "Maj droite",
    "ctrl": "Ctrl", "ctrl_l": "Ctrl gauche", "ctrl_r": "Ctrl droite",
    "alt": "Alt", "alt_l": "Alt gauche", "alt_r": "Alt droite", "alt_gr": "Alt Gr",
    "cmd": "Touche Windows", "cmd_l": "Touche Windows", "cmd_r": "Touche Windows droite",
    # (son nom sur un clavier français : pas le bouton « Pause » de l'appli)
    "pause": "Pause Attn",
}

# le petit sélecteur de touche (compact) sans touche : c'est un bouton, il doit en avoir l'air
CHOOSE_KEY = "Choisir…"

# touche vue par Tk (repli quand l'écoute globale du clavier ne marche pas) -> nom de touche de l'appli
_TK_KEYS: dict[str, str] = {
    "Return": "enter", "KP_Enter": "enter", "Escape": "esc", "space": "space", "Tab": "tab",
    "BackSpace": "backspace", "Delete": "delete", "Insert": "insert", "Home": "home", "End": "end",
    "Prior": "page_up", "Next": "page_down", "Up": "up", "Down": "down", "Left": "left",
    "Right": "right", "Shift_L": "shift", "Shift_R": "shift_r", "Control_L": "ctrl_l",
    "Control_R": "ctrl_r", "Alt_L": "alt_l", "Alt_R": "alt_r", "Caps_Lock": "caps_lock",
}


def key_label(name: str | None) -> str:
    """Nom lisible d'une touche : « F8 », « Clic gauche », « Aucune »…"""
    name = (name or "").strip().lower()
    if name in KEY_LABELS:
        return KEY_LABELS[name]
    if name.startswith("num") and name[3:].isdigit():
        return f"Pavé {name[3:]}"
    if name.startswith("vk") and name[2:].isdigit():
        return f"Touche n° {name[2:]}"
    return name.upper() if len(name) <= 3 else name.replace("_", " ").capitalize()


def _tk_key_name(event: tk.Event) -> str:
    sym = event.keysym or ""
    if sym in _TK_KEYS:
        return _TK_KEYS[sym]
    if sym.startswith("KP_") and sym[3:].isdigit():
        return f"num{sym[3:]}"
    if len(sym) > 1 and sym[0] == "F" and sym[1:].isdigit():
        return sym.lower()
    char = event.char or ""
    if len(char) == 1 and char.isprintable() and not char.isspace():
        return char.lower()
    return sym.lower()


def is_typing_key(name: str | None) -> bool:
    """Touche qui sert aussi à écrire : lettre, chiffre, signe de la rangée du haut, Espace.

    Un raccourci sur une telle touche part aussi quand le joueur écrit (Discord, tchat du jeu) :
    l'écoute du clavier ne sait pas dans quelle fenêtre il tape.
    """
    name = (name or "").strip().lower()
    if name == "space":
        return True
    return len(name) == 1 and name.isprintable() and not name.isspace()


def can_press(name: str | None) -> bool:
    """L'appli sait-elle appuyer sur cette touche pour le joueur (touche pour parler) ?

    Vrai aussi quand on ne peut pas le savoir ici (pas de clavier simulé) : on ne refuse une
    touche que si on est sûr de ne pas savoir l'appuyer.
    """
    name = (name or "").strip()
    if not name:
        return True
    try:
        from wt_soundboard import inputs
    except Exception:  # pragma: no cover - pynput cassé : rien à vérifier
        return True
    if getattr(inputs, "keyboard", None) is None:
        return True
    try:
        can_hold = getattr(inputs.PushToTalk, "can_hold", None)
        if can_hold is not None:  # la règle de la touche pour parler elle-même
            return bool(can_hold(name))
        return inputs.PushToTalk._resolve(name) is not None  # noqa: SLF001
    except Exception:  # pragma: no cover - par prudence : ne jamais bloquer le choix
        return True


# (ni F1 à F3 : changer de place dans Hell Let Loose, ni F12 : photo ; F6 à F10 servent déjà à
# l'appli au départ)
TYPING_WARNING = ("Attention : {key} sert aussi à écrire. Le son partira aussi quand tu écris "
                  "dans Discord ou le tchat du jeu. Mieux vaut le pavé numérique, ou une touche "
                  "comme F5 ou F11.")
CANNOT_PRESS = "L'appli ne sait pas appuyer sur la touche {key} pour toi. Choisis-en une autre."
# L'appli ne garde jamais une touche pour elle : le jeu la reçoit aussi (et fait son action)
GAME_GETS_KEY = "Le jeu reçoit aussi cette touche : prends-en une qui ne sert pas dans ton jeu."
# touches d'origine des jeux (sites de joueurs, vérifiés) : prévenir quand on les choisit
GAME_KEY_WARNINGS: dict[str, str] = {
    **{f"f{n}": "Attention : dans Hell Let Loose, F1 à F3 changent ta place dans le char. "
                "Le jeu reçoit aussi la touche : tu changerais de place en même temps."
       for n in (1, 2, 3)},
    "f12": "Attention : F12 prend une photo de l'écran dans War Thunder et dans Steam. "
           "Le jeu reçoit aussi la touche : tu prendrais une photo en même temps.",
}


def _and_list(items: list[str]) -> str:
    """« a », « a et b », « a, b et c »."""
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " et " + items[-1]


def key_clash(app: Any, key: str | None, me: str | None = None) -> str:
    """Ce qui se passe VRAIMENT quand ``key`` sert à plusieurs choses (texte simple, ou « »).

    ``me`` : qui reçoit la touche (``"hotkey:<nom>"``, ``"pad:<id>"``, ``"fire_key"``…), ou
    ``None`` pour un simple constat. Mêmes règles que l'écoute du clavier : les raccourcis de
    l'appli passent avant les boutons de soundboard (dans l'ordre des réglages), puis le
    premier bouton de la liste ; la touche de tir, elle, compte le tir ET lance l'autre chose.
    """
    if not key or not hasattr(app, "key_users"):
        return ""
    name = key_label(key)
    others = [(who, label) for who, label in app.key_users(key) if who != me]
    if not others:
        return ""
    if me == "ptt_key" or any(who == "ptt_key" for who, _ in others):
        # (l'appli appuie elle-même sur la touche pour parler : jamais à partager, c'est refusé
        # au choix ; les Réglages ajoutent « Change l'une des deux. »)
        labels = _and_list([label for _, label in others])
        return f"{name} sert aussi pour {labels}." if me else f"{name} sert pour {labels}."
    cfg = getattr(app, "cfg", None) or {}
    try:
        from wt_soundboard.engine import HOTKEY_NAMES
    except Exception:  # noqa: BLE001 - pragma: no cover - par prudence
        HOTKEY_NAMES = ()  # noqa: N806
    hotkeys = cfg.get("hotkeys") if hasattr(cfg, "get") else None
    hotkey_order = list(hotkeys) if isinstance(hotkeys, dict) else []
    pads = cfg.get("pads") if hasattr(cfg, "get") else None
    pad_order = [str(p.get("id")) for p in pads or () if isinstance(p, dict)]

    def rank(who: str | None) -> tuple[int, int] | None:
        """Plus petit = gagne. ``None`` : ne lance rien (le tir, ou inconnu)."""
        if not who:
            return None
        if who.startswith("hotkey:"):
            hotkey = who[len("hotkey:"):]
            if hotkey in HOTKEY_NAMES:
                return 0, HOTKEY_NAMES.index(hotkey)
            return 1, hotkey_order.index(hotkey) if hotkey in hotkey_order else len(hotkey_order)
        if who.startswith("pad:"):
            pad = who[len("pad:"):]
            return 2, pad_order.index(pad) if pad in pad_order else len(pad_order)
        return None

    mine = "ce bouton" if (me or "").startswith("pad:") else "ce raccourci"
    actions = [(rank(who), who, label) for who, label in others if rank(who) is not None]
    if rank(me) is not None:
        actions.append((rank(me), me, mine))
    fire = me == "fire_key" or any(who == "fire_key" for who, _ in others)
    labels = _and_list([label for _, label in others])
    parts = [f"{name} sert aussi pour {labels}." if me else f"{name} sert pour {labels}."]
    actions.sort(key=lambda item: item[0])
    winner = actions[0] if actions else None
    losers = actions[1:]
    if winner is not None and losers:
        lost = " ni ".join(label for _, _, label in losers)
        parts.append(f"Avec {name}, c'est {winner[2]} qui marchera, pas {lost}.")
    if fire and winner is not None:  # (« le tir » est déjà dans la première phrase)
        parts.append(f"Chaque tir lancera aussi {winner[2]}.")
        if winner[1].startswith("pad:"):
            parts.append("Et ton son de tir risque de ne plus partir, car un son joue déjà.")
    return " ".join(parts)


def fr(text: str) -> str:
    """Espaces insécables du français : « mot », « mot : », « mot ! » ne se coupent plus en fin de ligne."""
    text = str(text).replace("« ", "«\u00a0").replace(" »", "\u00a0»")
    for mark in (":", "!", "?", ";", "→"):
        text = text.replace(f" {mark}", f"\u00a0{mark}")
    return text


def cancel_timers(widget: tk.Misc) -> int:
    """Annule les « after » encore en attente posés par ``widget`` ou par un de ses descendants.

    À appeler juste avant de détruire un widget qui a pu poser des minuteries. Sinon la
    minuterie sonne après la destruction, et appelle une commande qui n'existe plus — ou pire,
    une autre commande qui a repris son nom entre-temps. ``Dialog.close()`` le fait tout seul.
    Rend le nombre de minuteries annulées.
    """
    names: set[str] = set()
    stack: list[Any] = [widget]
    while stack:
        current = stack.pop()
        names.update(getattr(current, "_tclCommands", None) or ())
        stack.extend(list(getattr(current, "children", {}).values()))
    if not names:
        return 0
    cancelled = 0
    try:
        call = widget.tk.call
        for job in widget.tk.splitlist(call("after", "info")):
            try:
                script = widget.tk.splitlist(call("after", "info", job))[0]
                if str(script) in names:
                    call("after", "cancel", job)
                    cancelled += 1
            except (tk.TclError, IndexError):
                continue
    except tk.TclError:
        return cancelled
    return cancelled


# ---------------------------------------------------------------- molette
_NATIVE_SCROLL = {"Text", "Listbox", "Treeview"}


def install_wheel(root: tk.Misc) -> None:
    """Molette de la souris : fait défiler la zone ``ScrollFrame`` sous le pointeur.

    Installé une fois par fenêtre principale. Les listes déroulantes et les champs à flèches
    ne réagissent plus à la molette (sinon on change un réglage sans le vouloir en faisant défiler).
    """
    top = root.winfo_toplevel()
    top = top._root() if hasattr(top, "_root") else top  # noqa: SLF001
    if getattr(top, "_wt_wheel", False):
        return
    top._wt_wheel = True  # noqa: SLF001
    try:
        system = str(top.tk.call("tk", "windowingsystem"))
    except tk.TclError:
        system = ""
    notch = 1.0 if system == "aqua" else 120.0  # valeur d'un cran de molette
    rest = [0.0, 0.0]  # [reste de mouvement pas encore compté, heure du dernier mouvement]

    def target_under(event: tk.Event) -> Any:
        try:
            widget = top.winfo_containing(event.x_root, event.y_root)
        except (tk.TclError, KeyError):
            return None
        while widget is not None:
            try:
                if widget.winfo_class() in _NATIVE_SCROLL:
                    return None  # ce widget défile déjà tout seul
            except tk.TclError:
                return None
            target = getattr(widget, "_wt_scroll", None)
            if target is not None and target.can_scroll():
                return target
            widget = getattr(widget, "master", None)
        return None

    def on_wheel(event: tk.Event) -> str | None:
        if getattr(event, "num", None) == 4:
            steps = -1
        elif getattr(event, "num", None) == 5:
            steps = 1
        else:
            delta = getattr(event, "delta", 0)
            if not delta:
                return None
            # un pavé tactile envoie beaucoup de petits mouvements : on les additionne, et on
            # ne défile que quand le total vaut un cran entier
            now = time.monotonic()
            if now - rest[1] > 0.6 or (rest[0] > 0) != (delta > 0):
                rest[0] = 0.0
            rest[1] = now
            rest[0] += delta
            steps = -int(rest[0] / notch)
            rest[0] += steps * notch
            if not steps:
                return "break" if target_under(event) is not None else None
        target = target_under(event)
        if target is None:
            return None
        target.scroll(steps)
        return "break"

    # <Button-4> / <Button-5> : la molette sous Linux seulement. Sous Windows ce sont les boutons
    # latéraux de la souris (souvent la touche pour parler) : ils ne doivent rien faire défiler.
    sequences = ("<MouseWheel>", "<Button-4>", "<Button-5>") if system == "x11" else ("<MouseWheel>",)
    for seq in sequences:
        top.bind_all(seq, on_wheel, add="+")
    for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
        for cls in ("TCombobox", "TSpinbox"):
            try:
                top.unbind_class(cls, seq)
            except tk.TclError:
                pass


class ScrollFrame(ttk.Frame):
    """Zone qui défile verticalement (barre + molette). Mets ton contenu dans ``.inner``.

    ``.inner`` prend toujours la largeur visible. La barre disparaît quand tout tient.
    ``max_width`` (pixels réels, ex. ``px(920)``) : ``.inner`` ne dépasse pas cette largeur et
    reste calé à gauche (des lignes de texte trop longues sont pénibles à lire).

        zone = ScrollFrame(parent) ; zone.pack(fill="both", expand=True)
        ttk.Label(zone.inner, text="…").pack(anchor="w")
    """

    def __init__(self, parent: tk.Misc, *, padding: Any = 0, max_width: int | None = None):
        super().__init__(parent)
        self.max_width = max_width
        self.canvas = tk.Canvas(self, highlightthickness=0, borderwidth=0,
                                background=theme.colors["bg"], yscrollincrement=px(20))
        self.vbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.inner = ttk.Frame(self.canvas, padding=padding)
        self._window = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=self._on_view)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.vbar.grid(row=0, column=1, sticky="ns")
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        # la colonne de la barre garde sa largeur : la cacher ne change pas la largeur du contenu
        self.columnconfigure(1, minsize=self.vbar.winfo_reqwidth())
        self._bar_shown = True
        self.inner.bind("<Configure>", self._on_inner, add="+")
        self.canvas.bind("<Configure>", self._on_canvas, add="+")
        self.bind("<<ThemeChanged>>", self._restyle, add="+")
        for w in (self, self.canvas, self.inner):
            w._wt_scroll = self  # noqa: SLF001 - repère pour la molette
        install_wheel(self)

    def _restyle(self, _event: tk.Event | None = None) -> None:
        self.canvas.configure(background=theme.colors["bg"])

    def _on_inner(self, _event: tk.Event) -> None:
        self.canvas.configure(scrollregion=(0, 0, self.inner.winfo_reqwidth(),
                                            self.inner.winfo_reqheight()))

    def _on_canvas(self, event: tk.Event) -> None:
        width = event.width
        if self.max_width:
            width = min(width, int(self.max_width))
        self.canvas.itemconfigure(self._window, width=width)

    def _on_view(self, first: str, last: str) -> None:
        self.vbar.set(first, last)
        needed = float(first) > 0.0 or float(last) < 1.0
        if needed != self._bar_shown:
            self._bar_shown = needed
            if needed:
                self.vbar.grid()
            else:
                self.vbar.grid_remove()

    def can_scroll(self) -> bool:
        first, last = self.canvas.yview()
        return first > 0.0 or last < 1.0

    def scroll(self, steps: int) -> None:
        """Défile de ``steps`` crans de molette (négatif = vers le haut)."""
        self.canvas.yview_scroll(int(steps) * 3, "units")

    def scroll_to_top(self) -> None:
        self.canvas.yview_moveto(0.0)

    def scroll_to_bottom(self) -> None:
        self.update_idletasks()
        self.canvas.yview_moveto(1.0)

    def see(self, widget: tk.Misc) -> None:
        """Fait défiler, si besoin, pour que ``widget`` (un descendant de ``.inner``) soit visible."""
        self.update_idletasks()
        try:
            y = widget.winfo_rooty() - self.inner.winfo_rooty()
            height = widget.winfo_height()
        except tk.TclError:
            return
        total = max(1, self.inner.winfo_reqheight())
        top = self.canvas.canvasy(0)
        if y < top or y + height > top + self.canvas.winfo_height():
            self.canvas.yview_moveto(max(0.0, (y - px(12)) / total))

    def position(self) -> float:
        """Haut de la partie visible, entre 0 et 1."""
        return float(self.canvas.yview()[0])


# ---------------------------------------------------------------- textes, cartes
class WrapLabel(ttk.Label):
    """Texte qui revient à la ligne tout seul selon la largeur donnée par son parent.

    À placer avec ``pack(fill="x")`` ou ``grid(sticky="ew")``.
    """

    def __init__(self, parent: tk.Misc, text: str = "", style: str = "TLabel", **kw: Any):
        kw.setdefault("justify", "left")
        kw.setdefault("anchor", "w")
        kw.setdefault("wraplength", px(520))
        super().__init__(parent, text=fr(text), style=style, **kw)
        self._wrap = 0
        self._chain: list[Any] | None = None  # parents, de la fenêtre vers ce texte
        self.bind("<Configure>", self._on_configure, add="+")
        self.bind("<Map>", self._on_map, add="+")

    def configure(self, cnf: Any = None, **kw: Any) -> Any:  # type: ignore[override]
        if "text" in kw:
            kw["text"] = fr(kw["text"])
        return super().configure(cnf, **kw)

    config = configure  # type: ignore[assignment]

    def _on_configure(self, event: tk.Event) -> None:
        # Texte dans une partie retirée de l'écran (page cachée) : sa largeur n'est fixée par rien.
        # La suivre ferait recalculer la page des dizaines de fois par texte (plusieurs secondes
        # au démarrage sous Windows). On attend qu'elle soit montrée (<Map>, puis <Configure>).
        # Une fenêtre pas encore affichée (petite fenêtre qui mesure sa taille avant de
        # s'ouvrir) n'est pas « retirée » : là, le texte suit sa largeur comme à l'écran.
        if not self.winfo_viewable() and self._in_hidden_part():
            return
        self._fit(event.width)

    def _on_map(self, _event: tk.Event) -> None:
        self._fit(self.winfo_width())

    def _in_hidden_part(self) -> bool:
        """Vrai si un parent (page, carte…) est retiré de sa fenêtre (``grid_remove``, jamais posé)."""
        chain = self._chain
        if chain is None:  # du haut vers le bas : la page cachée est tout en haut, trouvée vite
            chain = []
            widget: Any = self
            while widget is not None:
                chain.append(widget)
                widget = widget.master
            chain.reverse()
            self._chain = chain
        try:
            for widget in chain:
                manager = widget.winfo_manager()
                if manager == "":
                    return True
        except tk.TclError:  # fenêtre en cours de fermeture
            return True
        return False

    def _fit(self, available: int) -> None:
        if available <= 1:  # pas encore de taille
            return
        width = max(px(60), available - 4)
        if abs(width - self._wrap) > 2:
            self._wrap = width
            super().configure(wraplength=width)


class StatusDot(ttk.Frame):
    """Pastille d'état dessinée (pas un émoji) + texte : ✅ vert, ❌ rouge, ⚠ orange, ⏸ gris…

    ``kind`` : ok | error | warn | pause | info | off | busy.
    ``zone`` : "" (fond des pages), "Band", "Side" ou "Toast" selon l'endroit où elle est posée.
    """

    def __init__(self, parent: tk.Misc, kind: str = "off", text: str = "", *, size: int = 18,
                 zone: str = "", strong: bool = False, wrap: bool = False):
        super().__init__(parent, style=f"{zone}.TFrame" if zone else "TFrame")
        self.kind = ""
        self.text = text
        self._size = px(size)
        label_style = (f"{zone}Strong.TLabel" if strong else f"{zone}.TLabel") if zone else (
            "Strong.TLabel" if strong else "TLabel")
        self._icon = ttk.Label(self, style=f"{zone}.TLabel" if zone else "TLabel")
        self._icon.pack(side="left", anchor="n" if wrap else "center", pady=(px(2), 0) if wrap else 0)
        if wrap:
            self._label: ttk.Label = WrapLabel(self, text=text, style=label_style)
            self._label.pack(side="left", fill="x", expand=True, padx=(px(8), 0))
        else:
            self._label = ttk.Label(self, text=text, style=label_style)
            self._label.pack(side="left", padx=(px(8), 0))
        self.bind("<<ThemeChanged>>", lambda _e: self.set(self.kind, force=True), add="+")
        self.set(kind)

    def set(self, kind: str | None = None, text: str | None = None, *, force: bool = False) -> None:
        """Change l'état et / ou le texte (ne redessine que si ça change)."""
        if kind is not None and (kind != self.kind or force):
            self.kind = kind if kind in flags.STATUS_KINDS else "off"
            self._icon.configure(image=flags.status_image(self.kind, self._size, self))
        if text is not None and text != self.text:
            self.text = text
            self._label.configure(text=text)


class Card(ttk.Frame):
    """Carte : cadre arrondi avec un titre. Mets ton contenu dans ``.body``.

        card = Card(parent, "Tes sons", subtitle="Une phrase.", status="ok") ; card.pack(fill="x")
        ttk.Button(card.actions, text="➕ Ajouter", style="Small.TButton").pack(side="left")

    ``.actions`` : zone à droite du titre (petits boutons). ``set_status("ok")`` affiche une
    pastille d'état devant le titre (liste de contrôle), ``set_status(None)`` l'enlève.
    Dans une carte étroite, les boutons de ``.actions`` restent entiers : ils passent sous le
    titre s'il n'y a plus la place pour les deux, et un titre trop long passe à la ligne.
    """

    def __init__(self, parent: tk.Misc, title: str = "", *, subtitle: str = "",
                 status: str | None = None, padding: int = 16):
        super().__init__(parent, style="Card.TFrame", padding=px(padding))
        self.header = ttk.Frame(self)
        self.header.columnconfigure(1, weight=1)
        self._dot = ttk.Label(self.header)
        self._status: str | None = None
        self._stacked = False  # les actions sont passées sous le titre (carte étroite)
        self.title_label = WrapLabel(self.header, text=title, style="Subtitle.TLabel")
        self.title_label.grid(row=0, column=1, sticky="ew")
        self.actions = ttk.Frame(self.header)
        self.actions.grid(row=0, column=2, sticky="ne", padx=(px(8), 0))
        self.header.bind("<Configure>", self._fit_header, add="+")
        self.actions.bind("<Configure>", self._fit_header, add="+")
        if title:
            self.header.pack(fill="x")
        self.subtitle_label = WrapLabel(self, text=subtitle, style="Muted.TLabel")
        if subtitle:
            self.subtitle_label.pack(fill="x", pady=(px(2), 0))
        self.body = ttk.Frame(self)
        self.body.pack(fill="both", expand=True, pady=(px(10) if title or subtitle else 0, 0))
        self.bind("<<ThemeChanged>>", lambda _e: self.set_status(self._status, force=True), add="+")
        if status:
            self.set_status(status)

    def _fit_header(self, _event: tk.Event | None = None) -> None:
        """Carte étroite : s'il ne reste pas assez de place pour le titre, les actions passent dessous."""
        width = self.header.winfo_width()
        actions = self.actions.winfo_reqwidth()
        if width <= 1:
            return
        dot = self._dot.winfo_reqwidth() + px(10) if self._status else 0
        try:
            title = int(self.tk.call("font", "measure", theme.font("subtitle"),
                                     str(self.title_label.cget("text"))))
        except tk.TclError:
            title = px(150)
        room = width - dot - actions - px(8)
        # + marge : le titre perd quelques pixels (WrapLabel) ; sans elle, un titre court qui
        # tient tout juste passerait quand même sur deux lignes (vu sous Windows)
        stacked = actions > 1 and room < min(title + px(12), px(150))
        if stacked != self._stacked:
            self._stacked = stacked
            if stacked:
                self.actions.grid(row=1, column=0, columnspan=3, sticky="w", padx=0,
                                  pady=(px(8), 0))
            else:
                self.actions.grid(row=0, column=2, columnspan=1, sticky="ne", padx=(px(8), 0),
                                  pady=0)

    def set_title(self, title: str) -> None:
        self.title_label.configure(text=title)
        self._fit_header()

    def set_subtitle(self, text: str) -> None:
        self.subtitle_label.configure(text=text)
        if text and not self.subtitle_label.winfo_manager():
            self.subtitle_label.pack(fill="x", pady=(px(2), 0), before=self.body)
        elif not text and self.subtitle_label.winfo_manager():
            self.subtitle_label.pack_forget()

    def set_status(self, kind: str | None, *, force: bool = False) -> None:
        if kind == self._status and not force:
            return
        self._status = kind
        if kind:
            self._dot.configure(image=flags.status_image(kind, px(20), self))
            if not self._dot.winfo_manager():
                self._dot.grid(row=0, column=0, sticky="n", padx=(0, px(10)), pady=(px(2), 0))
        elif self._dot.winfo_manager():
            self._dot.grid_remove()
        self._fit_header()


# ---------------------------------------------------------------- vumètre, curseur
class VuMeter(tk.Canvas):
    """Petit vumètre horizontal. ``set(niveau)`` avec un niveau entre 0 et 1 (crête).

    L'affichage retombe en douceur : appelle ``set`` régulièrement (``on_tick`` suffit).
    ``zone`` : "" | "Band" | "Side" selon le fond sur lequel il est posé.
    """

    FLOOR_DB = 48.0

    def __init__(self, parent: tk.Misc, *, width: int = 110, height: int = 8, zone: str = ""):
        self._zone = zone
        super().__init__(parent, width=px(width), height=px(height), highlightthickness=0,
                         borderwidth=0, background=self._bg())
        self.level = 0.0  # ce qui est affiché, 0..1
        self._peak = 0.0
        self._peak_at = 0.0
        self._bar = self.create_rectangle(0, 0, 0, 0, width=0)
        self._hold = self.create_rectangle(0, 0, 0, 0, width=0)
        self._trough = self.create_rectangle(0, 0, 0, 0, width=0)
        self.tag_lower(self._trough)
        self._painted: tuple | None = None  # ce qui est dessiné (pixels, couleur) : rien à refaire
        self.bind("<Configure>", lambda _e: self._draw(force=True), add="+")
        self.bind("<<ThemeChanged>>", self._restyle, add="+")
        self._draw(force=True)

    def _bg(self) -> str:
        return theme.colors.get({"Band": "band", "Side": "sidebar", "Toast": "toast_bg"}.get(
            self._zone, "bg"), theme.colors["bg"])

    def _restyle(self, _event: tk.Event | None = None) -> None:
        self.configure(background=self._bg())
        self._draw(force=True)

    @classmethod
    def scale(cls, level: float) -> float:
        """Crête 0..1 -> longueur de barre 0..1 (échelle en décibels : plus lisible à l'œil)."""
        try:
            level = float(level)
        except (TypeError, ValueError):
            return 0.0
        if not level > 0.0:  # couvre aussi NaN
            return 0.0
        db = 20.0 * math.log10(min(1.0, level))
        return max(0.0, min(1.0, 1.0 + db / cls.FLOOR_DB))

    def set(self, level: float) -> None:
        target = self.scale(level)
        now = time.monotonic()
        shown = max(target, self.level * 0.72)
        if shown < 0.02:
            shown = 0.0
        peak = self._peak
        if target >= self._peak or now - self._peak_at > 1.2:
            self._peak, self._peak_at = target, now
        if shown != self.level or peak != self._peak:
            self.level = shown
            self._draw()

    def _draw(self, force: bool = False) -> None:
        """Redessine, seulement si un pixel ou une couleur change (``force`` : toujours)."""
        w, h = max(1, self.winfo_width()), max(1, self.winfo_height())
        if w <= 1:
            w, h = int(self.cget("width")), int(self.cget("height"))
        zone = "ok" if self.level < 0.8 else ("warn" if self.level < 0.94 else "error")
        bar = round(w * self.level)
        hold = round(w * self._peak) if self._peak > 0.02 and self._peak > self.level + 0.02 else None
        state = (w, h, zone, bar, hold)
        if state == self._painted and not force:
            return  # la barre n'a pas bougé d'un pixel : Tk n'a rien à redessiner
        self._painted = state
        c = theme.colors
        self.coords(self._trough, 0, 0, w, h)
        self.itemconfigure(self._trough, fill=c["vu_bg"])
        self.coords(self._bar, 0, 0, bar, h)
        self.itemconfigure(self._bar, fill=c[zone])
        if hold is not None:
            self.coords(self._hold, hold - max(1, px(2)), 0, hold, h)
            self.itemconfigure(self._hold, fill=c["muted"])
        else:
            self.coords(self._hold, 0, 0, 0, 0)


# volume d'un son (Mes sons, Boutons) au-dessus de 100 % : le même avertissement que l'éditeur
LOUD_FROM = 1.0  # (= editor.LOUD_FROM)


def loud_warning() -> str:
    """« Plus fort que tes autres sons… » : le texte de l'éditeur (editor.LOUD), chargé seulement
    quand il faut le dire (l'éditeur n'est pas chargé au démarrage)."""
    from wt_soundboard.ui.dialogs.editor import LOUD

    return LOUD


def percent(value: float) -> str:
    return f"{float(value) * 100:.0f} %"


def seconds(value: float) -> str:
    return f"{float(value):.1f} s".replace(".", ",")


class Slider(ttk.Frame):
    """Curseur avec sa valeur écrite à côté : « ───●─── 80 % ».

    ``variable`` : tk.DoubleVar (par exemple ``app.var("sound_volume", tk.DoubleVar)``).
    ``fmt`` : fonction valeur -> texte (``percent`` par défaut, ``seconds`` existe aussi).
    ``step`` : arrondi de la valeur (0.05…). ``command(valeur)`` : appelé quand elle change.
    ``warn_above`` + ``warn_text`` (texte ou fonction) : au-dessus de cette valeur, la valeur
    s'écrit en orange et l'infobulle (``tip`` + l'avertissement) prévient ; ``on_warn(texte)``
    est appelé quand le joueur fait passer le curseur au-dessus (une fois par passage).
    """

    def __init__(self, parent: tk.Misc, variable: tk.Variable, *, from_: float = 0.0,
                 to: float = 1.0, fmt: Callable[[float], str] = percent, length: int = 180,
                 step: float | None = None, command: Callable[[float], None] | None = None,
                 warn_above: float | None = None, warn_text: str | Callable[[], str] = "",
                 on_warn: Callable[[str], None] | None = None, tip: str = ""):
        super().__init__(parent)
        self.variable = variable
        self._fmt, self._step, self._command = fmt, step, command
        self._warn_above, self._warn_text, self._on_warn = warn_above, warn_text, on_warn
        self._tip = tip
        self.loud = False  # la valeur dépasse ``warn_above``
        # déjà prévenu pour ce passage au-dessus (Tk écrit la variable AVANT d'appeler
        # ``_moved`` : ``loud`` est déjà vrai quand on y arrive)
        self._warned = False
        self._busy = False
        self.scale = ttk.Scale(self, from_=from_, to=to, length=px(length), variable=variable,
                               command=self._moved)
        self.scale.pack(side="left", fill="x", expand=True)
        self.value_label = ttk.Label(self, width=7, anchor="e", style="Muted.TLabel")
        self.value_label.pack(side="left", padx=(px(8), 0))
        if tip or warn_above is not None:
            for widget in (self.scale, self.value_label):
                Tooltip(widget, self.tip_text)
        self._trace = variable.trace_add("write", lambda *_: self._show())
        self.bind("<Destroy>", self._on_destroy, add="+")
        self._show()

    def warning(self) -> str:
        """L'avertissement quand la valeur dépasse ``warn_above`` (vide sinon)."""
        if not self.loud:
            return ""
        text = self._warn_text
        return str(text() if callable(text) else text)

    def tip_text(self) -> str:
        warning = self.warning()
        if warning:
            return f"{self._tip}\n⚠ {warning}" if self._tip else f"⚠ {warning}"
        return self._tip

    def _on_destroy(self, event: tk.Event) -> None:
        if event.widget is self:
            try:
                self.variable.trace_remove("write", self._trace)
            except tk.TclError:
                pass

    def _value(self) -> float | None:
        try:
            return float(self.variable.get())
        except (tk.TclError, ValueError):
            return None

    def _show(self) -> None:
        value = self._value()
        if value is not None and self.winfo_exists():
            self.loud = self._warn_above is not None and value > self._warn_above + 1e-3
            if not self.loud:
                self._warned = False
            style = "Warn.TLabel" if self.loud else "Muted.TLabel"
            if str(self.value_label.cget("style")) != style:
                self.value_label.configure(style=style)
            self.value_label.configure(text=self._fmt(value))

    def _moved(self, _raw: str) -> None:
        if self._busy:
            return
        value = self._value()
        if value is None:
            return
        if self._step:
            snapped = round(round(value / self._step) * self._step, 6)
            if abs(snapped - value) > 1e-9:
                self._busy = True
                try:
                    self.variable.set(snapped)
                finally:
                    self._busy = False
                value = snapped
        self._show()
        if self.loud and not self._warned:
            self._warned = True
            if self._on_warn is not None:
                self._on_warn(self.warning())
        if self._command:
            self._command(value)

    def set_state(self, enabled: bool) -> None:
        self.scale.state(["!disabled"] if enabled else ["disabled"])


# ---------------------------------------------------------------- forme d'onde
class Waveform(tk.Canvas):
    """Forme d'onde avec deux poignées (début / fin) déplaçables à la souris et une tête de lecture.

        wave.set_audio(x, sr)                  # x : tableau mono (ou (n, canaux)), sr : fréquence
        wave.set_selection(0.2, 1.4)           # en secondes
        debut, fin = wave.get_selection()
        wave.set_playhead(0.8)  /  wave.set_playhead(None)
        wave.on_change = lambda debut, fin: …  # pendant qu'on tire une poignée
        wave.on_seek = lambda t: …             # clic ailleurs que sur une poignée
    """

    MIN_LENGTH = 0.05  # secondes minimum entre les deux poignées

    def __init__(self, parent: tk.Misc, *, height: int = 150,
                 on_change: Callable[[float, float], None] | None = None,
                 on_seek: Callable[[float], None] | None = None):
        super().__init__(parent, height=px(height), highlightthickness=0, borderwidth=0,
                         background=theme.colors["wave_bg"])
        self.on_change = on_change
        self.on_seek = on_seek
        self.duration = 0.0
        self.sr = 0
        self._x: np.ndarray = np.zeros(0, np.float32)
        self._start = 0.0
        self._end = 0.0
        self._playhead: float | None = None
        self._drag: str | None = None
        self._peaks: np.ndarray | None = None
        self._peaks_w = 0
        self._redraw_job: str | None = None
        self.empty_text = "Pas encore de son"
        self.bind("<Configure>", lambda _e: self._schedule(), add="+")
        self.bind("<<ThemeChanged>>", self._restyle, add="+")
        self.bind("<ButtonPress-1>", self._press)
        self.bind("<B1-Motion>", self._motion)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Motion>", self._hover)
        self.bind("<Destroy>", self._on_destroy, add="+")

    # --- données
    def set_audio(self, x: Any, sr: int) -> None:
        """Charge un son et sélectionne tout."""
        data = np.asarray(x, dtype=np.float32) if x is not None else np.zeros(0, np.float32)
        if data.ndim == 2:
            data = data.mean(axis=1 if data.shape[1] <= data.shape[0] else 0)
        data = np.nan_to_num(data.reshape(-1), nan=0.0, posinf=0.0, neginf=0.0)
        self._x = data
        self.sr = int(sr) if sr and sr > 0 else 0
        self.duration = len(data) / self.sr if self.sr else 0.0
        self._start, self._end = 0.0, self.duration
        self._playhead = None
        self._peaks = None
        self.redraw()

    def clear(self) -> None:
        self.set_audio(None, 0)

    def set_selection(self, start: float, end: float) -> None:
        start, end = self._clean(start, end)
        if (start, end) != (self._start, self._end):
            self._start, self._end = start, end
            self._draw_overlay()

    def get_selection(self) -> tuple[float, float]:
        """(début, fin) en secondes."""
        return self._start, self._end

    def select_all(self) -> None:
        self.set_selection(0.0, self.duration)

    def set_playhead(self, t: float | None) -> None:
        """Position de la tête de lecture en secondes, ``None`` pour la cacher."""
        if t is not None:
            t = max(0.0, min(self.duration, float(t)))
        if t != self._playhead:
            self._playhead = t
            self._draw_playhead()

    def _clean(self, start: float, end: float) -> tuple[float, float]:
        try:
            start, end = float(start), float(end)
        except (TypeError, ValueError):
            return self._start, self._end
        if start != start or end != end:  # NaN
            return self._start, self._end
        start, end = min(start, end), max(start, end)
        start = max(0.0, min(self.duration, start))
        end = max(0.0, min(self.duration, end))
        gap = min(self.MIN_LENGTH, self.duration)
        if end - start < gap:
            end = min(self.duration, start + gap)
            start = max(0.0, end - gap)
        return start, end

    # --- dessin
    def _restyle(self, _event: tk.Event | None = None) -> None:
        self.configure(background=theme.colors["wave_bg"])
        self.redraw()

    def _on_destroy(self, event: tk.Event) -> None:
        if event.widget is self and self._redraw_job:
            try:
                self.after_cancel(self._redraw_job)
            except tk.TclError:
                pass
            self._redraw_job = None

    def _schedule(self) -> None:
        if self._redraw_job is None:
            self._redraw_job = self.after_idle(self._redraw_now)

    def _redraw_now(self) -> None:
        self._redraw_job = None
        if self.winfo_exists():
            self.redraw()

    def _size(self) -> tuple[int, int]:
        w, h = self.winfo_width(), self.winfo_height()
        if w <= 1 or h <= 1:
            w, h = max(w, int(self.cget("width"))), max(h, int(self.cget("height")))
        return max(2, w), max(2, h)

    def _pad(self) -> int:
        return px(10)

    def _t2x(self, t: float) -> float:
        w, _ = self._size()
        pad = self._pad()
        if self.duration <= 0:
            return pad
        return pad + (w - 2 * pad) * t / self.duration

    def _x2t(self, x: float) -> float:
        w, _ = self._size()
        pad = self._pad()
        if self.duration <= 0 or w <= 2 * pad:
            return 0.0
        return max(0.0, min(self.duration, (x - pad) * self.duration / (w - 2 * pad)))

    def _compute_peaks(self, bins: int) -> np.ndarray:
        """(bins, 2) minimum / maximum par colonne."""
        n = len(self._x)
        if n == 0 or bins <= 0:
            return np.zeros((0, 2), np.float32)
        bins = min(bins, n)
        edges = np.linspace(0, n, bins + 1).astype(np.int64)[:-1]
        lo = np.minimum.reduceat(self._x, edges)
        hi = np.maximum.reduceat(self._x, edges)
        return np.stack([lo, hi], axis=1).astype(np.float32)

    def _polygon(self, first: int, last: int, mid: float, amp: float, x0: float,
                 step: float) -> list[float]:
        peaks = self._peaks
        assert peaks is not None
        seg = peaks[first:last]
        xs = x0 + (np.arange(first, last) + 0.5) * step
        top = mid - np.clip(seg[:, 1], -1, 1) * amp
        bottom = mid - np.clip(seg[:, 0], -1, 1) * amp
        bottom = np.maximum(bottom, top + 1.0)  # un silence reste un trait visible
        pts = np.concatenate([np.stack([xs, top], 1), np.stack([xs[::-1], bottom[::-1]], 1)])
        return pts.reshape(-1).tolist()

    def redraw(self) -> None:
        """Redessine tout (appelé tout seul quand la taille ou le thème change)."""
        c = theme.colors
        w, h = self._size()
        self.delete("all")
        if self.duration <= 0 or len(self._x) == 0:
            self.create_text(w / 2, h / 2, text=self.empty_text, fill=c["muted"],
                             font=theme.font("body"))
            return
        pad = self._pad()
        bins = max(1, w - 2 * pad)
        if self._peaks is None or self._peaks_w != bins:
            self._peaks = self._compute_peaks(bins)
            self._peaks_w = bins
        mid = h / 2
        self.create_line(pad, mid, w - pad, mid, fill=c["border"], tags="base")
        n = len(self._peaks)
        if n >= 2:
            amp = (h / 2 - px(16))
            step = (w - 2 * pad) / n
            self.create_polygon(self._polygon(0, n, mid, amp, pad, step), fill=c["wave_dim"],
                                outline="", tags="base")
        self._draw_overlay()

    def _draw_overlay(self) -> None:
        """Partie gardée (en clair), poignées et durées : redessiné pendant qu'on tire."""
        self.delete("overlay")
        if self.duration <= 0 or self._peaks is None:
            return
        c = theme.colors
        w, h = self._size()
        pad = self._pad()
        n = len(self._peaks)
        mid = h / 2
        x_start, x_end = self._t2x(self._start), self._t2x(self._end)
        if n >= 2:
            step = (w - 2 * pad) / n
            first = int(max(0, min(n - 1, math.floor((x_start - pad) / step))))
            last = int(max(first + 1, min(n, math.ceil((x_end - pad) / step))))
            if last - first >= 2:
                self.create_polygon(self._polygon(first, last, mid, h / 2 - px(16), pad, step),
                                    fill=c["wave"], outline="", tags="overlay")
        grip_w, grip_h = px(10), px(26)
        for x in (x_start, x_end):
            self.create_line(x, 0, x, h, fill=c["handle"], width=max(2, px(2)), tags="overlay")
            self.create_rectangle(x - grip_w / 2, mid - grip_h / 2, x + grip_w / 2,
                                  mid + grip_h / 2, fill=c["handle"], outline=c["wave_bg"],
                                  tags="overlay")
        # durées écrites en haut, à côté de chaque poignée, sans jamais se chevaucher
        gap = px(6)
        text_start, text_end = seconds(self._start), seconds(self._end)
        w_start, w_end = self._text_width(text_start), self._text_width(text_end)
        left_start = x_start + gap if x_start + gap + w_start <= w else x_start - gap - w_start
        left_end = x_end + gap if x_end + gap + w_end <= w else x_end - gap - w_end
        row_end = 0
        if left_start < left_end + w_end + gap and left_end < left_start + w_start + gap:
            # poignées proches : le début s'écrit à gauche de sa poignée, la fin à droite
            if x_start - gap - w_start >= 0 and x_end + gap + w_end <= w:
                left_start, left_end = x_start - gap - w_start, x_end + gap
            elif x_start - gap - w_start >= 0 and left_end >= x_start:
                left_start = x_start - gap - w_start
            else:  # pas la place (bord de la forme d'onde) : la fin passe sur une deuxième ligne
                row_end = 1
        line = self._line_height()
        self.create_text(left_start, px(3), text=text_start, anchor="nw", fill=c["handle"],
                         font=theme.font("small"), tags="overlay")
        self.create_text(left_end, px(3) + row_end * line, text=text_end, anchor="nw",
                         fill=c["handle"], font=theme.font("small"), tags="overlay")
        # « Gardé : … » en bas, là où aucune poignée ne le traverse
        kept = f"Gardé : {seconds(self._end - self._start)}"
        w_kept = self._text_width(kept)
        if x_end - x_start >= w_kept + 2 * px(8):
            left_kept = x_end - px(8) - w_kept  # dans la partie gardée, contre la poignée de fin
        elif x_end + px(8) + w_kept <= w:
            left_kept = x_end + px(8)  # à droite de la poignée de fin
        else:
            left_kept = max(0.0, x_start - px(8) - w_kept)  # à gauche de la poignée de début
        self.create_text(left_kept, h - px(3), text=kept, anchor="sw", fill=c["muted"],
                         font=theme.font("small"), tags="overlay")
        self._draw_playhead()

    def _text_width(self, text: str) -> int:
        try:
            return int(self.tk.call("font", "measure", theme.font("small"), text))
        except tk.TclError:
            return len(text) * px(7)

    def _line_height(self) -> int:
        try:
            return int(self.tk.call("font", "metrics", theme.font("small"), "-linespace"))
        except tk.TclError:
            return px(15)

    def _draw_playhead(self) -> None:
        self.delete("playhead")
        if self._playhead is None or self.duration <= 0:
            return
        _, h = self._size()
        x = self._t2x(self._playhead)
        self.create_line(x, 0, x, h, fill=theme.colors["playhead"], width=max(1, px(1)),
                         tags="playhead")

    # --- souris
    def _nearest_handle(self, x: float) -> str | None:
        if self.duration <= 0:
            return None
        d_start, d_end = abs(x - self._t2x(self._start)), abs(x - self._t2x(self._end))
        reach = px(12)
        if min(d_start, d_end) > reach:
            return None
        if d_start == d_end:  # poignées collées : on prend celle du côté de la souris
            return "start" if x < self._t2x(self._start) else "end"
        return "start" if d_start < d_end else "end"

    def _press(self, event: tk.Event) -> None:
        self._drag = self._nearest_handle(event.x)
        if self._drag is None and self.duration > 0 and self.on_seek:
            self.on_seek(self._x2t(event.x))

    def _motion(self, event: tk.Event) -> None:
        if self._drag is None:
            return
        t = self._x2t(event.x)
        gap = min(self.MIN_LENGTH, self.duration)
        if self._drag == "start":
            start, end = min(t, self._end - gap), self._end
        else:
            start, end = self._start, max(t, self._start + gap)
        start, end = self._clean(start, end)
        if (start, end) != (self._start, self._end):
            self._start, self._end = start, end
            self._draw_overlay()
            if self.on_change:
                self.on_change(start, end)

    def _release(self, _event: tk.Event) -> None:
        self._drag = None

    def _hover(self, event: tk.Event) -> None:
        wanted = "sb_h_double_arrow" if self._nearest_handle(event.x) else ""
        if str(self.cget("cursor")) != wanted:
            self.configure(cursor=wanted)


# ---------------------------------------------------------------- info-bulle
class Tooltip:
    """Petite explication qui apparaît quand la souris reste sur un widget.

    ``Tooltip(bouton, "Écouter dans le casque")`` ; ``text`` peut être une fonction sans argument.
    """

    def __init__(self, widget: tk.Misc, text: str | Callable[[], str], *, delay: int = 500):
        self.widget = widget
        self.text = text
        self.delay = delay
        self._job: str | None = None
        self._tip: tk.Toplevel | None = None
        widget.bind("<Enter>", self._enter, add="+")
        widget.bind("<Leave>", self._leave, add="+")
        widget.bind("<ButtonPress>", self._leave, add="+")
        widget.bind("<Destroy>", self._leave, add="+")

    def _enter(self, _event: tk.Event | None = None) -> None:
        self._cancel()
        try:
            self._job = self.widget.after(self.delay, self.show)
        except tk.TclError:
            self._job = None

    def _cancel(self) -> None:
        if self._job is not None:
            try:
                self.widget.after_cancel(self._job)
            except tk.TclError:
                pass
            self._job = None

    def _leave(self, _event: tk.Event | None = None) -> None:
        self._cancel()
        self.hide()

    def show(self) -> None:
        self._job = None
        text = self.text() if callable(self.text) else self.text
        if not text or self._tip is not None:
            return
        try:
            if not self.widget.winfo_exists():
                return
            c = theme.colors
            tip = tk.Toplevel(self.widget)
            tip.wm_overrideredirect(True)
            try:
                tip.wm_attributes("-topmost", True)
            except tk.TclError:
                pass
            tip.configure(background=c["border"])
            tk.Label(tip, text=text, justify="left", background=c["tooltip_bg"],
                     foreground=c["fg"], font=theme.font("small"), wraplength=px(320),
                     padx=px(8), pady=px(5)).pack(padx=1, pady=1)
            x = self.widget.winfo_rootx() + px(8)
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + px(6)
            tip.update_idletasks()
            x = max(0, min(x, tip.winfo_screenwidth() - tip.winfo_reqwidth() - 4))
            if y + tip.winfo_reqheight() > tip.winfo_screenheight():
                y = self.widget.winfo_rooty() - tip.winfo_reqheight() - px(6)
            tip.wm_geometry(f"+{x}+{y}")
            self._tip = tip
        except tk.TclError:
            self._tip = None

    def hide(self) -> None:
        tip, self._tip = self._tip, None
        if tip is not None:
            try:
                tip.destroy()
            except tk.TclError:
                pass


# ---------------------------------------------------------------- messages courts (toasts)
class Toast(tk.Frame):
    """Un message court : barre de couleur, pastille, texte, bouton d'action facultatif, croix."""

    def __init__(self, parent: tk.Misc, text: str, kind: str = "info", *,
                 action: tuple[str, Callable[[], None]] | None = None,
                 on_close: Callable[["Toast"], None] | None = None):
        c = theme.colors
        super().__init__(parent, background=c["toast_bg"], highlightthickness=1,
                         highlightbackground=c["border"], highlightcolor=c["border"])
        self.text, self.kind = text, kind
        self._on_close = on_close
        self.job: str | None = None
        self._bar = tk.Frame(self, width=px(4))
        self._bar.pack(side="left", fill="y")
        self._icon = ttk.Label(self, style="Toast.TLabel")
        self._icon.pack(side="left", padx=(px(12), px(10)), pady=px(10))
        self._restyle()
        self.bind("<<ThemeChanged>>", self._restyle, add="+")
        cross = ttk.Button(self, text="✕", style="Toast.Flat.TButton", width=2, command=self.close)
        cross.pack(side="right", padx=(0, px(6)))
        Tooltip(cross, "Fermer ce message")
        if action:
            label, callback = action

            def run() -> None:
                self.close()
                callback()

            ttk.Button(self, text=label, style="Toast.Flat.TButton",
                       command=run).pack(side="right", padx=(px(4), 0))
        self.label = ttk.Label(self, text=fr(text), style="Toast.TLabel", wraplength=px(460),
                               justify="left")
        self.label.pack(side="left", padx=(0, px(12)), pady=px(8))

    def _restyle(self, _event: tk.Event | None = None) -> None:
        """Couleurs du thème en cours (un message qui reste affiché suit le changement de thème)."""
        c = theme.colors
        self.configure(background=c["toast_bg"], highlightbackground=c["border"],
                       highlightcolor=c["border"])
        kind = self.kind if self.kind in ("ok", "warn", "error") else "info"
        self._bar.configure(background=c[kind])
        self._icon.configure(image=flags.status_image(kind, px(18), self))

    def close(self) -> None:
        if self._on_close:
            self._on_close(self)


class ToastHost:
    """Empile les messages courts en bas d'une zone (au plus 3 à la fois)."""

    MAX = 3

    def __init__(self, parent: tk.Misc):
        self.parent = parent
        self.toasts: list[Toast] = []

    def show(self, text: str, kind: str = "info", ms: int = 3500, *,
             action: tuple[str, Callable[[], None]] | None = None) -> Toast | None:
        """Affiche un message. ``ms <= 0`` : il reste jusqu'à ce qu'on le ferme."""
        text = str(text).strip()
        if not text:
            return None
        try:
            if not self.parent.winfo_exists():
                return None
        except tk.TclError:
            return None
        for old in self.toasts:  # le même message déjà affiché : on le prolonge seulement
            if old.text == text and old.kind == kind and action is None:
                self._arm(old, ms)
                return old
        while len(self.toasts) >= self.MAX:
            self.dismiss(self.toasts[0])
        toast = Toast(self.parent, text, kind, action=action, on_close=self.dismiss)
        self.toasts.append(toast)
        self._arm(toast, ms)
        self._layout()
        return toast

    def _arm(self, toast: Toast, ms: int) -> None:
        if toast.job is not None:
            try:
                toast.after_cancel(toast.job)
            except tk.TclError:
                pass
            toast.job = None
        if ms and ms > 0:
            toast.job = toast.after(int(ms), lambda: self.dismiss(toast))

    def dismiss(self, toast: Toast) -> None:
        if toast in self.toasts:
            self.toasts.remove(toast)
        try:
            if toast.job is not None:
                toast.after_cancel(toast.job)
            toast.destroy()
        except tk.TclError:
            pass
        self._layout()

    def clear(self) -> None:
        for toast in list(self.toasts):
            self.dismiss(toast)

    def _layout(self) -> None:
        y = -px(16)
        for toast in reversed(self.toasts):
            try:
                toast.place(relx=0.5, rely=1.0, anchor="s", y=y)
                toast.lift()
                toast.update_idletasks()
                y -= toast.winfo_reqheight() + px(8)
            except tk.TclError:
                pass


# ---------------------------------------------------------------- choix de la nation, de l'événement
class _Tile(tk.Frame):
    """Tuile cliquable (image + texte) avec survol et sélection."""

    def __init__(self, parent: tk.Misc, key: str, image: tk.PhotoImage, text: str,
                 command: Callable[[str], None], *, show_text: bool = True, pad: int = 6):
        c = theme.colors
        super().__init__(parent, background=c["bg"], highlightthickness=max(2, px(2)),
                         highlightbackground=c["bg"], highlightcolor=c["bg"], cursor="hand2",
                         takefocus=1)
        self.key = key
        self.selected = False
        self._hover = False
        self._command = command
        self.image_label = tk.Label(self, image=image, background=c["bg"], borderwidth=0)
        self.image_label.pack(padx=px(pad), pady=(px(pad), px(2) if show_text else px(pad)))
        self.text_label = tk.Label(self, text=text, background=c["bg"], foreground=c["fg"],
                                   font=theme.font("small"), borderwidth=0)
        self.badge_label = tk.Label(self, text="", background=c["bg"], foreground=c["muted"],
                                    font=theme.font("small"), borderwidth=0)
        if show_text:
            self.text_label.pack(padx=px(4), pady=(0, px(4)))
        for w in (self, self.image_label, self.text_label, self.badge_label):
            w.bind("<Button-1>", self._click, add="+")
            w.bind("<Enter>", lambda _e: self._set_hover(True), add="+")
            w.bind("<Leave>", lambda _e: self._set_hover(False), add="+")
        self.bind("<Return>", self._click, add="+")
        self.bind("<space>", self._click, add="+")
        self.bind("<FocusIn>", lambda _e: self.paint(), add="+")
        self.bind("<FocusOut>", lambda _e: self.paint(), add="+")

    def _click(self, _event: tk.Event | None = None) -> None:
        self._command(self.key)

    def _set_hover(self, on: bool) -> None:
        if on != self._hover:
            self._hover = on
            self.paint()

    def set_badge(self, text: str) -> None:
        self.badge_label.configure(text=text)
        if text and not self.badge_label.winfo_manager():
            self.badge_label.pack(padx=px(4), pady=(0, px(4)))
        elif not text and self.badge_label.winfo_manager():
            self.badge_label.pack_forget()

    def paint(self) -> None:
        c = theme.colors
        bg = c["field"] if (self.selected or self._hover) else c["bg"]
        try:
            focused = self.focus_get() is self
        except (tk.TclError, KeyError):
            focused = False
        edge = c["accent"] if self.selected else (c["faint"] if focused else bg)
        self.configure(background=bg, highlightbackground=edge, highlightcolor=edge)
        self.image_label.configure(background=bg)
        # même taille en gras : la tuile choisie ne pousse pas ses voisines
        self.text_label.configure(background=bg, foreground=c["fg"],
                                  font=theme.font("smallbold" if self.selected else "small"))
        self.badge_label.configure(background=bg, foreground=c["muted"])


class NationPicker(ttk.Frame):
    """Grille de drapeaux cliquables (+ « Auto », + « Toutes » si demandé).

        picker = NationPicker(parent, value="auto", command=lambda cle: …)
        picker.pack(fill="x")                   # fill="x" : la grille suit la largeur donnée
        picker.get() / picker.set("france")     # set() n'appelle pas command
        picker.set_badges({"france": "3 sons"}) # petit texte sous le nom
        picker.set_label("auto", "Auto (France)")

    Clés : celles de ``nations.NATIONS``, plus "auto" (``include_auto``) et "common"
    (``include_common``, « Toutes les nations »). ``flag`` : taille des drapeaux en pixels.
    ``columns`` : nombre MAXIMUM de colonnes ; s'il y a moins de place (carte en demi-largeur),
    la grille se replie toute seule sur plus de rangées, aucun drapeau n'est coupé.
    ``show_names=False`` : drapeaux seuls (le nom apparaît en info-bulle), pour une barre compacte ;
    seule la tuile « Toutes » garde son mot sous le drapeau (« Toutes · 3 » avec un nombre), car
    son drapeau n'est celui d'aucun pays.
    """

    def __init__(self, parent: tk.Misc, *, value: str = "auto",
                 command: Callable[[str], None] | None = None, include_auto: bool = True,
                 include_common: bool = False, columns: int = 6, flag: tuple[int, int] = (48, 32),
                 show_names: bool = True):
        super().__init__(parent)
        self.command = command
        self._value = value
        self.max_columns = max(1, int(columns))
        self.columns = 0  # colonnes réellement affichées (suit la largeur disponible)
        self.tiles: dict[str, _Tile] = {}
        keys: list[tuple[str, str]] = []
        if include_auto:
            keys.append(("auto", "Auto"))
        keys += list(NATIONS.items())
        if include_common:
            keys.append(("common", "Toutes"))
        fw, fh = px(flag[0]), px(flag[1])
        # les tuiles vivent dans un cadre intérieur ; le cadre extérieur demande toujours la
        # largeur de la grille complète, et se replie d'après la largeur qu'on lui donne vraiment
        self._grid = ttk.Frame(self)
        self._grid.place(x=0, y=0)
        self._pad = px(2)
        self._show_names = show_names
        self._flag_w, self._flag_h = fw, fh
        self._tile_pad = px(6 if show_names else 4)
        for key, label in keys:
            tile = _Tile(self._grid, key, flags.flag_image(key, fw, fh, self), label, self._clicked,
                         show_text=show_names, pad=6 if show_names else 4)
            if not show_names:
                Tooltip(tile, "Toutes les nations (sons de secours)" if key == "common" else label)
            self.tiles[key] = tile
        if "common" in self.tiles and not show_names:
            self.tiles["common"].set_badge(self._badge("common", ""))
        self._widths = self._measure_tiles()
        self._paint()
        self._reflow(self.max_columns)
        self.bind("<Configure>", self._on_configure, add="+")
        self._grid.bind("<Configure>", lambda _e: self._fit(), add="+")
        self.bind("<<ThemeChanged>>", lambda _e: self._paint(), add="+")

    def _measure(self, text: str, kind: str) -> int:
        try:
            return int(self.tk.call("font", "measure", theme.font(kind), text))
        except tk.TclError:
            return len(text) * px(7)

    def _measure_tiles(self) -> list[int]:
        """Largeur dont chaque tuile a besoin, son nom écrit en gras (comme quand elle est choisie).

        Calculée d'après les polices, donc connue tout de suite ; chaque colonne prend la largeur
        de sa tuile la plus large : choisir une nation ne déplace rien.
        """
        edge = 2 * max(2, px(2)) + 2 * self._pad  # cadre de sélection + espace entre tuiles
        widths = []
        for tile in self.tiles.values():
            inner = self._flag_w + 2 * self._tile_pad
            if self._show_names:
                name = self._measure(str(tile.text_label.cget("text")), "smallbold")
                inner = max(inner, name + 2 * px(4) + 4)
            badge = str(tile.badge_label.cget("text"))
            if badge:
                inner = max(inner, self._measure(badge, "small") + 2 * px(4) + 4)
            widths.append(inner + edge)
        return widths

    def _column_widths(self, columns: int) -> list[int]:
        return [max(self._widths[col::columns]) for col in range(columns)]

    def _columns_for(self, width: int) -> int:
        """Le plus grand nombre de colonnes qui tient dans ``width`` pixels."""
        limit = max(1, min(self.max_columns, len(self.tiles)))
        for columns in range(limit, 1, -1):
            if sum(self._column_widths(columns)) <= width:
                return columns
        return 1

    def _reflow(self, columns: int, force: bool = False) -> None:
        columns = max(1, min(self.max_columns, len(self.tiles), int(columns)))
        if columns == self.columns and not force:
            return
        old = self.columns
        self.columns = columns
        sizes = self._column_widths(columns)
        for col in range(max(old, columns)):
            self._grid.columnconfigure(col, minsize=sizes[col] if col < columns else 0)
        for i, tile in enumerate(self.tiles.values()):
            tile.grid(row=i // columns, column=i % columns, padx=self._pad, pady=self._pad,
                      sticky="new")
        self._fit()

    def _fit(self) -> None:
        """Le cadre demande la largeur de la grille complète et la hauteur de la grille repliée."""
        limit = max(1, min(self.max_columns, len(self.tiles)))
        full = sum(self._column_widths(limit))
        height = self._grid.winfo_reqheight()
        if height <= 1:  # pas encore mis en page : estimation, corrigée au premier affichage
            rows = -(-len(self.tiles) // max(1, self.columns))
            tile = self._flag_h + 2 * self._tile_pad + (px(22) if self._show_names else 0)
            height = rows * (tile + 2 * max(2, px(2)) + 2 * self._pad)
        if (int(self.cget("width")), int(self.cget("height"))) != (full, height):
            self.configure(width=full, height=height)

    def _on_configure(self, event: tk.Event) -> None:
        if event.widget is self and event.width > 1:
            self._reflow(self._columns_for(event.width))

    def _remeasure(self) -> None:
        widths = self._measure_tiles()
        if widths != self._widths:
            self._widths = widths
            wanted = self._columns_for(self.winfo_width()) if self.winfo_width() > 1 else self.columns
            self._reflow(wanted, force=True)

    def _clicked(self, key: str) -> None:
        changed = key != self._value
        self.set(key)
        if self.command and changed:
            self.command(key)

    def _paint(self) -> None:
        for key, tile in self.tiles.items():
            tile.selected = key == self._value
            tile.paint()

    def get(self) -> str:
        return self._value

    def set(self, key: str) -> None:
        if key != self._value:
            self._value = key
            self._paint()

    def _badge(self, key: str, text: str) -> str:
        if key == "common" and not self._show_names:
            return f"Toutes · {text}" if text else "Toutes"
        return text

    def set_badges(self, badges: dict[str, str]) -> None:
        for key, tile in self.tiles.items():
            tile.set_badge(self._badge(key, str(badges.get(key, ""))))
        self._remeasure()

    def set_label(self, key: str, text: str) -> None:
        if key in self.tiles:
            self.tiles[key].text_label.configure(text=text)
            self._remeasure()


class EventTabs(ttk.Frame):
    """Onglets « Rechargement | Canon prêt » (ou d'autres choix : ``events={cle: libellé}``).

        tabs = EventTabs(parent, value="reload", command=lambda cle: …)
        tabs.get() / tabs.set("ready") / tabs.set_counts({"reload": 4, "ready": 0})
    """

    def __init__(self, parent: tk.Misc, *, value: str = "reload",
                 command: Callable[[str], None] | None = None,
                 events: dict[str, str] | None = None):
        super().__init__(parent)
        self.command = command
        self.events = dict(events or EVENT_LABELS)
        self._value = value if value in self.events else next(iter(self.events))
        self._counts: dict[str, int] = {}
        self._tabs: dict[str, tuple[tk.Frame, tk.Label, tk.Frame]] = {}
        self._hover: str | None = None
        c = theme.colors
        for i, key in enumerate(self.events):
            tab = tk.Frame(self, background=c["bg"], cursor="hand2")
            label = tk.Label(tab, text="", background=c["bg"], padx=px(14), pady=px(7),
                             borderwidth=0)
            label.pack()
            bar = tk.Frame(tab, height=max(2, px(3)), background=c["bg"])
            bar.pack(fill="x")
            tab.grid(row=0, column=i, padx=(0, px(4)))
            for w in (tab, label, bar):
                w.bind("<Button-1>", lambda _e, k=key: self._clicked(k), add="+")
                w.bind("<Enter>", lambda _e, k=key: self._set_hover(k), add="+")
                w.bind("<Leave>", lambda _e: self._set_hover(None), add="+")
            self._tabs[key] = (tab, label, bar)
        self.bind("<<ThemeChanged>>", lambda _e: self._paint(), add="+")
        self._paint()

    def _clicked(self, key: str) -> None:
        changed = key != self._value
        self.set(key)
        if self.command and changed:
            self.command(key)

    def _set_hover(self, key: str | None) -> None:
        if key != self._hover:
            self._hover = key
            self._paint()

    def _paint(self) -> None:
        c = theme.colors
        for key, (tab, label, bar) in self._tabs.items():
            on = key == self._value
            bg = c["field"] if (key == self._hover and not on) else c["bg"]
            text = self.events[key]
            if key in self._counts:
                text += f" ({self._counts[key]})"
            tab.configure(background=bg)
            label.configure(text=text, background=bg, foreground=c["fg"] if on else c["muted"],
                            font=theme.font("bold" if on else "body"))
            bar.configure(background=c["accent"] if on else bg)

    def get(self) -> str:
        return self._value

    def set(self, key: str) -> None:
        if key in self.events and key != self._value:
            self._value = key
            self._paint()

    def set_counts(self, counts: dict[str, int]) -> None:
        self._counts = dict(counts)
        self._paint()


# ---------------------------------------------------------------- choix d'une touche
class KeyPicker(ttk.Frame):
    """Choix d'une touche : affiche la touche, « Changer » attend l'appui, ✕ l'enlève.

        KeyPicker(parent, app, app.var("hotkeys.play")).pack(fill="x")      # raccourci clavier
        KeyPicker(parent, app, app.var("fire_key"), mouse=True)             # souris acceptée
        KeyPicker(parent, app, app.var("ptt_key"), exclusive=True, mouse=True)  # refusée si prise
        KeyPicker(parent, app, variable, compact=True)                      # petit, pour un pad

    ``variable`` : tk.StringVar qui contient le nom de la touche (« f8 », « mouse_left », « »).
    Quand la touche change : l'appli rebranche ses raccourcis (``app.rebind_inputs()``), prévient
    si la touche sert déjà ailleurs, puis appelle ``on_change(nom)``. Une touche déjà prise par
    la touche pour parler (ou n'importe quel doublon si ``exclusive``) est refusée.

    ``mouse=False`` (défaut) : clavier seulement. Un clic pendant l'attente ne choisit JAMAIS
    rien : il annule (sinon « Pause » se retrouverait sur le clic gauche sans le vouloir).
    ``mouse=True`` (touche de tir, touche pour parler) : les boutons de la souris sont acceptés ;
    pour le clic gauche il faut cliquer sur le texte « … clique ici », un clic ailleurs annule.
    ``compact=True`` : un seul bouton qui porte le nom de la touche (« Choisir… » sans touche),
    et ✕ (pour les grilles serrées ; le clic gauche ne peut pas y être choisi). Sans touche,
    ✕ est grisé. ``width`` : place du texte, en lettres.
    ``allow_clear=False`` : pas de ✕, la touche ne peut pas être enlevée (touche de tir).
    ``must_press=True`` (touche pour parler) : refuse une touche que l'appli ne sait pas
    appuyer pour le joueur. ``warn_typing=True`` (raccourci qui joue un son, bouton de
    soundboard) : prévient quand la touche sert aussi à écrire (lettre, chiffre, Espace).
    ``who`` : à qui est la touche (``"hotkey:play"``, ``"pad:<id>"``, ``"fire_key"``…), pour dire
    laquelle des deux choses marchera quand la touche sert déjà ailleurs (``key_clash``). Sans
    lui, on le devine (variable ``app.var("hotkeys.…")``, ou bouton de soundboard parent).
    ``warn_game`` (par défaut : clavier seul, donc un raccourci de l'appli) : prévient quand la
    touche fait déjà quelque chose dans le jeu (F1 à F3 dans Hell Let Loose, F12 : photo).
    Échap, ou un clic sur « Annuler », arrête l'attente sans rien changer.
    Dans une carte étroite, les boutons restent entiers : c'est le texte qui se raccourcit.
    """

    TIMEOUT_MS = 8000
    _active: "KeyPicker | None" = None  # celui qui attend une touche (un seul à la fois)

    def __init__(self, parent: tk.Misc, app: Any, variable: tk.StringVar, *,
                 on_change: Callable[[str], None] | None = None, exclusive: bool = False,
                 allow_clear: bool = True, mouse: bool = False, compact: bool = False,
                 width: int | None = None, must_press: bool = False, warn_typing: bool = False,
                 who: str | None = None, warn_game: bool | None = None):
        super().__init__(parent)
        self.app = app
        self.who = who
        self.warn_game = (not mouse) if warn_game is None else warn_game
        self.variable = variable
        self.on_change = on_change
        self.exclusive = exclusive
        self.allow_clear = allow_clear
        self.must_press = must_press
        self.warn_typing = warn_typing
        self.mouse = mouse
        self.compact = compact
        self.listening = False
        self._timeout: str | None = None
        self._bind_ids: list[tuple[str, str]] = []
        self._global = False  # l'écoute globale (clavier + souris) est armée
        self._last_capture = 0.0
        self.clear_button = ttk.Button(self, text="✕", width=2, style="Flat.TButton",
                                       command=self.clear)
        # les boutons sont placés d'abord, à droite : s'il manque de la place, c'est le texte
        # qui raccourcit, jamais un bouton qui disparaît
        if allow_clear:
            self.clear_button.pack(side="right", padx=(px(4), 0))
            Tooltip(self.clear_button, "Enlever la touche")
        if compact:
            # largeur fixe : le bouton ne change pas de taille quand son texte change
            self.button = ttk.Button(self, text="", width=width or 9, command=self._toggle)
            self.button.pack(side="left", fill="x", expand=True)
            self.value_label: ttk.Label = self.button  # type: ignore[assignment]
            Tooltip(self.button, self._compact_tip)
        else:
            # largeur fixe : « Changer » et « Annuler » ne déplacent pas le bouton sous la souris
            self.button = ttk.Button(self, text="Changer", width=8, command=self._toggle)
            self.button.pack(side="right", padx=(px(8), 0))
            self.value_label = ttk.Label(self, width=width or 18, anchor="w", style="Strong.TLabel")
            self.value_label.pack(side="left", fill="x", expand=True)
            self.value_label.bind("<Configure>", lambda _e: self._show(), add="+")
            for number, name in ((1, "mouse_left"), (2, "mouse_middle"), (3, "mouse_right")):
                self.value_label.bind(f"<ButtonPress-{number}>",
                                      lambda _e, n=name: self._label_click(n), add="+")
        self._trace = variable.trace_add("write", lambda *_: self._show())
        self.bind("<Destroy>", self._on_destroy, add="+")
        self._show()

    def _on_destroy(self, event: tk.Event) -> None:
        if event.widget is not self:
            return
        self._stop_listening()
        try:
            self.variable.trace_remove("write", self._trace)
        except tk.TclError:
            pass

    def _compact_tip(self) -> str:
        try:
            name = self.variable.get()
        except tk.TclError:
            name = ""
        game = (" " + GAME_GETS_KEY) if self.warn_game else ""
        if self.listening:
            return "Appuie sur la touche voulue (Échap pour annuler)." + game
        if not name:
            return "Pas de touche. Clique, puis appuie sur la touche voulue." + game
        return f"Touche : {key_label(name)}. Clique pour la changer." + game

    def owner(self) -> str | None:
        """À qui est cette touche (voir ``key_clash``) : donné, ou deviné."""
        if self.who:
            return self.who
        for key, bound in (getattr(self.app, "_vars", None) or {}).items():
            # (app._vars range des _Bound : la variable est dans .var)
            if getattr(bound, "var", None) is self.variable or bound is self.variable:
                if key in ("fire_key", "ptt_key"):
                    return key
                if key.startswith("hotkeys."):
                    return "hotkey:" + key[len("hotkeys."):]
                return None
        pad_id = getattr(self.master, "pad_id", None)  # case d'un bouton de soundboard
        return f"pad:{pad_id}" if isinstance(pad_id, str) and pad_id else None

    def _prompt(self) -> str:
        """Phrase d'attente : la plus longue qui tient dans la place du texte."""
        if self.compact:
            return "Appuie…"
        if self.mouse:
            choices = ["Appuie sur une touche, ou clique ici", "Touche, ou clique ici", "Appuie…"]
        else:
            choices = ["Appuie sur une touche…", "Appuie…"]
        room = self.value_label.winfo_width()
        if room <= 1:
            room = self.value_label.winfo_reqwidth()
        for text in choices:
            try:
                needed = int(self.tk.call("font", "measure", theme.font("bold"), text))
            except tk.TclError:
                needed = 0
            if needed + px(4) <= room:
                return text
        return choices[-1]

    def _show(self) -> None:
        if not self.winfo_exists():
            return
        try:
            name = self.variable.get()
        except tk.TclError:
            name = ""
        if self.listening:
            text = self._prompt()
        elif self.compact and not name:
            text = CHOOSE_KEY  # un bouton, pas une valeur : « Aucune » ne donnait pas envie de cliquer
        else:
            text = key_label(name)
        if str(self.value_label.cget("text")) != text:
            self.value_label.configure(text=text)
        if self.allow_clear:  # rien à enlever : ✕ grisé
            self.clear_button.state(["!disabled"] if name else ["disabled"])
        if not self.compact:
            style = "Accent.TLabel" if self.listening else "Strong.TLabel"
            if str(self.value_label.cget("style")) != style:
                self.value_label.configure(style=style)

    def _toggle(self) -> None:
        if self.listening:
            self._stop_listening()
        elif time.monotonic() - self._last_capture > 0.4:  # le clic qui vient d'être choisi
            self._start_listening()

    def _start_listening(self) -> None:
        other = KeyPicker._active
        if other is not None and other is not self:
            other._stop_listening()  # un seul choix de touche en attente à la fois
        KeyPicker._active = self
        self.listening = True
        if not self.compact:
            self.button.configure(text="Annuler")
        self._show()
        # le clavier quitte le bouton : sinon Espace « appuierait » sur Annuler avant d'être
        # reçue comme touche choisie
        try:
            self.focus_set()
        except tk.TclError:
            pass
        self._global = self._arm_global()
        if not self._global:  # pas d'écoute globale : on prend la touche tapée dans la fenêtre
            top = self.winfo_toplevel()
            self._bind_ids = [("<KeyPress>", top.bind("<KeyPress>", self._tk_key, add="+")),
                              ("<ButtonPress>", top.bind("<ButtonPress>", self._tk_click, add="+"))]
        self._timeout = self.after(self.TIMEOUT_MS, self._stop_listening)

    def _arm_global(self) -> bool:
        """Demande à l'écoute globale la prochaine touche (ou le prochain clic). Faux si absente."""
        inputs = getattr(self.app, "inputs", None)
        if not getattr(self.app, "inputs_active", False) or inputs is None:
            return False
        inputs.capture_next = lambda name: self.app.call_soon(self._got, name)
        return True

    def _pointer_widget(self) -> Any:
        try:
            return self.winfo_containing(*self.winfo_pointerxy())
        except (tk.TclError, KeyError):
            return None

    def _over_own_buttons(self) -> bool:
        return self._pointer_widget() in (self.button, self.clear_button)

    def _over_label(self) -> bool:
        """La souris est sur le texte « … clique ici » (zone où le clic gauche est un choix)."""
        return not self.compact and self._pointer_widget() is self.value_label

    def _stop_listening(self) -> None:
        was = self.listening
        self.listening = False
        if KeyPicker._active is self:
            KeyPicker._active = None
        if self._timeout is not None:
            try:
                self.after_cancel(self._timeout)
            except tk.TclError:
                pass
            self._timeout = None
        inputs = getattr(self.app, "inputs", None)
        if was and self._global and inputs is not None:
            inputs.capture_next = None
        self._global = False
        for sequence, bind_id in self._bind_ids:
            try:
                self.winfo_toplevel().unbind(sequence, bind_id)
            except tk.TclError:
                pass
        self._bind_ids = []
        try:
            if self.winfo_exists():
                if not self.compact:
                    self.button.configure(text="Changer")
                self._show()
        except tk.TclError:
            pass

    def _tk_key(self, event: tk.Event) -> str | None:
        if not self.listening:
            return None
        self._got(_tk_key_name(event))
        return "break"

    def _tk_click(self, event: tk.Event) -> None:
        """Sans écoute globale : un clic ailleurs dans la fenêtre annule l'attente."""
        if not self.listening or getattr(event, "num", 1) not in (1, 2, 3):
            return
        if event.widget in (self.button, self.clear_button):
            return  # le bouton fait son travail tout seul
        if event.widget is self.value_label and self.mouse:
            return  # traité par _label_click
        self._last_capture = time.monotonic()
        self._stop_listening()

    def _label_click(self, name: str) -> None:
        """Sans écoute globale : un clic sur le texte d'attente choisit ce bouton de souris."""
        if self.listening and not self._global and self.mouse:
            self._last_capture = time.monotonic()
            self._stop_listening()
            self.choose(name)

    def _got(self, name: str) -> None:
        """Une touche (ou un clic) vient d'être captée pendant l'attente."""
        if not self.listening or not self.winfo_exists():
            return
        name = (name or "").strip().lower().replace(" ", "_")
        if name == "mouse_left":
            # le clic gauche sert à tout dans l'appli : il n'est un choix que fait exprès,
            # sur le texte d'attente ; partout ailleurs il annule
            if not (self.mouse and self._over_label()):
                name = ""
        elif name.startswith("mouse_") and not self.mouse:
            self._arm_global()  # souris refusée : on continue d'attendre une touche
            return
        self._last_capture = time.monotonic()
        self._stop_listening()
        if name and name != "esc":
            self.choose(name)

    def clear(self) -> None:
        self._stop_listening()
        if self.allow_clear:
            self.choose("")

    def choose(self, name: str) -> bool:
        """Applique une touche (comme si le joueur venait de l'appuyer). Faux si refusée."""
        try:
            old = self.variable.get()
        except tk.TclError:
            old = ""
        if name == old:
            return True
        app = self.app
        if name and self.must_press and not can_press(name):
            app.toast(CANNOT_PRESS.format(key=key_label(name)), "error", 6000)
            return False
        me = self.owner()
        if name and me and me.startswith(("hotkey:", "pad:")):
            from wt_soundboard import inputs as inputs_mod

            # tenues, Ctrl, Alt et Windows empêchent les raccourcis de partir (Alt+F10 de
            # NVIDIA…) : elles ne peuvent donc pas en être un (la touche pour parler, si)
            if inputs_mod.is_modifier(name):
                app.toast(inputs_mod.MODIFIER_KEY_TEXT, "error", 6000)
                return False
        users: list[tuple[str, str]] = []
        if name and hasattr(app, "key_users"):
            users = [(who, label) for who, label in app.key_users(name) if who != me]
        if users:
            names = _and_list([label for _, label in users])
            if self.exclusive or any(who == "ptt_key" for who, _ in users):
                app.toast(f"{key_label(name)} sert déjà pour {names}. Choisis une autre touche.",
                          "error", 6000)
                return False
            # dire laquelle des deux choses marchera vraiment (pas seulement « sert aussi »)
            clash = key_clash(app, name, me or "?")
            app.toast("Attention : " + (clash or f"{key_label(name)} sert aussi pour {names}."),
                      "warn", 9000)
        if self.warn_typing and is_typing_key(name):
            app.toast(TYPING_WARNING.format(key=key_label(name)), "warn", 9000)
        elif self.warn_game and name in GAME_KEY_WARNINGS:
            app.toast(GAME_KEY_WARNINGS[name], "warn", 9000)
        self.variable.set(name)
        if hasattr(app, "rebind_inputs"):
            app.rebind_inputs()
        if self.on_change:
            self.on_change(name)
        return True


# ---------------------------------------------------------------- fenêtres de dialogue
class Dialog(tk.Toplevel):
    """Fenêtre secondaire au thème de l'appli. Mets ton contenu dans ``.body``.

    Le titre est répété en gras en haut de la fenêtre (``heading=False`` pour l'enlever).

        dlg = Dialog(parent, "Titre")
        ttk.Label(dlg.body, text="…").pack()
        dlg.add_button("Enregistrer", lambda: dlg.close("ok"), style="Accent.TButton")
        dlg.add_button("Annuler", dlg.cancel)
        resultat = dlg.wait()        # bloque jusqu'à la fermeture (None si annulé / Échap)
        # ou dlg.show() pour une fenêtre qui ne bloque pas l'appli

    ``Dialog.current`` : la dernière fenêtre ouverte. ``Dialog.auto`` : pour les essais
    automatiques, fonction appelée avec la fenêtre dès qu'elle s'affiche (pour y répondre).
    """

    current: "Dialog | None" = None
    auto: Callable[["Dialog"], None] | None = None

    def __init__(self, parent: tk.Misc, title: str, *, modal: bool = True,
                 resizable: bool = False, padding: int = 22, heading: bool = True):
        self._parent_top = parent.winfo_toplevel()
        super().__init__(self._parent_top)
        self.withdraw()
        self.title(title)
        self.configure(background=theme.colors["bg"])
        self.resizable(resizable, resizable)
        self.modal = modal
        self.result: Any = None
        self.closed = False
        self.on_closed: Callable[[Any], None] | None = None
        pad = px(padding)
        self.buttons = ttk.Frame(self, padding=(pad, 0, pad, pad))
        self.buttons.pack(side="bottom", fill="x")
        self.heading_label = ttk.Label(self, text=title, style="Subtitle.TLabel",
                                       padding=(pad, pad, pad, 0))
        if heading and title:
            self.heading_label.pack(side="top", fill="x")
        # le contenu est posé dans un canevas : d'habitude il le remplit simplement ; si la fenêtre
        # ne tient pas dans l'écran (petit écran, grande taille d'interface), il défile dedans
        # (voir fit_screen). Le canevas ne reçoit aucun réglage tant qu'il ne sert pas à défiler :
        # un réglage lui ferait reprendre sa taille par défaut au lieu de celle du contenu.
        self.holder = tk.Canvas(self, highlightthickness=0, borderwidth=0, width=1, height=1)
        self.holder.pack(side="top", fill="both", expand=True)
        self.body = ttk.Frame(self.holder,
                              padding=(pad, px(12) if heading and title else pad, pad, px(16)))
        self.body.pack(side="top", fill="both", expand=True)
        self.scrolling = False  # le contenu défile (la fenêtre entière ne tenait pas)
        self.initial_focus: tk.Misc | None = None  # qui a le clavier à l'ouverture (sinon la fenêtre)
        self._vbar: ttk.Scrollbar | None = None
        self._hbar: ttk.Scrollbar | None = None
        self._item: int | None = None
        self._wide = False
        self._fit_job: str | None = None
        self._last_size: tuple[int, int] = (0, 0)
        self.protocol("WM_DELETE_WINDOW", self.cancel)
        self.bind("<Escape>", lambda _e: self.cancel(), add="+")
        self.bind("<Configure>", self._on_resized, add="+")
        try:
            self.transient(self._parent_top)
        except tk.TclError:
            pass

    def add_button(self, text: str, command: Callable[[], Any], *, style: str = "TButton",
                   side: str = "right") -> ttk.Button:
        button = ttk.Button(self.buttons, text=text, command=command, style=style)
        button.pack(side=side, padx=(px(8), 0) if side == "right" else (0, px(8)))
        return button

    def show(self) -> None:
        """Affiche la fenêtre, centrée sur l'appli, toujours entière dans l'écran."""
        Dialog.current = self
        self.update_idletasks()
        try:
            self.fit_screen()
        except tk.TclError:
            pass
        self.deiconify()
        theme_window(self)
        self.lift()
        if self.modal:
            try:
                self.wait_visibility()
                self.grab_set()
            except tk.TclError:
                pass
        try:
            (self.initial_focus or self).focus_set()
        except tk.TclError:
            pass
        if Dialog.auto is not None:
            auto = Dialog.auto
            self.after(30, lambda: auto(self) if not self.closed else None)

    def _room(self) -> tuple[int, int, int, int, int, int]:
        """``(gauche, haut, droite, bas, largeur, hauteur)`` : place du CONTENU de la fenêtre
        dans la zone de travail, une fois comptés son cadre et sa barre de titre."""
        left, upper, right, bottom = work_area(self._parent_top)
        extra_w, extra_h = frame_extra(self)
        return (left, upper, right, bottom, max(px(120), right - left - extra_w),
                max(px(120), bottom - upper - extra_h))

    def fit_screen(self) -> bool:
        """Garde la fenêtre entière dans la zone de travail (barre de titre et ✕ compris).

        Plus haute ou plus large que la place : la fenêtre prend la place qu'il y a, ses
        boutons du bas restent visibles et le contenu défile (barre + molette). Rend vrai si le
        contenu défile. Appelée par ``show`` (et toute seule quand la fenêtre grandit).
        """
        self.update_idletasks()
        _l, _u, _r, _b, room_w, room_h = self._room()
        if not self.scrolling:
            want_w, want_h = self.winfo_reqwidth(), self.winfo_reqheight()
            if want_w <= room_w and want_h <= room_h:
                x, y = self._place()
                self.geometry(f"+{x}+{y}")
                return False
            self._start_scrolling()
        want_w, want_h = self._natural_size()
        bar_w = self._vbar.winfo_reqwidth() if self._vbar is not None else 0
        bar_h = self._hbar.winfo_reqheight() if self._hbar is not None else 0
        wide = want_w > room_w
        tall = want_h + (bar_h if wide else 0) > room_h
        if tall and not wide:  # la barre verticale prend un peu de largeur
            wide = want_w + bar_w > room_w
            tall = want_h + (bar_h if wide else 0) > room_h
        width = min(want_w + (bar_w if tall else 0), room_w)
        height = min(want_h + (bar_h if wide else 0), room_h)
        self._wide = wide
        self._show_bars(tall, wide)
        # la taille demandée reste celle du contenu entier (barres comprises, pas en plus) : ce
        # que la fenêtre voudrait, comme avant ; c'est la taille donnée ci-dessous qui la borne
        self.holder.configure(width=max(1, self.body.winfo_reqwidth() - (bar_w if tall else 0)),
                              height=max(1, self.body.winfo_reqheight() - (bar_h if wide else 0)))
        self._fit_item()
        x, y = self._place(width, height)
        self.geometry(f"{width}x{height}+{x}+{y}")
        self._last_size = (width, height)
        return True

    def _natural_size(self) -> tuple[int, int]:
        """Taille qu'aurait le contenu de la fenêtre sans défilement (sans les barres)."""
        self.update_idletasks()
        body_w, body_h = self.body.winfo_reqwidth(), self.body.winfo_reqheight()
        around_h = self.buttons.winfo_reqheight()
        if self.heading_label.winfo_manager():
            around_h += self.heading_label.winfo_reqheight()
            body_w = max(body_w, self.heading_label.winfo_reqwidth())
        return max(body_w, self.buttons.winfo_reqwidth()), body_h + around_h

    def _start_scrolling(self) -> None:
        """Le contenu passe dans le canevas, qui défile (une fois pour toutes)."""
        self.scrolling = True
        holder = self.holder
        holder.configure(background=theme.colors["bg"], yscrollincrement=px(20),
                         xscrollincrement=px(20),
                         width=self.body.winfo_reqwidth(), height=self.body.winfo_reqheight())
        self.body.pack_forget()
        self._vbar = ttk.Scrollbar(self, orient="vertical", command=holder.yview)
        self._hbar = ttk.Scrollbar(self, orient="horizontal", command=holder.xview)
        holder.configure(yscrollcommand=self._vbar.set, xscrollcommand=self._hbar.set)
        self._item = holder.create_window(0, 0, window=self.body, anchor="nw")
        self.body.bind("<Configure>", lambda _e: self._update_region(), add="+")
        holder.bind("<Configure>", lambda _e: self._fit_item(), add="+")
        self.bind("<<ThemeChanged>>", lambda _e: holder.configure(background=theme.colors["bg"]),
                  add="+")
        for widget in (holder, self.body):
            widget._wt_scroll = self  # noqa: SLF001 - repère pour la molette (install_wheel)
        install_wheel(self)

    def _show_bars(self, vertical: bool, horizontal: bool) -> None:
        if self._vbar is None or self._hbar is None:
            return
        self._vbar.pack_forget()
        self._hbar.pack_forget()
        # placées avant le canevas : s'il manque de la place, c'est le canevas qui rétrécit
        if vertical:
            self._vbar.pack(side="right", fill="y", before=self.holder)
        if horizontal:
            self._hbar.pack(side="bottom", fill="x", before=self.holder)

    def _fit_item(self) -> None:
        """Le contenu prend la largeur visible (sauf s'il est plus large : il défile alors)."""
        if self._item is None:
            return
        width = self.holder.winfo_width()
        if self._wide or width <= 1:
            width = max(width, self.body.winfo_reqwidth())
        self.holder.itemconfigure(self._item, width=width)
        self._update_region()

    def _update_region(self) -> None:
        if self._item is None:
            return
        try:
            self.holder.configure(scrollregion=(0, 0, self.body.winfo_reqwidth()
                                                if self._wide else self.holder.winfo_width(),
                                                self.body.winfo_reqheight()))
        except tk.TclError:
            pass

    def can_scroll(self) -> bool:
        """(molette) Le contenu défile-t-il en ce moment ?"""
        if not self.scrolling:
            return False
        first, last = self.holder.yview()
        return first > 0.0 or last < 1.0

    def scroll(self, steps: int) -> None:
        """(molette) Défile de ``steps`` crans (négatif = vers le haut)."""
        self.holder.yview_scroll(int(steps) * 3, "units")

    def see(self, widget: tk.Misc) -> None:
        """Fait défiler, si besoin, pour que ``widget`` (dans ``.body``) soit visible."""
        if not self.scrolling:
            return
        self.update_idletasks()
        try:
            y = widget.winfo_rooty() - self.body.winfo_rooty()
            height = widget.winfo_height()
        except tk.TclError:
            return
        total = max(1, self.body.winfo_reqheight())
        top = self.holder.canvasy(0)
        if y < top or y + height > top + self.holder.winfo_height():
            self.holder.yview_moveto(max(0.0, (y - px(12)) / total))

    def _on_resized(self, event: tk.Event) -> None:
        """La fenêtre a changé de taille toute seule (contenu qui grandit) : on revérifie
        qu'elle tient dans l'écran, une fois que tout est posé."""
        if event.widget is not self or self.closed or self._fit_job is not None:
            return
        size = (event.width, event.height)
        if size == self._last_size or not self.winfo_ismapped():
            return  # (une fenêtre déplacée par le joueur n'est jamais ramenée de force)
        self._last_size = size

        def check() -> None:
            self._fit_job = None
            if self.closed or not self.winfo_exists():
                return
            try:
                left, upper, right, bottom, room_w, room_h = self._room()
                w, h = self.winfo_width(), self.winfo_height()
                if self.scrolling or w > room_w or h > room_h:
                    self.fit_screen()
                    return
                # elle tient encore : on la pousse juste assez pour qu'elle rentre dans l'écran.
                # On compte avec le coin du CADRE (celui de ``geometry``) : le contenu, lui,
                # commence sous la barre de titre (sous Windows, 8 px à droite et 31 px plus bas)
                extra_w, extra_h = frame_extra(self)
                corner = self._frame_xy()
                if corner is None:
                    return
                x, y = corner
                new_x = max(left, min(x, right - w - extra_w))
                new_y = max(upper, min(y, bottom - h - extra_h))
                if (new_x, new_y) != (x, y) and (x + w + extra_w > right
                                                 or y + h + extra_h > bottom):
                    self.geometry(f"+{new_x}+{new_y}")
            except tk.TclError:
                pass

        self._fit_job = self.after_idle(check)

    def _frame_xy(self) -> tuple[int, int] | None:
        """Coin haut-gauche du cadre de la fenêtre (comme ``geometry`` le donne et le prend)."""
        match = re.search(r"([+-]-?\d+)([+-]-?\d+)$", self.wm_geometry())
        if match is None:
            return None
        return int(match.group(1).lstrip("+")), int(match.group(2).lstrip("+"))

    def _place(self, w: int | None = None, h: int | None = None) -> tuple[int, int]:
        """Coin haut-gauche du cadre : centrée sur l'appli, mais toujours entière à l'écran.

        Le bas de la fenêtre (ses boutons) ne doit jamais passer sous la barre des tâches : on
        compte la zone de travail de Windows ET la barre de titre, que ``winfo_reqheight`` ne
        compte pas. ``w`` × ``h`` : taille du contenu (par défaut, celle qu'il demande).
        """
        top = self._parent_top
        w = self.winfo_reqwidth() if w is None else w
        h = self.winfo_reqheight() if h is None else h
        x = top.winfo_rootx() + (top.winfo_width() - w) // 2
        y = top.winfo_rooty() + (top.winfo_height() - h) // 3
        left, upper, right, bottom = work_area(top)
        extra_w, extra_h = frame_extra(self)
        x = max(left, min(x, right - w - extra_w))
        y = max(upper, min(y, bottom - h - extra_h))
        return x, y

    def wait(self) -> Any:
        """Affiche la fenêtre et attend sa fermeture ; renvoie ``result``."""
        self.show()
        try:
            self.wait_window(self)
        except tk.TclError:
            pass
        return self.result

    def close(self, result: Any = None) -> None:
        if self.closed:
            return
        self.closed = True
        self.result = result
        if Dialog.current is self:
            Dialog.current = None
        try:
            self.grab_release()
        except tk.TclError:
            pass
        cancel_timers(self)  # aucune minuterie de la fenêtre ne doit sonner après elle
        try:
            self.destroy()
        except tk.TclError:
            pass
        if self.on_closed:
            self.on_closed(result)
        # les objets Tk de la fenêtre pris dans des cycles (images…) sont rendus maintenant, dans
        # le fil principal, et pas plus tard par le ramasse-miettes dans un fil de travail
        gc.collect()

    def cancel(self) -> None:
        self.close(None)


# ---------------------------------------------------------------- place sur l'écran
_USER32: Any = None


def _user32() -> Any:
    """user32 de Windows, avec ses propres types d'arguments (sans toucher à ``ctypes.windll``)."""
    global _USER32
    if _USER32 is None:
        import ctypes
        from ctypes import wintypes

        lib = ctypes.WinDLL("user32")
        lib.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        lib.MonitorFromWindow.restype = wintypes.HMONITOR
        lib.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.c_void_p]
        lib.GetMonitorInfoW.restype = wintypes.BOOL
        lib.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p,
                                              wintypes.UINT]
        lib.SystemParametersInfoW.restype = wintypes.BOOL
        lib.GetSystemMetrics.argtypes = [ctypes.c_int]
        lib.GetSystemMetrics.restype = ctypes.c_int
        _USER32 = lib
    return _USER32


def _windows_work_area(widget: tk.Misc) -> tuple[int, int, int, int] | None:
    import ctypes
    from ctypes import wintypes

    class MonitorInfo(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

    try:
        lib = _user32()
        rect = None
        monitor = lib.MonitorFromWindow(int(widget.winfo_id()), 2)  # 2 : l'écran le plus proche
        if monitor:
            info = MonitorInfo()
            info.cbSize = ctypes.sizeof(MonitorInfo)
            if lib.GetMonitorInfoW(monitor, ctypes.byref(info)):
                rect = info.rcWork
        if rect is None:  # repli : la zone de travail de l'écran principal
            rect = wintypes.RECT()
            if not lib.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):  # SPI_GETWORKAREA
                return None
        area = (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
    except Exception:  # noqa: BLE001 - y compris ctypes.ArgumentError : la fenêtre doit s'ouvrir
        return None
    return area if area[2] > area[0] and area[3] > area[1] else None


def work_area(widget: tk.Misc) -> tuple[int, int, int, int]:
    """Partie de l'écran où une fenêtre se voit en entier : ``(gauche, haut, droite, bas)``.

    Sous Windows : l'écran où se trouve ``widget``, sans la barre des tâches. Ailleurs (ou si
    Windows ne répond pas) : l'écran entier, moins une barre des tâches probable en bas.
    """
    if sys.platform == "win32":
        area = _windows_work_area(widget)
        if area is not None:
            return area
    width, height = widget.winfo_screenwidth(), widget.winfo_screenheight()
    return 0, 0, width, max(1, height - px(48))


def frame_extra(widget: tk.Misc) -> tuple[int, int]:
    """Place prise par le cadre de la fenêtre autour du contenu : ``(largeur, hauteur)``.

    Sous Windows : bords + barre de titre (les valeurs suivent déjà l'échelle de l'écran).
    """
    if sys.platform == "win32":
        try:
            metric = _user32().GetSystemMetrics
            padded = metric(92)  # SM_CXPADDEDBORDER
            width = 2 * (metric(32) + padded)  # SM_CXFRAME
            height = metric(4) + 2 * (metric(33) + padded)  # SM_CYCAPTION, SM_CYFRAME
            if height > 0:
                return max(0, width), height
        except Exception:  # noqa: BLE001 - par prudence : une valeur par défaut suffit
            pass
    return 0, px(32)


def theme_window(window: tk.Misc) -> None:
    """Barre de titre sombre sous Windows quand le thème est sombre (sans effet ailleurs)."""
    if not sys.platform.startswith("win"):
        return
    try:
        import ctypes

        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
        value = ctypes.c_int(1 if theme.name == "dark" else 0)
        for attribute in (20, 19):  # selon la version de Windows 10 / 11
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value)) == 0:
                break
    except Exception:  # noqa: BLE001 - purement décoratif
        pass


def confirm(parent: tk.Misc, title: str, message: str, *, ok_text: str = "Oui",
            cancel_text: str = "Annuler", danger: bool = False) -> bool:
    """Question oui / non. Vrai si le joueur accepte.

    ``danger=True`` (le bouton rouge efface ou jette quelque chose) : Entrée choisit TOUJOURS le
    bouton sûr (``cancel_text``), qui a le clavier dès l'ouverture. Seul un clic (ou Espace
    après avoir choisi le bouton rouge avec Tab) fait la chose dangereuse : un Échap puis
    Entrée par réflexe ne jette plus rien.
    """
    dlg = Dialog(parent, title)
    ttk.Label(dlg.body, text=fr(message), wraplength=px(420), justify="left").pack(anchor="w")
    ok = dlg.add_button(ok_text, lambda: dlg.close(True),
                        style="Danger.TButton" if danger else "Accent.TButton")
    safe = dlg.add_button(cancel_text, dlg.cancel)
    if danger:
        # c'est la liaison de la fenêtre qui décide ce que fait Entrée (pas le bouton qui a le
        # clavier) ; le clavier sur le bouton sûr montre seulement au joueur lequel Entrée choisit
        for sequence in ("<Return>", "<KP_Enter>"):
            dlg.bind(sequence, lambda _e: dlg.cancel(), add="+")
            # même si le bouton rouge a le clavier (Tab) : Entrée ne l'appuie pas
            ok.bind(sequence, lambda _e: (dlg.cancel(), "break")[1])
        dlg.initial_focus = safe
    else:
        dlg.bind("<Return>", lambda _e: dlg.close(True), add="+")
    dlg.ok_button = ok  # type: ignore[attr-defined]
    dlg.cancel_button = safe  # type: ignore[attr-defined]
    return bool(dlg.wait())


def show_message(parent: tk.Misc, title: str, message: str, *, kind: str = "info",
                 ok_text: str = "OK") -> None:
    """Message à lire, avec un seul bouton."""
    dlg = Dialog(parent, title)
    row = ttk.Frame(dlg.body)
    row.pack(fill="x")
    ttk.Label(row, image=flags.status_image(kind, px(26), dlg)).pack(side="left", anchor="n",
                                                                     padx=(0, px(14)))
    ttk.Label(row, text=fr(message), wraplength=px(420), justify="left").pack(side="left", anchor="w")
    dlg.add_button(ok_text, lambda: dlg.close(True), style="Accent.TButton")
    dlg.bind("<Return>", lambda _e: dlg.close(True), add="+")
    dlg.wait()


def ask_text(parent: tk.Misc, title: str, prompt: str, initial: str = "", *,
             ok_text: str = "OK", cancel_text: str = "Annuler",
             validate: Callable[[str], str | None] | None = None) -> str | None:
    """Demande un texte court. Renvoie le texte (sans espaces autour) ou ``None`` si annulé.

    ``validate(texte)`` peut renvoyer une phrase d'erreur à afficher (la fenêtre reste ouverte).
    """
    dlg = Dialog(parent, title)
    ttk.Label(dlg.body, text=fr(prompt), wraplength=px(420), justify="left").pack(anchor="w")
    var = tk.StringVar(master=dlg, value=initial)
    entry = ttk.Entry(dlg.body, textvariable=var, width=38)
    entry.pack(fill="x", pady=(px(10), 0))
    error = ttk.Label(dlg.body, text="", style="Error.TLabel", wraplength=px(420), justify="left")
    error.pack(anchor="w", pady=(px(6), 0))

    def accept() -> None:
        text = var.get().strip()
        problem = validate(text) if validate else (None if text else "Écris quelque chose.")
        if problem:
            error.configure(text=problem)
            return
        dlg.close(text)

    dlg.add_button(ok_text, accept, style="Accent.TButton")
    dlg.add_button(cancel_text, dlg.cancel)
    dlg.bind("<Return>", lambda _e: accept(), add="+")
    dlg.entry, dlg.var, dlg.accept = entry, var, accept  # type: ignore[attr-defined]
    entry.focus_set()
    entry.selection_range(0, "end")
    entry.icursor("end")
    dlg.after(60, lambda: entry.focus_set() if entry.winfo_exists() else None)
    result = dlg.wait()
    # la variable Tk est rendue ici, dans le fil principal : sinon le ramasse-miettes peut la
    # détruire plus tard dans un fil de travail (« main thread is not in main loop »)
    dlg.entry = dlg.var = dlg.accept = None  # type: ignore[attr-defined]
    del var, accept
    return result if isinstance(result, str) else None
