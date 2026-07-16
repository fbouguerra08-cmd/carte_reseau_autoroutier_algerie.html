
import io
import json
import math
import re
import unicodedata
import zipfile
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional, Tuple

import folium
import pandas as pd
import streamlit as st
from streamlit_folium import st_folium


# ============================================================
# Configuration
# ============================================================

st.set_page_config(
    page_title="Réseau autoroutier national — ADA",
    page_icon="🛣️",
    layout="wide"
)

NON_DISPONIBLE = "non disponible"


# ============================================================
# Fonctions de nettoyage
# ============================================================

def normalize_text(value: Any) -> str:
    """Normalise un texte pour comparer feuilles, colonnes et noms."""
    if value is None or pd.isna(value):
        return ""
    text = str(value).strip().lower()
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.replace("œ", "oe").replace("æ", "ae")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def safe_value(value: Any) -> Any:
    """Transforme les valeurs vides en 'non disponible'."""
    if value is None:
        return NON_DISPONIBLE
    try:
        if pd.isna(value):
            return NON_DISPONIBLE
    except Exception:
        pass
    if isinstance(value, str):
        value = value.strip()
        return value if value else NON_DISPONIBLE
    return value


def to_float(value: Any) -> Optional[float]:
    """Convertit une valeur en float."""
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except Exception:
        pass

    if isinstance(value, (int, float)):
        try:
            if math.isnan(value):
                return None
        except Exception:
            pass
        return float(value)

    text = str(value).strip()
    text = text.replace("\u2212", "-")
    text = text.replace("\u202f", "")
    text = text.replace(" ", "")
    text = text.replace(",", ".")
    text = re.sub(r"[^0-9.\-]", "", text)

    if text in ["", ".", "-", "-."]:
        return None

    try:
        return float(text)
    except ValueError:
        return None


def slug(value: Any) -> str:
    return normalize_text(value)


def find_sheet_name(sheet_names: List[str], keywords: List[str]) -> Optional[str]:
    """Trouve une feuille à partir de mots-clés."""
    norm_keywords = [normalize_text(k) for k in keywords]

    for sheet in sheet_names:
        ns = normalize_text(sheet)
        if all(k in ns for k in norm_keywords):
            return sheet

    for sheet in sheet_names:
        ns = normalize_text(sheet)
        if any(k in ns for k in norm_keywords):
            return sheet

    return None


def find_column(df: pd.DataFrame, candidates: List[str]) -> Optional[str]:
    """Trouve une colonne selon plusieurs noms possibles."""
    norm_cols = {col: normalize_text(col) for col in df.columns}
    norm_candidates = [normalize_text(c) for c in candidates]

    for candidate in norm_candidates:
        for col, norm_col in norm_cols.items():
            if candidate == norm_col:
                return col

    for candidate in norm_candidates:
        for col, norm_col in norm_cols.items():
            if candidate and candidate in norm_col:
                return col

    for candidate in norm_candidates:
        words = candidate.split()
        for col, norm_col in norm_cols.items():
            if words and all(w in norm_col for w in words):
                return col

    return None


def read_table_smart(xlsx_bytes: bytes, sheet_name: str, expected_terms: List[str]) -> pd.DataFrame:
    """
    Lit une feuille même si l'en-tête n'est pas en ligne 1.
    Dans le fichier v8 ADA, les vrais en-têtes sont en ligne 4.
    """
    best_df = None
    best_score = -1

    for header_row in range(0, 20):
        try:
            df = pd.read_excel(io.BytesIO(xlsx_bytes), sheet_name=sheet_name, header=header_row)
        except Exception:
            continue

        df = df.dropna(axis=1, how="all")
        df = df.dropna(how="all")
        df.columns = [str(c).strip() for c in df.columns]

        norm_cols = " | ".join(normalize_text(c) for c in df.columns)
        score = sum(1 for term in expected_terms if normalize_text(term) in norm_cols)

        # Bonus si la ligne d'en-tête contient plusieurs colonnes non vides.
        if df.shape[1] >= 4:
            score += 0.25

        if score > best_score:
            best_score = score
            best_df = df

    if best_df is None:
        raise ValueError(f"Impossible de lire la feuille : {sheet_name}")

    # Nettoyage final.
    best_df = best_df.dropna(axis=1, how="all")
    best_df = best_df.dropna(how="all")
    best_df.columns = [str(c).strip() for c in best_df.columns]

    return best_df


# ============================================================
# Codes et correspondance des routes
# ============================================================

def extract_route_code(route_name: Any) -> str:
    """
    Extrait le code du tracé.
    Exemples :
    - A2 — Autoroute... -> A2
    - PORTS — Port de Béjaïa — A20 -> A20 si présent, sinon PORTS
    - VILLES — Guelma → AEO -> VILLES_GUELMA
    """
    if route_name is None or pd.isna(route_name):
        return ""

    text = str(route_name).strip()

    # Codes officiels présents dans le libellé.
    code_matches = re.findall(r"\bA\d{1,3}\b|\bAHP\b|\bR\d\b", text, flags=re.IGNORECASE)
    if code_matches:
        # Pour PORTS — ... — A20, garder A20.
        if text.upper().startswith("PORTS"):
            return code_matches[-1].upper()
        return code_matches[0].upper()

    prefix = text.split("—")[0].strip().upper()
    if prefix == "VILLES":
        name_part = text.split("—", 1)[1].strip() if "—" in text else text
        first_place = re.split(r"→|->|-", name_part)[0].strip()
        return "VILLES_" + re.sub(r"[^A-Z0-9]+", "_", normalize_text(first_place).upper()).strip("_")

    if prefix == "PORTS":
        name_part = text.split("—", 1)[1].strip() if "—" in text else text
        return "PORT_" + re.sub(r"[^A-Z0-9]+", "_", normalize_text(name_part).upper()).strip("_")

    return prefix


def extract_codes_from_official(value: Any) -> List[str]:
    """Extrait les codes officiels d'une cellule comme 'A2 / A3' ou 'A20 (52 km)'."""
    if value is None or pd.isna(value):
        return []
    text = str(value).upper()
    if "NON DISPONIBLE" in text:
        return []
    return sorted(set(re.findall(r"\bA\d{1,3}\b|\bAHP\b|\bR\d\b", text)))


def route_aliases_from_row(row: pd.Series, cols: Dict[str, Optional[str]]) -> List[str]:
    """Crée des alias textuels pour relier les tracés aux lignes de l'inventaire."""
    values = []
    for key in ["code", "nom", "nom_complet", "debut", "fin"]:
        col = cols.get(key)
        if col:
            values.append(row.get(col))

    aliases = set()
    for v in values:
        if v is None or pd.isna(v):
            continue
        txt = str(v)
        aliases.add(slug(txt))
        # Retirer les mots trop génériques mais garder le sens.
        simplified = txt
        simplified = re.sub(r"pénétrante autoroutière reliant", "", simplified, flags=re.I)
        simplified = re.sub(r"pénétrante du port de", "port de", simplified, flags=re.I)
        simplified = re.sub(r"pénétrante de", "", simplified, flags=re.I)
        simplified = re.sub(r"autoroute des", "", simplified, flags=re.I)
        simplified = re.sub(r"autoroute", "", simplified, flags=re.I)
        simplified = re.sub(r"troisième|troisieme", "3", simplified, flags=re.I)
        simplified = re.sub(r"quatrième|quatrieme", "4", simplified, flags=re.I)
        simplified = re.sub(r"deuxième|deuxieme", "2", simplified, flags=re.I)
        aliases.add(slug(simplified))

    return [a for a in aliases if a]


