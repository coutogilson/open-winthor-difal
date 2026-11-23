"""Serviço de geração do script SQL PCLANC para uma guia.

Lê o template ``scripts/integracao_pclanc.sql`` e substitui os placeholders
(``<NUMNOTA>``, ``<CODFILIAL>``, etc.) pelos valores reais da guia/nota/UF,
pronto para copiar e colar no DBeaver.

25/08/2026 (PCLANC INDIVIDUAL): guia consolidada (tipoGnre=1) gera UM bloco
SQL POR NOTA vinculada (NUMNOTA/NUMTRANSVENDA/VALOR da própria nota; mesmo
código de barras/vencimento da guia) — a contabilização é individual, como
seria sem o agrupamento.

ATENÇÃO: nenhuma escrita no Oracle é feita aqui — apenas montagem de texto.
"""
import os
from datetime import datetime, date

from app.models.configuracao import FornecedorUF
from app.services.fcp_separado import valores_gnre_para_nota
from config.config import Config

_BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_TEMPLATE_PATH = os.path.join(_BASE_DIR, 'scripts', 'integracao_pclanc.sql')


def _ler_template() -> str:
    """Lê o template SQL de referência do projeto."""
    try:
        with open(_TEMPLATE_PATH, 'r', encoding='utf-8') as f:
            return f.read()
    except FileNotFoundError:
        # Fallback inline mínimo (caso o arquivo não exista)
        return _TEMPLATE_FALLBACK


def _montar_sql_para_nota(guia, nota) -> str:
    """Monta o script SQL PCLANC completo para UMA nota da guia."""
    fornecedor = None
    if guia.uf_favorecida:
        fornecedor = FornecedorUF.get_fornecedor_por_uf(guia.uf_favorecida)

    numnota = nota.numnota if nota else None
    codfilial = nota.codfilial if nota else None
    numtransvenda = nota.numtransvenda if nota else None
    codconta = fornecedor.codconta if fornecedor else Config.CODCONTA_PADRAO
    codfornec = fornecedor.codfornec if fornecedor else None

    # TIPOPARCEIRO: 'F' = Fornecedor cadastrado; 'O' = Outros (SEFAZ não cadastrado)
    if fornecedor:
        tipoparceiro = 'F'
        nome_fornecedor = fornecedor.fornecedor or ''
    else:
        tipoparceiro = 'O'
        # Caso tipoparceiro seja 'O', usar "SEFAZ {UF} - DIFAL"
        uf_sigla = (guia.uf_favorecida or '').upper()
        nome_fornecedor = f'SEFAZ {uf_sigla} - DIFAL' if uf_sigla else ''

    # Valor INDIVIDUAL da nota (mesma base do lançamento: valores_gnre_para_nota)
    _, _, total_nota = valores_gnre_para_nota(nota)
    valor = float(total_nota or 0)
    codigo_barras = guia.codigo_barras or ''
    dtvenc = (guia.data_vencimento.strftime('%d/%m/%Y')
              if guia.data_vencimento else '')
    recnum = ':RECNUM'  # usuário anota no passo 2

    # Datas do lançamento (formato YYYY-MM-DD para TO_DATE).
    # DTLANC é gerado com TO_CHAR(SYSDATE,'YYYY-MM-DD') direto no template.
    # DTEMISSAO/DTCOMPETENCIA seguem a DATA DE EMISSÃO DA NOTA (sem hora),
    # conforme ajuste 12/08/2026.
    data_emissao = (
        nota.data_emissao.strftime('%Y-%m-%d')
        if nota and nota.data_emissao else ''
    )

    # Mapa de substituição dos placeholders do template
    substituicoes = {
        '<NUMNOTA>': str(numnota) if numnota is not None else 'NULL',
        '<CODFILIAL>': str(codfilial) if codfilial is not None else 'NULL',
        '<CODCONTA>': str(codconta) if codconta else '100018',
        '<NUMTRANSVENDA>': str(numtransvenda) if numtransvenda is not None else 'NULL',
        '<CODIGO_BARRAS_44DIG>': codigo_barras or 'NULL',
        '<CODIGO_BARRAS>': codigo_barras or '',
        '<CODFORNEC_UF>': str(codfornec) if codfornec else 'NULL',
        '<VALOR_TOTAL>': f'{valor:.2f}',
        '<DD/MM/AAAA>': dtvenc or '01/01/2099',
        '<NOME_FORNECEDOR_UF>': nome_fornecedor or '',
        '<TIPOPARCEIRO>': tipoparceiro,
        '<DTEMISSAO>': data_emissao or 'NULL',
        '<DTCOMPETENCIA>': data_emissao or 'NULL',
        '<RECNUM_USADO>': recnum,
        '<RECNUM>': recnum,
    }

    template = _ler_template()
    sql_completo = template
    for chave, valor_sub in substituicoes.items():
        sql_completo = sql_completo.replace(chave, valor_sub)

    # Cabeçalho dinâmico informativo (por nota)
    cabecalho = (
        '-- ============================================================\n'
        '-- INTEGRACAO DIFAL -> PCLANC (Winthor/Oracle)\n'
        f'-- Guia #{guia.id} | Nota: {numnota or "-"} | UF: {guia.uf_favorecida or "-"} | Valor: {valor:.2f}\n'
        f'-- Gerado em: {datetime.now().strftime("%d/%m/%Y %H:%M")}\n'
        '-- Substitua :RECNUM pelo valor retornado no passo 2.\n'
        '-- Execute MANUALMENTE no DBeaver com commit controlado.\n'
        '-- ============================================================\n\n'
    )
    return cabecalho + sql_completo


