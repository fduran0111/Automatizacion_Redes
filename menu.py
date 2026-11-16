from config import EXCEL, RUTA_SERVICIOS
from excel.revision_excel import generar_excel, marcar_cliente
from excel.validacion import CELDA_CLIENTE, direcciones_unicas, filas_ips_fuera, ips_del_excel, leer_cliente, leer_filas, leer_solicitudes, mostrar_resultados
from forti import forti_api
from registro import configurar_logs
from forti.reglas_forti import (
    ERRORES_API,
    obtener_lista_interfaces,
    obtener_nombres_politicas,
    quitar_filas_creadas,
    agrupar_solicitudes,
    comparar_direcciones,
    construir_reglas,
    crear_objetos_faltantes,
    crear_politicas,
    filtrar_politicas,
    mapear_objetos_por_ip,
    mostrar_advertencias,
    mostrar_politicas,
)
from reglas.servicios import sincronizar_servicios
import argparse
import logging
import sys

logger = logging.getLogger(__name__)
# Datos compartidos entre las opciones del menú
estado = {
    "solicitudes": None,
    "objetos": None,
    "faltantes": None,  # direcciones sin objeto en el Forti
    "reglas": None,
}
#esta funcion borra lo que se calculo desde el excel anterior, para que no se use por error
def borrar_resultados_viejos():
    estado["faltantes"] = None
    estado["reglas"] = None


# --------------------------------------------------
# Pasos
# --------------------------------------------------

#descarga los servicios que vienen desde el forti a puerto.json
def paso_sincronizar():

    # se conecta al forti y guarda los servicios
    try:
        sincronizar_servicios()
    except ERRORES_API as error:
        #sin conexcion, token malo, etc...
        logger.error(f"{error}")
        return False

    # Con otro catálogo, la validación anterior ya no sirve
    estado["solicitudes"] = None
    borrar_resultados_viejos()
    return True

# se lee el excel y valida cada fila(ips, servicios y seguridad)
def paso_validar():
    #sin puerto.json no se pueden traducir los puertos
    if not RUTA_SERVICIOS.exists() or RUTA_SERVICIOS.stat().st_size == 0:
        #avisa que se tiene que sincronizar primero
        logger.info("No existe puerto.json, se sincroniza primero.")
        if not paso_sincronizar():
            return
    # se lee y valida el excel, y se guarda para las demas opciones
    estado["solicitudes"] = leer_solicitudes(EXCEL)
    if not estado["solicitudes"]:
        logger.info("El Excel no tiene información, no hay nada que validar.")
        return
    #muestra el detalle de cada fila y el resumen
    mostrar_resultados(estado["solicitudes"])
    borrar_resultados_viejos()


def paso_comparar():
    # si todavia no se leyo el excel, se lee sin imprimir todos los detalles
    if estado["solicitudes"] is None:

        # validamos que el puerto.json exista y que no pese 0 bytes
        if not RUTA_SERVICIOS.exists() or RUTA_SERVICIOS.stat().st_size == 0:
            if not paso_sincronizar():
                return
        print("[INFO] Leyendo el Excel...")
        estado["solicitudes"] = leer_solicitudes(EXCEL)

    if not estado["solicitudes"]:
        logger.info("El Excel no tiene información, no hay nada que comparar.")
        return

    #ips de las filas validadas sin repetir
    unicas = direcciones_unicas(estado["solicitudes"])
    print("\nDirecciones únicas:", len(unicas))

    #le pedimos al forti todos sus objetos de direccion
    try:
        #objetos sueltos + grupos, para reconocer tambien los nombres de grupo
        estado["objetos"] = forti_api.obtener_objetos() + forti_api.obtener_grupos_objetos()
        
    except ERRORES_API as error:
        logger.error(f"{error}")
        estado["faltantes"] = None
        return

    #compraramos cuales ips ya tienen objetos y cuales faltan
    estado["faltantes"] = comparar_direcciones(unicas, estado["objetos"])

# crea los objetos de direcciones que faltan del forti
def paso_crear_objetos():
    #se compara con el forti
    if estado["faltantes"] is None:
        paso_comparar()

    #si la compraracion falla (sin conexion), no se puede seguir
    if estado["faltantes"] is None:
        return

    # Si no falta ninguno, no hay nada que crear
    if not estado["faltantes"]:
        logger.info("Todos los objetos ya existen en el Forti.")
        return

    # muestra los que faltan
    crear_objetos_faltantes(estado["faltantes"])

    # Después de crear hay que volver a comparar con el Forti
    print("\n--- VERIFICACIÓN FINAL ---")
    paso_comparar()

