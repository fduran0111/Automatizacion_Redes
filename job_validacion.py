import argparse
import json
import logging
import sys
import re

from config import CARPETA_VALIDACION
from logs.registro import configurar_logs, ID_EJECUCION
from excel.validacion import (leer_cliente, CELDA_CLIENTE,
    leer_solicitudes,direcciones_unicas,leer_filas, ErrorExcel, revisar_excel, mostrar_servicios_faltantes,)
from excel.revision_excel import marcar_cliente, generar_excel
from forti.forti_api import ERRORES, configurar_forti 
from forti.reglas_forti import (revision_objetos, revisar_politicas, nombre_politica,
    obtener_nombres_politicas, CAMPO_A_FILA)
from reglas.servicios import sincronizar_servicios
from forti.ubicacion import ubicacion_del_cliente, mapa_redes, elegir_vdom, ips_de_la_fila, ErrorInventario
logger = logging.getLogger(__name__)


def validar_grupo(excel, ticket, ubicacion, filas):
    """Valida las filas de UN VDOM, conectado a ese VDOM."""
    fw, host, vdom = ubicacion
    configurar_forti(fw, host, vdom)
    logger.info(f"Validando filas {[f[0] for f in filas]} en {fw}/{vdom}")    
    sincronizar_servicios()                  # puerto.json de este VDOM

    solicitudes = leer_solicitudes(excel, filas)
    for solicitud in solicitudes:
        solicitud["ticket"] = ticket
        solicitud["fortinet"] = fw           # cada fila sabe a dónde va,
        solicitud["host"] = host             # job_creacion lo va a usar
        solicitud["vdom"] = vdom

    revisables = [s for s in solicitudes if s["estado"] in ("VALIDADA", "WARNING")]
    faltantes = []
    if revisables:
        _, faltantes = revision_objetos(direcciones_unicas(revisables))
        marcar_fqdns_faltantes(revisables, faltantes)
        problemas, permitidas, ampliables = revisar_politicas(revisables)
        marcar_politicas(revisables, problemas, permitidas, ampliables)
        for solicitud in revisables:
            nombre = nombre_politica(solicitud)
            if nombre in ampliables:
                solicitud["accion"] = "ampliar_politica"
                solicitud["policyid"] = ampliables[nombre]["policyid"]
                solicitud["campo_ampliar"] = ampliables[nombre]["campo"]
                solicitud["intf_ampliar"] = ampliables[nombre]["interfaces"]                
    registrar_resultados(solicitudes)
    return solicitudes, faltantes

def validar_cliente(excel, ticket):
    cliente = leer_cliente(excel)
    if not cliente:
        mensaje = "Celda cliente vacia"
        salida = marcar_cliente(excel, CELDA_CLIENTE, mensaje, ticket)
        logger.error(f"{mensaje}. Excel: {salida}")
        return None

    try:
        ubicaciones = ubicacion_del_cliente(cliente)
    except ValueError as error:
        salida = marcar_cliente(excel, CELDA_CLIENTE, str(error), ticket)
        logger.error(f"{error}. Excel: {salida}")
        return None

    logger.info(f"Cliente {cliente} en {len(ubicaciones)} VDOM: {[u[2] for u in ubicaciones]}")
    return ubicaciones

def agrupar_filas_por_vdom(excel, mapa):
    grupos = {}       # (fw, host, vdom) -> [filas del Excel]
    con_error = []    # filas que no se pudieron ubicar
    for fila in leer_filas(excel):
        numero, origen, destino, puertos, fechas = fila
        ubicacion, error = elegir_vdom(ips_de_la_fila(origen, destino), mapa)
        if error:
            logger.warning(f"Fila: {numero}, Error: {error}")
            con_error.append({"fila_excel": numero, "estado": "REVISAR",
                              "errores": [f"Origen: {error}"], "advertencias": []})
            continue
        if ubicacion not in grupos:
            grupos[ubicacion] = []
        grupos[ubicacion].append(fila)
    return grupos, con_error