def score_route_match(trace_name: str, row: pd.Series, cols: Dict[str, Optional[str]]) -> float:
    """Score simple et transparent pour associer un tracé à une ligne d'inventaire."""
    trace_norm = slug(trace_name)
    trace_code = extract_route_code(trace_name)

    code_col = cols.get("code")
    official_codes = extract_codes_from_official(row.get(code_col)) if code_col else []
    if trace_code and trace_code in official_codes:
        return 100.0

    name_col = cols.get("nom")
    full_col = cols.get("nom_complet")
    type_col = cols.get("type")

    name = slug(row.get(name_col)) if name_col else ""
    full = slug(row.get(full_col)) if full_col else ""
    route_type = slug(row.get(type_col)) if type_col else ""

    # Correspondances spéciales utiles pour le fichier v8.
    if trace_code in ["A2", "A3"] and "est ouest" in name:
        return 95.0
    if trace_code == "AHP" and "hauts plateaux" in name:
        return 95.0
    if trace_code == "R2" and ("deuxieme rocade" in name or "2 rocade" in name):
        return 95.0
    if trace_code == "R3" and ("troisieme rocade" in name or "3 rocade" in name):
        return 95.0
    if trace_code == "R4" and ("quatrieme rocade" in name or "4 rocade" in name):
        return 95.0

    # Ports.
    if trace_norm.startswith("ports"):
        for port in [
            "skikda", "djendjen", "djen djen", "bejaia", "bejaia", "cherchell",
            "tenes", "mostaganem", "oran", "ghazaouet"
        ]:
            if port in trace_norm and port in (name + " " + full):
                return 90.0

    # Villes.
    if trace_norm.startswith("villes"):
        for ville in ["guelma", "batna", "tizi ouzou", "mascara", "tissemsilt", "djelfa", "boughzoul", "boughezoul"]:
            if ville in trace_norm and ville in (name + " " + full):
                return 90.0

    # Comparaison par similarité.
    best = 0.0
    for alias in route_aliases_from_row(row, cols):
        ratio = SequenceMatcher(None, trace_norm, alias).ratio() * 100
        if alias and alias in trace_norm:
            ratio += 20
        if trace_norm and trace_norm in alias:
            ratio += 20
        best = max(best, ratio)

    # Bonus type.
    if "ports" in trace_norm and "port" in route_type:
        best += 5
    if "villes" in trace_norm and "ville" in route_type:
        best += 5
    if "rocade" in trace_norm and "rocade" in route_type:
        best += 5

    return best


def build_route_inventory(routes_df: pd.DataFrame) -> Tuple[List[Dict[str, Any]], Dict[str, Optional[str]]]:
    """Prépare l'inventaire national sous forme de dictionnaires."""
    cols = {
        "code": find_column(routes_df, ["Code / Numérotation", "Code", "Numérotation", "Numerotation"]),
        "nom": find_column(routes_df, ["Nom du projet", "Nom"]),
        "nom_complet": find_column(routes_df, ["Nom complet"]),
        "type": find_column(routes_df, ["Type"]),
        "statut": find_column(routes_df, ["Statut"]),
        "longueur": find_column(routes_df, ["Longueur (km)", "Longueur", "Km"]),
        "debut": find_column(routes_df, ["Ville / Point de début", "Ville début", "Point de début", "Début"]),
        "fin": find_column(routes_df, ["Ville / Point de fin", "Ville fin", "Point de fin", "Fin"]),
        "villes": find_column(routes_df, ["Villes et localités traversées", "Villes traversées", "Localités"]),
        "wilayas": find_column(routes_df, ["Wilayas traversées", "Wilayas"]),
        "nb_wilayas": find_column(routes_df, ["Nb wilayas"]),
        "echangeurs": find_column(routes_df, ["Nb échangeurs", "Nb échangeurs (nœuds)", "Échangeurs", "Echangeurs"]),
        "viaducs": find_column(routes_df, ["Nb viaducs", "Viaducs"]),
        "ouvrages": find_column(routes_df, ["Nb ouvrages d'art", "Ouvrages d'art"]),
        "tunnels": find_column(routes_df, ["Nb tunnels", "Tunnels"]),
        "gares": find_column(routes_df, ["Nb gares de péage", "Gares de péage", "Péage"]),
        "aires_service": find_column(routes_df, ["Aires de service"]),
        "aires_repos": find_column(routes_df, ["Aires de repos"]),
        "description": find_column(routes_df, ["Description"]),
        "notes": find_column(routes_df, ["Notes"]),
    }

    inventory = []
    for idx, row in routes_df.iterrows():
        if cols["nom"] is None:
            continue

        nom = safe_value(row.get(cols["nom"]))
        if nom == NON_DISPONIBLE:
            continue

        official_codes = extract_codes_from_official(row.get(cols["code"])) if cols["code"] else []

        item = {
            "_row_index": int(idx),
            "_matched": False,
            "_match_trace_names": [],
            "_official_codes": official_codes,
            "code_officiel_cellule": safe_value(row.get(cols["code"])) if cols["code"] else NON_DISPONIBLE,
            "nom_projet": nom,
            "nom_complet": safe_value(row.get(cols["nom_complet"])) if cols["nom_complet"] else nom,
            "type": safe_value(row.get(cols["type"])) if cols["type"] else NON_DISPONIBLE,
            "statut": safe_value(row.get(cols["statut"])) if cols["statut"] else NON_DISPONIBLE,
            "longueur_km": safe_value(row.get(cols["longueur"])) if cols["longueur"] else NON_DISPONIBLE,
            "ville_debut": safe_value(row.get(cols["debut"])) if cols["debut"] else NON_DISPONIBLE,
            "ville_fin": safe_value(row.get(cols["fin"])) if cols["fin"] else NON_DISPONIBLE,
            "villes_localites_traversees": safe_value(row.get(cols["villes"])) if cols["villes"] else NON_DISPONIBLE,
            "wilayas_traversees": safe_value(row.get(cols["wilayas"])) if cols["wilayas"] else NON_DISPONIBLE,
            "nb_wilayas": safe_value(row.get(cols["nb_wilayas"])) if cols["nb_wilayas"] else NON_DISPONIBLE,
            "nb_echangeurs": safe_value(row.get(cols["echangeurs"])) if cols["echangeurs"] else NON_DISPONIBLE,
            "nb_viaducs": safe_value(row.get(cols["viaducs"])) if cols["viaducs"] else NON_DISPONIBLE,
            "nb_ouvrages_art": safe_value(row.get(cols["ouvrages"])) if cols["ouvrages"] else NON_DISPONIBLE,
            "nb_tunnels": safe_value(row.get(cols["tunnels"])) if cols["tunnels"] else NON_DISPONIBLE,
            "nb_gares_peage": safe_value(row.get(cols["gares"])) if cols["gares"] else NON_DISPONIBLE,
            "aires_service": safe_value(row.get(cols["aires_service"])) if cols["aires_service"] else NON_DISPONIBLE,
            "aires_repos": safe_value(row.get(cols["aires_repos"])) if cols["aires_repos"] else NON_DISPONIBLE,
            "description": safe_value(row.get(cols["description"])) if cols["description"] else NON_DISPONIBLE,
            "notes": safe_value(row.get(cols["notes"])) if cols["notes"] else NON_DISPONIBLE,
        }
        inventory.append(item)

    return inventory, cols


def find_best_inventory_match(trace_name: str, routes_df: pd.DataFrame, inventory: List[Dict[str, Any]], cols: Dict[str, Optional[str]]) -> Tuple[Optional[int], float]:
    """Retourne l'index de l'inventaire correspondant au tracé."""
    best_idx = None
    best_score = -1.0

    for i, row in routes_df.iterrows():
        if i >= len(inventory):
            continue
        score = score_route_match(trace_name, row, cols)
        if score > best_score:
            best_score = score
            best_idx = i

    if best_score >= 60:
        return best_idx, best_score

    return None, best_score


