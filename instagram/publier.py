#!/usr/bin/env python3
"""Publications Instagram automatiques de La Squisita.

Chaque jour, le programme regarde la date (heure de Paris) et prépare :
  - lundi          : un post avec la tournée de la semaine ;
  - mardi→vendredi : une story et un post « Ce soir à … » avec l'emplacement du jour ;
  - samedi         : un post qui présente une pizza (à tour de rôle, voir pizzas.json) ;
  - vacances       : chaque jour une story « Découverte du jour » (une pizza), sauf
                     le lundi où le programme de la semaine est publié.
Le lundi, le programme est publié en post et en story.
Rien n'est publié les jours de fermeture (liste FERMETURES de index.html), ni le
lundi si toute la semaine est fermée.

Toutes les informations (villages, adresses, alternance A/B, fermetures, carte)
sont lues dans index.html : il n'y a qu'un seul endroit à tenir à jour.

Utilisation :
  python3 instagram/publier.py preparer [--date AAAA-MM-JJ] [--sortie dossier]
      crée l'image et le fichier plan.json (ce qui doit être publié) ;
  python3 instagram/publier.py publier --plan dossier/plan.json --url-images URL
      publie sur Instagram (variables IG_USER_ID et IG_ACCESS_TOKEN).
"""

import argparse
import datetime as dt
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

RACINE = Path(__file__).resolve().parent.parent
POLICES = Path(__file__).resolve().parent / "fonts"
PARIS = ZoneInfo("Europe/Paris")

NOIR = (10, 10, 10)
NOIR_DOUX = (26, 26, 26)
OR = (212, 175, 55)
OR_CLAIR = (240, 208, 128)
ROUGE = (196, 30, 58)
VERT = (0, 146, 70)
BLANC = (255, 255, 255)
GRIS = (190, 190, 190)

TELEPHONE = "06 26 14 59 49"
SITE = "lasquisita.fr"
HORAIRES = "17h30 – 20h30"
HEURE_MATIN, HEURE_APRES_MIDI = 9, 16  # heures (Paris) des deux moments de publication
JOURS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août",
        "septembre", "octobre", "novembre", "décembre"]
HASHTAGS = "#lasquisita #pizza #pizzaartisanale #foodtruck #eureetloir #chartres #faitmaison"


# ───────────────────────── Lecture du site ─────────────────────────

def nettoyer(fragment):
    t = re.sub(r"<br\s*/?>", "\n", fragment)
    t = re.sub(r"<[^>]+>", "", t)
    return re.sub(r"[ \t]+", " ", html.unescape(t)).strip()


def lire_site():
    s = (RACINE / "index.html").read_text(encoding="utf-8")

    m = re.search(r"const LUNDI_REF_A = \[(\d+),\s*(\d+),\s*(\d+)\]", s)
    if not m:
        sys.exit("LUNDI_REF_A introuvable dans index.html")
    ref_a = dt.date(int(m[1]), int(m[2]) + 1, int(m[3]))  # mois comptés de 0 en JavaScript

    bloc = re.search(r"const FERMETURES = \[(.*?)\];", s, re.S)
    fermetures = []
    for ligne in (bloc[1] if bloc else "").splitlines():
        ligne = ligne.split("//")[0]
        du = re.search(r"du:\s*'(\d{4}-\d{2}-\d{2})'", ligne)
        if not du:
            continue
        au = re.search(r"au:\s*'(\d{4}-\d{2}-\d{2})'", ligne)
        motif = re.search(r"motif:\s*'((?:[^'\\]|\\.)*)'", ligne)
        fermetures.append({
            "du": dt.date.fromisoformat(du[1]),
            "au": dt.date.fromisoformat(au[1] if au else du[1]),
            "motif": motif[1].replace("\\'", "'") if motif else "",
        })

    tournee = {}
    for semaine in "AB":
        g = re.search(r'<div class="schedule-grid[^"]*" id="week-%s">(.*?)\n  </div>' % semaine, s, re.S)
        cartes = re.findall(
            r'<div class="schedule-day">(.*?)</div>\s*<div class="schedule-place">(.*?)</div>\s*'
            r'<div class="schedule-info">(.*?)</div>', g[1], re.S)
        for jour, lieu, info in cartes:
            n = JOURS.index(nettoyer(jour).lower()) + 1  # 1 = lundi
            adresse = nettoyer(info).split("\n")[0].strip()
            tournee[(semaine, n)] = {"lieu": nettoyer(lieu), "adresse": adresse}

    carte = {}
    for m in re.finditer(
            r'<div class="item-name">(.*?)</div><div class="item-ingredients">(.*?)</div>(.*?)'
            r'<div class="item-price">(.*?)</div>', s):
        nom = nettoyer(m[1])
        carte.setdefault(nom, {
            "ingredients": nettoyer(m[2]),
            "special": nettoyer(m[3]),
            "prix": nettoyer(m[4]),
        })
    for m in re.finditer(
            r'<div class="dessert-name">(.*?)</div>\s*<div class="dessert-desc">(.*?)</div>\s*'
            r'<div class="dessert-price">(.*?)</div>', s, re.S):
        carte.setdefault(nettoyer(m[1]), {
            "ingredients": nettoyer(m[2]).replace("\n", " "), "special": "", "prix": nettoyer(m[3])})

    return {"ref_a": ref_a, "fermetures": fermetures, "tournee": tournee, "carte": carte}


def type_semaine(jour, ref_a):
    lundi = jour - dt.timedelta(days=jour.weekday())
    n = (lundi - ref_a).days // 7
    return "A" if n % 2 == 0 else "B"


def fermeture(jour, site):
    return next((f for f in site["fermetures"] if f["du"] <= jour <= f["au"]), None)


def passage(jour, site):
    """Emplacement du jour (mardi→vendredi), ou None si pas de service."""
    if jour.weekday() not in (1, 2, 3, 4) or fermeture(jour, site):
        return None
    return site["tournee"].get((type_semaine(jour, site["ref_a"]), jour.weekday() + 1))


def prochain_passage(apres, site):
    for i in range(1, 70):
        j = apres + dt.timedelta(days=i)
        p = passage(j, site)
        if p:
            return j, p
    return None


def date_fr(j, jour_semaine=True):
    d = f"{j.day if j.day > 1 else '1er'} {MOIS[j.month - 1]}"
    return f"{JOURS[j.weekday()]} {d}" if jour_semaine else d


