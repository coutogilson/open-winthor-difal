"""Validação do XML de Lote GNRE contra os schemas XSD do Portal.

Usa ``lxml.etree.XMLSchema`` para validar o XML gerado pelo
``GNREService.gerar_xml_lote()`` **antes** do envio ao webservice, evitando
gastar chamadas ao portal com XML malformado.

Os XSDs oficiais estão na pasta ``Manual_de_Integracao_Contribuintes_GNRE_v2.15/``
(incluídos no projeto — 18/08/2026: corrigido de v2.11, que não existe). O
``lote_gnre_v2.00.xsd`` faz include de ``dados_gnre_v1.00.xsd``,
``dados_gnre_v2.00.xsd`` e, indiretamente, ``tiposBasicoGNRE_v1.00/v2.00`` —
o lxml resolve os ``schemaLocation`` relativos ao diretório do XSD principal
automaticamente.
"""
import os

from lxml import etree

# Diretório dos XSDs oficiais do Manual de Integração GNRE v2.15
XSD_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    'Manual_de_Integracao_Contribuintes_GNRE_v2.15'
)

XSD_LOTE = os.path.join(XSD_DIR, 'lote_gnre_v2.00.xsd')

# Cache do schema compilado (evita recompilar a cada chamada)
_schema_cache = None


def _obter_schema():
    """Carrega e compila o XSD do lote GNRE v2.00 (com cache)."""
    global _schema_cache
    if _schema_cache is not None:
        return _schema_cache

    if not os.path.exists(XSD_LOTE):
        raise FileNotFoundError(
            f'XSD não encontrado: {XSD_LOTE}. '
            'A pasta Manual_de_Integracao_Contribuintes_GNRE_v2.15 deve existir no projeto.'
        )

    # etree.parse resolve os schemaLocation relativos ao diretório do XSD
    xmlschema_doc = etree.parse(XSD_LOTE)
    _schema_cache = etree.XMLSchema(xmlschema_doc)
    return _schema_cache


def validar_xml_lote(xml_bytes):
    """Valida o XML do lote GNRE contra o schema ``lote_gnre_v2.00.xsd``.

    Args:
        xml_bytes: ``bytes`` (ou ``str``) do XML do lote gerado por
            ``GNREService.gerar_xml_lote()``.

    Returns:
        dict com:
        - ``valido``: bool indicando se o XML está válido;
        - ``erros``: lista de strings com as mensagens de erro (vazia se válido).
    """
    if isinstance(xml_bytes, str):
        xml_bytes = xml_bytes.encode('utf-8')

    try:
        schema = _obter_schema()
        doc = etree.fromstring(xml_bytes)
        valido = schema.validate(doc)

        erros = []
        if not valido:
            for erro in schema.error_log:
                erros.append(
                    f'Linha {erro.line}, coluna {erro.column}: '
                    f'{erro.level_name}: {erro.message}'
                )
        return {'valido': valido, 'erros': erros}

    except (etree.XMLSyntaxError, ValueError) as e:
        return {'valido': False, 'erros': [f'Erro de sintaxe XML: {str(e)}']}
    except Exception as e:
        return {'valido': False, 'erros': [f'Erro na validação: {str(e)}']}