#muestra las politicas que existen en el forti
def paso_ver_politicas():
    # le pide al forti todas las politicas
    try:
        politicas = forti_api.obtener_politicas()
    except ERRORES_API as error:
        logger.error(f"{error}")
        return

    # le pedimos al usuario que escriba que buscar(enter = todas)
    print(f"\n[INFO] Políticas en el Forti: {len(politicas)}")
    texto = input("Filtrar por nombre, ID, objeto, interfaz o servicio (Enter = todas): ")

    #filtra con lo que escribio el usuario y muestra
    encontradas = filtrar_politicas(politicas, texto)
    mostrar_politicas(encontradas)

#crear las politicas del forti y pide confirmacion
def paso_crear_politicas():
    # si todavia no se comparo con el forti se compara primero
    if estado["faltantes"] is None:
        paso_comparar()

    #si falla la comparacion, no deja seguir
    if estado["faltantes"] is None:
        return

    # Una regla no puede usar un objeto que no existe: primero hay que crearlos
    if estado["faltantes"]:
        logger.error(f"Faltan {len(estado['faltantes'])} objetos en el Forti.")
        return

    #nombres y contenido de las politicas que ya estan en el forti
    existentes = obtener_nombres_politicas()
    if existentes is None:
        return

    #se sacan las filas ya creadas, y se agrupan solo las nuevas
    pendientes = quitar_filas_creadas(estado["solicitudes"], existentes)
    grupos = agrupar_solicitudes(pendientes)
    print("\nReglas después de agrupar:", len(grupos))

    #warnings antes de elegir interfaces, por si cambian la decision
    mostrar_advertencias(grupos)

    # sirve para que cada regla use el nombre del objeto en vez de la IP
    mapa = mapear_objetos_por_ip(estado["objetos"])

    lista_interf = obtener_lista_interfaces()
    if not lista_interf :
        logger.error("No hay interfaces disponibles, se cancela la creación de reglas")
        return

    #arma las reglas en el formato de la api (pide interfaces por cada regla nueva)
    estado["reglas"] = construir_reglas(grupos, mapa, lista_interf, existentes)

    #muestra las reglas, pide confirmacion y las envia al forti
    crear_politicas(estado["reglas"])


# genera una copia del excel con lo que hay que corregir
def paso_excel_revision():

    #validamos si existe el puerto json y se sincroniza primero
    if not RUTA_SERVICIOS.exists() or RUTA_SERVICIOS.stat().st_size == 0:
        logger.info("No existe puerto.json, se sincroniza primero.")
        if not paso_sincronizar():
            return

    # Se relee el Excel por si el usuario lo corrigió desde la última validación
    estado["solicitudes"] = leer_solicitudes(EXCEL)
    borrar_resultados_viejos()

    #genera la copia del excel con las correciones correspondientes
    salida = generar_excel(EXCEL, estado["solicitudes"])
    if not estado["solicitudes"]:
        logger.info(f"El Excel no tiene información. Se generó: {salida}")
        return

    # Contar cuántas filas quedaron en REVISAR
    revisar = 0
    for solicitud in estado["solicitudes"]:
        if solicitud["estado"] != "VALIDADA":
            revisar += 1

    logger.info(f"Excel generado: {salida}")
    logger.info(f"Filas por revisar: {revisar} de {len(estado['solicitudes'])}")


# --------------------------------------------------
# Menú
# --------------------------------------------------

# número de opción: (texto que se muestra, función que se ejecuta)
OPCIONES = {
    "1": ("Sincronizar servicios del Forti -> puerto.json", paso_sincronizar),
    "2": ("Leer y validar el Excel", paso_validar),
    "3": ("Generar Excel con las correcciones", paso_excel_revision),
    "4": ("Comparar direcciones con el Forti", paso_comparar),
    "5": ("Ver políticas del Forti", paso_ver_politicas),
    "6": ("Crear objetos faltantes", paso_crear_objetos),
    "7": ("Crear políticas", paso_crear_politicas),
}

# Cómo se agrupan en pantalla: (título de la sección, opciones que incluye)
SECCIONES = [
    ("EXCEL", ["1", "2", "3"]),
    ("FORTI - SOLO LECTURA", ["4", "5"]),
    ("FORTI - CAMBIOS (piden confirmación)", ["6", "7"]),
]

def elegir_vdom(vdoms, vdom_argum=None):
    
    if vdom_argum is None:
        vdom_elegir = input("ingrese el vdom del cliente: ").strip().upper()
    else:
        vdom_elegir = vdom_argum.strip().upper()
    elegido = None
    for v in vdoms:
        if v.upper() == vdom_elegir:
            elegido = v
            
                
    if elegido:
        logger.info(f"su vdom es: {elegido}")
        return elegido
    logger.error("El vdom ingresado es INCORRECTO")
    

