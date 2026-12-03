import argparse
import json
import logging
import sys

from config import EXCEL, CARPETA_SALIDA, RUTA_CLIENTE
from logs.registro import configurar_logs
from excel.validacion import (leer_cliente, CELDA_CLIENTE, ips_del_excel, filas_ips_fuera,
    leer_solicitudes, registrar_resultados, direcciones_unicas, servicios_nuevos_unicos)
from excel.revision_excel import marcar_cliente, generar_excel
from forti.forti_api import obtener_vdoms, ips_fuera_del_vdom, usar_vdom, ERRORES, configurar_forti
from forti.reglas_forti import (revision_objetos, revisar_politicas, nombre_politica,
    obtener_nombres_politicas, quitar_filas_creadas)
from reglas.servicios import sincronizar_servicios

logger = logging.getLogger(__name__)

def asignar_cliente(ruta_excel):
    with open(RUTA_CLIENTE, encoding="utf-8") as archivo:
        clientes = json.load(archivo)
    
    cliente = leer_cliente(ruta_excel)

    if cliente in clientes:
        datos_cliente = clientes[cliente]
        fw, host, vdom = datos_cliente["fortinet"], datos_cliente["host"], datos_cliente["vdom"]

        return fw, host, vdom
    raise ValueError(f"Cliente {cliente} no esta en el inventario")

# - Busqueda de las vdom por el nombre del cliente - 
def elegir_vdom(vdoms, cliente):
    for vdom in vdoms:
        if vdom.upper() == cliente.strip().upper():
            return vdom
    return None

def validar_cliente(excel):
    
    #al no tener el apartado cliente se agrega error al jsonl
    cliente = leer_cliente(excel)
    if not cliente:
        mensaje = "Falta el cliente"
        salida = marcar_cliente(excel, CELDA_CLIENTE,mensaje)
        logger.error(f"{mensaje}. Excel: {salida}")
        return None
    
    try:
        fw, host, vdom = asignar_cliente(excel)
    except ValueError as error:
        salida = marcar_cliente(excel, CELDA_CLIENTE, str(error))
        logger.error(f"{error}. Excel: {salida}")
        return None

    configurar_forti(fw, host, vdom)
    if not elegir_vdom(obtener_vdoms(),vdom):
        mensaje = f"El VDOM {vdom} del cliente {cliente} no EXISTE en {fw}"
        salida = marcar_cliente(excel, CELDA_CLIENTE, mensaje)
        logger.error(f"{mensaje}. Excel: {salida}")
        return None
    #al no ser una ip del cliente se envia un error al json
    ips_ajenas, total_revisadas= ips_fuera_del_vdom(ips_del_excel(excel), vdom)
    if total_revisadas== 0:
        mensaje = f"El Excel no trae IPs privadas para confirmar que el cliente sea {vdom}"
        salida = marcar_cliente(excel, CELDA_CLIENTE,mensaje)
        logger.error(f"{mensaje}. Excel: {salida}")
        return None
    
    if ips_ajenas:
        mensaje = f"IPs que no pertenecen al cliente {vdom}: {', '.join(ips_ajenas)}"
        salida =  generar_excel(excel, filas_ips_fuera(excel,ips_ajenas,vdom))
        logger.error(f"{mensaje}. Excel: {salida}")
        return None
    logger.info(f"Todas las IPs privadas pertenecen a {vdom}")
    return fw,host,vdom



def validar_filas(excel):
    sincronizar_servicios()

    solicitudes = leer_solicitudes(excel)
    registrar_resultados(solicitudes)
    return solicitudes

def marcar_politicas(solicitudes, problemas, permitidas, ampliables):
    """Pasa al Excel lo que encontro revisar_politicas (deny, interfaz, ya permitida, ya creada)."""
    #filas que ya tienen su politica FILA-x en el forti (aunque este deshabilitada)
    existentes = obtener_nombres_politicas()
    pendientes = quitar_filas_creadas(solicitudes, existentes) if existentes else solicitudes

    for solicitud in solicitudes:
        nombre = nombre_politica(solicitud)
        if nombre in problemas:
            solicitud["errores"].append(f"Política: {problemas[nombre]}")
            solicitud["estado"] = "REVISAR"
        elif solicitud not in pendientes:
            solicitud["advertencias"].append(f"Política: {nombre} ya existe en el Forti, no se crea")
        elif nombre in permitidas:
            solicitud["advertencias"].append(f"Política: ya permitida por política(s) {permitidas[nombre]}, no se crea")
            if solicitud["estado"] == "VALIDADA":
                solicitud["estado"] = "AVISO"
        elif nombre in ampliables:
            solicitud["advertencias"].append(f"Politica: Se le agregara {solicitud["servicios"]} a politica: [{ampliables[nombre]["policyid"]}]")
            if solicitud["estado"] == "VALIDADA":
                solicitud["estado"] = "AVISO"
            
