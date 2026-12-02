# Automatización FortiGate

Herramienta en Python que lee solicitudes de permisos desde un Excel, las valida contra el FortiGate y crea los objetos de dirección, servicios, horarios y políticas de firewall correspondientes.

El trabajo se hace en **dos pasos separados**, cada uno con un ticket:

1. **Validación** (`job_validacion.py`): revisa el Excel y el Forti sin cambiar nada. Genera un Excel revisado y, si todo está bien, un archivo con lo que se va a crear.
2. **Creación** (`job_creacion.py`): toma ese archivo y crea en el Forti lo que falta.

Si la validación encuentra alguna fila con problemas, no se crea **nada** de ese ticket hasta corregir el Excel y volver a validar.

---

## Requisitos

- **Docker** (Docker Desktop en Windows)
- Una API key del FortiGate con acceso a los VDOMs de los clientes (solicitarla al responsable del equipo)

Para correrlo sin Docker se necesita Python 3.12 o superior y las librerías de `requirements.txt`:

```
pip install -r requirements.txt
```

---

## Configuración

### `.env` (en la raíz del proyecto, nunca se sube al repositorio)

Una API key por cada Forti del inventario, con el nombre `FORTI_KEY_<nombre del forti>`:

```
FORTI_KEY_FW_UTEM=xxxxxxxxxxxxxxxx
```

### `config/inventario.json`

Relaciona cada cliente con su Forti, el host y el VDOM:

```json
{
  "CLI-A": {"fortinet": "FW_UTEM", "host": "https://10.0.0.1", "vdom": "CLI-A"},
  "CLI-B": {"fortinet": "FW_UTEM", "host": "https://10.0.0.1", "vdom": "CLI-B"}
}
```

El nombre del cliente es el que se escribe en la celda **B4** del Excel. El valor de `fortinet` define qué API key se usa (`FORTI_KEY_FW_UTEM`).

### `config/puerto_seguridad.json`