# ============================================================
# Géométrie
# ============================================================

def is_littoral_name(value: Any) -> bool:
    text = normalize_text(value)
    return "littoral" in text or "coast" in text or "country" in text


def haversine_km(p1: List[float], p2: List[float]) -> float:
    lon1, lat1 = math.radians(p1[0]), math.radians(p1[1])
    lon2, lat2 = math.radians(p2[0]), math.radians(p2[1])
    dlon = lon2 - lon1
    dlat = lat2 - lat1
    a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * 6371.0088 * math.asin(math.sqrt(a))


def interpolate_on_line(coords: List[List[float]], fraction: float) -> Optional[List[float]]:
    """Interpole un point à partir d'une polyligne existante."""
    if not coords:
        return None
    if len(coords) == 1:
        return coords[0]

    fraction = max(0.0, min(1.0, fraction))
    segment_lengths = [haversine_km(coords[i], coords[i + 1]) for i in range(len(coords) - 1)]
    total_length = sum(segment_lengths)

    if total_length <= 0:
        return coords[0]

    target = total_length * fraction
    acc = 0.0

    for i, length in enumerate(segment_lengths):
        if acc + length >= target:
            local = (target - acc) / length if length else 0
            lon = coords[i][0] + local * (coords[i + 1][0] - coords[i][0])
            lat = coords[i][1] + local * (coords[i + 1][1] - coords[i][1])
            return [lon, lat]
        acc += length

    return coords[-1]


