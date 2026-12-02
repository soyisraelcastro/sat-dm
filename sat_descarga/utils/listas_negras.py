"""
Validación de RFCs contra las listas negras del SAT (Art. 69 y 69-B del CFF).

Descarga los listados públicos directo del SAT, los guarda en un caché local
(``~/.sat-descarga/listas`` por defecto) y cruza los RFCs contra ese caché, sin
servidores intermedios ni sesión.

- EFOS (Empresa que Factura Operaciones Simuladas) = RFC con `situacion`
  "Definitivo" o "Presunto" en la lista 69-B.
- EDOS (Empresa que Deduce Operaciones Simuladas) = receptor de un CFDI cuyo
  emisor es EFOS. Se detecta cruzando los emisores de un lote de CFDIs.

Fuentes (datos abiertos del SAT):
- 69-B: listado completo en el almacenamiento de publicaciones del SAT.
- Art. 69: firmes, exigibles, no localizados, cancelados y sentencias, en
  ``omawww.sat.gob.mx/cifras_sat``. Ese servidor solo responde por http; las
  URLs se pueden cambiar con ``SAT_DM_LISTAS_69_BASE`` si el SAT las mueve.

El SAT actualiza los listados más o menos cada mes. Por defecto el caché se
renueva si tiene más de 7 días; ``actualizar_listas(forzar=True)`` lo baja de
nuevo en cualquier momento.
"""

from __future__ import annotations

import csv
import io
import logging
import os
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterable, Optional, Union

import requests

logger = logging.getLogger(__name__)


URL_69B = (
    "https://wu1agsprosta001.blob.core.windows.net/agsc-publicaciones/"
    "Datos_abiertos/Documents_AGAFF/Listado_completo_69-B.csv"
)
_BASE_69 = os.environ.get(
    "SAT_DM_LISTAS_69_BASE", "http://omawww.sat.gob.mx/cifras_sat/Documents"
).rstrip("/")

# supuesto → nombre del archivo en el portal del SAT
FUENTES_69: dict[str, str] = {
    "firmes": "Firmes.csv",
    "exigibles": "Exigibles.csv",
    "no localizados": "No%20localizados.csv",
    "cancelados": "Cancelados.csv",
    "sentencias": "Sentencias.csv",
}

MAX_EDAD_DIAS = 7
_TIMEOUT = 180
_MIN_REGISTROS_69B = 5_000   # históricamente ~14,000; menos que esto = archivo roto
_USER_AGENT = "sat-dm (+https://github.com/soyisraelcastro/sat-dm)"

# RFC genéricos (público en general y extranjeros). El SAT los llega a listar
# en el Art. 69, pero no identifican a nadie: nunca se marcan.
RFC_GENERICOS = frozenset({"XAXX010101000", "XEXX010101000"})


# ---------------------------------------------------------------------------
# Modelos
# ---------------------------------------------------------------------------


@dataclass
class MatchListaNegra:
    """Resultado de la consulta de un RFC contra las dos listas del SAT."""
    rfc: str
    en_lista_69b: bool
    situacion_69b: Optional[str]            # Definitivo | Presunto | Desvirtuado | Sentencia Favorable
    fecha_publicacion_69b: Optional[str]
    en_lista_69: bool
    supuestos_69: list[str] = field(default_factory=list)
    risk_level: str = "limpio"              # "alto" | "medio" | "limpio"
    error: Optional[str] = None

    @property
    def es_efos(self) -> bool:
        """EFOS = en 69-B con situación Definitivo o Presunto (sin aclaración)."""
        return self.situacion_69b in ("Definitivo", "Presunto")


@dataclass
class ListasMetadata:
    """Fecha de los listados en caché y cuántos registros trae cada uno."""
    lista_69b_updated_at: Optional[str]
    lista_69_updated_at: Optional[str]
    record_count_69b: Optional[int] = None
    record_count_69: Optional[int] = None


# ---------------------------------------------------------------------------
# Caché local
# ---------------------------------------------------------------------------


def directorio_cache() -> Path:
    """Carpeta del caché. ``SAT_DM_LISTAS_DIR`` la cambia (útil en tests y CI)."""
    env = os.environ.get("SAT_DM_LISTAS_DIR")
    return Path(env).expanduser() if env else Path.home() / ".sat-descarga" / "listas"


def _archivo_69b(d: Path) -> Path:
    return d / "69b.csv"


def _archivo_69(d: Path, supuesto: str) -> Path:
    return d / f"69_{supuesto.replace(' ', '_')}.csv"


