"""Couleurs, polices et styles ttk de l'interface (thème sombre ou clair sv-ttk).

Usage pour une page :
    from wt_soundboard.ui import theme
    theme.colors["accent"]        # couleur du thème en cours (dictionnaire modifié sur place)
    theme.font("title")           # nom d'une police Tk prête à l'emploi
    theme.px(12)                  # 12 pixels « logiques » -> pixels réels (taille de l'interface)
"""

from __future__ import annotations

import logging
import sys
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

log = logging.getLogger(__name__)

DARK: dict[str, str] = {
    "bg": "#1c1c1c",  # fond des pages et des cartes (fond par défaut de tous les widgets ttk)
    "fg": "#fafafa",
    "muted": "#a8a8a8",  # texte secondaire
    "faint": "#6f6f6f",  # texte très discret, traits
    "border": "#343434",
    "sidebar": "#141414",
    "sidebar_hover": "#222222",
    "sidebar_active": "#2b2b2b",
    "band": "#232323",  # bandeau d'état
    "field": "#2a2a2a",  # fond d'un élément posé sur le fond (tuile, onglet survolé)
    "hover": "#303030",
    "accent": "#57c8ff",
    "accent_fg": "#000000",
    "ok": "#3fb950",
    "warn": "#e3b341",
    "error": "#f85149",
    "info": "#57c8ff",
    "pause": "#9aa0a6",
    "wave_bg": "#141414",
    "wave": "#57c8ff",
    "wave_dim": "#33505f",
    "handle": "#ffd166",
    "playhead": "#ffffff",
    "vu_bg": "#4a4a4a",
    "toast_bg": "#2d2d2d",
    "tooltip_bg": "#3a3a3a",
}

LIGHT: dict[str, str] = {
    "bg": "#fafafa",
    "fg": "#1c1c1c",
    "muted": "#5f5f5f",
    "faint": "#9a9a9a",
    "border": "#dcdcdc",
    "sidebar": "#ececec",
    "sidebar_hover": "#e0e0e0",
    "sidebar_active": "#d4d4d4",
    "band": "#f0f0f0",
    "field": "#efefef",
    "hover": "#e4e4e4",
    "accent": "#005fb8",
    "accent_fg": "#ffffff",
    "ok": "#1a7f37",
    "warn": "#9a6700",
    "error": "#cf222e",
    "info": "#005fb8",
    "pause": "#6e7781",
    "wave_bg": "#f0f0f0",
    "wave": "#005fb8",
    "wave_dim": "#a9c4dd",
    "handle": "#c2410c",
    "playhead": "#1c1c1c",
    "vu_bg": "#c4c4c4",
    "toast_bg": "#ffffff",
    "tooltip_bg": "#ffffff",
}

# palette en cours : même dictionnaire pendant toute la vie de l'appli (modifié sur place)
colors: dict[str, str] = dict(DARK)
name: str = "dark"  # "dark" | "light"
scale: float = 1.0  # taille de l'interface (écran haute résolution × réglage « ui_scale »)
family: str = "Segoe UI"

# polices : nom logique -> (nom de la police Tk, taille en pixels à l'échelle 1, graisse)
_FONTS: dict[str, tuple[str, int, str]] = {
    "body": ("WTBody", 14, "normal"),
    "bold": ("WTBold", 14, "bold"),
    "small": ("WTSmall", 12, "normal"),
    "smallbold": ("WTSmallBold", 12, "bold"),
    "nav": ("WTNav", 15, "normal"),
    "big": ("WTBig", 16, "bold"),
    "subtitle": ("WTSubtitle", 17, "bold"),
    "title": ("WTTitle", 26, "bold"),
    "huge": ("WTHuge", 46, "bold"),
    "mono": ("WTMono", 12, "normal"),
}
# polices du thème sv-ttk, ramenées à notre famille et à notre échelle
_SV_FONTS: dict[str, tuple[int, str]] = {
    "SunValleyCaptionFont": (12, "normal"),
    "SunValleyBodyFont": (14, "normal"),
    "SunValleyBodyStrongFont": (14, "bold"),
    "SunValleyBodyLargeFont": (18, "normal"),
    "SunValleySubtitleFont": (20, "bold"),
    "SunValleyTitleFont": (28, "bold"),
    "SunValleyTitleLargeFont": (40, "bold"),
    "SunValleyDisplayFont": (68, "bold"),
}
# polices de base de Tk : ce sont elles qu'utilisent les champs de saisie, listes déroulantes et
# champs à flèches de ttk (TkTextFont) ; sans ça leur texte ne suit pas la taille de l'interface
_TK_FONTS = ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont", "TkTooltipFont",
             "TkCaptionFont", "TkIconFont")