def marcar_fqdns_faltantes(solicitudes, faltantes):
    """Un FQDN que no esta en el Forti se manda a revisar (puede estar mal escrito)."""
    malos = []
    for direccion in faltantes:
        if "/" in direccion:      # las ip vienen como 10.1.1.1/32, esas si se crean
            continue
        malos.append(direccion)
        logger.error(f"El FQDN {direccion} no existe en el Forti, revisa si está bien escrito")

    for solicitud in solicitudes:
        for campo, columna in (("origenes", "Origen"), ("destinos", "Destino")):
            for direccion in solicitud[campo]:
                if str(direccion).strip().lower() in malos:
                    solicitud["errores"].append(f"{columna}: el FQDN {direccion} no existe en el Forti, revisa si está bien escrito")
                    solicitud["estado"] = "REVISAR"
    return malos
def guardar_resultado(ticket, excel, vdom, solicitudes, faltantes,fw,host):
    resultado = {
        "ticket": ticket,
        "excel": str(excel),
        "fortinet": fw,
        "host": host,
        "vdom": vdom,
        "objetos_faltantes": faltantes,
        "solicitudes": solicitudes,
    }
    CARPETA_SALIDA.mkdir(exist_ok=True)
    ruta = CARPETA_SALIDA / f"validacion_{ticket}.json"
    with open(ruta, "w", encoding="utf-8") as archivo:
        #default=str convierte las fechas de expiracion a texto
        json.dump(resultado, archivo, indent=2, ensure_ascii=False, default=str)
    return ruta


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--excel", default=EXCEL)
    parser.add_argument("--ticket", required=True)
    args = parser.parse_args()

    cliente = validar_cliente(args.excel)
    if not cliente:
        sys.exit(1)
    fw,host,vdom = cliente
    solicitudes = validar_filas(args.excel)
    if not solicitudes:
        sys.exit(1)
    for solicitud in solicitudes:
        solicitud["ticket"] = args.ticket    
    #solo se revisan contra el Forti las filas que se pudieron leer bien
    revisables = [s for s in solicitudes if s["estado"] in ("VALIDADA", "WARNING")]

    ampliables = []
    faltantes = []
    if revisables:
        _, faltantes = revision_objetos(direcciones_unicas(revisables))
        marcar_fqdns_faltantes(revisables, faltantes)
        problemas, permitidas, ampliables = revisar_politicas(revisables)
        marcar_politicas(revisables, problemas, permitidas, ampliables)

    for solicitud in solicitudes:
        nombre = nombre_politica(solicitud)
        if nombre in ampliables:
         solicitud["accion"] = "agregar_servicio"
         solicitud["policyid"] = ampliables[nombre]["policyid"]
         
    #un solo Excel con TODO lo encontrado
    salida = generar_excel(args.excel, solicitudes)
    logger.info(f"El Excel fue revisado: {salida}")
    bloqueantes = [s for s in solicitudes if s["estado"] in ("REVISAR", "WARNING")]
    if bloqueantes:
        logger.warning(f"{len(bloqueantes)} filas con REVISAR o WARNING, NO se creara nada")
        sys.exit(1)

    ruta = guardar_resultado(args.ticket, args.excel, vdom, solicitudes, faltantes,fw,host)
    logger.info(f"Validacion OK, resultado en {ruta}")

    sys.exit(0)


if __name__ == "__main__":
    configurar_logs()
    try:
        main()
    except ERRORES as error:
        logger.error(f"El Forti no respondió o devolvió error, se detuvo la validación: {error}")
        sys.exit(2)
    except KeyboardInterrupt:
        logger.error("Validación interrumpida")
        sys.exit(3)
