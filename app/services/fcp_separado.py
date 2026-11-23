"""Serviço de apoio para UFs cujo FCP (FECOEP) NÃO é emitido na GNRE nacional.

Alguns estados (ex.: AL) exigem que o FCP seja pago em página própria da SEFAZ
(tipo de receita FECOEP) e NÃO junto com a GNRE de DIFAL no portal nacional.

Para essas UFs:
- A guia GNRE é emitida SOMENTE com o valor do DIFAL (valor_fecp = 0);
- O `valor_total` da guia passa a ser apenas o DIFAL (FCP fica fora);
- A tela /notas exibe um ícone (i) clicável ao lado do FCP com o link da
  página de emissão própria + tipo/código da receita (config [integracao]
  fcp_separado em config/config.toml → Config.FCP_SEPARADO_UF).

As demais UFs continuam emitindo FCP junto com a GNRE normalmente (regra
isolada por UF — nenhum impacto global).
"""
from config.config import Config


def is_fcp_separado(uf):
    """True se a UF emite o FCP separadamente (fora da GNRE nacional).

    Args:
        uf: sigla da UF (ex.: 'AL').

    Returns:
        bool — True apenas para UFs cadastradas em Config.FCP_SEPARADO_UF.
    """
    uf = (uf or '').strip().upper()
    return uf in Config.FCP_SEPARADO_UF


def get_fcp_separado_info(uf):
    """Retorna as informações de emissão separada do FCP da UF.

    Args:
        uf: sigla da UF (ex.: 'AL').

    Returns:
        dict com {'link', 'tipo_receita', 'codigo_receita'} da UF, ou None
        se a UF não estiver cadastrada em Config.FCP_SEPARADO_UF.
    """
    uf = (uf or '').strip().upper()
    info = Config.FCP_SEPARADO_UF.get(uf)
    if not info:
        return None
    return {
        'link': (info.get('link') or '').strip(),
        'tipo_receita': (info.get('tipo_receita') or '').strip(),
        'codigo_receita': (info.get('codigo_receita') or '').strip(),
    }


def valores_gnre_para_nota(nota):
    """Calcula os valores da guia GNRE a partir da nota, respeitando FCP separado.

    UFs com FCP separado (ex.: AL/FECOEP):
        valor_principal = DIFAL
        valor_fecp       = 0.0
        valor_total      = DIFAL

    Demais UFs (comportamento atual preservado):
        valor_principal = DIFAL
        valor_fecp       = FCP
        valor_total      = DIFAL + FCP

    Args:
        nota: instância de NotaFiscal (com valor_difal_total/valor_fcp_total).

    Returns:
        tuple (valor_principal, valor_fecp, valor_total) como float.
    """
    if nota is None:
        return (0.0, 0.0, 0.0)

    difal = float(nota.valor_difal_total or 0)
    fcp = float(getattr(nota, 'valor_fcp_total', None) or 0)
    uf = (getattr(nota, 'uf_destino', None) or '').strip().upper()

    if is_fcp_separado(uf):
        # FCP emitido fora do portal nacional — guia GNRE apenas com o DIFAL.
        return (difal, 0.0, difal)

    return (difal, fcp, difal + fcp)