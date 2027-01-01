import os
import re
from datetime import datetime
from urllib.parse import urlparse, parse_qs, unquote

import gspread
import pandas as pd
import streamlit as st
from google.oauth2.service_account import Credentials

st.set_page_config(page_title="EDRunners · Gestor de Catálogo", page_icon="📦", layout="wide")

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

SHEET_NAME = os.getenv("EDRUNNERS_SHEET_NAME", "EDRunners")
HOJA_PRODUCTOS = "productos"
HOJA_COLA = "COLA_PENDIENTE"

PREFIJOS_CATEGORIA = {
    "celular": "CEL", "computacion": "COM", "electronica": "ELE", "gaming": "GAM",
    "tv": "TVX", "camara": "CAM", "faro led": "FAR", "belleza": "BEL",
    "ventiladores": "VEN", "herramientas": "HER", "bolsos": "BOL", "motocicleta": "MOT",
    "quincalleria": "QUI", "juguetes": "JUG", "jueguetes": "JUG", "mascaras": "MAS",
    "hogar": "HOG", "accesorio": "ACC",
}


def conectar_sheets():
    if "gcp_service_account" in st.secrets:
        creds = Credentials.from_service_account_info(dict(st.secrets["gcp_service_account"]), scopes=SCOPES)
    else:
        creds = Credentials.from_service_account_file(os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "credentials.json"), scopes=SCOPES)
    client = gspread.authorize(creds)
    ss = client.open(SHEET_NAME)
    ws_prod = ss.worksheet(HOJA_PRODUCTOS)
    ws_cola = ss.worksheet(HOJA_COLA)
    return ss, ws_prod, ws_cola


def parse_num(val, default=0.0):
    if val is None:
        return default
    s = str(val).strip().replace("$", "").replace("Bs", "").replace(" ", "")
    if not s:
        return default
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".") if s.rfind(",") > s.rfind(".") else s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return default


def limpiar_url_imagen(url):
    if not url:
        return ""
    u = str(url).strip().rstrip(",")
    if "wsrv.nl" in u:
        qs = parse_qs(urlparse(u).query)
        if "url" in qs and qs["url"]:
            u = unquote(qs["url"][0]).strip()
    return u if (u.startswith("http://") or u.startswith("https://")) else ""


def obtener_tasa_actual(ws_prod, fallback=947.5):
    try:
        tasa = parse_num(ws_prod.acell("S2").value, default=0.0)
        return tasa if tasa > 0 else fallback
    except Exception:
        return fallback


def siguiente_orden_e_id(ws_prod, categoria):
    records = ws_prod.get_all_values()
    max_orden = 0
    ids_existentes = set()
    for row in records[1:]:
        if not row:
            continue
        max_orden = max(max_orden, int(parse_num(row[0] if len(row) > 0 else 0, default=0)))
        id_val = (row[1] if len(row) > 1 else "").strip().upper()
        if id_val:
            ids_existentes.add(id_val)

    nuevo_orden = max_orden + 1
    cat_norm = (categoria or "producto").strip().lower()
    prefijo = PREFIJOS_CATEGORIA.get(cat_norm) or (re.sub(r"[^A-Z]", "", cat_norm.upper())[:3].ljust(3, "X") or "PRD")
    candidato = f"{prefijo}-{nuevo_orden:03d}"
    offset = 0
    while candidato in ids_existentes:
        offset += 1
        candidato = f"{prefijo}-{nuevo_orden + offset:03d}"
    return nuevo_orden, candidato


def leer_cola_con_filas(ws_cola):
    valores = ws_cola.get_all_values()
    if not valores:
        return [], []
    headers = [h.strip() for h in valores[0]]
    filas = []
    for idx, row in enumerate(valores[1:], start=2):
        if not any(c.strip() for c in row):
            continue
        item = {headers[i] if i < len(headers) else f"col_{i}": (row[i].strip() if i < len(row) else "") for i in range(max(len(headers), len(row)))}
        item["_row_num"] = idx
        filas.append(item)
    return headers, filas


