import argparse
import ipaddress
import json
import logging
import sys

from config import EXCEL, CARPETA_SALIDA, RUTA_CLIENTE
from logs.registro import configurar_logs
from excel.validacion import (leer_cliente, leer_filas, CELDA_CLIENTE, ips_del_excel, ips_origen_del_excel, filas_ips_fuera,
    leer_solicitudes, registrar_resultados, direcciones_unicas, servicios_nuevos_unicos)
from excel.revision_excel import marcar_cliente, generar_excel
from forti.forti_api import obtener_vdoms, ips_fuera_del_vdom, usar_vdom, ERRORES, configurar_forti
from forti.reglas_forti import (revision_objetos, revisar_politicas, nombre_politica,
    obtener_nombres_politicas, quitar_filas_creadas, buscar_ruta, REDES_PRIVADAS)
from reglas.servicios import sincronizar_servicios

logger = logging.getLogger(__name__)

def asignar_cliente(ruta_excel):
    with open(RUTA_CLIENTE, encoding="utf-8") as archivo:
        inventario = json.load(archivo)

    cliente = leer_cliente(ruta_excel)
    if cliente not in inventario["clientes"]:
        raise ValueError(f"Cliente {cliente} no esta en el inventario")

    datos_cliente = inventario["clientes"][cliente]
    fw = datos_cliente["forti"]
    if fw not in inventario["fortis"]:
        raise ValueError(f"El Forti {fw} del cliente {cliente} no esta en el inventario")

    host = inventario["fortis"][fw]["host"]
    ubicaciones = datos_cliente.get("ubicaciones")
    if not ubicaciones:
        #cliente en un solo vdom (formato simple), forti dedicado sin vdoms usa root
        ubicaciones = [{"vdom": datos_cliente.get("vdom", "root"),
                        "interfaces": datos_cliente.get("interfaces", [])}]
    return fw, host, ubicaciones

# - Busqueda de las vdom por el nombre del cliente -
def elegir_vdom(vdoms, cliente):
    for vdom in vdoms:
        if vdom.upper() == cliente.strip().upper():
            return vdom
    return None

def es_privada(ip):
    try:
        return any(ipaddress.ip_network(ip, strict=False).subnet_of(red) for red in REDES_PRIVADAS)
    except ValueError:
        return False

def propias_de(ubicacion, ips):
    #que ips privadas de origen pertenecen a esta ubicacion del cliente
    usar_vdom(ubicacion["vdom"])
    privadas = [ip for ip in ips if es_privada(ip)]
    if not ubicacion.get("interfaces"):
        fuera, _ = ips_fuera_del_vdom(privadas, ubicacion["vdom"])
        return [ip for ip in privadas if ip not in fuera], privadas
    propias = []
    for ip in privadas:
        try:
            interfaz, _ = buscar_ruta(ip.split("/")[0])
        except ValueError:
            continue
        if interfaz in ubicacion["interfaces"]:
            propias.append(ip)
    return propias, privadas

def elegir_ubicacion(ubicaciones, ips_origen):
    #el vdom se deduce de los origenes del excel
    #devuelve (ubicacion, motivo, donde) donde = {ip: [vdoms donde esta]}
    if len(ubicaciones) == 1:
        return ubicaciones[0], None, {}
    calzan = []
    donde = {}
    for ubicacion in ubicaciones:
        propias, privadas = propias_de(ubicacion, ips_origen)
        if not privadas:
            return None, "El Excel no trae IPs privadas de origen para saber el VDOM del cliente", {}
        for ip in privadas:
            donde.setdefault(ip, [])
        for ip in propias:
            donde[ip].append(ubicacion["vdom"])
        if len(propias) == len(privadas):
            calzan.append(ubicacion["vdom"])
    if len(calzan) == 1:
        return next(u for u in ubicaciones if u["vdom"] == calzan[0]), None, donde
    if not calzan:
        return None, "Los origenes del Excel son de VDOMs distintos, separar por VDOM", donde
    return None, f"Los origenes calzan en varios VDOMs del cliente: {', '.join(calzan)}", {}

