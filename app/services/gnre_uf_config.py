"""Configuração GNRE por UF/receita (padrão receita × UF).

Fonte de verdade oficial: serviço ``GnreConfigUF`` do portal GNRE Nacional
(Manual v2.15). As configurações são coletadas via
``scripts/consultar_config_uf.py`` e salvas em ``config/gnre_uf/<receita>/<UF>.json``.

Este módulo carrega os perfis e expõe funções de consulta por (UF, receita).
O ``gnre_service.montar_dados_gnre`` usa estas funções para montar o XML
de cada guia de forma declarativa (sem condicionais "if uf == ...").

Campos do perfil (Mapeamento direto do GnreConfigUF v2.15):
- documentoOrigem: {exigido: S/N, tipos: [{codigo, descricao}], valor_fonte}
- detalhamentoReceita: {exigido: S/N, codigos: [{codigo, descricao}]}
- produto: {exigido: S/N, codigos: [{codigo, descricao}]}
- referencia: {exigido: S/N, periodos: [...], parcela: S/N}
- dataVencimento / dataPagamento / convenio / valorFecp: S/N/O
- valorExigido: P/T/A/N/PO/TO/AO
- contribuinteDestinatario: S/N/O
- camposAdicionais: [{codigo, titulo, tipo, obrigatorio}]
- aceitaPgPix / enderecoObr / tiposGnre
"""
import json
import os
from datetime import datetime

from config.config import BASE_DIR

# Diretório base dos perfis por receita
GNRE_UF_CONFIG_DIR = os.path.join(BASE_DIR, 'config', 'gnre_uf')

# Cache em memória: {(receita, uf): perfil}
_CACHE = {}


def _norm_uf(uf):
    return (uf or '').strip().upper()


def _norm_receita(receita):
    """Normaliza código de receita para 6 dígitos (ex.: 100102)."""
    receita = str(receita or '').strip()
    if receita.isdigit() and len(receita) < 6:
        receita = receita.zfill(6)
    return receita


def _caminho_perfil(receita, uf):
    """Caminho do arquivo JSON do perfil (receita, uf)."""
    return os.path.join(GNRE_UF_CONFIG_DIR, _norm_receita(receita), f'{_norm_uf(uf)}.json')


def carregar_perfil(receita, uf):
    """
    Carrega o perfil GNRE da (receita, uf) do arquivo JSON correspondente.

    Retorna o dict do perfil, ou None se o arquivo não existir.
    Utiliza cache em memória para evitar leitura repetida do disco.
    """
    receita = _norm_receita(receita)
    uf = _norm_uf(uf)
    chave = (receita, uf)
    if chave in _CACHE:
        return _CACHE[chave]

    caminho = _caminho_perfil(receita, uf)
    if not os.path.exists(caminho):
        print(f"[gnre_uf_config] Aviso: perfil não encontrado para {uf}/{receita} em {caminho}")
        _CACHE[chave] = None
        return None

    try:
        with open(caminho, 'r', encoding='utf-8') as f:
            perfil = json.load(f)
        _CACHE[chave] = perfil
        return perfil
    except (json.JSONDecodeError, OSError) as e:
        print(f"[gnre_uf_config] Erro ao ler perfil {caminho}: {e}")
        _CACHE[chave] = None
        return None


def limpar_cache():
    """Limpa o cache de perfis (útil após gerar/alterar arquivos)."""
    _CACHE.clear()


# ---------------------------------------------------------------------------
# Consultas utilitárias usadas pelo montador XML
# ---------------------------------------------------------------------------
def exige_documento_origem(uf, receita, ambiente=None, nota=None):
    """True se a UF/receita exige documentoOrigem no XML (Manual 216/217/219)."""
    perfil = carregar_perfil(receita, uf)
    if not perfil:
        # Padrão nacional: SIM (erro 219 quando omitido)
        return True
    return (perfil.get('documentoOrigem', {}).get('exigido', 'S') or 'S').upper() != 'N'


def obter_tipo_documento_origem(uf, receita, ambiente=None):
    """
    Retorna o código do tipo de documento de origem preferencial:
    - Se a UF aceita exatamente 1 tipo, usa ele;
    - Se aceita vários, prioriza chaves (22/23/24) → NOTA FISCAL (10) → CTe (21/07/08) → primeiro.
    """
    perfil = carregar_perfil(receita, uf)
    if not perfil or not perfil.get('documentoOrigem', {}).get('tipos'):
        # Default nacional (11/08/2026): tipo 24 = CHAVE DO DFe (chave de
        # acesso NFe, 44 dígitos). A maioria das UFs do portal nacional
        # utiliza chave de acesso como documento de origem — o tipo 10
        # (NOTA FISCAL/numnota) causava rejeição 217 em UFs que exigem
        # chave (ex.: BA/100102 sem perfil). UFs com perfil seguem o tipo
        # oficial de cada uma.
        return '24'

    tipos = [t.get('codigo') for t in perfil['documentoOrigem']['tipos'] if t.get('codigo')]
    if len(tipos) == 1:
        return tipos[0]

    # Prioridade: chaves (22/23/24) → NOTA FISCAL (10) → CTe (07/08/21) → primeiro
    for prioridade in ('22', '23', '24', '10', '21', '07', '08'):
        if prioridade in tipos:
            return prioridade
    return tipos[0]