Reglas de seguridad por categoría de servicio y sentido del tráfico (ver [Seguridad](#seguridad)). Se puede ajustar sin tocar código.

### `config.py`

| Valor                        | Qué hace                                                                                                                              |
| ---------------------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| `ESTADO_POLICY = "enable"` | Las políticas se crean **habilitadas**                                                                                          |
| `CREAR_SERVICIOS = True`   | Si un puerto pedido no tiene servicio en el Forti, se crea automáticamente (ver [Puertos y servicios](#puertos-y-servicios-columna-g)) |

---

## Estructura

```
Automatizacion_Redes/
├── job_validacion.py        # Paso 1: valida el Excel contra el Forti
├── job_creacion.py          # Paso 2: crea en el Forti lo validado
├── config.py                # Rutas y opciones
├── Dockerfile
├── compose.yaml
├── requirements.txt
├── config/
│   ├── inventario.json      # Cliente -> forti, host y vdom
│   └── puerto_seguridad.json# Reglas de seguridad por servicio
├── entrada/
│   └── permisos.xlsx        # Excel con las solicitudes
├── salida/                  # Excel revisado y validacion_<ticket>.json
├── datos/
│   └── puerto.json          # Catálogo de servicios descargado del Forti
├── logs/
│   ├── registro.py          # Configuración de logs
│   └── automatizacion.jsonl # Log de todas las ejecuciones (JSON por línea)
├── excel/
│   ├── validacion.py        # Lectura y validación de cada fila
│   └── revision_excel.py    # Genera el Excel revisado
├── forti/
│   ├── forti_api.py         # Conexión con la API del FortiGate
│   └── reglas_forti.py      # Objetos, interfaces y políticas
└── reglas/
    ├── servicios.py         # Catálogo de servicios y búsqueda por puerto/rango
    └── seguridad.py         # Evaluación de seguridad de cada solicitud
```

---

## Uso con Docker

Todos los comandos se corren **desde la carpeta raíz del proyecto**.

### 1. Construir la imagen

```
docker compose build
```

El código y la carpeta `config/` se copian dentro de la imagen, así que **hay que volver a construirla después de cualquier cambio** en el código o en la configuración.

`entrada/`, `salida/`, `logs/` y `datos/` se montan como volúmenes: el Excel se lee desde `entrada/` y los resultados quedan en tu carpeta local.

### 2. Validar

```
docker compose run --rm forti python job_validacion.py --ticket INC12345
```

Opcionalmente se puede indicar otro Excel con `--excel entrada/otro.xlsx`.

### 3. Crear

Solo si la validación terminó bien:

```
docker compose run --rm forti python job_creacion.py --ticket INC12345
```

Usa el archivo `salida/validacion_INC12345.json` que dejó la validación. Se puede volver a correr sin problema: lo que ya existe en el Forti se salta.

### Códigos de salida

| Código | `job_validacion`                                          | `job_creacion`                       |
| ------- | ----------------------------------------------------------- | -------------------------------------- |
| 0       | Todo OK, se puede crear                                     | Creación terminada                    |
| 1       | Hay filas con problemas o falta el cliente: no se crea nada | No existe la validación de ese ticket |
| 2       | El Forti no respondió o devolvió error                    | Algo no se pudo crear                  |
| 3       | Interrumpido                                                | Interrumpido                           |

### Probar cambios de código sin reconstruir

Montando el código del proyecto dentro del contenedor (cmd):

```
docker run --rm --env-file .env -v "%cd%:/app" -w /app forti-auto python job_validacion.py --ticket prueba1
```

En PowerShell, reemplazar `%cd%` por `${PWD}`.

---

## Formato del Excel

- Hoja: **`CONFIGURADO`**
- Celda **B4**: cliente (debe existir en `config/inventario.json`)
- Las solicitudes empiezan en la **fila 4**
- Las filas con origen, destino y puertos vacíos se ignoran

| Columna | Contenido                             | Obligatorio                          |
| ------- | ------------------------------------- | ------------------------------------ |
| E       | Origen                                | Sí                                  |
| F       | Destino                               | Sí                                  |
| G       | Puertos / servicios                   | Sí                                  |
| H       | Fecha de expiración (`DD/MM/AAAA`) | No (vacío = la política no expira) |

Se pueden poner varios valores en una celda, separados por espacio, coma, punto y coma o salto de línea.

### Direcciones aceptadas (columnas E y F)

| Tipo                                                | Ejemplo             |
| --------------------------------------------------- | ------------------- |
| IP                                                  | `10.1.1.10`       |
| Red                                                 | `192.168.10.0/24` |
| Objeto o grupo existente en el Forti                | `SRV_WEB`         |
| Dominio (debe existir como objeto FQDN en el Forti) | `ejemplo.com`     |

No se aceptan IPv6, IPs terminadas en `.0` sin máscara, IPs de broadcast (`.255`) ni el mismo valor en origen y destino.

### Puertos y servicios (columna G)

| Formato                                            | Ejemplo                            |
| -------------------------------------------------- | ---------------------------------- |
| Número de puerto                                  | `443`                            |
| Puerto con protocolo                               | `514/udp` o `udp/514`          |
| Rango de puertos (**protocolo obligatorio**) | `tcp/5000-5080`                  |
| Nombre de servicio del Forti                       | `HTTPS`, `RDP`, `Web Access` |

- Un puerto o rango se traduce al servicio del Forti que abre **exactamente** eso. Si hay más de un servicio posible, la fila queda en REVISAR y hay que escribir el nombre del servicio.
- Un rango sin protocolo (`5000-5080`) queda en REVISAR. Un rango de un solo puerto (`tcp/5000-5000`) se trata como ese puerto.
- Si no existe el servicio y se indicó el protocolo, se crea automáticamente:

| Pedido            | Servicio que se crea |
| ----------------- | -------------------- |
| `tcp/5000`      | `TCP_5000`         |
| `udp/5000-5080` | `UDP_5000_5080`    |

Si se pide un puerto sin protocolo y no existe el servicio, la fila queda en REVISAR pidiendo que se indique `tcp/` o `udp/`.

---

## Validación

`job_validacion` revisa, en este orden:

1. **Cliente:** que B4 tenga un cliente del inventario y que su VDOM exista en el Forti.
2. **IPs del cliente:** que todas las IPs privadas del Excel pertenezcan al VDOM del cliente.
3. **Cada fila:** formato de direcciones, servicios, fecha de expiración y [seguridad](#seguridad).
4. **Contra el Forti** (solo las filas sin errores):
   - que los dominios existan como objeto;
   - que se puedan deducir las interfaces de origen y destino;
   - qué política atrapa hoy ese tráfico (*policy lookup*), para saber si ya está permitido o si lo bloquea un `deny`;
   - si ya existe una política con las mismas interfaces, origen y destino, a la que solo le falta el servicio.

### Estados de cada fila

| Estado                  | Significado                                                                                                 | ¿Bloquea el ticket? |
| ----------------------- | ----------------------------------------------------------------------------------------------------------- | -------------------- |
| **OK** (VALIDADA) | Todo correcto, se crea                                                                                      | No                   |
| **AVISO**         | Ya está permitido por otra política (no se crea), o se le agregará el servicio a una política existente | No                   |
| **WARNING**       | Advertencia de seguridad o origen/destino `ANY`: requiere aprobación                                     | **Sí**        |
| **REVISAR**       | Tiene errores                                                                                               | **Sí**        |

Si hay **alguna** fila en WARNING o REVISAR, no se crea nada del ticket.

### Seguridad

Cada fila se evalúa según el **sentido del tráfico** y la **categoría del servicio**:

- **Sentido:** se clasifica origen y destino como LAN (IP privada) o INTERNET (IP pública): `lan`, `hacia_internet` o `desde_internet`.
- **Categoría:** el servicio entra en una categoría por su nombre o por cualquiera de los puertos que abre, incluidos los que están dentro de un rango (por ejemplo, `tcp/5000-6000` incluye 5900 VNC y cae en "Administración remota").
- **Acción** de la categoría para ese sentido: `permitir` → OK, `advertir` → WARNING, `bloquear` → REVISAR. Si cae en varias categorías, gana la más estricta. Si no cae en ninguna, se usa `por_defecto`.

Ejemplos con la configuración actual: RDP o bases de datos hacia Internet → REVISAR; SSH hacia Internet → WARNING; HTTPS hacia Internet → OK.

### Excel revisado

Se genera en `salida/` con el nombre `<nombre>_revisado_DD_MM.xlsx`:

- **Columna N (ESTADOS):** OK (verde), WARNING (amarillo), REVISAR (rojo) o AVISO
- **Columna O (REVISION):** detalle de errores y advertencias
- Las celdas con problemas se pintan y llevan un comentario con el motivo

Si la validación termina bien, además se guarda `salida/validacion_<ticket>.json`, que es lo que usa `job_creacion`.

---

## Qué se crea en el Forti

`job_creacion` crea, en este orden, solo lo que falta:

### 1. Objetos de dirección

| Tipo | Nombre                  |
| ---- | ----------------------- |
| Host | `HOST_10_1_1_10`      |
| Red  | `NET_192_168_10_0_24` |

Si ya existe un objeto con esa IP o red (aunque tenga otro nombre), se usa ese.

### 2. Servicios

Los servicios nuevos pedidos con protocolo (`TCP_5000`, `TCP_5000_5080`, ...).

### 3. Horarios

Para las filas con fecha de expiración se crea un horario único `EXP_AAAAMMDD`, desde hoy hasta las 23:59 de esa fecha. Las filas sin fecha usan `always`.

### 4. Políticas

- Las filas con el **mismo destino, servicio y expiración** se agrupan en una sola política.
- Nombre: `<ticket>-F<filas del Excel>`, por ejemplo `INC12345-F4-5-6` (máximo 35 caracteres).
- Las interfaces de origen y destino se deducen con las rutas del Forti.
- Se crean con acción `accept`, NAT deshabilitado, **habilitadas** y un comentario con el ticket y las filas.
- No se vuelven a crear políticas que ya existen con el mismo nombre.

### 5. Servicio agregado a una política existente

Para las filas en AVISO donde ya existe una política con las mismas interfaces, origen y destino, se le agrega el servicio pedido y se deja en su comentario el ticket y la fila.

---

## Logs

Cada ejecución queda registrada en `logs/automatizacion.jsonl` (una línea JSON por evento, con fecha, nivel, módulo y mensaje) y también se muestra en pantalla.
