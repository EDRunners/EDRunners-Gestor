import os
import re
from datetime import datetime
from urllib.parse import urlparse, parse_qs, unquote

import gspread
import pandas as pd
import streamlit as st
from google.oauth2.service_account import Credentials

st.set_page_config(page_title="EDRunners · Capturador y Cola", page_icon="📦", layout="wide")

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

SHEET_NAME = os.getenv("EDRUNNERS_SHEET_NAME", "EDRunners")
HOJA_PRODUCTOS = "productos"
HOJA_COLA = "COLA_PENDIENTE"

PREFIJOS_CATEGORIA = {
    "celular": "CEL",
    "computacion": "COM",
    "electronica": "ELE",
    "gaming": "GAM",
    "tv": "TVX",
    "camara": "CAM",
    "faro led": "FAR",
    "belleza": "BEL",
    "ventiladores": "VEN",
    "herramientas": "HER",
    "bolsos": "BOL",
    "motocicleta": "MOT",
    "quincalleria": "QUI",
    "juguetes": "JUG",
    "jueguetes": "JUG",
    "mascaras": "MAS",
    "hogar": "HOG",
    "accesorio": "ACC",
}


def conectar_sheets():
    if "gcp_service_account" in st.secrets:
        creds_info = dict(st.secrets["gcp_service_account"])
        creds = Credentials.from_service_account_info(creds_info, scopes=SCOPES)
    else:
        creds_path = os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "credentials.json")
        creds = Credentials.from_service_account_file(creds_path, scopes=SCOPES)

    client = gspread.authorize(creds)
    spreadsheet = client.open(SHEET_NAME)
    ws_prod = spreadsheet.worksheet(HOJA_PRODUCTOS)
    try:
        ws_cola = spreadsheet.worksheet(HOJA_COLA)
    except gspread.WorksheetNotFound:
        ws_cola = spreadsheet.add_worksheet(title=HOJA_COLA, rows=200, cols=15)
        ws_cola.append_row([
            "ID_Lote", "Fecha", "Estado", "Origen_Foto", "URL_Borrador", "URL_Final",
            "Costo", "Proveedor", "Notas_Campo", "Nombre_IA", "Specs_IA", "Desc_IA"
        ])
    return spreadsheet, ws_prod, ws_cola


def parse_num(val, default=0.0):
    if val is None:
        return default
    s = str(val).strip().replace("$", "").replace("Bs", "").replace(" ", "")
    if not s:
        return default
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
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
    if not u:
        return ""
    if "wsrv.nl" in u:
        parsed = urlparse(u)
        qs = parse_qs(parsed.query)
        if "url" in qs and qs["url"]:
            u = unquote(qs["url"][0]).strip()
    if u.startswith("http://") or u.startswith("https://"):
        return u
    return ""


def obtener_tasa_actual(ws_prod, fallback=947.5):
    try:
        val = ws_prod.acell("S2").value
        tasa = parse_num(val, default=0.0)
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
        orden_val = int(parse_num(row[0] if len(row) > 0 else 0, default=0))
        if orden_val > max_orden:
            max_orden = orden_val
        id_val = (row[1] if len(row) > 1 else "").strip().upper()
        if id_val:
            ids_existentes.add(id_val)

    nuevo_orden = max_orden + 1
    cat_norm = (categoria or "producto").strip().lower()
    prefijo = PREFIJOS_CATEGORIA.get(cat_norm)
    if not prefijo:
        letras = re.sub(r"[^A-Z]", "", cat_norm.upper())[:3]
        prefijo = letras.ljust(3, "X") if letras else "PRD"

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
        item = {
            headers[i] if i < len(headers) else f"col_{i}": (row[i].strip() if i < len(row) else "")
            for i in range(max(len(headers), len(row)))
        }
        item["_row_num"] = idx
        filas.append(item)
    return headers, filas


def actualizar_lote_en_cola(ws_cola, cola_headers, row_num, nuevo_nombre, nueva_desc, nuevo_costo):
    """Actualiza Nombre_IA, Desc_IA y Costo en la fila correspondiente de COLA_PENDIENTE."""
    actualizados = []
    if "Nombre_IA" in cola_headers:
        col = cola_headers.index("Nombre_IA") + 1
        ws_cola.update_cell(row_num, col, nuevo_nombre.strip())
        actualizados.append("Nombre_IA")
    if "Desc_IA" in cola_headers:
        col = cola_headers.index("Desc_IA") + 1
        ws_cola.update_cell(row_num, col, nueva_desc.strip())
        actualizados.append("Desc_IA")
    if "Costo" in cola_headers:
        col = cola_headers.index("Costo") + 1
        ws_cola.update_cell(row_num, col, round(parse_num(nuevo_costo, default=0.0), 2))
        actualizados.append("Costo")
    return actualizados