def gerar_pclanc_sql(guia) -> dict:
    """Monta o script SQL completo de integração PCLANC de uma guia.

    Args:
        guia: instância de GuiaGNRE (com relacionamento ``nota`` carregado).

    Returns:
        dict com: guia_id, numnota, uf, valor_total, codigo_barras,
        sql_completo (script inteiro preenchido — 1 bloco por nota quando a
        guia é consolidada tipoGnre=1).
    """
    # Notas do lançamento: guia simples → âncora; guia multi → todas vinculadas
    if getattr(guia, 'is_multi', False):
        notas = guia.notas_vinculadas()
    else:
        notas = [guia.nota] if guia.nota else []

    if not notas:
        return {
            'guia_id': guia.id,
            'numnota': None,
            'uf': guia.uf_favorecida,
            'valor_total': float(guia.valor_total or 0),
            'codigo_barras': guia.codigo_barras or '',
            'sql_completo': (
                '-- Guia sem notas vinculadas para lançamento no PCLANC.\n'
                '-- Verifique os vínculos em guias_notas_vinculos.'
            ),
        }

    blocos = [_montar_sql_para_nota(guia, nota) for nota in notas]

    eh_multi = getattr(guia, 'is_multi', False)
    cabecalho_geral = (
        '-- ============================================================\n'
        '-- INTEGRACAO DIFAL -> PCLANC (Winthor/Oracle)\n'
        f'-- Guia #{guia.id} | UF: {guia.uf_favorecida or "-"} | '
        f'Valor total: {float(guia.valor_total or 0):.2f}\n'
        + (
            f'-- GUIA CONSOLIDADA (tipoGnre=1): {len(notas)} lançamento(s) '
            f'— 1 POR NOTA (PCLANC individual). Execute TODOS os blocos.\n'
            if eh_multi
            else '-- Lançamento único (guia simples).\n'
        )
        + '-- Execute MANUALMENTE no DBeaver com commit controlado.\n'
        '-- ============================================================\n\n'
    )

    return {
        'guia_id': guia.id,
        'numnota': notas[0].numnota if notas else None,
        'uf': guia.uf_favorecida,
        'valor_total': float(guia.valor_total or 0),
        'codigo_barras': guia.codigo_barras or '',
        'sql_completo': cabecalho_geral + '\n'.join(blocos),
    }


# Fallback inline mínimo usado apenas se scripts/integracao_pclanc.sql faltar.
_TEMPLATE_FALLBACK = """-- TEMPLATE NAO ENCONTRADO
-- Execute manualmente: SELECT PROXNUMLANC FROM PCCONSUM;
"""
