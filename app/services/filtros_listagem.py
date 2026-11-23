"""Helpers para filtros de listagem em /notas e /guias.

Centraliza a normalização de parâmetros de filtro (período, UF, filial,
busca, status) e a montagem de query strings para preservar filtros em
links de paginação/ordenação. Todas as colunas de ordenação são validadas
contra uma lista permitida por tela (evita SQL injection por nome de coluna
arbitrário).
"""
from datetime import datetime, date, timedelta


def parse_data(valor: str | None):
    """Converte string 'YYYY-MM-DD' para date, retornando None se inválida."""
    if not valor:
        return None
    try:
        return datetime.strptime(valor.strip(), '%Y-%m-%d').date()
    except (ValueError, TypeError):
        return None


def parse_filtros(args, campos_ordenaveis):
    """Normaliza parâmetros de filtro de uma request.

    Args:
        args: ``request.args`` (MultiDict do Flask).
        campos_ordenaveis: lista de colunas permitidas para ordenação.

    Returns:
        dict com chaves: data_inicio, data_fim, uf, filial, busca, status,
        status_gnre, per_page, ordenar_por, ordem, page.
    """
    data_inicio = parse_data(args.get('data_inicio'))
    data_fim = parse_data(args.get('data_fim'))

    # Valida período (troca se invertido)
    if data_inicio and data_fim and data_inicio > data_fim:
        data_inicio, data_fim = data_fim, data_inicio

    status = (args.get('status') or '').strip()
    # Situação da GNRE (status da guia da nota) — filtro separado do status
    # da nota (ATIVA/CANCELADA/DEVOLVIDA).
    status_gnre = (args.get('status_gnre') or '').strip().upper()
    uf = (args.get('uf') or '').strip().upper()
    filial = (args.get('filial') or '').strip()
    busca = (args.get('busca') or '').strip()

    # Quantidade de registros por página (20/50/100/200) — padrão 50
    try:
        per_page = int(args.get('per_page', 50))
    except (TypeError, ValueError):
        per_page = 50
    if per_page not in (20, 50, 100, 200):
        per_page = 50

    # Ordenação: valida contra lista permitida
    ordenar_por = (args.get('ordenar_por') or '').strip()
    if ordenar_por not in campos_ordenaveis:
        ordenar_por = campos_ordenaveis[0] if campos_ordenaveis else ''

    ordem = (args.get('ordem') or 'desc').strip().lower()
    if ordem not in ('asc', 'desc'):
        ordem = 'desc'

    try:
        page = max(int(args.get('page', 1)), 1)
    except (ValueError, TypeError):
        page = 1

    return {
        'data_inicio': data_inicio,
        'data_fim': data_fim,
        'uf': uf,
        'filial': filial,
        'busca': busca,
        'status': status,
        'status_gnre': status_gnre,
        'ordenar_por': ordenar_por,
        'ordem': ordem,
        'page': page,
        'per_page': per_page,
    }


def uri_filtros(args, **override):
    """Monta query string preservando filtros atuais (para paginação/ordenação).

    Args:
        args: ``request.args`` do Flask.
        **override: pares chave/valor para substituir (opcional).

    Returns:
        str com a query string (sem '?'), ou '' se vazia.
    """
    filtros = {}
    for chave in ('data_inicio', 'data_fim', 'uf', 'filial', 'busca', 'status',
                  'status_gnre', 'per_page', 'ordenar_por', 'ordem'):
        valor = args.get(chave)
        if valor:
            filtros[chave] = valor

    for chave, valor in override.items():
        if valor:
            filtros[chave] = valor
        else:
            filtros.pop(chave, None)

    # 'page' só aparece quando passada explicitamente no override (links de
    # paginação "Anterior"/"Próxima"). Não é coletada da request.args nas
    # chaves acima, então trocar filtro/ordenação naturalmente volta à
    # página 1 sem precisar removê-la aqui.
    from urllib.parse import urlencode
    return urlencode(filtros)


def atalho_periodo(atalho: str):
    """Retorna (data_inicio, data_fim) para atalhos de período.

    Atalhos válidos: 'hoje', 'ontem', 'semana'.
    """
    hoje = date.today()

    if atalho == 'hoje':
        return hoje, hoje
    if atalho == 'ontem':
        ontem = hoje - timedelta(days=1)
        return ontem, ontem
    if atalho == 'semana':
        # Segunda-feira da semana atual
        segunda = hoje - timedelta(days=hoje.weekday())
        return segunda, hoje

    return None, None