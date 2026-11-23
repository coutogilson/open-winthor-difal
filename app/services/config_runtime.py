"""Configuração dinâmica em runtime (overlay sobre o config.toml).

A classe ``Config`` (config/config.py) é carregada UMA única vez no import e
seus valores viram atributos estáticos. Para permitir que o usuário ajuste
parâmetros pela interface (tela /configuracao/parametros) SEM editar o
config.toml, esta camada lê um *overlay* persistido na tabela local
``configuracoes_sistema`` (tabela chave/valor).

Regra de precedência (semelhante à receita padrão GNRE):
  1. ``configuracoes_sistema`` (overlay salvo pela interface) — prioridade máxima;
  2. ``Config`` (config.toml) — fallback do primeiro deploy (seed).

O config.toml NUNCA é editado pelo sistema: ele permanece como fonte dos
valores padrão para o primeiro deploy (sem .db), e o usuário aplica apenas
deltas por cima.
"""
from app.models.configuracao import ConfiguracaoSistema


def _get_raw(chave: str, fallback=None):
    """Retorna o valor bruto salvo no overlay, ou o fallback se ausente."""
    return ConfiguracaoSistema.get_valor(chave, fallback)


def get_str(chave: str, fallback: str = '') -> str:
    """Lê uma configuração de texto (com fallback)."""
    valor = _get_raw(chave, fallback)
    if valor is None:
        return fallback
    return str(valor).strip()


def get_int(chave: str, fallback: int = 0) -> int:
    """Lê uma configuração inteira (com fallback).

    Aceita ``0`` como valor válido (ex.: dias de vencimento = 0 → vencimento
    na data de emissão). Em caso de erro de conversão, retorna o fallback.
    """
    valor = _get_raw(chave, fallback)
    try:
        return int(str(valor).strip())
    except (TypeError, ValueError):
        return int(fallback)


def get_bool(chave: str, fallback: bool = False) -> bool:
    """Lê uma configuração booleana (com fallback).

    ``_get_raw`` pode retornar ``False`` (valor salvo) — por isso não usamos
    ``or fallback``, que trataria ``False`` como ausente.
    """
    valor = _get_raw(chave, fallback)
    if isinstance(valor, bool):
        return valor
    if valor is None:
        return fallback
    texto = str(valor).strip().lower()
    if texto in ('1', 'true', 'sim', 's', 'yes'):
        return True
    if texto in ('0', 'false', 'nao', 'n', 'no'):
        return False
    return fallback


def get_list(chave: str, fallback: list = None) -> list:
    """Lê uma configuração de lista, separada por vírgula no overlay.

    O overlay (SQLite) armazena strings; listas são persistidas como
    "UF1,UF2,UF3". O fallback (config.toml) já vem como lista Python.
    """
    if fallback is None:
        fallback = []
    valor = _get_raw(chave, None)
    if valor is None:
        return list(fallback)
    if isinstance(valor, (list, tuple)):
        return list(valor)
    # Separar por vírgula e normalizar (remove espaços e itens vazios)
    itens = [str(i).strip() for i in str(valor).split(',')]
    return [i for i in itens if i]


def set_valor(chave: str, valor, descricao: str = None) -> None:
    """Persiste um valor no overlay (tabela configuracoes_sistema)."""
    ConfiguracaoSistema.set_valor(chave, str(valor), descricao=descricao)


# ======================================================================
# Vencimento da GNRE (regra centralizada — Grupo A)
# ======================================================================
def obter_dias_vencimento() -> int:
    """Retorna a quantidade de dias para o vencimento da GNRE.

    - 0 → vencimento = data atual (dia da emissão da guia);
    - N → vencimento = data atual + N dias.

    Precedência: overlay (configuracoes_sistema) > config.toml (fallback 15).
    """
    from config.config import Config
    return get_int('gnre_dias_vencimento', Config.GNRE_DIAS_VENCIMENTO)


def data_vencimento_gnre(nota=None) -> object:
    """Calcula a data de vencimento da GNRE a partir da DATA ATUAL.

    Regra vigente (17/09/2026): vencimento = data atual + N dias
    (``gnre_dias_vencimento``), e NÃO mais a data de emissão da nota.

    ``timedelta(days=0)`` já resulta na própria data atual — não é necessário
    branch especial para o caso 0.

    O parâmetro ``nota`` é mantido apenas para compatibilidade das chamadas
    existentes; ele não é mais usado no cálculo.
    """
    from datetime import date, timedelta
    dias = obter_dias_vencimento()
    # Proteção contra valores negativos (vencimento nunca antes de hoje)
    if dias < 0:
        dias = 0
    return date.today() + timedelta(days=dias)


def obter_ufs_referencia_vencimento() -> list:
    """UFs cuja <referencia> da GNRE vem do mês/ano do VENCIMENTO.

    Motivo (SEFAZ-SE, verificado em produção em 23/10/2026): a UF rejeita o
    lote com 700 ``item_referencia`` — "Referencia deve ser a mesma do
    vencimento informado" — quando ``referencia.mes/ano`` difere do mês/ano do
    ``dataVencimento``. Como o vencimento passou a ser data atual + N
    (17/09/2026), a referência da nota (mês de apuração) ficou sempre defasada
    para notas de meses anteriores.

    Precedência: overlay (configuracoes_sistema) > Config (config.toml ou
    default do próprio código).

    Atenção (04/11/2026): o deploy preserva o ``config.toml`` do servidor
    (robocopy ``/XF "config.toml"``), então o default de produção vem do
    código (``Config.GNRE_UFS_REFERENCIA_VENCIMENTO``). Overlay gravado vazio
    (tela salva em branco) NÃO desliga a regra: cai no fallback.

    Returns:
        list[str] de siglas em maiúsculas (vazia = nenhuma UF usa a regra).
    """
    from config.config import Config
    fallback = list(Config.GNRE_UFS_REFERENCIA_VENCIMENTO)
    try:
        valores = get_list('gnre_ufs_referencia_vencimento', fallback)
    except RuntimeError:
        # Sem contexto de aplicação (testes unitários, scripts standalone):
        # usa o fallback do Config em vez de falhar.
        valores = fallback
    if not valores:
        # Overlay vazio não pode desligar a regra da SE por acidente.
        valores = fallback
    return [
        str(uf).strip().upper()
        for uf in valores
        if str(uf).strip()
    ]


# ======================================================================
# Verificação de cancelamentos (CPCNFSAID.DTCANCEL — janela configurável)
# ======================================================================
def obter_janela_cancelamentos_dias() -> int:
    """Retorna a janela (em dias) para verificação de cancelamentos.

    A verificação de cancelamentos olha notas canceladas nos últimos N dias
    (PCNFSAID.DTCANCEL >= now - N dias) — NÃO se limita ao período selecionado
    na integração manual.

    Precedência: overlay (configuracoes_sistema) > config.toml (fallback 15).
    """
    from config.config import Config
    return get_int(
        'integracao_cancelamentos_janela_dias',
        Config.CANCELAMENTOS_JANELA_DIAS
    )