_FAMILIES = ("Segoe UI", "Inter", "Noto Sans", "DejaVu Sans", "Liberation Sans", "Arial")
_MONO = ("Cascadia Mono", "Consolas", "JetBrains Mono", "DejaVu Sans Mono", "Courier New")


def px(value: float) -> int:
    """Pixels « logiques » -> pixels réels, selon la taille de l'interface."""
    return int(round(value * scale))


def font(kind: str = "body") -> str:
    """Nom de la police Tk : body, bold, small, smallbold, nav, big, subtitle, title, huge, mono."""
    return _FONTS.get(kind, _FONTS["body"])[0]


def color(key: str) -> str:
    return colors.get(key, colors["fg"])


def enable_dpi_awareness() -> None:
    """Interface nette sur les écrans à 125 % / 150 % (Windows). À appeler AVANT de créer la fenêtre."""
    if not sys.platform.startswith("win"):
        return
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:  # vieux Windows, déjà réglé…
        log.debug("Réglage de la netteté impossible", exc_info=True)


def _pick(root: tk.Misc, wanted: tuple[str, ...], fallback: str) -> str:
    try:
        known = {f.lower(): f for f in tkfont.families(root)}
    except tk.TclError:
        return fallback
    for fam in wanted:
        if fam.lower() in known:
            return known[fam.lower()]
    return fallback


def _screen_factor(root: tk.Misc) -> float:
    """1.0 à 100 %, 1.25 à 125 %… d'après ce que dit l'écran."""
    try:
        factor = float(root.winfo_fpixels("1i")) / 96.0
    except (tk.TclError, ValueError):
        return 1.0
    return min(3.0, max(1.0, round(factor * 20) / 20))


MIN_WINDOW = (940, 640)  # taille la plus petite de la fenêtre principale, avant l'échelle


def _fitting_scale(root: tk.Misc) -> float:
    """La plus grande échelle où MIN_WINDOW (cadre compris) tient dans la zone de travail."""
    try:
        from wt_soundboard.ui import widgets

        left, top, right, bottom = widgets.work_area(root)
        frame_w, frame_h = widgets.frame_extra(root)
    except Exception:  # noqa: BLE001 - par prudence : pas de limite
        return 3.0
    width, height = MIN_WINDOW
    return max(0.5, min((right - left - frame_w) / width, (bottom - top - frame_h) / height))


def apply(root: tk.Tk, theme_name: str = "dark", ui_scale: float = 1.0) -> None:
    """Installe le thème, les polices et les styles nommés. Peut être rappelé (changement de thème)."""
    global name, scale, family
    import sv_ttk

    name = "light" if theme_name == "light" else "dark"
    try:
        ui_scale = float(ui_scale)
    except (TypeError, ValueError):
        ui_scale = 1.0
    ui_scale = min(3.0, max(0.5, ui_scale))
    base = _screen_factor(root)
    scale = base * min(1.0, ui_scale)
    if ui_scale > 1.0:
        # « Grande » ou « Très grande » : jamais plus grand que l'écran (la plus petite fenêtre
        # de l'appli, MIN_WINDOW, cadre compris, doit tenir dans la zone de travail). Sinon le
        # menu de gauche et les boutons du bas des fenêtres passent sous la barre des tâches.
        scale = max(scale, min(base * ui_scale, _fitting_scale(root)))
    previous = dict(colors) if getattr(root, "_wt_themed", False) else {}
    root._wt_themed = True  # noqa: SLF001
    colors.clear()
    colors.update(LIGHT if name == "light" else DARK)

    family = _pick(root, _FAMILIES, "TkDefaultFont")
    mono = _pick(root, _MONO, "TkFixedFont")
    # polices nommées créées par des commandes Tcl directes : un objet tkinter.font.Font
    # supprimerait la police dès qu'il n'est plus référencé
    existing = set(tkfont.names(root))
    for font_name, size, weight in _FONTS.values():
        fam = mono if font_name == "WTMono" else family
        root.tk.call("font", "configure" if font_name in existing else "create", font_name,
                     "-family", fam, "-size", -px(size), "-weight", weight)

    # (si Tcl rate la lecture d'un fichier du thème, il reste chargé à moitié et ne peut pas
    # être relu dans la même fenêtre : c'est l'appli qui repart d'une fenêtre neuve, voir App)
    sv_ttk.set_theme(name, root)
    existing = set(tkfont.names(root))
    for font_name, (size, weight) in _SV_FONTS.items():
        if font_name in existing:
            root.tk.call("font", "configure", font_name, "-family", family, "-size", -px(size),
                         "-weight", weight)
    for font_name in _TK_FONTS:
        if font_name in existing:
            options = ["-size", -px(14)]
            if family != "TkDefaultFont":
                options += ["-family", family]
            root.tk.call("font", "configure", font_name, *options)

    _palette(root, previous)
    _styles(ttk.Style(root))


