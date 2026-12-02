<p align="center">
  <img src="assets/banner.png" alt="SAT Descarga Masiva" width="600">
</p>


# sat-descarga-masiva

[![Tests](https://github.com/soyisraelcastro/sat-dm/actions/workflows/tests.yml/badge.svg)](https://github.com/soyisraelcastro/sat-dm/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)

Cliente Python para el **Web Service oficial de Descarga Masiva de CFDIs del SAT** (México),
versión 1.5. Usa la e.firma (FIEL) para solicitar, verificar y descargar los XML o la
metadata de tus comprobantes emitidos y recibidos.

Incluye además:

- Validación del estatus de un CFDI ante el SAT (Vigente, Cancelado, No Encontrado).
- Lectura de metadata y organización de XML (carpetas, renombrado, duplicados).
- Lectura de la Constancia de Situación Fiscal y de la Opinión de Cumplimiento 32-D en PDF.
- Generación de requerimientos de e.firma y de solicitudes de CSD.

## Requisitos

- Python 3.10+
- E.firma vigente (`.cer` + `.key` + contraseña)

```bash
pip install -e .
# o con uv
uv pip install -e .
```

## Descargar CFDIs

```python
from datetime import date
from sat_descarga import descargar_cfdi

descargar_cfdi(
    cer_path="mi_fiel.cer",
    key_path="mi_fiel.key",
    password="mi_contraseña",
    fecha_inicio=date(2025, 1, 1),
    fecha_fin=date(2025, 12, 31),
    tipo_comprobante="E",              # "E" = emitidos | "R" = recibidos
    estado_comprobante="Vigente",      # "Vigente", "Cancelado" o "Todos"
    directorio_salida="./cfdi/",
)
```

### Retomar una solicitud interrumpida

El SAT puede tardar hasta 72 horas. Si el proceso se cortó durante la verificación:

```python
from sat_descarga import verificar_solicitud_existente

verificar_solicitud_existente(
    cer_path="mi_fiel.cer",
    key_path="mi_fiel.key",
    password="mi_contraseña",
    id_solicitud="el-request-id-anterior",
    directorio_salida="./cfdi/",
    poll=True,
)
```

### Descargar por UUID

```python
from sat_descarga.webservice.client import descargar_por_uuid

descargar_por_uuid(
    cer_path="mi_fiel.cer",
    key_path="mi_fiel.key",
    password="mi_contraseña",
    uuids=["UUID-1111-...", "UUID-2222-..."],
    directorio_salida="./cfdi/",
)
```

## Metadata (sin descargar XML)

La metadata es un resumen de tus CFDIs (UUID, RFC, monto, estatus) que el SAT procesa en
segundos o minutos.

| | Descarga CFDI | Descarga Metadata |
|---|---|---|
| Contenido | XML completos | CSV con resumen |
| Límite | 200,000 por solicitud | 1,000,000 por solicitud |
| Tiempo SAT | 24-72 horas | Segundos a minutos |

```python
from datetime import date
from sat_descarga.webservice.client import descargar_metadata

registros = descargar_metadata(
    cer_path="mi_fiel.cer",
    key_path="mi_fiel.key",
    password="mi_contraseña",
    fecha_inicio=date(2025, 1, 1),
    fecha_fin=date(2025, 12, 31),
    tipo_comprobante="R",
)
```

## Validar el estatus de CFDIs

Consulta pública del SAT, no requiere e.firma.

```python
from sat_descarga.utils.validacion import validar_cfdi, validar_masivo

resultado = validar_cfdi(
    uuid="AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE",
    emisor_rfc="AAA010101AAA",
    receptor_rfc="BBB020202BBB",
    total=1160.00,
)
print(resultado.estado)  # "Vigente", "Cancelado" o "No Encontrado"

cfdis = [{"uuid": "...", "emisor_rfc": "...", "receptor_rfc": "...", "total": 1000.0}]
resultados = validar_masivo(cfdis, concurrency=10)
```

## Organizar XML

```python
from sat_descarga.utils.organizador import organizar, renombrar, eliminar_duplicados

organizar("./descargas/", "./organizado/", estructura="rfc_emisor/anio/mes", copiar=True)
renombrar("./organizado/", patron="emisor_fecha_total")
eliminar_duplicados("./organizado/", dry_run=True)
```

Estructuras: `rfc_emisor/anio/mes`, `rfc_emisor/anio`, `anio/mes/rfc_emisor`, `anio/mes`,
`anio/mes/dia`, `tipo/anio/mes`, `rfc_emisor/tipo/anio/mes`, `rfc_receptor/anio/mes`, `plano`.

## Constancia de Situación Fiscal y Opinión 32-D

```python
from sat_descarga import parsear_csf, parsear_opinion

csf = parsear_csf("constancia.pdf")
print(csf.rfc, csf.nombre)

opinion = parsear_opinion("opinion.pdf")
```

## Flujo del Web Service

```
1. SolicitaDescarga  -> IdSolicitud
2. VerificaSolicitud -> IdsPaquetes   (polling hasta CodEstado = 3)
3. DescargaMasiva    -> ZIP con los XML
```

| CodEstado | Significado |
|---|---|
| 1 | En cola |
| 2 | Procesando |
| **3** | **Lista para descargar** |
| 4 | Error en el SAT |
| 5 | Rechazada |

| Parámetro | Valor | Descripción |
|---|---|---|
| `tipo_solicitud` | `"CFDI"` / `"Metadata"` | XML completos o solo metadatos |
| `tipo_comprobante` | `"E"` / `"R"` | Emitidos o recibidos |
| `estado_comprobante` | `"Vigente"` / `"Cancelado"` / `"Todos"` | Para recibidos con CFDI, el SAT solo acepta `"Vigente"` (error 301) |

## Problemas conocidos del SAT y cómo se resuelven

| Problema | Solución |
|---|---|
| SSL/TLS inestable | TLSv1.2 y reintentos con backoff |
| El token expira en ~5 min | Se renueva antes de descargar |
| ZIP grandes rompen el parser XML | `lxml` con `huge_tree=True` y parser seguro (sin XXE) |
| Procesamiento asíncrono | Polling con backoff exponencial |
| "Solicitudes agotadas de por vida" (5002) | El SAT limita por rango exacto de fechas; se varían los segundos y se reintenta |
| Recibidos requiere `RfcReceptor` | Se incluye automáticamente |

## Endpoints

| Servicio | URL |
|---|---|
| Autenticación | `https://cfdidescargamasivasolicitud.clouda.sat.gob.mx/Autenticacion/Autenticacion.svc` |
| SolicitaDescarga | `https://cfdidescargamasivasolicitud.clouda.sat.gob.mx/SolicitaDescargaService.svc` |
| VerificaSolicitud | `https://cfdidescargamasivasolicitud.clouda.sat.gob.mx/VerificaSolicitudDescargaService.svc` |
| DescargaMasiva | `https://cfdidescargamasiva.clouda.sat.gob.mx/DescargaMasivaService.svc` |

## Tests

```bash
pip install -e ".[dev]"
pytest -v
```

## Notas

- Solo hay acceso a los últimos 5 ejercicios fiscales (versión 1.5 del servicio, desde mayo de 2025).
- Los RFC, nombres y certificados de los tests son ficticios.

## Licencia

[MIT](LICENSE)