def feature_collection(features: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {"type": "FeatureCollection", "features": features}


def geojson_bytes(obj: Dict[str, Any]) -> bytes:
    return json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")


# ============================================================
# Chargement du classeur
# ============================================================

def load_workbook_tables(xlsx_bytes: bytes) -> Dict[str, Any]:
    xls = pd.ExcelFile(io.BytesIO(xlsx_bytes))
    sheet_names = xls.sheet_names

    routes_sheet = find_sheet_name(sheet_names, ["toutes", "autoroutes"]) or find_sheet_name(sheet_names, ["autoroutes"])
    gps_sheet = find_sheet_name(sheet_names, ["traces", "gps"]) or find_sheet_name(sheet_names, ["html", "gps"])
    aeo_sheet = find_sheet_name(sheet_names, ["diagramme", "aeo"]) or find_sheet_name(sheet_names, ["aeo", "carte"])
    coords_sheet = find_sheet_name(sheet_names, ["coordonnees", "gps"]) or find_sheet_name(sheet_names, ["coordonnées", "gps"])
    stats_sheet = find_sheet_name(sheet_names, ["statistiques"])

    required = {
        "Toutes les autoroutes": routes_sheet,
        "Tracés HTML (GPS)": gps_sheet,
        "Diagramme AEO (carte)": aeo_sheet,
    }
    missing = [name for name, value in required.items() if value is None]
    if missing:
        raise ValueError("Feuilles obligatoires non détectées : " + ", ".join(missing))

    routes_df = read_table_smart(xlsx_bytes, routes_sheet, ["Code", "Nom du projet", "Type", "Statut", "Longueur"])
    gps_df = read_table_smart(xlsx_bytes, gps_sheet, ["Route", "Liaison", "Longitude", "Latitude", "Ordre", "Hex"])
    aeo_df = read_table_smart(xlsx_bytes, aeo_sheet, ["Ordre", "Type", "Désignation", "District"])

    coords_df = None
    if coords_sheet:
        try:
            coords_df = read_table_smart(xlsx_bytes, coords_sheet, ["Ville", "Longitude", "Latitude"])
        except Exception:
            coords_df = None

    stats_df = None
    if stats_sheet:
        try:
            stats_df = pd.read_excel(io.BytesIO(xlsx_bytes), sheet_name=stats_sheet, header=None)
        except Exception:
            stats_df = None

    return {
        "sheet_names": sheet_names,
        "routes_sheet": routes_sheet,
        "gps_sheet": gps_sheet,
        "aeo_sheet": aeo_sheet,
        "coords_sheet": coords_sheet,
        "stats_sheet": stats_sheet,
        "routes_df": routes_df,
        "gps_df": gps_df,
        "aeo_df": aeo_df,
        "coords_df": coords_df,
        "stats_df": stats_df,
    }


# ============================================================
# Construction des GeoJSON
# ============================================================

def build_reseau_geojson(gps_df: pd.DataFrame) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    route_col = find_column(gps_df, ["Route / Liaison", "Route/Liaison", "Route", "Liaison"])
    hex_col = find_column(gps_df, ["Hex", "Couleur"])
    order_col = find_column(gps_df, ["Ordre"])
    point_type_col = find_column(gps_df, ["Type de point"])
    name_col = find_column(gps_df, ["Nom", "Désignation", "Designation"])
    lon_col = find_column(gps_df, ["Longitude", "Lon"])
    lat_col = find_column(gps_df, ["Latitude", "Lat"])
    dist_col = find_column(gps_df, ["Dist. point précédent", "Distance au point précédent", "Distance"])

    required = {
        "Route / Liaison": route_col,
        "Ordre": order_col,
        "Longitude": lon_col,
        "Latitude": lat_col,
    }
    missing_required = [k for k, v in required.items() if v is None]
    if missing_required:
        raise ValueError("Colonnes GPS obligatoires non détectées : " + ", ".join(missing_required))

    df = gps_df.copy()
    df["_lon"] = df[lon_col].apply(to_float)
    df["_lat"] = df[lat_col].apply(to_float)
    df["_ordre"] = df[order_col].apply(to_float)
    df["_distance"] = df[dist_col].apply(to_float) if dist_col else None

    invalid_points = int(df[df["_lon"].isna() | df["_lat"].isna()].shape[0])
    df_valid = df.dropna(subset=["_lon", "_lat"])

    route_features = []
    littoral_features = []
    skipped_littoral_rows = []
    skipped_short_routes = []

    # Lignes littoral qui existent sans coordonnées.
    for _, row in df.iterrows():
        if is_littoral_name(row.get(route_col)) and (pd.isna(row.get("_lon")) or pd.isna(row.get("_lat"))):
            skipped_littoral_rows.append(str(row.get(route_col)))

    for route_name, group in df_valid.groupby(route_col):
        group = group.sort_values("_ordre", na_position="last")
        coords = group[["_lon", "_lat"]].values.tolist()

        if len(coords) < 2:
            skipped_short_routes.append(str(route_name))
            continue

        color = "#2f6f4e"
        if hex_col and not group[hex_col].dropna().empty:
            raw_color = str(group[hex_col].dropna().iloc[0]).strip()
            color = raw_color if raw_color.startswith("#") else f"#{raw_color}"

        distances = [v for v in group["_distance"].tolist() if v is not None] if "_distance" in group else []
        length_sum = round(sum(distances), 3) if distances else round(sum(haversine_km(coords[i], coords[i + 1]) for i in range(len(coords) - 1)), 3)

        props = {
            "nom_route": safe_value(route_name),
            "code_trace": extract_route_code(route_name),
            "code": extract_route_code(route_name),
            "hex": color,
            "longueur_calculee_km": length_sum,
            "nb_points": len(coords),
        }

        if point_type_col:
            props["types_points"] = [safe_value(v) for v in group[point_type_col].dropna().unique().tolist()]
        if name_col:
            props["points_noms"] = [safe_value(v) for v in group[name_col].dropna().tolist()]

        if is_littoral_name(route_name):
            closed = coords[0] == coords[-1]
            geometry = {"type": "Polygon", "coordinates": [coords]} if closed else {"type": "LineString", "coordinates": coords}
            props["type_objet"] = "littoral"
            littoral_features.append({
                "type": "Feature",
                "geometry": geometry,
                "properties": props,
            })
        else:
            route_features.append({
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": coords},
                "properties": props,
            })

    diagnostics = {
        "invalid_points_gps": invalid_points,
        "nb_routes_tracees": len(route_features),
        "nb_littoral_features": len(littoral_features),
        "littoral_sans_coordonnees": skipped_littoral_rows,
        "routes_ignorees_moins_2_points": skipped_short_routes,
    }

    return feature_collection(route_features), feature_collection(littoral_features), diagnostics


def build_reseau_national(
    routes_df: pd.DataFrame,
    reseau_geojson: Dict[str, Any]
) -> Tuple[Dict[str, Any], List[Dict[str, Any]], Dict[str, Any]]:
    inventory, cols = build_route_inventory(routes_df)

    national_features = []
    match_report = []
    matched_inventory_ids = set()

    for feature in reseau_geojson["features"]:
        trace_name = feature["properties"].get("nom_route", "")
        match_idx, score = find_best_inventory_match(trace_name, routes_df, inventory, cols)

        props = feature["properties"].copy()
        if match_idx is not None and 0 <= match_idx < len(inventory):
            inv = inventory[match_idx].copy()
            inv["_matched"] = True
            inv["_match_trace_names"] = inv.get("_match_trace_names", []) + [trace_name]
            matched_inventory_ids.add(match_idx)

            props.update({
                k: v for k, v in inv.items()
                if not k.startswith("_")
            })
            props["code"] = props.get("code_trace") or props.get("code")
            props["source_jointure"] = "jointure par code ou similarité contrôlée"
            props["score_jointure"] = round(score, 2)

            match_report.append({
                "trace": trace_name,
                "code_trace": props.get("code_trace"),
                "ligne_inventaire": inv.get("nom_projet"),
                "score": round(score, 2),
                "statut_jointure": "associé",
            })
        else:
            props.update({
                "nom_projet": props.get("nom_route"),
                "nom_complet": props.get("nom_route"),
                "type": NON_DISPONIBLE,
                "statut": NON_DISPONIBLE,
                "longueur_km": NON_DISPONIBLE,
                "ville_debut": NON_DISPONIBLE,
                "ville_fin": NON_DISPONIBLE,
                "wilayas_traversees": NON_DISPONIBLE,
                "nb_echangeurs": NON_DISPONIBLE,
                "nb_viaducs": NON_DISPONIBLE,
                "nb_tunnels": NON_DISPONIBLE,
                "nb_gares_peage": NON_DISPONIBLE,
                "source_jointure": "non associé à la feuille 1",
                "score_jointure": round(score, 2),
            })
            match_report.append({
                "trace": trace_name,
                "code_trace": props.get("code_trace"),
                "ligne_inventaire": NON_DISPONIBLE,
                "score": round(score, 2),
                "statut_jointure": "non associé",
            })

        national_features.append({
            "type": "Feature",
            "geometry": feature["geometry"],
            "properties": props,
        })

    routes_sans_trace = []
    for i, inv in enumerate(inventory):
        if i not in matched_inventory_ids:
            inv_clean = {k: v for k, v in inv.items() if not k.startswith("_")}
            routes_sans_trace.append(inv_clean)

    ecarts = []
    for feature in national_features:
        props = feature["properties"]
        official = to_float(props.get("longueur_km"))
        calculated = to_float(props.get("longueur_calculee_km"))

        if official and calculated:
            pct = abs(calculated - official) / official * 100
            if pct > 15:
                ecarts.append({
                    "code": props.get("code"),
                    "trace": props.get("nom_route"),
                    "nom": props.get("nom_projet", props.get("nom_route")),
                    "longueur_officielle_km": official,
                    "longueur_calculee_km": calculated,
                    "ecart_pourcentage": round(pct, 2),
                    "niveau": "écart important > 30%" if pct > 30 else "écart à signaler > 15%",
                })

    diagnostics = {
        "nb_routes_feuille_1": len(inventory),
        "nb_traces_reseau": len(national_features),
        "nb_lignes_inventaire_associees": len(matched_inventory_ids),
        "nb_routes_sans_trace": len(routes_sans_trace),
        "rapport_jointure": match_report,
        "ecarts_longueur": ecarts,
    }

    return feature_collection(national_features), routes_sans_trace, diagnostics


def get_aeo_coords(reseau_geojson: Dict[str, Any]) -> List[List[float]]:
    """
    Construit la polyligne AEO dans l'ordre Ouest -> Est.

    Dans le fichier v8 :
    - A3 est libellée Blida -> Tlemcen, donc elle est inversée pour obtenir Tlemcen -> Blida.
    - A2 est libellée Alger/Birtouta -> El Tarf, donc elle est conservée dans son ordre.
    """
    features_by_code = {}
    for f in reseau_geojson["features"]:
        code = str(f["properties"].get("code_trace") or f["properties"].get("code", "")).upper()
        if code in ["A2", "A3"]:
            features_by_code[code] = f["geometry"]["coordinates"]

    coords = []

    # Ouest -> Centre : A3 doit être inversée.
    a3 = features_by_code.get("A3")
    if a3:
        coords.extend(list(reversed(a3)))

    # Centre -> Est : A2 garde son ordre.
    a2 = features_by_code.get("A2")
    if a2:
        if coords and coords[-1] == a2[0]:
            coords.extend(a2[1:])
        else:
            coords.extend(a2)

    return coords


def build_equipements_aeo_geojson(
    aeo_df: pd.DataFrame,
    reseau_geojson: Dict[str, Any]
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    order_col = find_column(aeo_df, ["Ordre (O→E)", "Ordre", "Order"])
    type_col = find_column(aeo_df, ["Type d'équipement", "Type equipement", "Type"])
    designation_col = find_column(aeo_df, ["Désignation", "Designation", "Nom"])
    assoc_col = find_column(aeo_df, ["Équipements associés", "Equipements associes", "Associés", "Associes"])
    district_col = find_column(aeo_df, ["District (linéaire)", "District", "Linéaire", "Lineaire"])

    if order_col is None:
        raise ValueError("Colonne Ordre non détectée dans la feuille AEO.")

    df = aeo_df.copy()
    df["_ordre"] = df[order_col].apply(to_float)

    # Le fichier v8 contient une synthèse en bas de feuille.
    # On garde uniquement les équipements réels ordonnés 1→136.
    df = df.dropna(subset=["_ordre"])
    df = df[(df["_ordre"] >= 1) & (df["_ordre"] <= 136)]
    df = df.sort_values("_ordre")

    aeo_coords = get_aeo_coords(reseau_geojson)
    features = []
    n = len(df)

    for i, (_, row) in enumerate(df.iterrows()):
        fraction = 0.0 if n <= 1 else i / (n - 1)
        point = interpolate_on_line(aeo_coords, fraction)

        if point is None:
            continue

        props = {
            "ordre": int(row["_ordre"]),
            "designation": safe_value(row.get(designation_col)) if designation_col else NON_DISPONIBLE,
            "type_equipement": safe_value(row.get(type_col)) if type_col else NON_DISPONIBLE,
            "equipements_associes": safe_value(row.get(assoc_col)) if assoc_col else NON_DISPONIBLE,
            "district_lineaire": safe_value(row.get(district_col)) if district_col else NON_DISPONIBLE,
            "position_methode": "Position interpolée par ordre relatif. Ce n’est pas une position GPS exacte.",
        }

        features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": point},
            "properties": props,
        })

    diagnostics = {
        "nb_lignes_aeo_lues": int(len(aeo_df)),
        "nb_equipements_aeo_filtrees_1_136": int(n),
        "nb_equipements_aeo_geojson": len(features),
        "aeo_base": "A3 inversée + A2, ordre ouest vers est",
        "aeo_position_exacte": False,
    }

    return feature_collection(features), diagnostics