def mostrar_menu():

    print("\n" + "=" * 50)
    print(f"  AUTOMATIZACIÓN FORTIGATE  |  VDOM: {forti_api.vdom_actual()}")
    print("=" * 50)

    # Cada sección con su título y sus opciones debajo
    for titulo, claves in SECCIONES:
        print(f" {titulo}")
        for clave in claves:
            texto, funcion = OPCIONES[clave]
            print(f"  {clave}. {texto}")
        print()

    print("-" * 50)
    print("  0. Salir")
    print("=" * 50)


def menu():

    while True:

        mostrar_menu()
        eleccion = input("Elige una opción: ").strip()

        # 0 = salir del menú
        if eleccion == "0":
            print("Hasta luego.")
            break

        # Opción que no existe: se avisa y se vuelve a mostrar el menú
        if eleccion not in OPCIONES:
            logger.warning("Opción no válida.")
            continue

        # Se busca la función de la opción elegida y se ejecuta.
        # Si falla, se muestra el error y el programa sigue funcionando
        try:
            texto, funcion = OPCIONES[eleccion]
            funcion()
        except (OSError, ValueError, KeyError, forti_api.FortiError) as error:
            logger.error(f"{error}")

        input("\nPresiona Enter para volver al menú...")


if __name__ == "__main__":

    configurar_logs()
    logger.info("Inicio de la automatizacion")
    parser = argparse.ArgumentParser()
    parser.add_argument("--vdom", help="VDOM del cliente (si no se indica, se detecta por las IPs)")
    args = parser.parse_args()

    # 1ro se revisa el Excel: si está vacío no tiene sentido conectarse al Forti
    if not leer_filas(EXCEL):
        salida = generar_excel(EXCEL, [])
        logger.info(f"El Excel no tiene información. Se generó: {salida}")
        sys.exit()

    # si el Forti no responde o el token es malo, se avisa y se cierra sin traceback
    try:
        vdoms = forti_api.obtener_vdoms()
    except forti_api.ERRORES as error:
        logger.error(f"No se pudo conectar al Forti: {error}")
        sys.exit()
    vdom_elegido = None
    cliente = leer_cliente(EXCEL)

    if args.vdom:
        vdom_elegido = elegir_vdom(vdoms, args.vdom)

    elif cliente:
        logger.info(f"Cliente del Excel: {cliente}")
        vdom_elegido = elegir_vdom(vdoms, cliente)

        # el cliente no existe como VDOM: se marca la celda del cliente y se devuelve el Excel
        if not vdom_elegido:
            mensaje = f"El cliente {cliente} no existe en el Forti"
            salida = marcar_cliente(EXCEL, CELDA_CLIENTE, mensaje)
            logger.error(mensaje)
            logger.info(f"Se generó el Excel con la corrección: {salida}")
            sys.exit()

        # el VDOM existe: se revisa que las IPs del Excel sean de ese cliente
        if vdom_elegido:
            try:
                fuera, revisadas = forti_api.ips_fuera_del_vdom(ips_del_excel(EXCEL), vdom_elegido)
            except forti_api.ERRORES as error:
                logger.error(f"No se pudieron leer las redes de {vdom_elegido}: {error}")
                sys.exit()

            # sin IPs privadas no hay cómo confirmar que el cliente sea el correcto
            if revisadas == 0:
                mensaje = f"El Excel no trae IPs privadas para confirmar que el cliente sea {vdom_elegido}"
                salida = marcar_cliente(EXCEL, CELDA_CLIENTE, mensaje)
                logger.error(mensaje)
                logger.info(f"Se generó el Excel con la corrección: {salida}")
                sys.exit()

            # IPs de otro cliente: se marcan esas celdas y se devuelve el Excel
            if fuera:
                logger.error(f"IPs que no pertenecen a {vdom_elegido}: {', '.join(fuera)}")
                revisar = filas_ips_fuera(EXCEL, fuera, vdom_elegido)
                salida = generar_excel(EXCEL, revisar)
                logger.info(f"Se generó el Excel con las IPs a corregir: {salida}")
                sys.exit()
            logger.info(f"Todas las IPs privadas pertenecen a {vdom_elegido}")

    else:
        logger.info("Detectando el VDOM por las IPs del Excel...")
        estado["solicitudes"] = leer_solicitudes(EXCEL)
        ips = direcciones_unicas(estado["solicitudes"])
        vdom_elegido = forti_api.detectar_vdom(ips, vdoms)
        if vdom_elegido:
            logger.info(f"detectado: {vdom_elegido}")
        else:
            vdom_elegido = elegir_vdom(vdoms)

    # VDOM incorrecto: elegir_vdom devuelve None, no se sigue sin VDOM
    if not vdom_elegido:
        logger.error(f"No se eligió un VDOM válido. Opciones: {', '.join(vdoms)}")
        sys.exit()

    forti_api.usar_vdom(vdom_elegido)
    menu()