def actualizar_lote_en_cola(ws_cola, cola_headers, row_num, nuevo_nombre, nueva_desc, nuevo_costo, nuevas_specs):
    updates = {
        "Nombre_IA": nuevo_nombre.strip(),
        "Desc_IA": nueva_desc.strip(),
        "Costo": round(parse_num(nuevo_costo, default=0.0), 2),
        "Specs_IA": nuevas_specs.strip(),
    }
    actualizados = []
    for col_name, val in updates.items():
        if col_name in cola_headers:
            ws_cola.update_cell(row_num, cola_headers.index(col_name) + 1, val)
            actualizados.append(col_name)
    return actualizados


def traspasar_a_productos(ws_prod, ws_cola, cola_headers, item, categoria, utilidad, stock, etiqueta, tasa, imagenes_extra="", relacionados="", amazon_link="", marcar_estado="EN_CATALOGO"):
    orden, id_producto = siguiente_orden_e_id(ws_prod, categoria)
    nombre = (item.get("Nombre_IA") or item.get("Notas_Campo") or item.get("ID_Lote") or "Producto EDRunners").strip()
    especificaciones = (item.get("Specs_IA") or "").strip()
    descripcion = (item.get("Desc_IA") or item.get("Notas_Campo") or "").strip()

    costo_usd = round(parse_num(item.get("Costo"), default=0.0), 2)
    util_num = round(parse_num(utilidad, default=0.0), 2)
    precio_detal = round(costo_usd + util_num, 2)
    precio_mayor = round(precio_detal * 0.90, 2)
    precio_bs = round(precio_detal * tasa, 2)

    imagen_url = limpiar_url_imagen(item.get("URL_Final")) or limpiar_url_imagen(item.get("URL_Borrador"))

    fila = [
        orden, id_producto, nombre, (categoria or "electronica").strip().lower(),
        especificaciones, costo_usd, util_num, precio_detal, precio_mayor,
        precio_detal, precio_bs, (stock or "disponible").strip().lower(),
        (etiqueta or "").strip().lower(), imagen_url, imagenes_extra.strip(),
        descripcion, relacionados.strip(), amazon_link.strip(),
    ]
    ws_prod.append_row(fila, value_input_option="USER_ENTERED")

    if ws_cola is not None and "Estado" in cola_headers:
        ws_cola.update_cell(item["_row_num"], cola_headers.index("Estado") + 1, marcar_estado)
    return orden, id_producto


