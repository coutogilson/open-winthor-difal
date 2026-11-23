"""Serviço de certificado digital A1 (PFX) para autenticação mútua TLS.

O ``requests`` exige certificados em formato PEM (não aceita .pfx diretamente).
Este serviço converte o certificado PFX (chave privada + certificado + cadeia de
intermediárias) para arquivos PEM temporários em ``temp/certificado_pem/``,
com cache por caminho de arquivo (não reconverte a cada chamada).

Também prepara a estrutura para múltiplos certificados por filial
(``Config.GNRE_CERTIFICADOS_FILIAIS``), permitindo selecionar o PFX correto
conforme o CNPJ da filial da nota — uso futuro.
"""
import os

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509 import Certificate

from config.config import Config

# Diretório dos PEMs convertidos (não versionado)
TEMP_CERT_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    'temp', 'certificado_pem'
)

# Cache: caminho do PFX -> dict com cert_pem/key_pem (arquivos)
_cache = {}


def _serializar_pem(dados_bytes, tipo: str) -> None:
    """Salva bytes PEM em arquivo dentro de TEMP_CERT_DIR."""
    os.makedirs(TEMP_CERT_DIR, exist_ok=True)
    caminho = os.path.join(TEMP_CERT_DIR, tipo)
    with open(caminho, 'wb') as f:
        f.write(dados_bytes)
    return caminho


def converter_pfx_para_pem(caminho_pfx=None, senha=None) -> dict:
    """Converte um certificado PFX (A1) em arquivos PEM (cert + key + cadeia).

    Args:
        caminho_pfx: caminho do .pfx (default: ``Config.GNRE_CERTIFICADO_PATH``).
        senha: senha do certificado (default: ``Config.GNRE_CERTIFICADO_SENHA``).

    Returns:
        dict com ``cert_pem`` (caminho do certificado + cadeia) e
        ``key_pem`` (caminho da chave privada) para usar no ``cert=`` do requests.

    Raises:
        FileNotFoundError: se o .pfx não existir no caminho informado.
        ValueError: se a senha estiver incorreta ou o arquivo não for PFX válido.
    """
    caminho_pfx = caminho_pfx or Config.GNRE_CERTIFICADO_PATH
    senha = senha or Config.GNRE_CERTIFICADO_SENHA

    if not caminho_pfx or not os.path.exists(caminho_pfx):
        raise FileNotFoundError(
            f'Certificado PFX não encontrado: {caminho_pfx}. '
            'Verifique CERTIFICADO_PATH no .env.'
        )

    # Cache por caminho
    cache_key = os.path.abspath(caminho_pfx)
    if cache_key in _cache:
        c = _cache[cache_key]
        if os.path.exists(c['cert_pem']) and os.path.exists(c['key_pem']):
            return c

    try:
        with open(caminho_pfx, 'rb') as f:
            pfx_data = f.read()

        chave_privada, certificado, cadeia = pkcs12.load_key_and_certificates(
            pfx_data,
            senha.encode('utf-8') if senha else None,
        )

        if chave_privada is None or certificado is None:
            raise ValueError('PFX não contém chave privada e/ou certificado.')

        # Chave privada (PKCS#8) -> PEM
        key_pem = chave_privada.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )

        # Certificado + cadeia de intermediárias (se houver) -> PEM
        cert_parts = [certificado.public_bytes(serialization.Encoding.PEM)]
        if cadeia:
            for c in cadeia:
                if isinstance(c, Certificate):
                    cert_parts.append(c.public_bytes(serialization.Encoding.PEM))
        cert_pem = b''.join(cert_parts)

        # Salvar em temp (não versionado)
        base = os.path.splitext(os.path.basename(caminho_pfx))[0]
        # Usa hash do caminho para evitar conflitos entre filiais
        import hashlib
        sufixo = hashlib.md5(cache_key.encode('utf-8')).hexdigest()[:8]

        caminho_cert = _serializar_pem(cert_pem, f'{base}_{sufixo}_cert.pem')
        caminho_key = _serializar_pem(key_pem, f'{base}_{sufixo}_key.pem')

        resultado = {'cert_pem': caminho_cert, 'key_pem': caminho_key}
        _cache[cache_key] = resultado
        return resultado

    except (ValueError, TypeError) as e:
        raise ValueError(
            f'Não foi possível abrir o certificado PFX. '
            f'Verifique a CERTIFICADO_SENHA no .env. Detalhe: {str(e)}'
        )


def obter_certificado_por_filial(cnpj_filial=None) -> dict:
    """Retorna o certificado apropriado para a filial (preparo futuro).

    Se ``Config.GNRE_CERTIFICADOS_FILIAIS`` contiver o CNPJ da filial
    (somente dígitos), usa o PFX correspondente. Caso contrário, usa o
    certificado padrão.
    """
    if cnpj_filial:
        cnpj_limpo = ''.join(filter(str.isdigit, str(cnpj_filial)))
        mapa = Config.GNRE_CERTIFICADOS_FILIAIS or {}
        caminho_filial = mapa.get(cnpj_limpo) or mapa.get(cnpj_filial)
        if caminho_filial:
            return converter_pfx_para_pem(caminho_pfx=caminho_filial)

    return converter_pfx_para_pem()