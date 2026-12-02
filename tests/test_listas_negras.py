"""Listas negras del SAT (Art. 69 y 69-B): parseo de los CSV y consulta en caché."""

import pytest
import requests

from sat_descarga.utils import listas_negras as ln

CSV_69B = (
    '"Información actualizada al 31 de octubre de 2026; los listados a que se hace mención",,,\n'
    "Listado completo de contribuyentes (Artículo 69-B del CFF),,,\n"
    "No,RFC,Nombre del Contribuyente,Situación del contribuyente,Oficio presunción SAT,"
    "Publicación SAT presuntos,c6,c7,Oficio desvirtuados SAT,Publicación SAT desvirtuados,"
    "c10,c11,Oficio definitivos SAT,Publicación SAT definitivos,c14,c15,Oficio sentencia SAT,"
    "Publicación SAT sentencia\n"
    "1,EFO010101AA1,EMISORA FANTASMA SA DE CV,Definitivo,o,01/02/2020,,,,,,,o,15/06/2020,,,,\n"
    "2,PRE020202BB2,PRESUNTA SA DE CV,Presunto,o,10/03/2026,,,,,,,,,,,,\n"
    "3,DES030303CC3,DESVIRTUADA SA DE CV,Desvirtuado,o,01/01/2019,,,o,20/05/2019,,,,,,,,\n"
)

CSV_FIRMES = (
    "RFC,RAZON SOCIAL,TIPO PERSONA,SUPUESTO,FECHA DE PRIMERA PUBLICACION,ENTIDAD FEDERATIVA\n"
    "FIR040404DD4,CREDITOS FIRMES SA DE CV,M,FIRMES,01/01/2014,GUERRERO\n"
    "XAXX010101000,PUBLICO EN GENERAL,F,FIRMES,01/01/2014,CIUDAD DE MEXICO\n"
    "PRE020202BB2,PRESUNTA SA DE CV,M,FIRMES,01/01/2015,JALISCO\n"
)

CSV_CANCELADOS = (
    "RFC,RAZÓN SOCIAL,TIPO PERSONA,SUPUESTO,FECHA DE CANCELACIÓN,MONTO ,FECHA DE PUBLICACIÓN,ENTIDAD FEDERATIVA\n"
    'CAN050505EE5,CANCELADA SA DE CV,M,CANCELADOS POR INSOLVENCIA,28/05/2019,"1,390,273",20/08/2019,SONORA\n'
)

CSV_SENTENCIAS = (
    "RFC,RAZÓN SOCIAL,TIPO PERSONA,SUPUESTO,FECHAS DE PRIMERA PUBLICACION,ENTIDAD FEDERATIVA\n"
    "SEN060606FF6,SENTENCIADA,F,SENTENCIAS,01/01/2014,YUCATAN\n"
    "SEN060606FF6,SENTENCIADA,F,SENTENCIAS,01/01/2014,YUCATAN\n"
)


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setenv("SAT_DM_LISTAS_DIR", str(tmp_path))
    ln._INDICE.clear()
    (tmp_path / "69b.csv").write_bytes(CSV_69B.encode("cp1252"))
    (tmp_path / "69_firmes.csv").write_text(CSV_FIRMES, encoding="utf-8")
    (tmp_path / "69_cancelados.csv").write_bytes(CSV_CANCELADOS.encode("cp1252"))
    (tmp_path / "69_sentencias.csv").write_text(CSV_SENTENCIAS, encoding="utf-8")
    yield tmp_path
    ln._INDICE.clear()


def test_parsear_69b_toma_la_fecha_segun_la_situacion():
    lista = ln.parsear_69b(CSV_69B)
    assert lista["EFO010101AA1"][0]["fecha_publicacion"] == "15/06/2020"
    assert lista["PRE020202BB2"][0]["fecha_publicacion"] == "10/03/2026"
    assert lista["DES030303CC3"][0]["situacion"] == "Desvirtuado"
    assert lista["DES030303CC3"][0]["fecha_publicacion"] == "20/05/2019"
    assert ln.fecha_corte_69b(CSV_69B) == "2026-10-31"