def extract_cities(coords_df: Optional[pd.DataFrame]) -> pd.DataFrame:
    if coords_df is None or coords_df.empty:
        return pd.DataFrame(columns=["ville", "longitude", "latitude", "ville_majeure"])

    city_col = find_column(coords_df, ["Ville"])
    lon_col = find_column(coords_df, ["Longitude", "Lon"])
    lat_col = find_column(coords_df, ["Latitude", "Lat"])
    major_col = find_column(coords_df, ["Ville majeure", "Majeure"])

    if not city_col or not lon_col or not lat_col:
        return pd.DataFrame(columns=["ville", "longitude", "latitude", "ville_majeure"])

    cities = coords_df[[city_col, lon_col, lat_col]].copy()
    cities.columns = ["ville", "longitude", "latitude"]
    cities["longitude"] = cities["longitude"].apply(to_float)
    cities["latitude"] = cities["latitude"].apply(to_float)
    cities = cities.dropna(subset=["longitude", "latitude"])

    if major_col:
        cities["ville_majeure"] = coords_df.loc[cities.index, major_col].apply(safe_value)
    else:
        cities["ville_majeure"] = NON_DISPONIBLE

    cities = cities[cities["ville"].apply(lambda x: safe_value(x) != NON_DISPONIBLE)]
    cities["priorite"] = cities["ville_majeure"].apply(lambda x: 0 if normalize_text(x) in ["oui", "yes", "true", "1"] else 1)
    return cities.sort_values(["priorite", "ville"]).drop(columns=["priorite"])


# ============================================================
# Carte Folium
# ============================================================

def route_weight(route_type: Any) -> int:
    text = normalize_text(route_type)
    if "autoroute" in text:
        return 6
    if "rocade" in text:
        return 5
    if "penetrante" in text:
        return 4
    if "liaison" in text:
        return 3
    return 4


def route_popup_html(props: Dict[str, Any]) -> str:
    fields = [
        ("Code tracé", props.get("code_trace")),
        ("Nom du projet", props.get("nom_projet")),
        ("Nom complet", props.get("nom_complet")),
        ("Type", props.get("type")),
        ("Statut", props.get("statut")),
        ("Longueur officielle km", props.get("longueur_km")),
        ("Longueur calculée km", props.get("longueur_calculee_km")),
        ("Ville début", props.get("ville_debut")),
        ("Ville fin", props.get("ville_fin")),
        ("Wilayas traversées", props.get("wilayas_traversees")),
        ("Échangeurs", props.get("nb_echangeurs")),
        ("Viaducs", props.get("nb_viaducs")),
        ("Tunnels", props.get("nb_tunnels")),
        ("Gares de péage", props.get("nb_gares_peage")),
        ("Source jointure", props.get("source_jointure")),
    ]
    rows = "".join(f"<tr><th>{label}</th><td>{safe_value(value)}</td></tr>" for label, value in fields)
    return f"""
    <div style="font-family:Arial; font-size:13px; width:360px;">
      <h4 style="margin:0 0 8px 0;">Fiche route</h4>
      <table>{rows}</table>
    </div>
    """


def equipment_popup_html(props: Dict[str, Any]) -> str:
    fields = [
        ("Ordre", props.get("ordre")),
        ("Désignation", props.get("designation")),
        ("Type", props.get("type_equipement")),
        ("Équipements associés", props.get("equipements_associes")),
        ("District / linéaire", props.get("district_lineaire")),
        ("Méthode", props.get("position_methode")),
    ]
    rows = "".join(f"<tr><th>{label}</th><td>{safe_value(value)}</td></tr>" for label, value in fields)
    return f"""
    <div style="font-family:Arial; font-size:13px; width:360px;">
      <h4 style="margin:0 0 8px 0;">Fiche équipement AEO</h4>
      <table>{rows}</table>
      <p style="color:#9b1c1c;"><b>Position interpolée par ordre relatif. Ce n’est pas une position GPS exacte.</b></p>
    </div>
    """


def geojson_bounds(*collections: Dict[str, Any]) -> Optional[List[List[float]]]:
    lats, lons = [], []

    def collect(coords):
        if not coords:
            return
        if isinstance(coords[0], (float, int)) and len(coords) >= 2:
            lons.append(float(coords[0]))
            lats.append(float(coords[1]))
        else:
            for item in coords:
                collect(item)

    for collection in collections:
        for feature in collection.get("features", []):
            collect(feature.get("geometry", {}).get("coordinates", []))

    if not lats or not lons:
        return None
    return [[min(lats), min(lons)], [max(lats), max(lons)]]