def traspasar_lote_a_productos(
    ws_prod,
    ws_cola,
    cola_headers,
    item,
    categoria,
    utilidad,
    stock,
    etiqueta,
    tasa,
    imagenes_extra="",
    relacionados="",
    amazon_link="",
    marcar_estado="EN_CATALOGO",
):
    orden, id_producto = siguiente_orden_e_id(ws_prod, categoria)

    nombre = (item.get("Nombre_IA") or item.get("Notas_Campo") or item.get("ID_Lote") or "Producto EDRunners").strip()
    especificaciones = (item.get("Specs_IA") or "").strip()
    descripcion = (item.get("Desc_IA") or item.get("Notas_Campo") or "").strip()

    costo_usd = round(parse_num(item.get("Costo"), default=0.0), 2)
    util_num = round(parse_num(utilidad, default=0.0), 2)
    precio_detal = round(costo_usd + util_num, 2)
    precio_mayor = round(precio_detal * 0.90, 2)
    precio = precio_detal
    precio_bs = round(precio * tasa, 2)

    img_final = limpiar_url_imagen(item.get("URL_Final"))
    img_borrador = limpiar_url_imagen(item.get("URL_Borrador"))
    imagen_url = img_final or img_borrador

    cat_limpia = (categoria or "electronica").strip().lower()
    stock_limpio = str(stock).strip().lower() if stock else "disponible"
    etiqueta_limpia = str(etiqueta).strip().lower()

    fila_productos = [
        orden,
        id_producto,
        nombre,
        cat_limpia,
        especificaciones,
        costo_usd,
        util_num,
        precio_detal,
        precio_mayor,
        precio,
        precio_bs,
        stock_limpio,
        etiqueta_limpia,
        imagen_url,
        imagenes_extra.strip(),
        descripcion,
        relacionados.strip(),
        amazon_link.strip(),
    ]

    ws_prod.append_row(fila_productos, value_input_option="USER_ENTERED")

    if ws_cola is not None and "Estado" in cola_headers:
        col_estado = cola_headers.index("Estado") + 1
        ws_cola.update_cell(item["_row_num"], col_estado, marcar_estado)

    return orden, id_producto


