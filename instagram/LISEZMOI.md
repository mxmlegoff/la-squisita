# Publications Instagram automatiques

Chaque matin vers 9 h (10 h en été), avec des créneaux de secours dans la journée, GitHub lance `instagram/publier.py` :

| Jour | Publication |
|---|---|
| Lundi | Post « Cette semaine » : les 4 emplacements, dates, adresses et horaires |
| Mardi → vendredi | Story « Ce soir à … » avec l'emplacement, l'adresse et les horaires |
| Samedi | Post « La pizza de la semaine » (à tour de rôle, liste dans `pizzas.json`) |
| Dimanche | Rien |

Tout est lu dans `index.html` : villages, adresses, alternance des semaines A/B,
carte et prix, et surtout la liste `FERMETURES`. Un jour fermé ne donne pas de
story ; une semaine entièrement fermée ne donne pas de post du lundi.

## Mise en service (une seule fois)

1. **Compte Instagram professionnel** : dans Instagram, Paramètres → Type de compte
   → Passer à un compte professionnel (gratuit).
2. **Application Meta** : sur developers.facebook.com, créer une application de type
   « Entreprise » et y ajouter le produit **Instagram** (« API Instagram avec
   connexion Instagram »). Ajouter le compte @la_squisita28 et générer un
   **jeton d'accès** avec l'autorisation `instagram_business_content_publish`.
   Noter aussi l'**identifiant du compte Instagram** affiché à côté.
3. **Secrets GitHub** : dans le dépôt, Settings → Secrets and variables → Actions →
   New repository secret :
   - `IG_ACCESS_TOKEN` : le jeton d'accès ;
   - `IG_USER_ID` (facultatif) : l'identifiant du compte Instagram. Sans lui, le
     programme le retrouve à partir du jeton (compte @la_squisita28).
4. **Essai** : onglet Actions → « Publications Instagram » → Run workflow.
   La case « Essai » est cochée par défaut : l'image est préparée (téléchargeable
   dans « apercu-instagram ») sans être publiée. Décocher pour publier vraiment.

Avec la « connexion unifiée » de Meta (jeton d'utilisateur système), le jeton
n'expire pas. Un jeton « connexion Instagram » (commençant par IG) dure 60 jours.
Chaque lancement commence par vérifier la connexion (étape « Vérifier la
connexion Instagram ») : en mode essai, cela permet de tester la clé sans publier.

## Modifier

- **Fermetures, villages, carte** : dans `index.html`, comme pour le site.
- **Pizzas du samedi** : `instagram/pizzas.json` (nom exact de la carte + photo du dossier `img/`).
  Ce même fichier sert au site : sur la carte, une pizza qui a une photo (ou un dessert listé
  dans `autres_photos`) devient cliquable et affiche sa photo.
- **Heure de publication** : ligne `cron` de `.github/workflows/instagram.yml` (heure UTC).

Les images publiées sont gardées dans la branche `instagram-medias`
(Instagram les télécharge depuis GitHub) avec un `journal.txt` qui évite de
publier deux fois la même chose.

Polices : Playfair Display, Montserrat et Cormorant Garamond (licence SIL Open Font,
fichiers OFL dans `instagram/fonts`).

## Déclenchement à heure fixe (cron-job.org)

Les tâches programmées de GitHub sont souvent en retard de plusieurs heures. Chaque
jour à 9 h (heure de Paris), le service gratuit cron-job.org (tâche « Instagram La
Squisita ») demande donc à GitHub de lancer la publication. Il utilise une clé GitHub
limitée au droit « Actions » de ce dépôt, qui expire le 22 décembre 2027 : la recréer
avant cette date et la remplacer dans l'en-tête Authorization de la tâche cron-job.org.
Les créneaux GitHub (toutes les 30 min en journée) restent actifs en secours.

