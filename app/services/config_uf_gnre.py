"""Configuração GNRE por UF/receita (wrapper de compatibilidade).

Este módulo é o **wrapper** que delega as regras por UF/receita ao carregador
declarativo ``gnre_uf_config.py`` (perfis JSON em ``config/gnre_uf/<receita>/<UF>.json``),
mantendo as mesmas funções públicas usadas pelo ``gnre_service.py``:

- ``exige_documento_origem(uf, receita, ambiente, nota)`` → True/False
- ``obter_tipo_documento_origem(uf, receita, ambiente)`` → código (ex.: '24')
- ``obter_detalhamento_receita(uf, receita, ambiente)`` → código ou None
- ``montar_detalhamento_xml(uf, receita)`` → bloco XML ou ''

Fonte de verdade oficial: serviço ``GnreConfigUF`` (Manual v2.15, produção),
coletado via ``scripts/consultar_config_uf.py`` e convertido em perfis via
``scripts/gerar_config_uf_json.py``.

ATENÇÃO (09/08/2026 → 10/08/2026): os códigos empíricos antigos (PR 66,
RS 91, SE 94, SC 96) foram SUBSTITUÍDOS pelos códigos oficiais do portal
(PR 107, RS 74, SE 77, SC 84, AC 120, MT tipo 22 CHAVE DA NFe).
"""
from app.services.gnre_uf_config import (
    exige_documento_origem,
    obter_tipo_documento_origem,
    obter_detalhamento_receita,
    obter_valor_minimo_guia,
    limpar_cache,
)


# ---------------------------------------------------------------------------
# Funções públicas mantidas por compatibilidade (delegam ao carregador)
# ---------------------------------------------------------------------------
def montar_detalhamento_xml(uf, receita):
    """Monta o bloco XML <detalhamentoReceita> se exigido pela UF/receita."""
    codigo = obter_detalhamento_receita(uf, receita)
    if codigo:
        return f"<detalhamentoReceita>{codigo}</detalhamentoReceita>"
    return ''