def _descargar(url: str, destino: Path) -> None:
    resp = requests.get(url, timeout=_TIMEOUT, headers={"User-Agent": _USER_AGENT})
    if resp.status_code != 200:
        raise RuntimeError(f"El SAT respondió {resp.status_code} al bajar {url}")
    tmp = destino.with_suffix(".tmp")
    tmp.write_bytes(resp.content)
    tmp.replace(destino)


def _vigente(p: Path, max_edad_dias: float) -> bool:
    return p.exists() and (time.time() - p.stat().st_mtime) < max_edad_dias * 86_400


def actualizar_listas(
    forzar: bool = False,
    max_edad_dias: float = MAX_EDAD_DIAS,
    directorio: Optional[Union[str, Path]] = None,
) -> ListasMetadata:
    """Baja del SAT los listados que falten o estén viejos.

    Un listado que no se pudo bajar no borra el que ya estaba en caché: se
    registra el error y se sigue con el anterior. Solo levanta RuntimeError si
    no hay ninguna copia del 69-B (sin ella no se puede validar nada).
    """
    d = Path(directorio).expanduser() if directorio else directorio_cache()
    d.mkdir(parents=True, exist_ok=True)

    pendientes = [(URL_69B, _archivo_69b(d))] + [
        (f"{_BASE_69}/{nombre}", _archivo_69(d, sup)) for sup, nombre in FUENTES_69.items()
    ]
    for url, destino in pendientes:
        if not forzar and _vigente(destino, max_edad_dias):
            continue
        try:
            _descargar(url, destino)
            logger.info("Listado actualizado: %s", destino.name)
        except (requests.RequestException, RuntimeError) as e:
            if not destino.exists():
                if destino == _archivo_69b(d):
                    raise RuntimeError(f"No se pudo bajar la lista 69-B del SAT: {e}") from e
                logger.warning("Sin copia de %s: %s", destino.name, e)
            else:
                logger.warning("Se usa la copia anterior de %s: %s", destino.name, e)

    _INDICE.clear()
    return _cargar_indice(d).metadata


# ---------------------------------------------------------------------------
# Lectura de los CSV del SAT
# ---------------------------------------------------------------------------


def _leer_texto(p: Path) -> str:
    raw = p.read_bytes()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


# En el 69-B la fecha de publicación (página del SAT) depende de la situación.
_COL_FECHA_69B = {
    "Presunto": 5,
    "Desvirtuado": 9,
    "Definitivo": 13,
    "Sentencia Favorable": 17,
}


def parsear_69b(texto: str) -> dict[str, list[dict]]:
    """Listado completo 69-B → {RFC: [{nombre, situacion, fecha_publicacion}]}.

    El archivo trae dos renglones de leyenda antes del encabezado ``No,RFC,...``.
    """
    out: dict[str, list[dict]] = {}
    encabezado = False
    for row in csv.reader(io.StringIO(texto)):
        if not encabezado:
            encabezado = len(row) > 1 and row[0].strip() == "No" and row[1].strip() == "RFC"
            continue
        if len(row) < 4:
            continue
        rfc = row[1].strip().upper()
        if len(rfc) < 12:
            continue
        situacion = row[3].strip()
        col = _COL_FECHA_69B.get(situacion)
        fecha = row[col].strip() if col is not None and col < len(row) else ""
        out.setdefault(rfc, []).append({
            "nombre": row[2].strip(),
            "situacion": situacion,
            "fecha_publicacion": fecha or None,
        })
    if not encabezado:
        raise ValueError("El CSV del 69-B no trae el encabezado 'No,RFC'")
    return out


_MESES = {
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7,
    "agosto": 8, "septiembre": 9, "setiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12,
}


def fecha_corte_69b(texto: str) -> Optional[str]:
    """Fecha de corte del 69-B en ISO (aaaa-mm-dd), igual que la del 69.

    La lee de la leyenda "Información actualizada al 31 de octubre de 2026; ..." del
    primer renglón. Si la leyenda no trae una fecha reconocible, regresa None y el
    llamador usa la fecha de descarga.
    """
    m = re.search(
        r"actualizada?\s+al\s+(\d{1,2})\s+de\s+([a-záéíóú]+)\s+de(?:l)?\s+(\d{4})",
        texto[:2_000], re.I,
    )
    if not m:
        return None
    mes = _MESES.get(m.group(2).lower())
    if not mes:
        return None
    try:
        return date(int(m.group(3)), mes, int(m.group(1))).isoformat()
    except ValueError:
        return None