def filas_por_vdom(ruta_excel, cliente, donde):
    #cada fila queda en revisar diciendo en que vdom esta cada ip de origen
    vdoms = sorted({v for lista in donde.values() for v in lista})
    solicitudes = []
    for fila, origen, destino, puertos, fechas in leer_filas(ruta_excel):
        texto = str(origen or "").replace(",", " ").replace(";", " ")
        detalle = []
        for ip in texto.split():
            if ip not in donde:
                continue
            lugar = ", ".join(donde[ip]) if donde[ip] else f"no es de ninguna ubicacion de {cliente}"
            detalle.append(f"{ip} -> {lugar}")
        if detalle:
            solicitudes.append({
                "fila_excel": fila,
                "estado": "REVISAR",
                "errores": [f"Origen: el Excel mezcla VDOMs ({', '.join(vdoms)}), separar por VDOM: " + " | ".join(detalle)],
                "advertencias": [],
            })
    return solicitudes

def validar_cliente(excel):
    
    #al no tener el apartado cliente se agrega error al jsonl
    cliente = leer_cliente(excel)
    if not cliente:
        mensaje = "Falta el cliente"
        salida = marcar_cliente(excel, CELDA_CLIENTE,mensaje)
        logger.error(f"{mensaje}. Excel: {salida}")
        return None
    
    try:
        fw, host, ubicaciones = asignar_cliente(excel)
    except ValueError as error:
        salida = marcar_cliente(excel, CELDA_CLIENTE, str(error))
        logger.error(f"{error}. Excel: {salida}")
        return None

    configurar_forti(fw, host, ubicaciones[0]["vdom"])
    existentes = obtener_vdoms()
    for ubicacion in ubicaciones:
        if not elegir_vdom(existentes, ubicacion["vdom"]):
            mensaje = f"El VDOM {ubicacion['vdom']} del cliente {cliente} no EXISTE en {fw}"
            salida = marcar_cliente(excel, CELDA_CLIENTE, mensaje)
            logger.error(f"{mensaje}. Excel: {salida}")
            return None

    ubicacion, motivo, donde = elegir_ubicacion(ubicaciones, ips_origen_del_excel(excel))
    if motivo and donde:
        #el excel mezcla vdoms: cada fila queda en revisar con el vdom de cada ip
        salida = generar_excel(excel, filas_por_vdom(excel, cliente, donde))
        detalle = ", ".join(f"{ip} -> {'/'.join(v) or 'ninguno'}" for ip, v in donde.items())
        logger.error(f"{motivo}: {detalle}. Excel: {salida}")
        return None
    if motivo:
        salida = marcar_cliente(excel, CELDA_CLIENTE, motivo)
        logger.error(f"{motivo}. Excel: {salida}")
        return None
    vdom, interfaces = ubicacion["vdom"], ubicacion.get("interfaces", [])
    usar_vdom(vdom)
    logger.info(f"Cliente {cliente}: se trabaja en el VDOM {vdom}")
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
    return fw, host, vdom, interfaces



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

def marcar_interfaces_cliente(solicitudes, cliente, interfaces):
    #en un vdom compartido el origen debe salir por una vlan del cliente
    #y si el destino es de otra vlan se pide aprobacion
    if not interfaces:
        return
    for solicitud in solicitudes:
        for campo, columna in (("origenes", "Origen"), ("destinos", "Destino")):
            for direccion in solicitud[campo]:
                ip = str(direccion).strip().split("/")[0]
                try:
                    privada = any(ipaddress.ip_address(ip) in red for red in REDES_PRIVADAS)
                except ValueError:
                    #objetos y fqdn no se revisan aca
                    continue
                if not privada:
                    continue
                try:
                    interfaz, _ = buscar_ruta(ip)
                except ValueError:
                    continue
                if interfaz in interfaces:
                    continue
                mensaje = f"{columna}: {direccion} sale por {interfaz}, no es del cliente {cliente}"
                if campo == "origenes":
                    solicitud["errores"].append(mensaje)
                    solicitud["estado"] = "REVISAR"
                else:
                    solicitud["advertencias"].append(f"{mensaje}, requiere aprobacion")
                    if solicitud["estado"] == "VALIDADA":
                        solicitud["estado"] = "WARNING"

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
    fw, host, vdom, interfaces = cliente
    solicitudes = validar_filas(args.excel)
    if not solicitudes:
        sys.exit(1)
    marcar_interfaces_cliente(solicitudes, leer_cliente(args.excel), interfaces)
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