def filter_geojson(
    reseau_national: Dict[str, Any],
    equipements: Dict[str, Any],
    selected_types: List[str],
    selected_status: List[str],
    selected_codes: List[str],
    selected_equipment_types: List[str]
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    route_features = []
    for f in reseau_national["features"]:
        p = f["properties"]
        if selected_types and p.get("type") not in selected_types:
            continue
        if selected_status and p.get("statut") not in selected_status:
            continue
        if selected_codes and p.get("code_trace") not in selected_codes:
            continue
        route_features.append(f)

    eq_features = []
    for f in equipements["features"]:
        p = f["properties"]
        if selected_equipment_types and p.get("type_equipement") not in selected_equipment_types:
            continue
        eq_features.append(f)

    return feature_collection(route_features), feature_collection(eq_features)


def build_folium_map(
    reseau_national: Dict[str, Any],
    littoral: Dict[str, Any],
    equipements: Dict[str, Any],
    selected_city: Optional[Dict[str, Any]] = None,
    add_light_tiles: bool = False
) -> folium.Map:
    bounds = geojson_bounds(reseau_national, littoral, equipements)

    if selected_city:
        location = [selected_city["latitude"], selected_city["longitude"]]
        zoom = 8
    else:
        location = [28.0, 2.7]
        zoom = 5

    m = folium.Map(
        location=location,
        zoom_start=zoom,
        tiles=None,
        control_scale=True,
        prefer_canvas=True,
    )

    if add_light_tiles:
        folium.TileLayer(
            tiles="CartoDB positron",
            name="Fond clair optionnel",
            control=True,
            opacity=0.35,
        ).add_to(m)

    if littoral.get("features"):
        folium.GeoJson(
            littoral,
            name="Littoral / silhouette",
            style_function=lambda x: {
                "fillColor": "#e9efe8",
                "color": "#8ca08d",
                "weight": 1,
                "fillOpacity": 0.45,
            },
        ).add_to(m)

    for feature in reseau_national["features"]:
        props = feature["properties"]
        color = props.get("hex", "#2f6f4e")
        if not str(color).startswith("#"):
            color = "#" + str(color)

        folium.GeoJson(
            feature,
            name=f"{props.get('code_trace', '')} — {props.get('nom_projet', props.get('nom_route', ''))}",
            style_function=lambda x, c=color, p=props: {
                "color": c,
                "weight": route_weight(p.get("type")),
                "opacity": 0.95,
            },
            tooltip=f"{props.get('code_trace', '')} — {props.get('nom_projet', props.get('nom_route', ''))}",
            popup=folium.Popup(route_popup_html(props), max_width=430),
        ).add_to(m)

    type_colors = {}
    palette = ["red", "blue", "green", "purple", "orange", "darkred", "cadetblue", "darkgreen"]
    for feature in equipements["features"]:
        eq_type = str(feature["properties"].get("type_equipement", NON_DISPONIBLE))
        if eq_type not in type_colors:
            type_colors[eq_type] = palette[len(type_colors) % len(palette)]

    for feature in equipements["features"]:
        lon, lat = feature["geometry"]["coordinates"]
        props = feature["properties"]
        eq_type = str(props.get("type_equipement", NON_DISPONIBLE))

        folium.Marker(
            location=[lat, lon],
            tooltip=f"{props.get('ordre', '')}. {props.get('designation', '')} — {eq_type}",
            popup=folium.Popup(equipment_popup_html(props), max_width=430),
            icon=folium.Icon(color=type_colors.get(eq_type, "blue"), icon="info-sign"),
        ).add_to(m)

    if selected_city:
        folium.Marker(
            location=[selected_city["latitude"], selected_city["longitude"]],
            tooltip=f"Ville : {selected_city['ville']}",
            icon=folium.Icon(color="black", icon="search"),
        ).add_to(m)

    folium.LayerControl(collapsed=False).add_to(m)

    if not selected_city and bounds:
        try:
            m.fit_bounds(bounds)
        except Exception:
            pass

    return m


# ============================================================
# HTML autonome Leaflet
# ============================================================

def build_index_html(
    reseau_national: Dict[str, Any],
    littoral: Dict[str, Any],
    equipements: Dict[str, Any]
) -> str:
    reseau_json = json.dumps(reseau_national, ensure_ascii=False)
    littoral_json = json.dumps(littoral, ensure_ascii=False)
    equip_json = json.dumps(equipements, ensure_ascii=False)

    return f"""<!DOCTYPE html>
<html lang="fr">
<head>
  <meta charset="utf-8">
  <title>Réseau autoroutier national — Algérienne des Autoroutes</title>
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/leaflet.css">
  <script src="https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/leaflet.js"></script>
  <script src="https://cdn.jsdelivr.net/npm/html2canvas@1.4.1/dist/html2canvas.min.js"></script>
  <style>
    body {{ margin:0; font-family:Arial, sans-serif; background:#f6f7f4; color:#1f2a24; }}
    header {{ padding:14px 18px; background:#1f3d2b; color:white; }}
    header h1 {{ margin:0; font-size:22px; }}
    header p {{ margin:4px 0 0 0; font-size:13px; opacity:.9; }}
    #map {{ height:calc(100vh - 72px); width:100%; background:#f7faf6; }}
    #toolbar {{
      position:absolute; top:86px; left:12px; z-index:999; background:white;
      padding:10px; border:1px solid #ccd2ca; border-radius:8px; max-width:320px;
      box-shadow:0 2px 8px rgba(0,0,0,.12);
    }}
    #toolbar button {{ margin:3px; padding:8px 10px; border:1px solid #8ca08d; background:#f7faf6; cursor:pointer; border-radius:6px; }}
    .source {{
      position:absolute; bottom:8px; left:8px; background:rgba(255,255,255,.92);
      padding:5px 8px; z-index:999; font-size:12px; border-radius:4px;
    }}
    table {{ border-collapse:collapse; font-size:12px; }}
    th {{ text-align:left; padding:3px 6px 3px 0; color:#1f3d2b; }}
    td {{ padding:3px 0; }}
  </style>
</head>
<body>
  <header>
    <h1>Réseau autoroutier national — Algérienne des Autoroutes</h1>
    <p>Source : Annuaire des projets ADA 2024 + Carte Autoroutière ADA 2022</p>
  </header>
  <div id="toolbar">
    <b>Axes</b><br>
    <div id="axisButtons"></div>
    <button onclick="showAll()">Afficher tout</button>
    <button onclick="exportPNG()">Exporter PNG</button>
  </div>
  <div id="map"></div>
  <div class="source">Les équipements AEO sont interpolés par ordre relatif. Ce ne sont pas des positions GPS exactes.</div>

<script>
const reseau = {reseau_json};
const littoral = {littoral_json};
const equipements = {equip_json};

const map = L.map('map', {{ zoomControl:true }}).setView([28.0, 2.7], 5);

function valueOrND(v) {{ return (v === null || v === undefined || v === "") ? "non disponible" : v; }}
function routeWeight(t) {{
  const s = String(t || "").toLowerCase();
  if (s.includes("autoroute")) return 6;
  if (s.includes("rocade")) return 5;
  if (s.includes("pénétrante") || s.includes("penetrante")) return 4;
  if (s.includes("liaison")) return 3;
  return 4;
}}
function tableFromProps(title, props, fields) {{
  let rows = fields.map(([label,key]) => `<tr><th>${{label}}</th><td>${{valueOrND(props[key])}}</td></tr>`).join("");
  return `<div style="font-family:Arial; width:360px;"><h4>${{title}}</h4><table>${{rows}}</table></div>`;
}}
function routePopup(feature) {{
  const p = feature.properties || {{}};
  return tableFromProps("Fiche route", p, [
    ["Code tracé","code_trace"], ["Nom du projet","nom_projet"], ["Nom complet","nom_complet"],
    ["Type","type"], ["Statut","statut"], ["Longueur officielle km","longueur_km"],
    ["Longueur calculée km","longueur_calculee_km"], ["Ville début","ville_debut"],
    ["Ville fin","ville_fin"], ["Wilayas","wilayas_traversees"], ["Échangeurs","nb_echangeurs"],
    ["Viaducs","nb_viaducs"], ["Tunnels","nb_tunnels"], ["Gares péage","nb_gares_peage"]
  ]);
}}
function equipPopup(feature) {{
  const p = feature.properties || {{}};
  return tableFromProps("Fiche équipement AEO", p, [
    ["Ordre","ordre"], ["Désignation","designation"], ["Type","type_equipement"],
    ["Équipements associés","equipements_associes"], ["District / linéaire","district_lineaire"],
    ["Méthode","position_methode"]
  ]) + `<p style="color:#9b1c1c;"><b>Position interpolée par ordre relatif. Ce n’est pas une position GPS exacte.</b></p>`;
}}

if (littoral.features && littoral.features.length > 0) {{
  L.geoJSON(littoral, {{
    style: {{ fillColor:"#e9efe8", color:"#8ca08d", weight:1, fillOpacity:.45 }}
  }}).addTo(map);
}}

const routeLayers = {{}};
const allRoutesLayer = L.layerGroup().addTo(map);

reseau.features.forEach(f => {{
  const code = valueOrND(f.properties.code_trace);
  const color = String(f.properties.hex || "#2f6f4e").startsWith("#") ? f.properties.hex : "#" + f.properties.hex;
  const layer = L.geoJSON(f, {{
    style: {{ color:color, weight:routeWeight(f.properties.type), opacity:.95 }},
    onEachFeature: function(feature, lyr) {{
      lyr.bindPopup(routePopup(feature));
      lyr.bindTooltip(`${{valueOrND(feature.properties.code_trace)}} — ${{valueOrND(feature.properties.nom_projet || feature.properties.nom_route)}}`);
    }}
  }});
  routeLayers[code] = routeLayers[code] || L.layerGroup();
  routeLayers[code].addLayer(layer);
  allRoutesLayer.addLayer(layer);
}});

const colors = ["red","blue","green","purple","orange","darkred","cadetblue","darkgreen"];
const typeColors = {{}};
equipements.features.forEach(f => {{
  const t = valueOrND(f.properties.type_equipement);
  if (!(t in typeColors)) typeColors[t] = colors[Object.keys(typeColors).length % colors.length];
  const c = f.geometry.coordinates;
  L.marker([c[1], c[0]]).bindPopup(equipPopup(f)).bindTooltip(`${{valueOrND(f.properties.ordre)}}. ${{valueOrND(f.properties.designation)}}`).addTo(map);
}});

function refreshAxisButtons() {{
  const container = document.getElementById("axisButtons");
  container.innerHTML = Object.keys(routeLayers).sort().map(code => `<button onclick="showOnly('${{code}}')">${{code}}</button>`).join("");
}}
function showOnly(code) {{
  Object.values(routeLayers).forEach(layer => map.removeLayer(layer));
  map.removeLayer(allRoutesLayer);
  if (routeLayers[code]) {{
    routeLayers[code].addTo(map);
    try {{ map.fitBounds(routeLayers[code].getBounds()); }} catch(e) {{}}
  }}
}}
function showAll() {{
  Object.values(routeLayers).forEach(layer => map.removeLayer(layer));
  allRoutesLayer.addTo(map);
  try {{ const b = allRoutesLayer.getBounds(); if (b.isValid()) map.fitBounds(b); }} catch(e) {{}}
}}
function exportPNG() {{
  html2canvas(document.getElementById("map")).then(canvas => {{
    const link = document.createElement("a");
    link.download = "carte_autoroutiere_ada.png";
    link.href = canvas.toDataURL("image/png");
    link.click();
  }});
}}
refreshAxisButtons();
showAll();
</script>
</body>
</html>
"""


# ============================================================
# Rapport et exports
# ============================================================

def count_missing_values(df: pd.DataFrame) -> Dict[str, int]:
    result = {}
    for col in df.columns:
        n = int(df[col].isna().sum())
        if n:
            result[str(col)] = n
    return result


def build_report(
    tables: Dict[str, Any],
    diag_gps: Dict[str, Any],
    diag_national: Dict[str, Any],
    diag_aeo: Dict[str, Any],
    routes_sans_trace: List[Dict[str, Any]]
) -> str:
    lines = []
    lines.append("# Rapport de contrôle — Carte autoroutière ADA")
    lines.append("")
    lines.append("## Feuilles détectées")
    lines.append(f"- Feuille routes : {tables['routes_sheet']}")
    lines.append(f"- Feuille GPS : {tables['gps_sheet']}")
    lines.append(f"- Feuille AEO : {tables['aeo_sheet']}")
    lines.append(f"- Feuille coordonnées : {tables.get('coords_sheet') or 'non détectée'}")
    lines.append("")
    lines.append("## Extraction")
    lines.append(f"- Tracés de routes générés : {diag_gps.get('nb_routes_tracees')}")
    lines.append(f"- Objets littoral générés : {diag_gps.get('nb_littoral_features')}")
    if diag_gps.get("littoral_sans_coordonnees"):
        lines.append("- Ligne littoral détectée sans coordonnées détaillées : littoral.geojson reste vide pour ne pas inventer de coordonnées.")
    lines.append(f"- Points GPS invalides ignorés : {diag_gps.get('invalid_points_gps')}")
    lines.append(f"- Lignes d'inventaire national : {diag_national.get('nb_routes_feuille_1')}")
    lines.append(f"- Lignes d'inventaire associées à au moins un tracé : {diag_national.get('nb_lignes_inventaire_associees')}")
    lines.append(f"- Lignes d'inventaire sans tracé associé : {diag_national.get('nb_routes_sans_trace')}")
    lines.append(f"- Équipements AEO réels filtrés 1→136 : {diag_aeo.get('nb_equipements_aeo_filtrees_1_136')}")
    lines.append(f"- Équipements AEO géolocalisés par interpolation : {diag_aeo.get('nb_equipements_aeo_geojson')}")
    lines.append("")
    lines.append("## Règle de positionnement AEO")
    lines.append("- Les équipements AEO sont placés par interpolation relative sur A3 inversée puis A2, dans l'ordre ouest vers est.")
    lines.append("- Ces positions ne sont pas des positions GPS exactes.")
    lines.append("- Aucune coordonnée externe n'est utilisée.")
    lines.append("")
    lines.append("## Jointures entre traces GPS et inventaire")
    for item in diag_national.get("rapport_jointure", []):
        lines.append(f"- {item['code_trace']} : {item['trace']} → {item['ligne_inventaire']} | score {item['score']} | {item['statut_jointure']}")
    lines.append("")
    lines.append("## Routes de l'inventaire sans tracé associé")
    if routes_sans_trace:
        for r in routes_sans_trace:
            lines.append(f"- {r.get('code_officiel_cellule', NON_DISPONIBLE)} — {r.get('nom_projet', NON_DISPONIBLE)}")
    else:
        lines.append("- Aucune ligne d'inventaire sans tracé associé.")
    lines.append("")
    lines.append("## Écarts de longueur signalés")
    ecarts = diag_national.get("ecarts_longueur", [])
    if ecarts:
        for e in ecarts:
            lines.append(
                f"- {e['code']} — {e['nom']} : officiel {e['longueur_officielle_km']} km, "
                f"calculé {e['longueur_calculee_km']} km, écart {e['ecart_pourcentage']} % ({e['niveau']})."
            )
    else:
        lines.append("- Aucun écart supérieur à 15 % détecté avec les données disponibles.")
    lines.append("")
    lines.append("## Valeurs manquantes")
    lines.append(f"- Feuille routes : {len(count_missing_values(tables['routes_df']))} colonnes avec valeurs manquantes.")
    lines.append(f"- Feuille GPS : {len(count_missing_values(tables['gps_df']))} colonnes avec valeurs manquantes.")
    lines.append(f"- Feuille AEO : {len(count_missing_values(tables['aeo_df']))} colonnes avec valeurs manquantes.")
    lines.append("")
    lines.append("## Contrôle final")
    lines.append("- Les valeurs absentes sont affichées comme 'non disponible'.")
    lines.append("- Les routes non associées sont listées dans routes_sans_trace.json.")
    lines.append("- Les équipements AEO sont bien signalés comme interpolés.")
    lines.append("- Aucune coordonnée absente du classeur n'a été inventée.")
    return "\n".join(lines)


def build_outputs_zip(files: Dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for filename, content in files.items():
            zf.writestr(filename, content)
    buffer.seek(0)
    return buffer.getvalue()


def process_workbook(xlsx_bytes: bytes) -> Dict[str, Any]:
    tables = load_workbook_tables(xlsx_bytes)
    reseau_geojson, littoral_geojson, diag_gps = build_reseau_geojson(tables["gps_df"])
    reseau_national_geojson, routes_sans_trace, diag_national = build_reseau_national(tables["routes_df"], reseau_geojson)
    equipements_aeo_geojson, diag_aeo = build_equipements_aeo_geojson(tables["aeo_df"], reseau_geojson)
    cities_df = extract_cities(tables.get("coords_df"))
    report_md = build_report(tables, diag_gps, diag_national, diag_aeo, routes_sans_trace)
    index_html = build_index_html(reseau_national_geojson, littoral_geojson, equipements_aeo_geojson)

    files = {
        "reseau.geojson": geojson_bytes(reseau_geojson),
        "littoral.geojson": geojson_bytes(littoral_geojson),
        "equipements_aeo.geojson": geojson_bytes(equipements_aeo_geojson),
        "reseau_national.geojson": geojson_bytes(reseau_national_geojson),
        "routes_sans_trace.json": json.dumps(routes_sans_trace, ensure_ascii=False, indent=2).encode("utf-8"),
        "index.html": index_html.encode("utf-8"),
        "rapport_controle.md": report_md.encode("utf-8"),
    }

    return {
        "tables": tables,
        "reseau_geojson": reseau_geojson,
        "littoral_geojson": littoral_geojson,
        "reseau_national_geojson": reseau_national_geojson,
        "equipements_aeo_geojson": equipements_aeo_geojson,
        "routes_sans_trace": routes_sans_trace,
        "diag_gps": diag_gps,
        "diag_national": diag_national,
        "diag_aeo": diag_aeo,
        "cities_df": cities_df,
        "report_md": report_md,
        "index_html": index_html,
        "files": files,
    }


# ============================================================
# Interface Streamlit
# ============================================================

st.title("🛣️ Réseau autoroutier national — Algérienne des Autoroutes")
st.caption("Application Streamlit pour extraire, contrôler et visualiser le réseau autoroutier algérien à partir du classeur Excel ADA.")

with st.sidebar:
    st.header("1. Import du fichier Excel")
    uploaded_file = st.file_uploader(
        "Importer le fichier Base_de_donnees_Autoroutes_Algerie_ADA__v8.xlsx",
        type=["xlsx", "xls"]
    )

    st.markdown("---")
    st.info(
        "L'application utilise uniquement les coordonnées présentes dans le classeur. "
        "Elle ne crée pas de coordonnées externes."
    )

if uploaded_file is None:
    st.warning("Veuillez importer le fichier Excel pour commencer.")
    st.stop()

xlsx_bytes = uploaded_file.getvalue()

try:
    result = process_workbook(xlsx_bytes)
except Exception as exc:
    st.error("Erreur pendant le traitement du fichier Excel.")
    st.exception(exc)
    st.stop()

tables = result["tables"]
reseau_geojson = result["reseau_geojson"]
littoral_geojson = result["littoral_geojson"]
reseau_national_geojson = result["reseau_national_geojson"]
equipements_aeo_geojson = result["equipements_aeo_geojson"]
routes_sans_trace = result["routes_sans_trace"]
diag_gps = result["diag_gps"]
diag_national = result["diag_national"]
diag_aeo = result["diag_aeo"]
cities_df = result["cities_df"]
report_md = result["report_md"]
files = result["files"]

tab1, tab2, tab3, tab4 = st.tabs([
    "📘 Données détectées",
    "🗺️ Carte interactive",
    "📦 Exports",
    "✅ Rapport de contrôle"
])

with tab1:
    st.subheader("Feuilles détectées")

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Routes", tables["routes_sheet"])
    c2.metric("GPS", tables["gps_sheet"])
    c3.metric("AEO", tables["aeo_sheet"])
    c4.metric("Coordonnées", tables.get("coords_sheet") or "non détectée")

    st.subheader("Indicateurs")
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Tracés routes", diag_gps["nb_routes_tracees"])
    k2.metric("Lignes inventaire associées", diag_national["nb_lignes_inventaire_associees"])
    k3.metric("Équipements AEO", diag_aeo["nb_equipements_aeo_geojson"])
    k4.metric("Littoral généré", diag_gps["nb_littoral_features"])

    if diag_gps.get("littoral_sans_coordonnees"):
        st.warning(
            "Le fichier v8 contient une ligne décrivant le littoral, mais pas les 37 coordonnées détaillées. "
            "L'application laisse donc littoral.geojson vide pour ne pas inventer de coordonnées."
        )

    st.subheader("Aperçu des tables")
    with st.expander("1-Toutes les autoroutes"):
        st.dataframe(tables["routes_df"], use_container_width=True)
    with st.expander("11-Tracés HTML (GPS)"):
        st.dataframe(tables["gps_df"], use_container_width=True)
    with st.expander("10-Diagramme AEO"):
        st.dataframe(tables["aeo_df"], use_container_width=True)
    if tables.get("coords_df") is not None:
        with st.expander("6-Coordonnées GPS"):
            st.dataframe(tables["coords_df"], use_container_width=True)

with tab2:
    st.subheader("Carte interactive")

    route_types = sorted({
        str(f["properties"].get("type"))
        for f in reseau_national_geojson["features"]
        if f["properties"].get("type") not in [None, NON_DISPONIBLE]
    })

    statuses = sorted({
        str(f["properties"].get("statut"))
        for f in reseau_national_geojson["features"]
        if f["properties"].get("statut") not in [None, NON_DISPONIBLE]
    })

    route_codes = sorted({
        str(f["properties"].get("code_trace"))
        for f in reseau_national_geojson["features"]
        if f["properties"].get("code_trace") not in [None, ""]
    })

    equipment_types = sorted({
        str(f["properties"].get("type_equipement"))
        for f in equipements_aeo_geojson["features"]
        if f["properties"].get("type_equipement") not in [None, NON_DISPONIBLE]
    })

    f1, f2, f3, f4 = st.columns(4)
    with f1:
        selected_types = st.multiselect("Type de route", route_types, default=route_types)
    with f2:
        selected_status = st.multiselect("Statut", statuses, default=statuses)
    with f3:
        selected_codes = st.multiselect("Axes", route_codes, default=route_codes)
    with f4:
        selected_equipment_types = st.multiselect("Type d'équipement AEO", equipment_types, default=equipment_types)

    add_light_tiles = st.checkbox("Ajouter un fond clair optionnel", value=False)

    selected_city = None
    if not cities_df.empty:
        city_names = ["Vue nationale"] + cities_df["ville"].astype(str).tolist()
        city_choice = st.selectbox("Recherche par ville", city_names)
        if city_choice != "Vue nationale":
            row = cities_df[cities_df["ville"].astype(str) == city_choice].iloc[0]
            selected_city = {
                "ville": row["ville"],
                "longitude": row["longitude"],
                "latitude": row["latitude"],
            }

    filtered_routes, filtered_equips = filter_geojson(
        reseau_national_geojson,
        equipements_aeo_geojson,
        selected_types,
        selected_status,
        selected_codes,
        selected_equipment_types,
    )

    total_length = 0.0
    for f in filtered_routes["features"]:
        val = to_float(f["properties"].get("longueur_km"))
        if val:
            total_length += val

    m1, m2, m3 = st.columns(3)
    m1.metric("Routes affichées", len(filtered_routes["features"]))
    m2.metric("Linéaire officiel filtré", f"{total_length:,.1f} km".replace(",", " "))
    m3.metric("Équipements AEO affichés", len(filtered_equips["features"]))

    fmap = build_folium_map(
        filtered_routes,
        littoral_geojson,
        filtered_equips,
        selected_city=selected_city,
        add_light_tiles=add_light_tiles,
    )

    st_folium(fmap, width=None, height=720, returned_objects=[])

    st.caption(
        "Source : Annuaire des projets ADA 2024 + Carte Autoroutière ADA 2022. "
        "Les équipements AEO sont positionnés par interpolation relative."
    )

with tab3:
    st.subheader("Fichiers générés")

    col_a, col_b = st.columns(2)
    with col_a:
        st.download_button(
            "Télécharger tous les fichiers ZIP",
            data=build_outputs_zip(files),
            file_name="ada_carte_autoroutiere_outputs.zip",
            mime="application/zip"
        )
    with col_b:
        st.download_button(
            "Télécharger index.html",
            data=files["index.html"],
            file_name="index.html",
            mime="text/html"
        )

    for filename, content in files.items():
        mime = "application/json" if filename.endswith((".json", ".geojson")) else "text/plain"
        if filename.endswith(".html"):
            mime = "text/html"
        st.download_button(
            f"Télécharger {filename}",
            data=content,
            file_name=filename,
            mime=mime
        )

with tab4:
    st.subheader("Rapport de contrôle")
    st.markdown(report_md)

    if routes_sans_trace:
        st.warning("Certaines lignes de l'inventaire n'ont pas de tracé associé.")
        st.dataframe(pd.DataFrame(routes_sans_trace), use_container_width=True)

    if diag_national.get("rapport_jointure"):
        with st.expander("Rapport de jointure détaillé"):
            st.dataframe(pd.DataFrame(diag_national["rapport_jointure"]), use_container_width=True)

    if diag_national.get("ecarts_longueur"):
        st.warning("Des écarts de longueur supérieurs à 15 % ont été détectés.")
        st.dataframe(pd.DataFrame(diag_national["ecarts_longueur"]), use_container_width=True)

st.markdown("---")
st.caption("Application générée pour un usage académique, SIG et institutionnel. Aucune coordonnée externe n'est inventée.")