def parsear_69(texto: str, supuesto: str) -> dict[str, list[dict]]:
    """Un listado del Art. 69 → {RFC: [{nombre, supuesto, tipo_persona, ...}]}.

    Columnas: RFC, razón social, tipo de persona, supuesto, fecha, entidad.
    Cancelados agrega fecha de cancelación y monto antes de la de publicación.
    """
    out: dict[str, list[dict]] = {}
    lector = csv.reader(io.StringIO(texto))
    next(lector, None)
    for row in lector:
        if len(row) < 5:
            continue
        rfc = row[0].strip().upper()
        if len(rfc) < 12:
            continue
        if supuesto == "cancelados":
            fecha, monto, entidad = _col(row, 6), _col(row, 5), _col(row, 7)
        else:
            fecha, monto, entidad = _col(row, 4), None, _col(row, 5)
        registro = {
            "nombre": row[1].strip(),
            "supuesto": supuesto,
            "detalle": _col(row, 3),
            "tipo_persona": _col(row, 2),
            "fecha_primera_publicacion": fecha,
            "entidad_federativa": entidad,
            "monto": monto,
        }
        previos = out.setdefault(rfc, [])
        if registro not in previos:        # Sentencias repite renglones idénticos
            previos.append(registro)
    return out


def _col(row: list[str], i: int) -> Optional[str]:
    return row[i].strip() or None if i < len(row) else None


@dataclass
class _Indice:
    lista_69b: dict[str, list[dict]]
    lista_69: dict[str, list[dict]]
    metadata: ListasMetadata


_INDICE: dict[tuple, _Indice] = {}


def _cargar_indice(d: Path) -> _Indice:
    archivos = [_archivo_69b(d)] + [_archivo_69(d, s) for s in FUENTES_69]
    clave = tuple((str(p), p.stat().st_mtime) for p in archivos if p.exists())
    if clave in _INDICE:
        return _INDICE[clave]

    p69b = _archivo_69b(d)
    texto = _leer_texto(p69b)
    lista_69b = parsear_69b(texto)
    n69b = sum(len(v) for v in lista_69b.values())
    if n69b < _MIN_REGISTROS_69B:
        logger.warning("La lista 69-B en caché trae solo %d registros", n69b)

    lista_69: dict[str, list[dict]] = {}
    fechas_69: list[float] = []
    for sup in FUENTES_69:
        p = _archivo_69(d, sup)
        if not p.exists():
            continue
        fechas_69.append(p.stat().st_mtime)
        for rfc, regs in parsear_69(_leer_texto(p), sup).items():
            lista_69.setdefault(rfc, []).extend(regs)

    meta = ListasMetadata(
        lista_69b_updated_at=fecha_corte_69b(texto) or _iso(p69b.stat().st_mtime),
        lista_69_updated_at=_iso(min(fechas_69)) if fechas_69 else None,
        record_count_69b=n69b,
        record_count_69=sum(len(v) for v in lista_69.values()),
    )
    _INDICE.clear()
    _INDICE[clave] = _Indice(lista_69b, lista_69, meta)
    return _INDICE[clave]


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).date().isoformat()


def _indice(actualizar: bool) -> _Indice:
    d = directorio_cache()
    if actualizar or not _archivo_69b(d).exists():
        actualizar_listas(directorio=d)
    return _cargar_indice(d)


# ---------------------------------------------------------------------------
# Consulta
# ---------------------------------------------------------------------------


def nivel_riesgo(items_69b: list[dict], items_69: list[dict]) -> str:
    """alto: 69-B Definitivo/Presunto o cualquier supuesto del 69.
    medio: solo antecedente aclarado en 69-B. limpio: no aparece."""
    if any(r["situacion"] in ("Definitivo", "Presunto") for r in items_69b) or items_69:
        return "alto"
    if items_69b:
        return "medio"
    return "limpio"


def _match(rfc: str, items_69b: list[dict], items_69: list[dict]) -> MatchListaNegra:
    # Si hay varios registros 69-B, manda el que todavía es riesgo.
    activos = [r for r in items_69b if r["situacion"] in ("Definitivo", "Presunto")]
    principal = (activos or items_69b or [None])[0]
    supuestos: list[str] = []
    for it in items_69:
        if it["supuesto"] not in supuestos:
            supuestos.append(it["supuesto"])
    return MatchListaNegra(
        rfc=rfc,
        en_lista_69b=bool(items_69b),
        situacion_69b=principal["situacion"] if principal else None,
        fecha_publicacion_69b=principal["fecha_publicacion"] if principal else None,
        en_lista_69=bool(items_69),
        supuestos_69=supuestos,
        risk_level=nivel_riesgo(items_69b, items_69),
    )


