"""
Fixtures compartidos para todos los tests.

pytest carga este archivo automáticamente. Los fixtures definidos aquí
están disponibles en cualquier test sin necesidad de importarlos.
"""

import pytest
from pathlib import Path

FIXTURES_DIR = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def keyring_en_memoria():
    """
    Backend de keyring en memoria para TODOS los tests: las credenciales nunca
    tocan el keychain real del SO. Se aísla por test (cada uno arranca vacío).
    """
    keyring = pytest.importorskip("keyring")
    from keyring.backend import KeyringBackend

    class _MemKeyring(KeyringBackend):
        priority = 1

        def __init__(self):
            self._store: dict = {}

        def set_password(self, service, username, password):
            self._store[(service, username)] = password

        def get_password(self, service, username):
            return self._store.get((service, username))

        def delete_password(self, service, username):
            self._store.pop((service, username), None)

    anterior = keyring.get_keyring()
    keyring.set_keyring(_MemKeyring())
    try:
        yield
    finally:
        keyring.set_keyring(anterior)




@pytest.fixture(autouse=True)
def sin_instalacion_de_navegador(monkeypatch):
    """
    Los tests nunca deben descargar Chromium: se marca el navegador como ya verificado. Los tests de
    portal/setup.py (test_portal_setup.py) revierten el flag localmente.
    """
    from sat_descarga.portal import setup

    monkeypatch.setattr(setup, "_install_checked", True)


@pytest.fixture(autouse=True)
def indexado_apagado(monkeypatch):
    """
    Indexado automático al procesador (procesador/indexar.py) APAGADO en todas
    las pruebas: ni el lifespan indexa la carpeta de descargas real ni una
    descarga simulada escribe en el `procesador.db` real. Las pruebas del
    indexado lo encienden a mano.
    """
    monkeypatch.setenv("SAT_DM_SIN_INDEXADO", "1")



@pytest.fixture
def fixtures_dir():
    """Ruta al directorio de fixtures."""
    return FIXTURES_DIR


@pytest.fixture
def test_cer():
    """Ruta al certificado de prueba (.cer)."""
    return str(FIXTURES_DIR / "test_fiel.cer")


@pytest.fixture
def test_key():
    """Ruta a la llave privada de prueba (.key)."""
    return str(FIXTURES_DIR / "test_fiel.key")


@pytest.fixture
def test_password():
    """Contraseña de la llave de prueba."""
    return "12345678"


@pytest.fixture
def test_rfc():
    """RFC del certificado de prueba."""
    return "XAXX010101000"
