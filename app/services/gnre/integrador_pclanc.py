"""Integrador PCLANC (stub) — UFs SP/ES (integração própria futura).

Por enquanto, SP e ES NÃO emitem guia no portal nacional GNRE — as notas
DIFAL são lançadas diretamente na tabela PCLANC do Oracle (fluxo existente
em `LancamentoWinthorService`). Este stub marca o local onde será plugada
a integração própria de cada UF (EFD/SEFAZ/portal estadual) no futuro.

O método `enviar` retorna um erro informativo para que as rotas saibam que
a emissão GNRE não se aplica a UFs PCLANC (sem quebrar o contrato ABC).
"""
from .base_integrador import BaseIntegradorGNRE


class IntegradorPclanc(BaseIntegradorGNRE):
    """Integrador stub para UFs que usam PCLANC direto (SP/ES hoje)."""

    def __init__(self, ambiente=None):
        self.ambiente = ambiente

    def config_receita(self, uf, receita, ambiente=None):
        from app.services.gnre_uf_config import carregar_perfil
        return carregar_perfil(receita, uf)

    def gerar_xml(self, guia):
        raise NotImplementedError(
            f'UF {getattr(guia, "uf_favorecida", "")} usa integração própria '
            f'(PCLANC) — não gera XML GNRE nacional.'
        )

    def enviar(self, guia, autorizar_envio=False):
        return {
            'sucesso': False,
            'erro': (
                f'UF {getattr(guia, "uf_favorecida", "")} não usa o portal '
                f'nacional GNRE. Integração própria (PCLANC/SEFAZ) será '
                f'implementada em etapa futura.'
            ),
        }

    def consultar(self, guia):
        return {'erro': 'UF PCLANC não possui protocolo no portal nacional GNRE.'}