# ───────────────────────── Dessin ─────────────────────────

def police(nom, taille, graisse=None):
    f = ImageFont.truetype(str(POLICES / nom), taille)
    if graisse:
        try:
            f.set_variation_by_axes([graisse])
        except Exception:
            pass
    return f


def playfair(t, g=700): return police("PlayfairDisplay.ttf", t, g)
def playfair_i(t, g=700): return police("PlayfairDisplay-Italic.ttf", t, g)
def montserrat(t, g=500): return police("Montserrat.ttf", t, g)
def cormorant_i(t, g=500): return police("CormorantGaramond-Italic.ttf", t, g)


def espace(texte, ecart):
    """Lettres espacées, comme les petits titres dorés du site."""
    return ("\u200a" * ecart).join(texte) if ecart else texte


def centrer(d, y, texte, f, couleur, largeur, ombre=False):
    l = d.textlength(texte, font=f)
    x = (largeur - l) / 2
    if ombre:
        d.text((x + 3, y + 3), texte, font=f, fill=(0, 0, 0))
    d.text((x, y), texte, font=f, fill=couleur)
    b = d.textbbox((x, y), texte, font=f)
    return b[3]


def ajuster(d, texte, nom_police, taille_max, largeur_max, graisse=700):
    t = taille_max
    while t > 30:
        f = police(nom_police, t, graisse)
        if d.textlength(texte, font=f) <= largeur_max:
            return f
        t -= 4
    return police(nom_police, 30, graisse)


def couper(d, texte, f, largeur_max):
    mots, lignes, cur = texte.split(), [], ""
    for m in mots:
        essai = (cur + " " + m).strip()
        if d.textlength(essai, font=f) <= largeur_max:
            cur = essai
        else:
            lignes.append(cur)
            cur = m
    if cur:
        lignes.append(cur)
    return lignes


def photo_recadree(chemin, w, h, cadrage=0.5):
    im = ImageOps.exif_transpose(Image.open(RACINE / chemin)).convert("RGB")
    return ImageOps.fit(im, (w, h), Image.LANCZOS, centering=(0.5, cadrage))


def degrade(w, h, haut, bas):
    """Voile noir vertical : opacité haut → bas (0-255)."""
    g = Image.new("L", (1, h))
    for y in range(h):
        g.putpixel((0, y), int(haut + (bas - haut) * (y / (h - 1))))
    return g.resize((w, h))


def drapeau(d, x, y, w, h=8):
    t = w / 3
    d.rectangle([x, y, x + t, y + h], fill=VERT)
    d.rectangle([x + t, y, x + 2 * t, y + h], fill=BLANC)
    d.rectangle([x + 2 * t, y, x + w, y + h], fill=ROUGE)