def obter_detalhamento_receita(uf, receita, ambiente=None):
    """
    Retorna o primeiro código de detalhamentoReceita (6 dígitos) exigido pela
    UF/receita, ou None se não houver. Corrige rejeição 213.
    """
    perfil = carregar_perfil(receita, uf)
    if not perfil or not perfil.get('detalhamentoReceita', {}).get('exigido') == 'S':
        return None
    codigos = perfil['detalhamentoReceita'].get('codigos') or []
    if codigos:
        return str(codigos[0].get('codigo') or '').zfill(6) or None
    return None


def obter_campos_adicionais(uf, receita, ambiente='producao'):
    """
    Retorna os campos adicionais OBRIGATÓRIOS da (UF, receita).

    O perfil JSON registra os campos da PRODUÇÃO (fonte oficial v2.15).
    Se ``ambiente == 'homologacao'`` e houver divergência, o CSV de
    homologação é usado (campos_adicionais.py mantém esse fallback).
    """
    perfil = carregar_perfil(receita, uf)
    if not perfil:
        return []
    return [
        c for c in (perfil.get('camposAdicionais') or [])
        if (c.get('obrigatorio') or 'S').upper() in ('S', 'SIM', '1')
    ]


def obter_valor_exigido(uf, receita, ambiente=None):
    """Retorna o valor exigido (P/T/A/N/PO/TO/AO) da UF/receita, ou 'P' default."""
    perfil = carregar_perfil(receita, uf)
    if not perfil or not perfil.get('valorExigido'):
        return 'P'
    return perfil['valorExigido']


def obter_destinatario(uf, receita, ambiente=None):
    """Retorna S/N/O para contribuinteDestinatario da (UF, receita)."""
    perfil = carregar_perfil(receita, uf)
    if not perfil or not perfil.get('contribuinteDestinatario'):
        return 'S'  # Default nacional: obrigatório
    return perfil['contribuinteDestinatario']


def exige_periodo_referencia(uf, receita, ambiente=None):
    """Retorna True se a UF/receita exige <referencia> no XML (erro 253)."""
    perfil = carregar_perfil(receita, uf)
    if not perfil or not perfil.get('referencia', {}).get('exigido'):
        return True  # Default nacional: exigido
    return perfil['referencia']['exigido'].upper() != 'N'


def resolver_valor_documento_origem(nota, tipo_doc):
    """
    Resolve o VALOR do <documentoOrigem> conforme o tipo do documento.

    - Tipos de CHAVE (22, 23, 24): valor = chave de acesso (44 dígitos).
      - 22 = CHAVE DA NFe → nota.chave_nfe
      - 23 = CHAVE DO CTe/CTe-OS → nota.chave_cte
      - 24 = CHAVE DO DFe → nota.chave_nfe (fallback chave_cte)
    - Tipos de NOTA/CONHECIMENTO (10, 21, 07, 08): valor = número do documento.
      - 10 = NOTA FISCAL → nota.numnota
      - 21/07/08 = CTe → futuro nota.numero_cte (hoje numnota como fallback)

    Retorna string com o valor, ou '' se não for possível determinar.
    """
    if nota is None:
        return ''

    tipo = str(tipo_doc or '').strip()

    # Tipos baseados em CHAVE (44 dígitos)
    if tipo in ('22', '23', '24'):
        chave = ''
        if tipo == '22':
            chave = (nota.chave_nfe or '').strip()
        elif tipo == '23':
            chave = (getattr(nota, 'chave_cte', None) or '').strip()
        else:  # 24 = CHAVE DO DFe (NFe ou CTe)
            chave = (nota.chave_nfe or '').strip() or \
                (getattr(nota, 'chave_cte', None) or '').strip()
        return chave

    # Tipos baseados em NÚMERO do documento
    num = str(getattr(nota, 'numnota', None) or '').strip()
    return num if num.isdigit() else ''


def obter_valor_minimo_guia(uf, receita, ambiente=None):
    """
    Retorna o valor mínimo da guia para a UF/receita, ou None se não houver mínimo.

    Algumas UFs exigem que o valor total da guia seja >= um mínimo (ex.: MA = R$ 10,00).
    Quando a nota individual é menor que o mínimo, o sistema pode agrupar múltiplas notas
    em uma única guia (tipoGnre=1 — Múltiplos Documentos de Origem).
    """
    perfil = carregar_perfil(receita, uf)
    if not perfil:
        return None
    valor = perfil.get('valorMinimoGuia')
    if valor is None:
        return None
    try:
        return float(valor)
    except (TypeError, ValueError):
        return None