def _normalizar_rfcs(rfcs: Iterable[str]) -> list[str]:
    """Trim + upper + deduplica preservando orden. RFCs vacíos se descartan."""
    visto: set[str] = set()
    out: list[str] = []
    for rfc in rfcs:
        if not rfc:
            continue
        clean = rfc.strip().upper()
        if not clean or clean in visto:
            continue
        visto.add(clean)
        out.append(clean)
    return out


def consultar_rfcs(
    rfcs: Iterable[str],
    actualizar: bool = True,
) -> tuple[list[MatchListaNegra], ListasMetadata]:
    """Cruza RFCs contra los listados del SAT en caché.

    Con ``actualizar=True`` (default) primero renueva los listados que tengan
    más de 7 días; la primera vez baja ~45 MB. Los RFCs que no aparecen
    vuelven con ``en_lista_*=False`` y ``risk_level="limpio"``.

    Returns:
        (matches en el orden de la entrada normalizada, metadata del caché)

    Raises:
        RuntimeError: si no hay copia del 69-B y no se pudo bajar.
    """
    rfcs_norm = _normalizar_rfcs(rfcs)
    if not rfcs_norm:
        return [], ListasMetadata(None, None)
    idx = _indice(actualizar)
    matches = [
        _match(r, [], []) if r in RFC_GENERICOS
        else _match(r, idx.lista_69b.get(r, []), idx.lista_69.get(r, []))
        for r in rfcs_norm
    ]
    return matches, idx.metadata


def consultar_metadata(actualizar: bool = False) -> ListasMetadata:
    """Fecha y tamaño de los listados en caché (los baja si no hay copia)."""
    return _indice(actualizar).metadata


# ---------------------------------------------------------------------------
# Helpers de alto nivel: detección EFOS / EDOS
# ---------------------------------------------------------------------------


@dataclass
class EdosResultado:
    """Un CFDI marcado como EDOS porque su emisor es EFOS."""
    cfdi_uuid: str
    emisor_rfc: str
    situacion_69b: Optional[str]
    fecha_publicacion_69b: Optional[str]


def detectar_edos(
    cfdis: Iterable[tuple[str, str]],
    actualizar: bool = True,
) -> tuple[list[EdosResultado], ListasMetadata]:
    """Detecta EDOS sobre una lista de tuples (uuid, emisor_rfc).

    Solo cuenta como EDOS si el emisor está en 69-B con `Definitivo` o
    `Presunto`. Aclaraciones (Desvirtuado / Sentencia Favorable) ya no
    representan riesgo fiscal.
    """
    pares = list(cfdis)
    emisores_unicos = _normalizar_rfcs(rfc for _, rfc in pares)
    matches, meta = consultar_rfcs(emisores_unicos, actualizar=actualizar)

    efos_por_rfc = {m.rfc: m for m in matches if m.es_efos}

    edos: list[EdosResultado] = []
    for uuid, emisor in pares:
        if not emisor:
            continue
        m = efos_por_rfc.get(emisor.strip().upper())
        if m is None:
            continue
        edos.append(EdosResultado(
            cfdi_uuid=uuid,
            emisor_rfc=m.rfc,
            situacion_69b=m.situacion_69b,
            fecha_publicacion_69b=m.fecha_publicacion_69b,
        ))
    return edos, meta


# ---------------------------------------------------------------------------
# Helpers de mapping para persistencia en el procesador SQLite
# ---------------------------------------------------------------------------


def clasificar(match: MatchListaNegra) -> str:
    """Etiqueta corta para columnas `*_en_lista_negra`.

    "EFOS"     → en 69-B con Definitivo/Presunto.
    "Aclarado" → en 69-B con Desvirtuado/Sentencia Favorable (antecedente, sin riesgo activo).
    "69"       → solo en lista 69 (créditos firmes, no localizado, etc.).
    "Limpio"   → no aparece en ninguna lista.
    """
    if match.en_lista_69b and match.situacion_69b in ("Definitivo", "Presunto"):
        return "EFOS"
    if match.en_lista_69b:
        return "Aclarado"
    if match.en_lista_69:
        return "69"
    return "Limpio"


def match_to_json_dict(match: MatchListaNegra) -> dict:
    """Serializa el match a dict para guardar en la columna TEXT de SQLite."""
    return {
        "situacion_69b": match.situacion_69b,
        "fecha_publicacion_69b": match.fecha_publicacion_69b,
        "supuestos_69": match.supuestos_69,
        "risk_level": match.risk_level,
    }


__all__ = [
    "MatchListaNegra", "ListasMetadata", "EdosResultado",
    "actualizar_listas", "consultar_rfcs", "consultar_metadata", "detectar_edos",
    "clasificar", "match_to_json_dict", "nivel_riesgo",
    "parsear_69b", "parsear_69", "directorio_cache",
]