#ticket que lleva el nombre de una politica: "INC123-F4-5" -> "INC123", "RF-6809045" -> "RF-6809045"
def ticket_del_nombre(nombre):
    return re.sub(r"-F\d+(-\d+)*$", "", str(nombre).strip()).upper()


def marcar_politicas(solicitudes, problemas, permitidas, ampliables):
    """Pasa al Excel lo que encontro revisar_politicas (deny, interfaz, ya permitida, ya creada)."""
    #politicas del forti con este mismo ticket, tengan o no la fila (aunque esten deshabilitadas)
    existentes = obtener_nombres_politicas()
    ticket = solicitudes[0]["ticket"]
    en_uso = sorted(n for n in (existentes or {}).get("nombres", [])
                    if n and ticket_del_nombre(n) == ticket.strip().upper())

    for solicitud in solicitudes:
        nombre = nombre_politica(solicitud)
        if en_uso:
            #el ticket ya se uso antes: no se crea nada y se pide otro ticket
            solicitud["errores"].append(f"Política: el ticket {ticket} ya está en uso "
                                        f"({', '.join(en_uso)} ya existe en el Forti), usar otro ticket")
            solicitud["estado"] = "REVISAR"
            #el excel revisado pinta toda la fila, no es un error de una sola celda
            solicitud["ticket_en_uso"] = True
        elif nombre in problemas:
            solicitud["errores"].append(f"Política: {problemas[nombre]}")
            solicitud["estado"] = "REVISAR"
        elif nombre in permitidas:
            solicitud["advertencias"].append(f"Política: ya permitida por política(s) {permitidas[nombre]}, no se crea")
            if solicitud["estado"] == "VALIDADA":
                solicitud["estado"] = "AVISO"
        elif nombre in ampliables:
            campo = ampliables[nombre]["campo"]
            texto = {"srcaddr": "el origen", "dstaddr": "el destino", "service": "el servicio"}[campo]
            valores = solicitud[CAMPO_A_FILA[campo]]
            solicitud["advertencias"].append(f"Política: se agregará {texto} {valores} a la política [{ampliables[nombre]['policyid']}]")
            if solicitud["estado"] == "VALIDADA":
                solicitud["estado"] = "AVISO"
            
def marcar_fqdns_faltantes(solicitudes, faltantes):
    """Un FQDN que no esta en el Forti se manda a revisar (puede estar mal escrito)."""
    malos = []
    for direccion in faltantes:
        if "/" in direccion:      # las ip vienen como 10.1.1.1/32, esas si se crean
            continue
        malos.append(direccion)

    for solicitud in solicitudes:
        for campo, columna in (("origenes", "Origen"), ("destinos", "Destino")):
            for direccion in solicitud[campo]:
                if str(direccion).strip().lower() in malos:
                    solicitud["errores"].append(f"{columna}: el FQDN {direccion} no existe en el Forti, revisa si está bien escrito")
                    solicitud["estado"] = "REVISAR"
    return malos

def registrar_resultados(solicitudes):

    validadas = 0
    avisos = 0
    con_warnings = 0
    por_revisar = 0

    # Detalle de cada fila (queda en el log, una línea por fila)
    for s in solicitudes:

        # el detalle queda en el Excel revisado, en el log solo en debug
        for error in s["errores"]:
            logger.debug(f"Fila {s['fila_excel']}: {error}")

        for advertencia in s["advertencias"]:
            logger.debug(f"Fila {s['fila_excel']} ({s['estado']}): {advertencia}")

        # Contadores
        if s["estado"] == "VALIDADA":
            validadas += 1
        elif s["estado"] == "AVISO":
            avisos += 1
        elif s["estado"] == "WARNING":
            con_warnings += 1
        else:
            por_revisar += 1

        # Resumen final en una sola línea
        logger.info(f"Fila {s['fila_excel']}: {s['estado']}")
        logger.info(f"Solicitudes: {len(solicitudes)} | Validadas: {validadas} | Avisos: {avisos} | Por revisar: {por_revisar} | Con warnings: {con_warnings}")
        logger.debug(f"Fila {s['fila_excel']} | Origen: {s['origenes']} | Destino: {s['destinos']} | Servicios: {s['servicios']}")

    # Resumen de puertos que faltan en el Forti
    mostrar_servicios_faltantes(solicitudes)

