# Application Streamlit — Carte autoroutière ADA v8

Cette version est adaptée au fichier :

`Base_de_donnees_Autoroutes_Algerie_ADA__v8.xlsx`

## Fonctionnalités

- Lecture automatique du classeur Excel.
- Détection des feuilles principales.
- Extraction des tracés GPS depuis `11-Tracés HTML (GPS)`.
- Génération de :
  - `reseau.geojson`
  - `littoral.geojson`
  - `equipements_aeo.geojson`
  - `reseau_national.geojson`
  - `routes_sans_trace.json`
  - `index.html`
  - `rapport_controle.md`
- Carte interactive Streamlit/Folium.
- Filtres par type, statut, axe et type d'équipement.
- Recherche par ville.
- Rapport de contrôle.

## Installation

```bash
pip install -r requirements.txt
```

## Lancement

```bash
streamlit run app.py
```

## Remarque importante

Dans la version v8 testée, la feuille 11 contient une ligne qui décrit le littoral,
mais elle ne contient pas les 37 coordonnées détaillées du contour côtier.
Par prudence, l'application ne crée donc pas de coordonnées littorales inventées.
`littoral.geojson` reste vide si les points ne sont pas présents dans le classeur.