def main():
    st.title("EDRunners · Capturador y Traspaso a Catálogo")

    try:
        _, ws_prod, ws_cola = conectar_sheets()
    except Exception as e:
        st.error(f"Error conectando a Google Sheets: {e}")
        st.stop()

    tasa_sheet = obtener_tasa_actual(ws_prod, fallback=947.5)

    with st.sidebar:
        st.header("Configuración")
        tasa_bs = st.number_input("Tasa Bs / USD", min_value=1.0, value=float(tasa_sheet), step=0.5)
        st.caption(f"Tasa detectada en productos!S2: {tasa_sheet}")

    tab_cola, tab_manual = st.tabs(["📥 Cola Pendiente → productos", "➕ Captura Manual"])

    with tab_cola:
        cola_headers, filas_cola = leer_cola_con_filas(ws_cola)
        if not filas_cola:
            st.info("No hay registros en COLA_PENDIENTE.")
        else:
            estados_disp = sorted({f.get("Estado", "") for f in filas_cola if f.get("Estado", "")})
            filtro_estado = st.multiselect(
                "Filtrar por estado",
                options=estados_disp,
                default=[e for e in estados_disp if e == "LISTO_PARA_CATALOGO"] or estados_disp,
            )

            filtradas = [
                f for f in filas_cola
                if (not filtro_estado or f.get("Estado", "") in filtro_estado)
            ]

            df_preview = pd.DataFrame([
                {
                    "Fila": f["_row_num"],
                    "ID_Lote": f.get("ID_Lote", ""),
                    "Fecha": f.get("Fecha", ""),
                    "Estado": f.get("Estado", ""),
                    "Nombre_IA": f.get("Nombre_IA", ""),
                    "Costo": f.get("Costo", ""),
                    "URL_Final": f.get("URL_Final", ""),
                }
                for f in filtradas
            ])
            st.dataframe(df_preview, use_container_width=True, hide_index=True)

            if filtradas:
                opciones = {
                    f"{f.get('ID_Lote', 'SIN-LOTE')} · {f.get('Nombre_IA') or f.get('Notas_Campo') or 'Sin nombre'} (fila {f['_row_num']})": f
                    for f in filtradas
                }
                seleccion_label = st.selectbox("Selecciona el lote a editar o traspasar", list(opciones.keys()))
                item_sel = opciones[seleccion_label]
                row_key = item_sel["_row_num"]

                img_preview = limpiar_url_imagen(item_sel.get("URL_Final")) or limpiar_url_imagen(item_sel.get("URL_Borrador"))
                c1, c2 = st.columns([1, 2])
                with c1:
                    if img_preview:
                        st.image(img_preview, use_container_width=True)
                    else:
                        st.warning("Sin URL de imagen válida en el lote.")
                with c2:
                    st.write(f"**Estado actual:** `{item_sel.get('Estado', '')}`")
                    st.write(f"**Specs IA:** {item_sel.get('Specs_IA', '')}")

                    # Formulario de edición de Nombre, Descripción y Costo en COLA_PENDIENTE
                    with st.form(f"form_editar_cola_{row_key}"):
                        st.subheader("✏️ Editar Nombre, Descripción y Costo")
                        edit_nombre = st.text_input(
                            "Nombre (Nombre_IA)",
                            value=item_sel.get("Nombre_IA") or item_sel.get("Notas_Campo") or "",
                        )
                        edit_desc = st.text_area(
                            "Descripción (Desc_IA)",
                            value=item_sel.get("Desc_IA") or item_sel.get("Notas_Campo") or "",
                            height=110,
                        )
                        edit_costo = st.number_input(
                            "Costo USD (Costo)",
                            min_value=0.0,
                            value=float(parse_num(item_sel.get("Costo"), default=0.0)),
                            step=0.5,
                        )
                        guardar_edit_btn = st.form_submit_button("💾 Guardar cambios en cola")

                    if guardar_edit_btn:
                        try:
                            cols_act = actualizar_lote_en_cola(
                                ws_cola=ws_cola,
                                cola_headers=cola_headers,
                                row_num=row_key,
                                nuevo_nombre=edit_nombre,
                                nueva_desc=edit_desc,
                                nuevo_costo=edit_costo,
                            )
                            st.success(f"Cambios guardados en la fila {row_key} ({', '.join(cols_act)}).")
                            st.rerun()
                        except Exception as e:
                            st.error(f"Error al guardar cambios en cola: {e}")

                st.divider()

                with st.form("form_traspaso_cola"):
                    col_a, col_b, col_c, col_d = st.columns(4)
                    with col_a:
                        categoria = st.selectbox("Categoría (productos.D)", sorted(PREFIJOS_CATEGORIA.keys()), index=3)
                    with col_b:
                        utilidad = st.number_input("Utilidad USD (G)", min_value=0.0, value=6.0, step=0.5)
                    with col_c:
                        stock = st.text_input("Stock (L)", value="disponible")
                    with col_d:
                        etiqueta = st.selectbox("Etiqueta (M)", ["", "nuevo", "oferta", "top"], index=0)

                    col_e, col_f, col_g = st.columns(3)
                    with col_e:
                        imagenes_extra = st.text_input("Imágenes extra (O)", value="")
                    with col_f:
                        relacionados = st.text_input("Relacionados (Q)", value="")
                    with col_g:
                        amazon_link = st.text_input("Amazon link (R)", value="")

                    pass_btn = st.form_submit_button("🚀 Pasar a catálogo (productos)", type="primary")

                if pass_btn:
                    try:
                        # Usa siempre el valor actual (ya editado si se guardó antes)
                        orden_creado, id_creado = traspasar_lote_a_productos(
                            ws_prod=ws_prod,
                            ws_cola=ws_cola,
                            cola_headers=cola_headers,
                            item=item_sel,
                            categoria=categoria,
                            utilidad=utilidad,
                            stock=stock,
                            etiqueta=etiqueta,
                            tasa=tasa_bs,
                            imagenes_extra=imagenes_extra,
                            relacionados=relacionados,
                            amazon_link=amazon_link,
                            marcar_estado="EN_CATALOGO",
                        )
                        st.success(f"Traspasado a `productos` como **{id_creado}** (orden `{orden_creado}`) y marcado como `EN_CATALOGO` en `COLA_PENDIENTE`.")
                    except Exception as e:
                        st.error(f"Error al traspasar: {e}")

    with tab_manual:
        with st.form("form_manual_productos"):
            nombre_m = st.text_input("Nombre")
            cat_m = st.selectbox("Categoría", sorted(PREFIJOS_CATEGORIA.keys()), key="cat_m")
            specs_m = st.text_area("Especificaciones")
            desc_m = st.text_area("Descripción")
            c1, c2, c3 = st.columns(3)
            with c1:
                costo_m = st.number_input("Costo USD", min_value=0.0, value=10.0, step=0.5)
            with c2:
                util_m = st.number_input("Utilidad USD", min_value=0.0, value=6.0, step=0.5)
            with c3:
                stock_m = st.text_input("Stock", value="disponible")
            img_m = st.text_input("URL Imagen principal")
            submit_m = st.form_submit_button("Guardar directo en productos")

        if submit_m:
            if not nombre_m.strip():
                st.warning("El nombre es obligatorio.")
            else:
                try:
                    item_manual = {
                        "ID_Lote": f"MAN-{datetime.now().strftime('%Y%m%d%H%M%S')}",
                        "Nombre_IA": nombre_m.strip(),
                        "Specs_IA": specs_m.strip(),
                        "Desc_IA": desc_m.strip(),
                        "Costo": costo_m,
                        "URL_Final": img_m.strip(),
                    }
                    orden_creado, id_creado = traspasar_lote_a_productos(
                        ws_prod=ws_prod,
                        ws_cola=None,
                        cola_headers=[],
                        item=item_manual,
                        categoria=cat_m,
                        utilidad=util_m,
                        stock=stock_m,
                        etiqueta="",
                        tasa=tasa_bs,
                        marcar_estado="EN_CATALOGO",
                    )
                    st.success(f"Guardado en `productos` como **{id_creado}** (orden `{orden_creado}`).")
                except Exception as e:
                    st.error(f"Error al guardar: {e}")


if __name__ == "__main__":
    main()