def test_fecha_corte_69b_sin_fecha_reconocible():
    assert ln.fecha_corte_69b('"Información actualizada al cierre del mes; ..."') is None
    assert ln.fecha_corte_69b('"Información actualizada al 31 de brumario de 2026; ..."') is None
    assert ln.fecha_corte_69b('"Información actualizada al 31 de febrero de 2026; ..."') is None


def test_parsear_69b_sin_encabezado_falla():
    with pytest.raises(ValueError):
        ln.parsear_69b("RFC,Nombre\nAAA010101AAA,X\n")


def test_parsear_cancelados_lee_monto_y_fecha_de_publicacion():
    reg = ln.parsear_69(CSV_CANCELADOS, "cancelados")["CAN050505EE5"][0]
    assert reg["monto"] == "1,390,273"
    assert reg["fecha_primera_publicacion"] == "20/08/2019"
    assert reg["entidad_federativa"] == "SONORA"
    assert reg["detalle"] == "CANCELADOS POR INSOLVENCIA"


def test_parsear_69_quita_renglones_repetidos():
    assert len(ln.parsear_69(CSV_SENTENCIAS, "sentencias")["SEN060606FF6"]) == 1


def test_consultar_rfcs_clasifica(cache):
    matches, meta = ln.consultar_rfcs(
        [" efo010101aa1", "PRE020202BB2", "DES030303CC3", "FIR040404DD4",
         "LIM070707GG7", "EFO010101AA1", ""],
        actualizar=False,
    )
    por_rfc = {m.rfc: m for m in matches}
    assert [m.rfc for m in matches] == [
        "EFO010101AA1", "PRE020202BB2", "DES030303CC3", "FIR040404DD4", "LIM070707GG7",
    ]
    assert ln.clasificar(por_rfc["EFO010101AA1"]) == "EFOS"
    assert por_rfc["EFO010101AA1"].risk_level == "alto"
    assert por_rfc["PRE020202BB2"].supuestos_69 == ["firmes"]
    assert ln.clasificar(por_rfc["DES030303CC3"]) == "Aclarado"
    assert por_rfc["DES030303CC3"].risk_level == "medio"
    assert ln.clasificar(por_rfc["FIR040404DD4"]) == "69"
    assert por_rfc["LIM070707GG7"].risk_level == "limpio"
    assert meta.record_count_69b == 3
    assert meta.lista_69b_updated_at == "2026-10-31"


def test_rfc_generico_nunca_se_marca(cache):
    (m,), _ = ln.consultar_rfcs(["XAXX010101000"], actualizar=False)
    assert ln.clasificar(m) == "Limpio"


def test_detectar_edos(cache):
    edos, _ = ln.detectar_edos(
        [("uuid-1", "EFO010101AA1"), ("uuid-2", "DES030303CC3"), ("uuid-3", "FIR040404DD4")],
        actualizar=False,
    )
    assert [(e.cfdi_uuid, e.situacion_69b) for e in edos] == [("uuid-1", "Definitivo")]


def test_actualizar_conserva_la_copia_si_el_sat_falla(cache, monkeypatch):
    def caido(*a, **k):
        raise requests.ConnectionError("sin red")

    monkeypatch.setattr(ln.requests, "get", caido)
    meta = ln.actualizar_listas(forzar=True)
    assert meta.record_count_69b == 3


def test_sin_copia_del_69b_y_sin_red_avisa(tmp_path, monkeypatch):
    monkeypatch.setenv("SAT_DM_LISTAS_DIR", str(tmp_path))
    ln._INDICE.clear()

    def caido(*a, **k):
        raise requests.ConnectionError("sin red")

    monkeypatch.setattr(ln.requests, "get", caido)
    with pytest.raises(RuntimeError, match="69-B"):
        ln.consultar_rfcs(["AAA010101AAA"])