# widgets Tk « classiques » (pas ttk) : leurs couleurs et leur police viennent de la base d'options
_CLASSIC = ("Label", "Button", "Text", "Listbox", "Entry", "Menu", "Message", "Checkbutton",
            "Radiobutton", "Canvas", "Spinbox", "Scale", "Menubutton", "Labelframe", "Frame",
            "Toplevel")
_SELECT_BG = "#2f60d8"


def _palette(root: tk.Tk, previous: dict[str, str]) -> None:
    """Couleurs de base du thème, pour ttk (style « . ») et pour les widgets Tk classiques.

    Le thème sv-ttk le fait d'habitude avec ``tk_setPalette`` à CHAQUE changement de style, ce qui
    écrase les couleurs des textes ttk (un « Muted.TLabel » redevient blanc). On le remplace.
    """
    c = colors
    try:  # on retire le réglage automatique de sv-ttk (posé sur la classe de la fenêtre)
        root.tk.call("bind", root.winfo_class(), "<<ThemeChanged>>", "")
    except tk.TclError:  # pragma: no cover
        pass
    style = ttk.Style(root)
    style.configure(".", background=c["bg"], foreground=c["fg"], troughcolor=c["bg"],
                    focuscolor=_SELECT_BG, selectbackground=_SELECT_BG, selectforeground="#ffffff",
                    insertwidth=1, insertcolor=c["fg"], fieldbackground=c["bg"],
                    font=font("body"), borderwidth=0, relief="flat")
    style.map(".", foreground=[("disabled", c["faint"])])
    root.configure(background=c["bg"])
    options = {
        "background": c["bg"], "foreground": c["fg"], "highlightBackground": c["bg"],
        "highlightColor": _SELECT_BG, "selectBackground": _SELECT_BG, "selectForeground": "#ffffff",
        "activeBackground": c["hover"], "activeForeground": c["fg"], "insertBackground": c["fg"],
        "disabledForeground": c["faint"], "troughColor": c["field"],
    }
    for option, value in options.items():
        root.option_add(f"*{option}", value, "widgetDefault")
    for cls in _CLASSIC:
        root.option_add(f"*{cls}.font", font("body"), "widgetDefault")
    root.option_add("*TCombobox*Listbox.font", font("body"))
    if previous and previous.get("bg") != c["bg"]:
        _recolor(root, str(root), previous)


_SWAPS = {"-background": "bg", "-foreground": "fg", "-highlightbackground": "bg",
          "-insertbackground": "fg"}


def _recolor(root: tk.Misc, path: str, previous: dict[str, str]) -> None:
    """Changement de thème : les widgets classiques qui avaient les couleurs de base prennent les
    nouvelles (ceux qui ont leurs propres couleurs se redessinent eux-mêmes sur <<ThemeChanged>>).

    On passe par les noms Tcl des widgets : la liste d'une liste déroulante déjà ouverte
    (fenêtre « .popdown ») n'est pas connue de tkinter, mais elle doit changer aussi.
    """
    call = root.tk.call
    try:
        if str(call("winfo", "class", path)) in _CLASSIC:
            for option, key in _SWAPS.items():
                try:
                    if str(call(path, "cget", option)).lower() == previous[key].lower():
                        call(path, "configure", option, colors[key])
                except tk.TclError:
                    pass
        children = root.tk.splitlist(call("winfo", "children", path))
    except tk.TclError:
        return
    for child in children:
        _recolor(root, str(child), previous)