def guardar_resultado(ticket, excel, solicitudes, faltantes):
    resultado = {
        "ticket": ticket,
        "ejecucion": ID_EJECUCION,      # la creacion sigue con este mismo id
        "excel": str(excel),
        "objetos_faltantes": faltantes,
        "solicitudes": solicitudes,     # cada fila trae su fortinet/host/vdom
    }
    CARPETA_VALIDACION.mkdir(exist_ok=True)
    ruta = CARPETA_VALIDACION / f"validacion_{ticket}.json"
    with open(ruta, "w", encoding="utf-8") as archivo:
        #default=str convierte las fechas de expiracion a texto
        json.dump(resultado, archivo, indent=2, ensure_ascii=False, default=str)
    return ruta


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--excel", required=True)
    parser.add_argument("--ticket", required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", args.ticket):
        logger.error(f"Ticket '{args.ticket}' no valido: solo letras, numeros, - y _")
        sys.exit(1)    


    revisar_excel(args.excel)
    logger.info(f"EXCEL: {args.excel}")
    ubicaciones = validar_cliente(args.excel, args.ticket)
    if not ubicaciones:
        sys.exit(1)

    #en que VDOM va cada fila, segun las rutas del Forti
    mapa = mapa_redes(ubicaciones)
    grupos, con_error = agrupar_filas_por_vdom(args.excel, mapa)
    if not grupos and not con_error:
        logger.warning("El Excel no tiene filas con datos")
        sys.exit(1)

    #cada grupo se valida conectado a su VDOM
    solicitudes = list(con_error)
    faltantes = {}
    for ubicacion, filas in grupos.items():
        del_grupo, faltan = validar_grupo(args.excel, args.ticket, ubicacion, filas)
        solicitudes += del_grupo
        fw, host, vdom = ubicacion
        faltantes[f"{fw}/{vdom}"] = faltan

    #generar_excel necesita las filas en orden
    solicitudes.sort(key=lambda s: s["fila_excel"])

    #un solo Excel con TODO lo encontrado
    salida = generar_excel(args.excel, solicitudes, args.ticket)
    logger.info(f"El Excel fue revisado: {salida}")
    bloqueantes = [s for s in solicitudes if s["estado"] in ("REVISAR", "WARNING")]
    if bloqueantes:
        logger.warning(f"{len(bloqueantes)} filas con REVISAR o WARNING, NO se creara nada")
        sys.exit(1)

    ruta = guardar_resultado(args.ticket, args.excel, solicitudes, faltantes)
    logger.info(f"Validacion OK, resultado en {ruta}")
    sys.exit(0)


if __name__ == "__main__":
    try:
        configurar_logs()
        main()
    except ErrorExcel as error:
        logger.error(error)
        sys.exit(1)
    except ErrorInventario as error:
        logger.error(error)
        sys.exit(1)
    except ERRORES as error:
        logger.error(f"El Forti no respondio o devolvio error ({type(error).__name__}), se detuvo la validacion")
        logger.debug("Detalle del error", exc_info=True)
        sys.exit(2)
    except KeyboardInterrupt:
        logger.error("Validacion interrumpida")
        sys.exit(3)
    except Exception as error:
        logger.error(f"Error inesperado ({type(error).__name__}): {error}")
        logger.debug("Detalle del error", exc_info=True)
        sys.exit(4)