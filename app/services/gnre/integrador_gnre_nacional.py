"""Integrador GNRE Nacional (fluxo atual — portal GNRE Nacional SOAP).

Wrapper sobre o ``GNREService`` existente que implementa o contrato ABC
``BaseIntegradorGNRE``. Preserva o fluxo de emissão atual (SOAP assíncrono,
homologação p/ teste, produção com guard) e usa o perfil declarativo por UF.
"""
from .base_integrador import BaseIntegradorGNRE


class IntegradorGnreNacional(BaseIntegradorGNRE):
    """Integrador via portal nacional GNRE (LoteRecepcao/ResultadoLote/ConfigUf)."""

    def __init__(self, ambiente=None):
        self.ambiente = ambiente

    def _servico(self):
        from app.services.gnre_service import GNREService
        return GNREService(ambiente=self.ambiente)

    def config_receita(self, uf, receita, ambiente=None):
        from app.services.gnre_uf_config import carregar_perfil
        perfil = carregar_perfil(receita, uf)
        if perfil:
            return perfil
        # Fallback: consulta SOAP GnreConfigUF (síncrona, produção primária)
        svc = GNREService(ambiente=ambiente or self.ambiente or 'producao')
        return svc.consultar_config_uf(uf, receita)

    def gerar_xml(self, guia, **kwargs):
        """Gera o XML do lote GNRE contendo a guia (bytes)."""
        svc = self._servico()
        return svc.gerar_xml_lote([guia], **kwargs)

    def enviar(self, guia, autorizar_envio=False, **kwargs):
        """Envia a guia (fluxo assíncrono com recibo) e retorna dict de resultado."""
        svc = self._servico()
        if not autorizar_envio and getattr(self, '_default_sem_autorizacao', False):
            raise PermissionError(
                'Envio ao webservice GNRE não autorizado. '
                'Forneça autorizar_envio=True apenas após confirmação explícita.'
            )
        return svc.emitir_gnre_individual(guia, autorizar_envio=autorizar_envio, **kwargs)

    def consultar(self, guia):
        """Consulta o resultado de um protocolo/recibo associado à guia."""
        recibo = getattr(guia, 'recibo_lote', None)
        if not recibo:
            return {'erro': 'Guia sem recibo/protocolo para consulta.'}
        svc = self._servico()
        return svc.consultar_resultado_lote(recibo)