def logo(im, cx, cy, diametre):
    lg = Image.open(RACINE / "img/logo.png").convert("RGB")
    lg = ImageOps.fit(lg, (diametre, diametre), Image.LANCZOS)
    masque = Image.new("L", (diametre, diametre), 0)
    ImageDraw.Draw(masque).ellipse([0, 0, diametre - 1, diametre - 1], fill=255)
    im.paste(lg, (cx - diametre // 2, cy - diametre // 2), masque)
    ImageDraw.Draw(im).ellipse([cx - diametre // 2 - 3, cy - diametre // 2 - 3,
                                cx + diametre // 2 + 3, cy + diametre // 2 + 3], outline=OR, width=3)


def petit_titre(d, y, texte, largeur, couleur=OR, taille=30):
    f = montserrat(taille, 600)
    t = espace(texte.upper(), 2)
    l = d.textlength(t, font=f)
    x = (largeur - l) / 2
    d.line([x - 90, y + taille * 0.6, x - 30, y + taille * 0.6], fill=couleur, width=2)
    d.line([x + l + 30, y + taille * 0.6, x + l + 90, y + taille * 0.6], fill=couleur, width=2)
    d.text((x, y), t, font=f, fill=couleur)
    return y + taille * 1.3


def story_du_jour(jour, p, photo):
    W, H = 1080, 1920
    im = photo_recadree(photo, W, H).filter(ImageFilter.GaussianBlur(1.2))
    voile = Image.new("RGB", (W, H), NOIR)
    im = Image.composite(voile, im, degrade(W, H, 120, 235))
    d = ImageDraw.Draw(im)

    logo(im, W // 2, 300, 210)
    centrer(d, 450, "La Squisita", playfair_i(64), OR, W)
    y = petit_titre(d, 760, "Ce soir", W, OR_CLAIR, 40)
    f = ajuster(d, p["lieu"], "PlayfairDisplay.ttf", 128, W - 120)
    y = centrer(d, y + 40, p["lieu"], f, BLANC, W, ombre=True)
    y = centrer(d, y + 40, p["adresse"], montserrat(42, 500), GRIS, W)
    y = centrer(d, y + 70, HORAIRES, playfair(96), OR, W)
    centrer(d, y + 30, date_fr(jour).capitalize(), cormorant_i(54), BLANC, W)
    drapeau(d, W // 2 - 180, 1500, 360, 10)
    centrer(d, 1580, "Commandez au", montserrat(36, 400), GRIS, W)
    centrer(d, 1630, TELEPHONE, playfair(76), BLANC, W)
    centrer(d, 1750, SITE, montserrat(34, 600), OR, W)
    return im


def post_semaine(lundi, site):
    W, H = 1080, 1350
    im = Image.new("RGB", (W, H), NOIR)
    d = ImageDraw.Draw(im)
    d.rectangle([40, 40, W - 40, H - 40], outline=(90, 76, 30), width=2)
    logo(im, W // 2, 150, 130)
    y = petit_titre(d, 250, "Où nous trouver", W)
    y = centrer(d, y + 10, "Cette semaine", playfair(84), BLANC, W)
    vendredi = lundi + dt.timedelta(days=4)
    y = centrer(d, y + 15, f"du {date_fr(lundi + dt.timedelta(days=1), False)} au {date_fr(vendredi, False)}",
                cormorant_i(50), OR, W) + 45

    for i in range(1, 5):
        j = lundi + dt.timedelta(days=i)
        lieu = site["tournee"][(type_semaine(j, site["ref_a"]), i + 1)]
        f = fermeture(j, site)
        x0, x1, h = 100, W - 100, 168
        d.rectangle([x0, y, x1, y + h - 18], fill=(30, 30, 30))
        d.rectangle([x0, y, x0 + 8, y + h - 18], fill=ROUGE if f else VERT)
        d.text((x0 + 40, y + 22), JOURS[j.weekday()].upper(), font=montserrat(26, 600), fill=VERT if not f else ROUGE)
        d.text((x0 + 40, y + 56), date_fr(j, False), font=montserrat(24, 400), fill=GRIS)
        nom_f = ajuster(d, lieu["lieu"], "PlayfairDisplay.ttf", 46, x1 - 40 - (x0 + 250))
        couleur = (120, 120, 120) if f else BLANC
        d.text((x0 + 250, y + 22), lieu["lieu"], font=nom_f, fill=couleur)
        d.text((x0 + 250, y + 86), lieu["adresse"], font=montserrat(24, 400), fill=GRIS)
        etat = ("Fermé" + (f" · {f['motif']}" if f["motif"] else "")) if f else HORAIRES
        d.text((x0 + 40, y + 96), etat, font=montserrat(24, 600), fill=ROUGE if f else OR)
        y += h

    drapeau(d, W // 2 - 150, H - 175, 300, 8)
    centrer(d, H - 140, f"Commandes : {TELEPHONE}", montserrat(34, 600), BLANC, W)
    centrer(d, H - 92, SITE, montserrat(28, 500), OR, W)
    return im


def visuel_italie(w, h):
    """Visuel sans photo : bandes vert-blanc-rouge assombries, logo au centre."""
    im = Image.new("RGB", (w, h), NOIR)
    d = ImageDraw.Draw(im)
    for i, c in enumerate((VERT, (235, 230, 220), ROUGE)):
        d.rectangle([i * w // 3, 0, (i + 1) * w // 3, h], fill=c)
    im = Image.composite(Image.new("RGB", (w, h), NOIR), im, degrade(w, h, 150, 205))
    d = ImageDraw.Draw(im)
    d.ellipse([w // 2 - 230, h // 2 - 250, w // 2 + 230, h // 2 + 210], fill=NOIR)
    logo(im, w // 2, h // 2 - 20, 380)
    return im


def post_pizza(nom, infos, photo, cadrage=0.5, etiquette="LA PIZZA DE LA SEMAINE"):
    W, H = 1080, 1350
    im = Image.new("RGB", (W, H), NOIR)
    ing = infos["ingredients"].replace("(", "").replace(")", "")
    fi = cormorant_i(44)
    lignes = couper(ImageDraw.Draw(im), ing, fi, W - 180)[:5]
    # la photo raccourcit quand la liste d'ingrédients est longue
    hp = 760 - max(0, len(lignes) - 2) * 62 - (40 if infos.get("special") else 0)
    im.paste(photo_recadree(photo, W, hp, cadrage) if photo else visuel_italie(W, hp), (0, 0))
    bas = Image.new("RGB", (W, 160), NOIR)
    im.paste(bas, (0, hp - 160), degrade(W, 160, 0, 255))
    d = ImageDraw.Draw(im)
    drapeau(d, 0, hp, W, 8)
    # étiquette
    f = montserrat(26, 700)
    t = espace(etiquette, 2)
    lt = d.textlength(t, font=f)
    d.rectangle([60, 60, 60 + lt + 50, 118], fill=ROUGE)
    d.text((85, 73), t, font=f, fill=BLANC)

    y = centrer(d, hp + 50, nom, ajuster(d, nom, "PlayfairDisplay-Italic.ttf", 110, W - 140), OR, W)
    for ligne in lignes:
        y = centrer(d, y + 14, ligne, fi, BLANC, W)
    y = centrer(d, y + 34, infos["prix"], playfair(64), BLANC, W)
    if infos.get("special"):
        centrer(d, y + 16, infos["special"], montserrat(28, 600), OR_CLAIR, W)
    centrer(d, H - 110, f"{TELEPHONE}  ·  {SITE}", montserrat(30, 600), GRIS, W)
    return im


def story_decouverte(jour, nom, infos, photo, cadrage, site):
    W, H = 1080, 1920
    im = Image.new("RGB", (W, H), NOIR)
    d = ImageDraw.Draw(im)
    ing = infos["ingredients"].replace("(", "").replace(")", "")
    fi = cormorant_i(50)
    lignes = couper(d, ing, fi, W - 160)[:5]
    hp = 1060 - max(0, len(lignes) - 2) * 66
    im.paste(photo_recadree(photo, W, hp, cadrage) if photo else visuel_italie(W, hp), (0, 0))
    im.paste(Image.new("RGB", (W, 200), NOIR), (0, hp - 200), degrade(W, 200, 0, 255))
    d = ImageDraw.Draw(im)
    drapeau(d, 0, hp, W, 10)
    f = montserrat(34, 700)
    t = espace("DÉCOUVERTE DU JOUR", 2)
    lt = d.textlength(t, font=f)
    d.rectangle([(W - lt) / 2 - 34, 150, (W + lt) / 2 + 34, 226], fill=ROUGE)
    d.text(((W - lt) / 2, 167), t, font=f, fill=BLANC)

    y = centrer(d, hp + 50, nom, ajuster(d, nom, "PlayfairDisplay-Italic.ttf", 130, W - 120), OR, W)
    for ligne in lignes:
        y = centrer(d, y + 16, ligne, fi, BLANC, W)
    y = centrer(d, y + 36, infos["prix"], playfair(76), BLANC, W)
    if infos.get("special"):
        y = centrer(d, y + 16, infos["special"], montserrat(32, 600), OR_CLAIR, W)
    suite = prochain_passage(jour, site)
    if suite and fermeture(jour, site):
        centrer(d, H - 230, "Le camion est en vacances", montserrat(34, 500), GRIS, W)
        centrer(d, H - 180, f"Retour {date_fr(suite[0])} à {suite[1]['lieu']}", montserrat(34, 600), OR, W)
    centrer(d, H - 110, f"{TELEPHONE}  ·  {SITE}", montserrat(32, 600), GRIS, W)
    return im


def post_ce_soir(jour, p, photo):
    W, H = 1080, 1350
    im = photo_recadree(photo, W, H).filter(ImageFilter.GaussianBlur(1.2))
    im = Image.composite(Image.new("RGB", (W, H), NOIR), im, degrade(W, H, 120, 235))
    d = ImageDraw.Draw(im)
    logo(im, W // 2, 190, 170)
    y = petit_titre(d, 340, "Ce soir", W, OR_CLAIR, 40)
    f = ajuster(d, p["lieu"], "PlayfairDisplay.ttf", 120, W - 120)
    y = centrer(d, y + 30, p["lieu"], f, BLANC, W, ombre=True)
    y = centrer(d, y + 30, p["adresse"], montserrat(40, 500), GRIS, W)
    y = centrer(d, y + 50, HORAIRES, playfair(90), OR, W)
    centrer(d, y + 25, date_fr(jour).capitalize(), cormorant_i(52), BLANC, W)
    drapeau(d, W // 2 - 150, H - 220, 300, 8)
    centrer(d, H - 180, f"Commandez au {TELEPHONE}", montserrat(38, 600), BLANC, W)
    centrer(d, H - 120, SITE, montserrat(32, 600), OR, W)
    return im


CATEGORIES = [("tomate", "Base tomate", "Nos pizzas"), ("creme", "Base crème", "Nos pizzas"),
              ("speciales", "Les spéciales", "Nos pizzas"), ("desserts", "Les desserts", "Pour finir")]


def lire_menu():
    """Carte du site par catégorie : [(nom, ingrédients, prix, mention)]."""
    s = (RACINE / "index.html").read_text(encoding="utf-8")
    menu = {}
    for cle, _, _ in CATEGORIES:
        if cle == "desserts":
            bloc = s[s.index('id="desserts-tab"'):]
            bloc = bloc[:bloc.index("</section>")] if "</section>" in bloc else bloc
            items = [(nettoyer(n), nettoyer(i).replace("\n", " "), nettoyer(p), "") for n, i, p in re.findall(
                r'<div class="dessert-name">(.*?)</div>\s*<div class="dessert-desc">(.*?)</div>\s*'
                r'<div class="dessert-price">(.*?)</div>', bloc, re.S)]
        else:
            debut = s.index(f'id="tab-{cle}"')
            bloc = s[debut:s.index('<div class="menu-grid', debut + 10)]
            items = []
            for m in re.finditer(r'<div class="item-name">(.*?)</div>\s*<div class="item-ingredients">(.*?)</div>(.*?)'
                                 r'<div class="item-price">(.*?)</div>', bloc, re.S):
                sp = re.search(r'<div class="item-special">(.*?)</div>', m[3], re.S)
                items.append((nettoyer(m[1]), nettoyer(m[2]).replace("(", "").replace(")", ""), nettoyer(m[4]),
                              nettoyer(sp[1]).replace("⭐", "").strip() if sp else ""))
        menu[cle] = items
    return menu


def visuel_menu(cle, W, H):
    titre, surtitre = next((t, st) for c, t, st in CATEGORIES if c == cle)
    items = lire_menu()[cle]
    im = Image.new("RGB", (W, H), NOIR)
    d = ImageDraw.Draw(im)
    d.rectangle([30, 30, W - 30, H - 30], outline=(90, 76, 30), width=2)
    haut = 110 if H > 1500 else 60
    logo(im, W // 2, haut + 55, 110)
    y = petit_titre(d, haut + 130, surtitre, W, OR_CLAIR, 28)
    y = centrer(d, y + 5, titre, playfair_i(86 if H > 1500 else 76), OR, W)
    drapeau(d, W // 2 - 120, y + 28, 240, 6)
    y += 60
    bas = H - (150 if H > 1500 else 105)
    photo = {"speciales": "img/pizza8.jpg", "desserts": "img/pizza5.jpg"}.get(cle)
    if photo and len(items) <= 4:  # peu de lignes : une photo pour remplir
        hp = int((bas - y) * (0.42 if len(items) <= 2 else 0.34))
        im.paste(photo_recadree(photo, W - 120, hp), (60, int(y)))
        y += hp + 40
    deux = len(items) > 7
    cols = 2 if deux else 1
    par_col = -(-len(items) // cols)
    larg = (W - 120 - (40 if deux else 0)) // cols
    hauteur = (bas - y) / par_col
    if hauteur > 230:  # peu de pizzas : on resserre et on centre le bloc
        y += (hauteur - 230) * par_col / 2
        hauteur = 230
    # tailles selon la place disponible
    tn = max(24, min(44, int(hauteur * (0.34 if deux else 0.30))))
    ti = max(17, min(32, int(tn * 0.68)))
    fn, fi, fp, fs = playfair(tn), cormorant_i(ti), montserrat(int(tn * 0.72), 700), montserrat(int(ti * 0.85), 600)
    for k, (nom, ing, prix, mention) in enumerate(items):
        c, r = divmod(k, par_col)
        x = 60 + c * (larg + 40)
        yy = y + r * hauteur
        d.text((x, yy), nom, font=fn, fill=BLANC)
        lp = d.textlength(prix, font=fp)
        d.text((x + larg - lp, yy + tn * 0.18), prix, font=fp, fill=OR)
        ln = d.textlength(nom, font=fn)
        if x + ln + 16 < x + larg - lp - 16:  # pointillés entre le nom et le prix
            d.line([x + ln + 12, yy + tn * 0.82, x + larg - lp - 12, yy + tn * 0.82], fill=(90, 76, 30), width=1)
        ly = yy + tn * 1.22
        lignes = couper(d, ing, fi, larg)
        place = int((hauteur - tn * 1.25 - (fs.size * 1.3 if mention else 0)) // (ti * 1.15))
        for l in lignes[:max(1, place)]:
            d.text((x, ly), l, font=fi, fill=GRIS)
            ly += ti * 1.15
        if mention:
            d.text((x, ly + 2), mention, font=fs, fill=OR_CLAIR)
    drapeau(d, W // 2 - 120, H - (125 if H > 1500 else 92), 240, 6)
    centrer(d, H - (100 if H > 1500 else 76), f"Commandes : {TELEPHONE}  ·  {SITE}", montserrat(28, 600), BLANC, W)
    return im


def menu_du_jour(jour, site):
    """Pendant des vacances : la carte en 4 épisodes (tomate, crème, spéciales, desserts)."""
    f = fermeture(jour, site)
    if not f or "vacances" not in f["motif"].lower():
        return None
    n = (jour - f["du"]).days
    jours = (3, 5, 7, 8)  # 4e, 6e, 8e et 9e jours (desserts la veille du réveillon pour les vacances de Noël)
    return CATEGORIES[jours.index(n)][0] if n in jours else None


def story_depuis_post(post):
    """Story 1080×1920 : le post au centre, sur un fond flou du même visuel."""
    W, H = 1080, 1920
    fond = ImageOps.fit(post.convert("RGB"), (W, H), Image.LANCZOS).filter(ImageFilter.GaussianBlur(40))
    fond = Image.composite(Image.new("RGB", (W, H), NOIR), fond, Image.new("L", (W, H), 150))
    fond.paste(post, (0, (H - post.height) // 2))
    return fond


def story_semaine(lundi, site):
    W, H = 1080, 1920
    im = Image.new("RGB", (W, H), NOIR)
    im.paste(post_semaine(lundi, site), (0, (H - 1350) // 2))
    d = ImageDraw.Draw(im)
    centrer(d, 150, "La tournée de la semaine", cormorant_i(60), OR_CLAIR, W)
    centrer(d, H - 200, "On vous attend de 17h30 à 20h30 !", montserrat(36, 600), BLANC, W)
    return im


def decouverte(jour, site, eviter=None):
    """Pizza « découverte du jour » : une par jour, celles avec photo d'abord."""
    liste = json.loads((Path(__file__).parent / "pizzas.json").read_text(encoding="utf-8"))["pizzas"]
    liste = [e for e in liste if e.get("photo")] + [e for e in liste if not e.get("photo")]
    deja = {e["nom"] for e in json.loads((Path(__file__).parent / "pizzas.json").read_text(encoding="utf-8"))["pizzas"][:2]}
    liste = [e for e in liste if e["nom"] not in deja] + [e for e in liste if e["nom"] in deja]  # posts des 26/12 et 2/1
    n = (jour - dt.date(2026, 12, 22)).days
    choix = liste[n % len(liste)]
    if eviter and choix["nom"] == eviter and jour.weekday() == 5:  # pas la même que le post du samedi
        choix = liste[(n + len(liste) // 2) % len(liste)]
    return choix


def pizza_du_samedi(jour):
    liste = json.loads((Path(__file__).parent / "pizzas.json").read_text(encoding="utf-8"))["pizzas"]
    samedi = jour + dt.timedelta(days=(5 - jour.weekday()) % 7)
    return liste[((samedi - dt.date(2026, 12, 26)).days // 7) % len(liste)]


def confettis(im, graine, n=140, zone=None):
    """Petites paillettes dorées (toujours les mêmes pour une même date)."""
    import random
    r = random.Random(graine)
    d = ImageDraw.Draw(im)
    w, h = im.size
    x0, y0, x1, y1 = zone or (0, 0, w, h)
    for _ in range(n):
        x, y, t = r.randint(x0, x1), r.randint(y0, y1), r.choice((2, 3, 3, 4, 5, 7))
        if 70 < x < w - 70 and y > 370 and r.random() < 0.97:  # laisse les textes lisibles
            continue
        c = r.choice((OR, OR_CLAIR, OR, (150, 125, 45), BLANC))
        if t >= 6:  # petite étoile
            d.line([x - t, y, x + t, y], fill=c, width=2)
            d.line([x, y - t, x, y + t], fill=c, width=2)
        else:
            d.ellipse([x - t / 2, y - t / 2, x + t / 2, y + t / 2], fill=c)


def phrase_reprise(jour, site):
    suite = prochain_passage(jour, site)
    if not suite:
        return None
    return f"Reprise {date_fr(suite[0])} à {suite[1]['lieu']}", suite


def post_fete(jour, site, surtitre, titre, lignes, photo=None):
    W, H = 1080, 1350
    if photo:
        im = photo_recadree(photo, W, H)
        im = Image.composite(Image.new("RGB", (W, H), NOIR), im, degrade(W, H, 150, 235))
    else:
        im = Image.new("RGB", (W, H), NOIR)
        confettis(im, jour.toordinal(), n=420)
    d = ImageDraw.Draw(im)
    d.rectangle([40, 40, W - 40, H - 40], outline=(120, 100, 40), width=2)
    logo(im, W // 2, 230, 220)
    y = petit_titre(d, 400, surtitre, W, OR_CLAIR, 34)
    f = ajuster(d, titre, "PlayfairDisplay-Italic.ttf", 150, W - 160)
    y = centrer(d, y + 20, titre, f, OR, W, ombre=True)
    drapeau(d, W // 2 - 150, y + 45, 300, 8)
    y += 90
    for texte, style in lignes:
        y += 22
        if style == "fort":
            y = centrer(d, y + 18, texte, playfair(50), BLANC, W, ombre=True)
        elif style == "or":
            y = centrer(d, y + 18, texte, montserrat(36, 600), OR, W)
        else:
            for l in couper(d, texte, cormorant_i(50), W - 200):
                y = centrer(d, y + 12, l, cormorant_i(50), BLANC, W)
    centrer(d, H - 110, f"{TELEPHONE}  ·  {SITE}", montserrat(30, 600), GRIS, W)
    return im


def evenement(jour, site):
    """Posts ponctuels : début des vacances, Noël, réveillon, nouvel an. Renvoie (nom, image, légende) ou None."""
    f = fermeture(jour, site)
    rep = phrase_reprise(jour, site)
    reprise = rep[0] if rep else None
    if f and "vacances" in f["motif"].lower() and f["du"] == jour:
        lignes = [(f"du {date_fr(f['du'], False)} au {date_fr(f['au'], False)} inclus", "or"),
                  ("Le camion fait une petite pause pour se reposer et préparer la suite.", "texte")]
        if reprise:
            lignes += [(f"Reprise le {date_fr(rep[1][0])}", "fort"), (rep[1][1]["lieu"] + " · " + HORAIRES, "or")]
        leg = (f"🎄 La Squisita part en vacances !\n\nLe camion sera fermé du {date_fr(f['du'], False)} au "
               f"{date_fr(f['au'], False)} inclus.\n"
               + (f"On se retrouve {date_fr(rep[1][0])} à {rep[1][1]['lieu']}, de 17h30 à 20h30.\n" if rep else "")
               + "\nMerci pour votre fidélité et passez de très belles fêtes ! 🍕\n\n" + HASHTAGS)
        return "vacances", post_fete(jour, site, "Fermeture", "En vacances", lignes, "img/camion.jpg"), leg
    if (jour.month, jour.day) == (12, 24):
        lignes = [("Toute l'équipe de La Squisita vous souhaite un joyeux Noël, entouré de ceux que vous aimez.", "texte")]
        if reprise and f:
            lignes.append((reprise, "or"))
        leg = ("🎄 Joyeux Noël !\n\nToute l'équipe de La Squisita vous souhaite de très belles fêtes, "
               "et vous remercie pour votre fidélité tout au long de l'année. ❤️\n\n" + HASHTAGS)
        return "noel", post_fete(jour, site, "24 décembre", "Joyeux Noël", lignes), leg
    if (jour.month, jour.day) == (12, 31):
        lignes = [(f"Merci pour cette belle année {jour.year} à vos côtés, dans tous nos villages !", "texte"),
                  ("Bon réveillon à tous", "fort")]
        leg = (f"🥂 Dernier jour de {jour.year} !\n\nMerci à vous tous pour cette belle année : vos visites, "
               "vos commandes et vos sourires à chaque soirée. Passez un excellent réveillon !\n\n" + HASHTAGS)
        return "reveillon", post_fete(jour, site, "Saint-Sylvestre", "Bon réveillon", lignes), leg
    if (jour.month, jour.day) == (1, 1):
        lignes = [("Santé, bonheur et de bonnes pizzas pour cette nouvelle année !", "texte")]
        if reprise:
            lignes.append((reprise, "or"))
        leg = (f"🎉 Bonne année {jour.year} !\n\nToute l'équipe de La Squisita vous souhaite une très belle année, "
               "pleine de bonheur… et de bonnes pizzas."
               + (f"\n\nOn se retrouve {date_fr(rep[1][0])} à {rep[1][1]['lieu']}, dès 17h30 ! 🍕" if rep else "")
               + "\n\n" + HASHTAGS)
        return "nouvel-an", post_fete(jour, site, "1er janvier", f"Bonne année {jour.year}", lignes), leg
    return None


# ───────────────────────── Plan du jour ─────────────────────────

PHOTOS_STORY = ["img/pizza8.jpg", "img/pizza3.jpg", "img/pizza7.jpg", "img/pizza6.jpg", "img/pizza9.jpg",
                "img/pizza2.jpg", "img/pizza4.jpg", "img/pizza8.jpeg", "img/pizza7.jpeg", "img/pizza1.jpg",
                "img/burger.jpg", "img/sadali.jpg"]


def preparer(jour, sortie):
    site = lire_site()
    sortie.mkdir(parents=True, exist_ok=True)
    plan = {"date": jour.isoformat(), "publications": []}
    wd = jour.weekday()

    if wd in (1, 2, 3, 4):
        p = passage(jour, site)
        if p:
            photo = PHOTOS_STORY[jour.toordinal() % len(PHOTOS_STORY)]
            fichier = f"{jour.isoformat()}-story.jpg"
            story_du_jour(jour, p, photo).save(sortie / fichier, quality=90)
            fp = f"{jour.isoformat()}-ce-soir-post.jpg"
            post_ce_soir(jour, p, photo).save(sortie / fp, quality=92)
            legende = (f"📍 Ce soir, on est à {p['lieu']} !\n{p['adresse']} · de {HORAIRES.replace(' – ', ' à ')}\n\n"
                       f"Commandez au {TELEPHONE} pour éviter l'attente 🍕\n\n{HASHTAGS}")
            plan["publications"].append({"type": "IMAGE", "fichier": fp, "legende": legende, "story": False})
            plan["publications"].append({"type": "STORIES", "fichier": fichier, "legende": ""})
        else:
            plan["raison"] = "jour de fermeture"

    elif wd == 0:
        jours = [jour + dt.timedelta(days=i) for i in range(1, 5)]
        ouverts = [j for j in jours if passage(j, site)]
        if ouverts:
            fichier = f"{jour.isoformat()}-semaine.jpg"
            post_semaine(jour, site).save(sortie / fichier, quality=92)
            lignes = []
            for j in jours:
                lieu = site["tournee"][(type_semaine(j, site["ref_a"]), j.weekday() + 1)]
                lignes.append(f"• {JOURS[j.weekday()].capitalize()} {date_fr(j, False)} : "
                              + (f"{lieu['lieu']} ({lieu['adresse']})" if passage(j, site) else "fermé"))
            legende = ("🍕 Où trouver le camion cette semaine ?\n\n" + "\n".join(lignes)
                       + f"\n\nService de {HORAIRES.replace(' – ', ' à ')}. Commandez au {TELEPHONE} pour éviter l'attente !"
                       + f"\n\n{HASHTAGS}")
            plan["publications"].append({"type": "IMAGE", "fichier": fichier, "legende": legende})
            fichier = f"{jour.isoformat()}-semaine-story.jpg"
            story_semaine(jour, site).save(sortie / fichier, quality=90)
            plan["publications"].append({"type": "STORIES", "fichier": fichier, "legende": ""})
        else:
            plan["raison"] = "semaine entièrement fermée"

    elif wd == 5:
        liste = json.loads((Path(__file__).parent / "pizzas.json").read_text(encoding="utf-8"))["pizzas"]
        choix = pizza_du_samedi(jour)  # une pizza par semaine, dans l'ordre de la liste
        infos = site["carte"].get(choix["nom"])
        if not infos:
            sys.exit(f"« {choix['nom']} » (pizzas.json) n'est pas sur la carte du site")
        fichier = f"{jour.isoformat()}-pizza.jpg"
        post_pizza(choix["nom"], infos, choix.get("photo"), choix.get("cadrage", 0.5)).save(sortie / fichier, quality=92)
        suite = prochain_passage(jour, site)
        quand = (f"Retrouvez-la dès {date_fr(suite[0])} à {suite[1]['lieu']}, de 17h30 à 20h30."
                 if suite else "")
        legende = (f"✨ La pizza de la semaine : la {choix['nom']} !\n\n"
                   f"{infos['ingredients']}\n{infos['prix']}"
                   + (f" · {infos['special']}" if infos.get("special") else "")
                   + f"\n\nTout est fait maison, de la pâte à la sauce. {quand}\n"
                   f"Commandes au {TELEPHONE}.\n\n{HASHTAGS}")
        plan["publications"].append({"type": "IMAGE", "fichier": fichier, "legende": legende})
    else:
        plan["raison"] = "dimanche : rien à publier"

    ev = evenement(jour, site)
    if ev:
        fichier = f"{jour.isoformat()}-{ev[0]}.jpg"
        ev[1].save(sortie / fichier, quality=92)
        plan["publications"].insert(0, {"type": "IMAGE", "fichier": fichier, "legende": ev[2]})
        plan.pop("raison", None)

    f = fermeture(jour, site)
    programme = any(p["fichier"].endswith("semaine.jpg") for p in plan["publications"])
    deja_pizza = any(p["fichier"].endswith("-pizza.jpg") for p in plan["publications"])  # une seule pizza présentée par jour
    if f and "vacances" in f["motif"].lower() and not programme and not deja_pizza:
        choix = decouverte(jour, site, eviter=pizza_du_samedi(jour)["nom"])
        infos = site["carte"].get(choix["nom"])
        if not infos:
            sys.exit(f"« {choix['nom']} » (pizzas.json) n'est pas sur la carte du site")
        fichier = f"{jour.isoformat()}-decouverte.jpg"
        story_decouverte(jour, choix["nom"], infos, choix.get("photo"), choix.get("cadrage", 0.5), site).save(
            sortie / fichier, quality=90)
        fp = f"{jour.isoformat()}-decouverte-post.jpg"
        post_pizza(choix["nom"], infos, choix.get("photo"), choix.get("cadrage", 0.5), "DÉCOUVERTE DU JOUR").save(
            sortie / fp, quality=92)
        suite = prochain_passage(jour, site)
        legende = (f"🍕 Découverte du jour : la {choix['nom']} !\n\n{infos['ingredients']}\n{infos['prix']}"
                   + (f" · {infos['special']}" if infos.get("special") else "")
                   + ("\n\nLe camion est en vacances : on se retrouve "
                      f"{date_fr(suite[0])} à {suite[1]['lieu']}, de {HORAIRES.replace(' – ', ' à ')} !" if suite and f else "")
                   + f"\n\n{HASHTAGS}")
        plan["publications"].append({"type": "IMAGE", "fichier": fp, "legende": legende, "story": False})
        plan["publications"].append({"type": "STORIES", "fichier": fichier, "legende": ""})
        plan.pop("raison", None)

    cle = menu_du_jour(jour, site)
    if cle:
        titre = next(t for c, t, _ in CATEGORIES if c == cle)
        items = lire_menu()[cle]
        fp, fs = f"{jour.isoformat()}-menu-{cle}.jpg", f"{jour.isoformat()}-menu-{cle}-story.jpg"
        visuel_menu(cle, 1080, 1350).save(sortie / fp, quality=93)
        visuel_menu(cle, 1080, 1920).save(sortie / fs, quality=92)
        lignes = "\n".join(f"• {n} – {p} : {i}" + (f" ({m})" if m else "") for n, i, p, m in items)
        if len(lignes) > 1800:  # limite Instagram : 2 200 caractères par légende
            lignes = "\n".join(f"• {n} – {p}" + (f" ({m})" if m else "") for n, _, p, m in items)
        legende = (f"📜 La carte : {titre.lower()} !\n\n{lignes}\n\nTous les ingrédients sur {SITE} 🍕"
                   f"\nCommandes au {TELEPHONE}.\n\n{HASHTAGS}")
        plan["publications"].append({"type": "IMAGE", "fichier": fp, "legende": legende, "story": False})
        plan["publications"].append({"type": "STORIES", "fichier": fs, "legende": ""})
        plan.pop("raison", None)

    # chaque post est aussi publié en story (le lundi, la story du programme existe déjà)
    for pub in list(plan["publications"]):
        if pub["type"] != "IMAGE" or pub["fichier"].endswith("-semaine.jpg") or pub.get("story") is False:
            continue
        fichier = pub["fichier"].replace(".jpg", "-story.jpg")
        story_depuis_post(Image.open(sortie / pub["fichier"])).save(sortie / fichier, quality=90)
        plan["publications"].insert(plan["publications"].index(pub) + 1,
                                    {"type": "STORIES", "fichier": fichier, "legende": ""})

    # deux moments dans la journée : la publication principale à 9 h, la découverte du jour à 16 h
    autres = any("decouverte" not in p["fichier"] for p in plan["publications"])
    for p in plan["publications"]:
        p["heure"] = HEURE_APRES_MIDI if (autres and "decouverte" in p["fichier"]) else HEURE_MATIN

    (sortie / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    return plan


# ───────────────────────── Publication ─────────────────────────

class ErreurAPI(Exception):
    pass


def appel(methode, url, donnees=None, souple=False):
    corps = urllib.parse.urlencode(donnees).encode() if donnees else None
    req = urllib.request.Request(url, data=corps, method=methode)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")
        if souple:
            raise ErreurAPI(f"{e.code} : {detail}")
        sys.exit(f"Erreur Instagram {e.code} : {detail}")


def connexion():
    """Renvoie (adresse de l'API, jeton, identifiant du compte, nom du compte).
    Si IG_USER_ID est absent ou ne convient pas, le compte est retrouvé à partir du jeton."""
    jeton = os.environ.get("IG_ACCESS_TOKEN", "").strip()
    if not jeton:
        sys.exit("IG_ACCESS_TOKEN doit être défini (secret GitHub).")
    compte = os.environ.get("IG_USER_ID", "").strip()
    voulu = os.environ.get("IG_USERNAME", "la_squisita28").strip().lstrip("@").lower()
    q = "access_token=" + urllib.parse.quote(jeton)
    version = os.environ.get("IG_GRAPH_VERSION", "").strip() or "v21.0"
    hotes = [os.environ["IG_GRAPH_HOST"]] if os.environ.get("IG_GRAPH_HOST") else (
        ["graph.instagram.com", "graph.facebook.com"] if jeton.startswith("IG") else ["graph.facebook.com", "graph.instagram.com"])
    erreurs = []

    for hote in hotes:
        base = f"https://{hote}/{version}/"
        if compte:  # 1. le numéro fourni
            try:
                info = appel("GET", f"{base}{compte}?fields=username&{q}", souple=True)
                return base, jeton, compte, info.get("username", "?")
            except ErreurAPI as e:
                erreurs.append(f"{hote}, numéro IG_USER_ID : {e}")
        if hote == "graph.instagram.com":  # 2. le compte du jeton Instagram
            try:
                moi = appel("GET", f"{base}me?fields=user_id,username&{q}", souple=True)
                print("(IG_USER_ID ignoré : le compte a été retrouvé à partir de la clé)" if compte else "", end="")
                return base, jeton, str(moi.get("user_id") or moi["id"]), moi.get("username", "?")
            except ErreurAPI as e:
                erreurs.append(f"{hote}, me : {e}")
            continue
        trouves = []  # 3. les comptes autorisés dans la clé, puis les pages Facebook accessibles
        try:  # la clé peut être celle d'une page Facebook : son compte Instagram lié
            moi = appel("GET", f"{base}me?fields=id,name&{q}", souple=True)
            print(f"Clé au nom de « {moi.get('name', '?')} »")
            try:
                perms = appel("GET", f"{base}me/permissions?{q}", souple=True).get("data", [])
                print("Autorisations :", ", ".join(f"{x['permission']}({x['status']})" for x in perms) or "aucune")
            except ErreurAPI:
                pass
            try:
                pg = appel("GET", f"{base}me?fields=instagram_business_account{{id,username}}&{q}", souple=True)
                ig = pg.get("instagram_business_account")
                if ig:
                    trouves.append((ig["id"], ig.get("username", "?")))
                else:
                    print("La page Facebook de cette clé n'est reliée à aucun compte Instagram professionnel.")
            except ErreurAPI:
                pass  # ce n'est pas une clé de page
        except ErreurAPI as e:
            erreurs.append(f"{hote}, me : {e}")
        try:
            dbg = appel("GET", f"{base}debug_token?input_token={urllib.parse.quote(jeton)}&{q}", souple=True).get("data", {})
            print(f"Clé : {dbg.get('type', '?')}, valide={dbg.get('is_valid')}, "
                  f"expire={'jamais' if not dbg.get('expires_at') else dt.datetime.fromtimestamp(dbg['expires_at']).date()}")
            print("Autorisations :", ", ".join(dbg.get("scopes", [])) or "aucune")
            for g in dbg.get("granular_scopes", []):
                print(f"  {g.get('scope')} → {g.get('target_ids', 'tous')}")
                if g.get("scope") in ("instagram_content_publish", "instagram_basic"):
                    for ident in g.get("target_ids", []):
                        try:
                            nom = appel("GET", f"{base}{ident}?fields=username&{q}", souple=True).get("username", "?")
                            trouves.append((ident, nom))
                        except ErreurAPI:
                            pass
        except ErreurAPI as e:
            erreurs.append(f"{hote}, debug_token : {e}")
        for chemin in ("me/accounts", "me/businesses"):
            try:
                if chemin == "me/accounts":
                    r = appel("GET", f"{base}me/accounts?fields=name,instagram_business_account{{id,username}}&limit=100&{q}", souple=True)
                    trouves += [(p["instagram_business_account"]["id"], p["instagram_business_account"].get("username", "?"))
                                for p in r.get("data", []) if p.get("instagram_business_account")]
                else:
                    r = appel("GET", f"{base}me/businesses?fields=instagram_business_accounts{{id,username}}&limit=100&{q}", souple=True)
                    for b in r.get("data", []):
                        trouves += [(x["id"], x.get("username", "?")) for x in b.get("instagram_business_accounts", {}).get("data", [])]
            except ErreurAPI as e:
                erreurs.append(f"{hote}, {chemin} : {e}")
        if trouves:
            for ident, nom in trouves:
                if nom.lower() == voulu:
                    return base, jeton, ident, nom
            return base, jeton, trouves[0][0], trouves[0][1]
        erreurs.append(f"{hote} : aucun compte Instagram professionnel trouvé")
    sys.exit("Impossible de trouver le compte Instagram avec cette clé :\n- " + "\n- ".join(erreurs))


def verifier():
    _, _, compte, nom = connexion()
    print(f"Connexion Instagram OK : compte @{nom} (identifiant {compte}).")


def publier(plan_chemin, url_images):
    base, jeton, compte, nom = connexion()
    print(f"Compte : @{nom}")

    plan = json.loads(Path(plan_chemin).read_text(encoding="utf-8"))
    for pub in plan["publications"]:
        image = url_images.rstrip("/") + "/" + pub["fichier"]
        donnees = {"image_url": image, "access_token": jeton}
        if pub["type"] == "STORIES":
            donnees["media_type"] = "STORIES"
        else:
            donnees["caption"] = pub["legende"]
        conteneur = appel("POST", f"{base}{compte}/media", donnees)["id"]
        for _ in range(30):
            etat = appel("GET", f"{base}{conteneur}?fields=status_code&access_token={urllib.parse.quote(jeton)}")
            if etat.get("status_code") == "FINISHED":
                break
            if etat.get("status_code") == "ERROR":
                sys.exit(f"Instagram a refusé l'image {image}")
            time.sleep(5)
        res = appel("POST", f"{base}{compte}/media_publish", {"creation_id": conteneur, "access_token": jeton})
        print(f"Publié ({pub['type']}) : {pub['fichier']} → {res.get('id')}")
        if os.environ.get("JOURNAL"):
            with open(os.environ["JOURNAL"], "a", encoding="utf-8") as j:
                j.write(pub["fichier"] + "\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    a = sp.add_parser("preparer")
    a.add_argument("--date", help="AAAA-MM-JJ (par défaut : aujourd'hui, heure de Paris)")
    a.add_argument("--sortie", default="instagram/sortie")
    b = sp.add_parser("publier")
    b.add_argument("--plan", required=True)
    b.add_argument("--url-images", required=True)
    sp.add_parser("verifier", help="teste la clé Instagram sans rien publier")
    args = ap.parse_args()

    if args.cmd == "verifier":
        verifier()
    elif args.cmd == "preparer":
        jour = dt.date.fromisoformat(args.date) if args.date else dt.datetime.now(PARIS).date()
        plan = preparer(jour, Path(args.sortie))
        print(json.dumps(plan, ensure_ascii=False, indent=1))
    else:
        publier(args.plan, args.url_images)


if __name__ == "__main__":
    main()
