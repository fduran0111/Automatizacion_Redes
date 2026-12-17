<rama-que-traes></rama>

# Automatización FortiGate

Herramienta en Python que toma un Excel de solicitud de permisos, decide en qué Forti y VDOM del cliente va cada fila, lo valida contra el FortiGate y, si todo está bien, crea los objetos, servicios, horarios y políticas por la API REST.

Corre como dos pasos de un job de Rundeck dentro de un contenedor Docker. El paso 2 solo corre si el paso 1 terminó con exit 0.

> Probada solo en FortiGate 300D con FortiOS 6.4.15 (multi-VDOM y zonas). Sin FortiManager y sin IPv6.

## Cómo funciona

1. **Validación** (`job_validacion.py`, solo lectura en el Forti)
   - Lee el cliente de la celda B4 (sin importar mayúsculas) y lo busca en `config/inventario.json`.
   - Ubica cada fila en un VDOM del cliente según las rutas del Forti (un ticket puede quedar repartido en varios VDOMs).
   - Valida IPs, servicios, puertos, expiración, reglas de seguridad, objetos, zonas y políticas existentes.
   - Deja `salida/<excel>_revisado_<ticket>.xlsx` con el estado de cada fila. Si todo está OK, escribe `salida/validacion_<ticket>.json` y termina con exit 0.
2. **Creación** (`job_creacion.py`)
   - Lee el JSON del paso 1 y, VDOM por VDOM, crea lo que falta: objetos `HOST_`/`NET_`, servicios, horarios `EXP_AAAAMMDD` y políticas `<ticket>-F<filas>`, o agrega servicios a una política existente.
   - Se puede relanzar sin duplicar nada.

## Estructura

```
job_validacion.py       Paso 1 de Rundeck
job_creacion.py         Paso 2 de Rundeck
config.py               Rutas y valores ajustables (ESTADO_POLICY, CREAR_SERVICIOS)
registro.py             Logs
config/
  inventario.json       Fortis, clientes y sus VDOMs
  puerto_seguridad.json Qué servicios se permiten, advierten o bloquean por sentido
excel/                  Lectura y validación del Excel, Excel revisado
forti/                  API del Forti, ubicación por VDOM, objetos/zonas/políticas
reglas/                 Servicios y reglas de seguridad
entrada/                Excel de solicitud
salida/                 Excel revisado y JSON del paso 1
datos/                  puerto.json (servicios descargados del Forti)
logs/                   automatizacion.jsonl
```

## Configuración

### Inventario (`config/inventario.json`)

```json
{
  "firewalls": {"FW300D": "192.168.252.1"},
  "clientes": {
    "AACH": {"FW300D": ["root", "310_2"]}
  }
}
```

- `firewalls`: nombre de cada Forti y su IP de administración.
- `clientes`: por cada cliente, en qué Forti y en qué VDOMs está.

El inventario va dentro de la imagen Docker: si se cambia, hay que reconstruirla.

### API keys (`.env`)

Una variable por Forti, con el mismo nombre que tiene en el inventario:

```
FORTI_KEY_FW300D=xxxxxxxxxxxxxxxx
```

El `.env` vive solo en el servidor. No se sube a Git ni entra en la imagen (`.dockerignore`).

## Uso con Docker

```bash
docker compose build

# Paso 1
docker compose run --rm forti python job_validacion.py --excel entrada/<excel>.xlsx --ticket <ticket>

# Paso 2 (solo si el paso 1 devolvió 0)
docker compose run --rm forti python job_creacion.py --ticket <ticket>
```

- `compose.yaml` carga las keys con `env_file: .env`.
- Volúmenes: `entrada` (solo lectura), `salida`, `logs` y `datos`. Deben ser los mismos en los dos pasos.
- El código y `config/` van dentro de la imagen: cualquier cambio requiere `docker compose build`.

En Rundeck, el job tiene dos opciones (`excel` y `ticket`) y llama a esos dos comandos por SSH en el servidor.

## Uso sin Docker

```bash
pip install -r requirements.txt
python job_validacion.py --excel entrada/permisos.xlsx --ticket RFC-123
python job_creacion.py --ticket RFC-123
```

## Códigos de salida

| Código | Significado                                                                                            |
| ------- | ------------------------------------------------------------------------------------------------------ |
| 0       | Todo OK                                                                                                |
| 1       | Problema de datos (cliente fuera del inventario, filas en REVISAR o WARNING, falta el JSON del paso 1) |
| 2       | Error del Forti o de la API (falta la key, Forti caído, algo no se pudo crear)                        |
| 3       | Cancelado (Ctrl+C o Rundeck aborta)                                                                    |

## Documentación

- **Manual de usuario**: cómo llenar el Excel, lanzar el ticket y qué hacer con cada mensaje.
- **Manual técnico**: detalle de cada paso, módulos, endpoints de la API y despliegue.
- **Alcances y limitaciones**: qué cubre la herramienta y qué queda pendiente.
- Diagrama de flujo: `diagramas/flujo_ticket_forti_multivdom.png`