def _styles(style: ttk.Style) -> None:
    c = colors
    body, bold, small = font("body"), font("bold"), font("small")

    style.configure("TButton", padding=(px(12), px(5), px(12), px(6)))
    style.configure("Accent.TButton", padding=(px(12), px(5), px(12), px(6)))
    style.configure("Toggle.TButton", padding=(px(12), px(5), px(12), px(6)))
    style.configure("Treeview", rowheight=px(28))

    # --- textes ---
    style.configure("Title.TLabel", font=font("title"))
    style.configure("Subtitle.TLabel", font=font("subtitle"))
    style.configure("Strong.TLabel", font=bold)
    style.configure("Muted.TLabel", foreground=c["muted"])
    style.configure("Small.TLabel", font=small, foreground=c["muted"])
    style.configure("Huge.TLabel", font=font("huge"))
    style.configure("Mono.TLabel", font=font("mono"))
    for kind in ("ok", "warn", "error", "accent"):
        style.configure(f"{kind.capitalize()}.TLabel", foreground=c[kind], font=bold)

    # --- boutons ---
    big_pad = (px(18), px(10), px(18), px(11))
    style.configure("Big.TButton", font=font("big"), padding=big_pad)
    style.configure("Big.Accent.TButton", font=font("big"), padding=big_pad)
    style.configure("Danger.TButton", foreground=c["error"])
    style.map("Danger.TButton", foreground=[("disabled", c["faint"]), ("pressed", c["error"])])
    style.configure("Small.TButton", font=small, padding=(px(8), px(2), px(8), px(3)))
    # bouton sans cadre (petites actions : ▶ ✏ 🗑, liens)
    style.layout("Flat.TButton", [("Button.padding", {"sticky": "nswe", "children": [
        ("Button.label", {"sticky": "nswe"})]})])
    style.configure("Flat.TButton", padding=(px(8), px(4)), background=c["bg"],
                    foreground=c["fg"], anchor="center")
    style.map("Flat.TButton",
              background=[("pressed", c["hover"]), ("active", c["field"])],
              foreground=[("disabled", c["faint"])])
    style.layout("Link.TButton", [("Button.padding", {"sticky": "nswe", "children": [
        ("Button.label", {"sticky": "nswe"})]})])
    style.configure("Link.TButton", padding=(0, px(2)), background=c["bg"],
                    foreground=c["accent"], anchor="w")
    style.map("Link.TButton", foreground=[("disabled", c["faint"]), ("active", c["fg"])],
              background=[("active", c["bg"])])

    # --- zones qui n'ont pas le fond des pages : barre latérale, bandeau, toasts ---
    for zone, bg in (("Side", c["sidebar"]), ("Band", c["band"]), ("Toast", c["toast_bg"])):
        style.configure(f"{zone}.TFrame", background=bg)
        style.configure(f"{zone}.TLabel", background=bg, foreground=c["fg"])
        style.configure(f"{zone}Muted.TLabel", background=bg, foreground=c["muted"], font=small)
        style.configure(f"{zone}Strong.TLabel", background=bg, foreground=c["fg"], font=bold)
        style.layout(f"{zone}.Flat.TButton", style.layout("Flat.TButton"))
        style.configure(f"{zone}.Flat.TButton", background=bg, foreground=c["accent"],
                        padding=(px(8), px(4)), anchor="center")
        style.map(f"{zone}.Flat.TButton",
                  background=[("pressed", c["hover"]), ("active", c["hover"])],
                  foreground=[("disabled", c["faint"])])
    style.configure("Side.Flat.TButton", font=small, padding=(px(2), px(4)), anchor="w")
    style.configure("SideTitle.TLabel", background=c["sidebar"], foreground=c["fg"],
                    font=font("subtitle"))
    style.configure("Line.TFrame", background=c["border"])