def obter_ufs_disponiveis(receita):
    """Lista as UFs com perfil JSON salvo para a receita informada."""
    caminho_receita = os.path.join(GNRE_UF_CONFIG_DIR, _norm_receita(receita))
    if not os.path.isdir(caminho_receita):
        return []
    ufs = []
    for nome in os.listdir(caminho_receita):
        if nome.endswith('.json'):
            ufs.append(nome[:-5])
    return sorted(ufs)

def obter_valor_minimo_pagamento(uf, receita, ambiente=None):
    """
    Valor mínimo de PAGAMENTO aplicado pela própria UF (acréscimo automático).

    Diferente de ``valorMinimoGuia`` (MA): a UF NÃO rejeita a guia abaixo do
    mínimo — ela aceita o valor enviado e eleva o pagamento ao mínimo
    sozinha. Ex.: TO = R$ 3,00 (Portaria SEFAZ n. 801/2019, redação da
    Portaria SEFAZ n. 703/2026): guia enviada com R$ 2,57 é processada com
    sucesso e o pagamento passa a R$ 3,00. Não há agrupamento/reserva.
    """
    perfil = carregar_perfil(receita, uf)
    if not perfil:
        return None
    valor = perfil.get('valorMinimoPagamento')
    if valor is None:
        return None
    try:
        return float(valor)
    except (TypeError, ValueError):
        return None


def extrair_valor_codigo_barras(codigo_barras):
    """
    Lê o valor (R$) embutido no código de barras de arrecadação (44 dígitos,
    padrão FEBRABAN iniciado por '8'). Posição 3 = identificador de valor:
    6/8 → valor efetivo em reais nas posições 5-15 (centavos). Retorna None
    quando o código não traz valor efetivo ou não é reconhecido.
    """
    codigo = ''.join(ch for ch in str(codigo_barras or '') if ch.isdigit())
    if len(codigo) != 44 or codigo[0] != '8' or codigo[2] not in ('6', '8'):
        return None
    try:
        centavos = int(codigo[4:15])
    except ValueError:
        return None
    return centavos / 100 if centavos > 0 else None


def aplicar_valor_minimo_pagamento(guia, valor_retorno=None):
    """
    Ajusta ``guia.valor_total`` ao valor que a UF efetivamente cobra após a
    emissão (acréscimo automático do mínimo de pagamento, ex.: TO R$ 3,00).

    Fonte de verdade, nesta ordem: ``valorGNRE`` do retorno do lote
    (``valor_retorno``), o valor embutido no código de barras e, na falta
    de ambos, o ``valorMinimoPagamento`` do perfil da UF.
    ``valor_principal``/``valor_fecp`` ficam intactos (o ICMS devido não
    muda — a diferença é acréscimo da UF). Retorna o acréscimo aplicado
    (float) ou 0.0.
    """
    uf = (getattr(guia, 'uf_favorecida', None) or '').upper()
    receita = getattr(guia, 'codigo_receita', None) or '100102'
    minimo = obter_valor_minimo_pagamento(uf, receita)
    if not minimo:
        return 0.0

    atual = float(getattr(guia, 'valor_total', None) or 0)
    if atual >= minimo:
        return 0.0

    cobrado = None
    for candidato in (
        _para_float(valor_retorno),
        extrair_valor_codigo_barras(getattr(guia, 'codigo_barras', None)),
    ):
        if candidato and candidato > atual:
            cobrado = candidato
            break
    if not cobrado:
        cobrado = minimo

    guia.valor_total = round(cobrado, 2)
    return round(cobrado - atual, 2)


def _para_float(valor):
    try:
        return float(str(valor).strip()) if valor not in (None, '') else None
    except (TypeError, ValueError):
        return None


def aplicar_vencimento_retorno(guia, data_retorno):
    """
    Grava em ``guia.data_vencimento`` o vencimento que a UF devolve no
    resultado do lote, quando difere do enviado.

    Algumas UFs recalculam a data ("Data de Vencimento recalculada pela UF
    favorecida!" — ex.: TO, NF 4208: enviada 11/12/2026, devolvida
    10/12/2026). A data do retorno é a que vale para o pagamento e para o
    lançamento no PCLANC. Retorna True se alterou.
    """
    texto = str(data_retorno or '').strip()[:10]
    if not texto:
        return False
    try:
        nova = datetime.strptime(texto, '%Y-%m-%d').date()
    except ValueError:
        return False
    atual = getattr(guia, 'data_vencimento', None)
    if isinstance(atual, datetime):
        atual = atual.date()
    if atual == nova:
        return False
    guia.data_vencimento = nova
    return True


def aplicar_retorno_uf(guia, retorno=None):
    """
    Aplica na guia recém-EMITIDA os dados efetivos devolvidos pela UF:
    vencimento recalculado e valor com acréscimo do mínimo de pagamento.
    ``retorno`` é o dict do resultado (``data_vencimento``/``valor_gnre``).
    """
    retorno = retorno or {}
    aplicar_vencimento_retorno(guia, retorno.get('data_vencimento'))
    return aplicar_valor_minimo_pagamento(guia, retorno.get('valor_gnre'))