def main():
    st.title("EDRunners · Gestor de Catálogo (Cola → productos)")
    try:
        _, ws_prod, ws_cola = conectar_sheets()
    except Exception as e:
        st.error(f"Error conectando a Google Sheets: {e}")
        st.stop()

    tasa_sheet = obtener_tasa_actual(ws_prod, fallback=947.5)
    with st.sidebar:
        st.header("Configuración")
        tasa_bs = st.number_input("Tasa Bs / USD", min_value=1.0, value=float(tasa_sheet), step=0.5)
        st.caption(f"Tasa en productos!S2: {tasa_sheet}")

    tab_cola, tab_manual = st.tabs(["📥 Cola Pendiente → productos", "➕ Alta Manual en productos"])

    with tab_cola:
        cola_headers, filas_cola = leer_cola_con_filas(ws_cola)
        if not filas_cola:
            st.info("No hay registros en COLA_PENDIENTE.")
        else:
            estados = sorted({f.get("Estado", "") for f in filas_cola if f.get("Estado", "")})
            filtro = st.multiselect("Filtrar por estado", estados, default=[e for e in estados if e == "LISTO_PARA_CATALOGO"] or estados)
            filtradas = [f for f in filas_cola if not filtro or f.get("Estado", "") in filtro]

            st.dataframe(pd.DataFrame([{
                "Fila": f["_row_num"], "ID_Lote": f.get("ID_Lote", ""), "Estado": f.get("Estado", ""),
                "Origen": f.get("Origen_Foto", ""), "Nombre_IA": f.get("Nombre_IA", ""),
                "Costo": f.get("Costo", ""), "URL_Final": f.get("URL_Final", ""),
            } for f in filtradas]), use_container_width=True, hide_index=True)

            if filtradas:
                opciones = {f"{f.get('ID_Lote','SIN-LOTE')} · {f.get('Nombre_IA') or f.get('Notas_Campo') or 'Sin nombre'} (fila {f['_row_num']})": f for f in filtradas}
                item_sel = opciones[st.selectbox("Selecciona el lote", list(opciones.keys()))]
                row_key = item_sel["_row_num"]

                img_preview = limpiar_url_imagen(item_sel.get("URL_Final")) or limpiar_url_imagen(item_sel.get("URL_Borrador"))
                c1, c2 = st.columns([1, 2])
                with c1:
                    if img_preview:
                        st.image(img_preview, use_container_width=True)
                    else:
                        st.warning("Sin URL pública de imagen (súbela desde capturador.html).")
                with c2:
                    st.write(f"**Estado:** `{item_sel.get('Estado','')}` · **Origen:** `{item_sel.get('Origen_Foto','')}`")
                    with st.form(f"edit_cola_{row_key}"):
                        st.subheader("✏️ Editar en COLA_PENDIENTE")
                        edit_nombre = st.text_input("Nombre (Nombre_IA)", value=item_sel.get("Nombre_IA") or item_sel.get("Notas_Campo") or "")
                        edit_specs = st.text_input("Especificaciones (Specs_IA)", value=item_sel.get("Specs_IA") or "")
                        edit_desc = st.text_area("Descripción (Desc_IA)", value=item_sel.get("Desc_IA") or item_sel.get("Notas_Campo") or "", height=95)
                        edit_costo = st.number_input("Costo USD", min_value=0.0, value=float(parse_num(item_sel.get("Costo"), 0.0)), step=0.5)
                        if st.form_submit_button("💾 Guardar cambios en cola"):
                            cols_act = actualizar_lote_en_cola(ws_cola, cola_headers, row_key, edit_nombre, edit_desc, edit_costo, edit_specs)
                            st.success(f"Actualizado ({', '.join(cols_act)}).")
                            st.rerun()

                st.divider()
                with st.form("traspaso_cola"):
                    col_a, col_b, col_c, col_d = st.columns(4)
                    with col_a: categoria = st.selectbox("Categoría", sorted(PREFIJOS_CATEGORIA.keys()), index=3)
                    with col_b: utilidad = st.number_input("Utilidad USD", min_value=0.0, value=6.0, step=0.5)
                    with col_c: stock = st.text_input("Stock", value="disponible")
                    with col_d: etiqueta = st.selectbox("Etiqueta", ["", "nuevo", "oferta", "top"], index=0)
                    col_e, col_f, col_g = st.columns(3)
                    with col_e: imagenes_extra = st.text_input("Imágenes extra", value="")
                    with col_f: relacionados = st.text_input("Relacionados", value="")
                    with col_g: amazon_link = st.text_input("Amazon link", value="")
                    if st.form_submit_button("🚀 Pasar a catálogo (productos)", type="primary"):
                        orden, id_prod = traspasar_a_productos(ws_prod, ws_cola, cola_headers, item_sel, categoria, utilidad, stock, etiqueta, tasa_bs, imagenes_extra, relacionados, amazon_link)
                        st.success(f"Traspasado como **{id_prod}** (orden `{orden}`).")

    with tab_manual:
        with st.form("manual_prod"):
            nombre_m = st.text_input("Nombre")
            cat_m = st.selectbox("Categoría", sorted(PREFIJOS_CATEGORIA.keys()), key="cat_m")
            specs_m = st.text_area("Especificaciones")
            desc_m = st.text_area("Descripción")
            c1, c2, c3 = st.columns(3)
            with c1: costo_m = st.number_input("Costo USD", min_value=0.0, value=10.0, step=0.5)
            with c2: util_m = st.number_input("Utilidad USD", min_value=0.0, value=6.0, step=0.5)
            with c3: stock_m = st.text_input("Stock", value="disponible")
            img_m = st.text_input("URL Imagen principal (https://...)")
            if st.form_submit_button("Guardar directo en productos"):
                if not nombre_m.strip():
                    st.warning("El nombre es obligatorio.")
                else:
                    item_m = {"ID_Lote": f"MAN-{datetime.now().strftime('%Y%m%d%H%M%S')}", "Nombre_IA": nombre_m.strip(), "Specs_IA": specs_m.strip(), "Desc_IA": desc_m.strip(), "Costo": costo_m, "URL_Final": img_m.strip()}
                    orden, id_prod = traspasar_a_productos(ws_prod, None, [], item_m, cat_m, util_m, stock_m, "", tasa_bs)
                    st.success(f"Guardado como **{id_prod}** (orden `{orden}`).")


if __name__ == "__main__":
    main()
