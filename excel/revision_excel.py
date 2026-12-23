from openpyxl import load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.comments import Comment
from datetime import datetime
from pathlib import Path
from excel.validacion import buscar_columnas, ErrorExcel
from config import CARPETA_SALIDA

# costantes de estilos para trabajar el excel
LETRA_NEGRITA = Font(bold=True)
LINEA = Side(style="thin")
BORDE = Border(left=LINEA, right=LINEA, top=LINEA, bottom=LINEA)
ROJO = PatternFill("solid", fgColor="F8CBAD")
VERDE = PatternFill("solid", fgColor="C6EFCE")   
AMARILLO = PatternFill("solid", fgColor="FFE699")
CELESTE = PatternFill("solid", fgColor="DDEBF7")
TITULOS = PatternFill("solid", fgColor="FFDE21")

def comentario_revision(celda,mensaje):
    #Validamos si tiene comentario, si tiene se "\n" abajo
    if celda.comment:
        texto = celda.comment.text + "\n" + mensaje 
    else:
        texto = mensaje

    comentario = Comment(texto, "Automatizacion")
    comentario.width = 300
    comentario.height = 100
    celda.comment = comentario


def columna_del_error(mensaje, columnas):
    #segun como empieza el mensaje se sabe en que columna pintar
    if mensaje.startswith("Origen:"):
        return columnas["origen"]
    elif mensaje.startswith("Destino:") or "destinos" in mensaje:
        return columnas["destino"]
    elif mensaje.startswith("Expiración:"):
        return columnas.get("expiracion", columnas["puertos"])
    else:
        return columnas["puertos"]

def marcar_celdas_error(solicitudes, hoja):
    columnas = buscar_columnas(hoja)
    for aux in solicitudes:
        fila = aux["fila_excel"]

        #AVISO (agregar puerto o ya permitida): se pinta toda la fila de datos
        if aux["estado"] == "AVISO" and aux["advertencias"]:
            for columna in columnas.values():
                hoja.cell(fila, columna).fill = CELESTE
            celda = hoja.cell(fila, columnas["puertos"])
            comentario_revision(celda, "AVISO: " + "\n".join(aux["advertencias"]))
        else:
            for warning in aux["advertencias"]:
                celda = hoja.cell(fila, columna_del_error(warning, columnas))
                celda.fill = AMARILLO
                comentario_revision(celda, "WARNING: " + warning)

        #ticket en uso: el problema es de toda la fila, se pintan origen, destino, puertos y fecha
        if aux.get("ticket_en_uso"):
            for columna in columnas.values():
                hoja.cell(fila, columna).fill = ROJO

        for error in aux["errores"]:
            celda = hoja.cell(fila, columna_del_error(error, columnas))
            celda.fill = ROJO
            comentario_revision(celda, "ERROR: " + error)
            
def aplicar_bordes(hoja, fila_inicio, fila_fin):
    for fila in range(fila_inicio, fila_fin + 1):  
        for columna in (14, 15):                        
            hoja.cell(fila, columna).border = BORDE

def color_revision(solicitudes, hoja):
    #Aplicamos parametros en los titulos(colores,letras negras)
    titulo_estado = hoja.cell(3, 14, "ESTADOS")
    titulo_estado.fill = TITULOS
    titulo_estado.font = LETRA_NEGRITA

    titulo_revision = hoja.cell(3, 15, "REVISION")  
    titulo_revision.fill = TITULOS
    titulo_revision.font = LETRA_NEGRITA

    #Asignamos colores segun sus estados
    for aux in solicitudes:
        fila = aux["fila_excel"]
        if aux["estado"] == "REVISAR":
            texto = "REVISAR"
            color = ROJO
        elif aux["estado"] == "WARNING":
            texto = "WARNING"
            color = AMARILLO
        elif aux["estado"] == "AVISO":
            texto = "AVISO"
            color = CELESTE
        else:
            texto = "OK"
            color = VERDE
        celda_color = hoja.cell(fila, 14, texto)
        celda_color.fill = color
        celda_color.font = LETRA_NEGRITA


def revision_errores(solicitudes, hoja):
    #Alargamos la columna "O" para ingresar texto
    hoja.column_dimensions["O"].width = 70

    #Comentamos segun su estado del error
    for aux in solicitudes:
        fila = aux["fila_excel"]
        mensajes = []
        if aux["estado"] in ("VALIDADA", "AVISO") and aux.get("interfaces"):     
            mensajes.append(f"Regla en {aux.get('vdom')}: {aux['interfaces']}")
        for error in aux["errores"]:
            mensajes.append("ERROR: "+ error)

        for warning in aux["advertencias"]:
            if aux["estado"] == "AVISO":
                mensajes.append("AVISO: " + warning)
            else:
                mensajes.append("WARNING: " + warning)

        texto = "\n".join(mensajes)
        celda = hoja.cell(fila, 15, texto)
        celda.alignment = Alignment(wrap_text=True, horizontal="left")

             
def generar_excel(ruta_excel, solicitudes, ticket):
    
    libro = load_workbook(ruta_excel)
    hoja = libro.worksheets[0]
    if not solicitudes:
        celda = hoja.cell(4, 5, "EXCEL VACIO")
        celda.fill = ROJO
        celda.font = LETRA_NEGRITA
        mensaje = hoja.cell(4, 6, "No se encontro informacion en las filas de Origen, Destino o Puertos")
        mensaje.alignment = Alignment(wrap_text=True, horizontal="left")

        CARPETA_SALIDA.mkdir(exist_ok=True)
        ruta = Path(ruta_excel)
        salida = CARPETA_SALIDA / f"{ruta.stem}_sin_informacion_{ticket}{ruta.suffix}"
        try:
            libro.save(salida)
        except PermissionError:
            raise ErrorExcel(f"No se pudo guardar {salida.name}: está abierto, ciérralo y vuelve a correr") from None
        return salida
    
    #SE CREA TODA LA COLUMNA DE ESTADOS CON SUS COLORES CORRESPONDIENTES
    color_revision(solicitudes, hoja)

    # SE CREA TODAS LAS COLUMNA DE REVISION  CON SUS ERRORES CORRESPONDIENTES
    revision_errores(solicitudes, hoja)

    # BORDES DE LA TABLAS
    ultima_fila = solicitudes[-1]["fila_excel"]
    aplicar_bordes(hoja, 3, ultima_fila)

    # Pintar la celda con el problema
    marcar_celdas_error(solicitudes, hoja)

    # salida del nuevo excel revisado
    ruta = Path(ruta_excel)
    #se guarda en la carpeta salida (si no existe la crea)
    CARPETA_SALIDA.mkdir(exist_ok=True)
    salida = CARPETA_SALIDA / f"{ruta.stem}_revisado_{ticket}{ruta.suffix}"
    try:
        libro.save(salida)
    except PermissionError:
        raise ErrorExcel(f"No se pudo guardar {salida.name}: está abierto, ciérralo y vuelve a correr") from None

    return salida


# marca la celda del cliente en rojo con el error y guarda el Excel de revisión
def marcar_cliente(ruta_excel, celda_cliente, mensaje, ticket):

    libro = load_workbook(ruta_excel)
    hoja = libro.worksheets[0]

    celda = hoja[celda_cliente]
    celda.fill = ROJO
    comentario_revision(celda, "ERROR: " + mensaje)

    ruta = Path(ruta_excel)
    fecha = datetime.now().strftime("%d_%m")
    CARPETA_SALIDA.mkdir(exist_ok=True)
    salida = CARPETA_SALIDA / f"{ruta.stem}_revisado_{ticket}{ruta.suffix}"
    libro.save(salida)
    return salida
